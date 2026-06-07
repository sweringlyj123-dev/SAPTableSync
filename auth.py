"""
SAPTableSync — API authentication (C3 fix).

Provides:
- Cookie-based session auth via Starlette's SessionMiddleware
- Single-admin bootstrap driven by env vars (ADMIN_USERNAME / ADMIN_PASSWORD),
  password bcrypt-hashed in memory on startup
- Endpoints:  POST /api/auth/login,  POST /api/auth/logout,  GET /api/auth/me
- HTTP middleware that gates every /api/* route except /api/auth/*

Design notes:
- Session cookie is httponly=True (XSS-resistant) and samesite="lax" (basic CSRF guard).
  For deployments behind a reverse proxy, set COOKIE_SECURE=true to enable
  the Secure flag (HTTPS-only).
- The middleware also performs a same-origin check on state-changing methods
  (POST/PUT/DELETE) to mitigate cross-site form submissions.
- All sensitive material (password hash) is computed in memory only and is
  never written to disk.
"""
from __future__ import annotations

import os
import secrets
import logging
from typing import Optional

# Load .env BEFORE reading env vars (must come before any os.getenv call).
# config.py also calls load_dotenv() but is imported after auth in main.py,
# so we have to do it ourselves to ensure SESSION_SECRET etc. resolve.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

import bcrypt
from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

logger = logging.getLogger(__name__)


# ─── Config (resolved once at module import) ──────────────────────────────────

SESSION_SECRET: str = os.getenv("SESSION_SECRET", "")
ADMIN_USERNAME: str = os.getenv("ADMIN_USERNAME", "")
ADMIN_PASSWORD_PLAIN: str = os.getenv("ADMIN_PASSWORD", "")
COOKIE_SECURE: bool = os.getenv("COOKIE_SECURE", "false").lower() in ("1", "true", "yes")
SESSION_MAX_AGE: int = int(os.getenv("SESSION_MAX_AGE", "86400"))  # 24h default


def is_configured() -> bool:
    """True if the minimum required env vars are present and non-empty."""
    return bool(SESSION_SECRET) and bool(ADMIN_USERNAME) and bool(ADMIN_PASSWORD_PLAIN)


def validate_on_startup() -> None:
    """
    Hard-fail at startup if auth env is incomplete. Mirrors the C1 pattern
    of refusing to 'soft-start' with missing secrets.
    """
    missing = []
    if not SESSION_SECRET:
        missing.append("SESSION_SECRET")
    if not ADMIN_USERNAME:
        missing.append("ADMIN_USERNAME")
    if not ADMIN_PASSWORD_PLAIN:
        missing.append("ADMIN_PASSWORD")
    if missing:
        raise RuntimeError(
            f"[C3 auth] Missing required environment variables: {', '.join(missing)}. "
            "Copy .env.example to .env and fill in auth settings before launching."
        )
    if len(SESSION_SECRET) < 32:
        raise RuntimeError(
            "[C3 auth] SESSION_SECRET must be at least 32 characters. "
            "Generate one with:  python -c \"import secrets; print(secrets.token_urlsafe(48))\""
        )


# ─── Password hash (computed once on import) ──────────────────────────────────

_PASSWORD_HASH: Optional[bytes] = None


def _ensure_hash() -> bytes:
    global _PASSWORD_HASH
    if _PASSWORD_HASH is None:
        _PASSWORD_HASH = bcrypt.hashpw(ADMIN_PASSWORD_PLAIN.encode("utf-8"), bcrypt.gensalt())
    return _PASSWORD_HASH


def verify_credentials(username: str, password: str) -> bool:
    """Constant-ish-time credential check using bcrypt."""
    if not is_configured():
        return False
    if not secrets.compare_digest(username.encode("utf-8"), ADMIN_USERNAME.encode("utf-8")):
        # Still hash a dummy to keep timing similar
        bcrypt.checkpw(b"dummy", _ensure_hash())
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8"), _ensure_hash())
    except Exception:
        return False


# ─── Router ───────────────────────────────────────────────────────────────────

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginPayload(BaseModel):
    username: str = Field(..., min_length=1, max_length=128)
    password: str = Field(..., min_length=1, max_length=256)


@router.post("/login")
async def login(payload: LoginPayload, request: Request):
    if not verify_credentials(payload.username, payload.password):
        # Constant delay to discourage username enumeration
        import time as _t
        _t.sleep(0.3)
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    request.session["user"] = payload.username
    request.session["login_at"] = int(__import__("time").time())
    return {"success": True, "user": payload.username}


@router.post("/logout")
async def logout(request: Request):
    request.session.clear()
    return {"success": True}


@router.get("/me")
async def me(request: Request):
    user = request.session.get("user")
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return {"user": user, "login_at": request.session.get("login_at")}


# ─── Middleware ───────────────────────────────────────────────────────────────

# Paths that never require auth.
_PUBLIC_PREFIXES = (
    "/static/",
    "/api/auth/",
)


def _is_public(path: str) -> bool:
    if path == "/" or path == "/login.html" or path == "/favicon.ico":
        return True
    return any(path.startswith(p) for p in _PUBLIC_PREFIXES)


def install_session_middleware(app) -> None:
    """
    Attach SessionMiddleware to the FastAPI app.

    Call this once, right after `app = FastAPI(...)` in main.py.
    """
    if not SESSION_SECRET:
        # Defer the failure to validate_on_startup() so unit tests / imports
        # don't crash on missing env. The startup event will raise clearly.
        logger.warning("[C3 auth] SESSION_SECRET not set; SessionMiddleware installed with empty key (UNSAFE).")
    app.add_middleware(
        SessionMiddleware,
        secret_key=SESSION_SECRET or "INSECURE-DO-NOT-USE-IN-PROD",
        session_cookie="sap_session",
        max_age=SESSION_MAX_AGE,
        same_site="lax",
        https_only=COOKIE_SECURE,
    )


async def auth_gate_middleware(request: Request, call_next):
    """
    Gate /api/* (except /api/auth/*) behind a valid session.
    Static assets and the SPA shell are always public; the SPA itself
    calls /api/auth/me on load to decide whether to render the login page.
    """
    path = request.url.path

    if _is_public(path):
        return await call_next(request)

    # Optional Origin/Referer check for state-changing methods to mitigate CSRF.
    if request.method in ("POST", "PUT", "DELETE", "PATCH") and path.startswith("/api/"):
        origin = request.headers.get("origin") or request.headers.get("referer") or ""
        host = request.headers.get("host", "")
        if host and origin:
            # Accept same-host origin (e.g. http://localhost:8001)
            allowed = (origin.startswith(f"http://{host}") or
                       origin.startswith(f"https://{host}"))
            if not allowed:
                return JSONResponse(
                    status_code=status.HTTP_403_FORBIDDEN,
                    content={"detail": "Cross-origin request rejected"},
                )

    if not request.session.get("user"):
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": "Not authenticated"},
        )

    return await call_next(request)
