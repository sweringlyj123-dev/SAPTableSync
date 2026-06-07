"""
Smoke tests for the C3 full-site API authentication.

C3 added cookie-based session auth to every `/api/*` route (except
`/api/auth/*`). These tests verify the gate works end-to-end via
FastAPI's TestClient — no real DB or SAP needed.

Coverage:
    - Public paths (/api/auth/login, /api/auth/me) are reachable
    - Wrong password returns 401
    - Correct password returns 200 and sets the session cookie
    - /api/auth/me with the cookie returns 200
    - Protected routes without cookie return 401
    - Protected routes with cookie reach the handler (200/422, not 401)
    - Cross-origin POST to a protected route returns 403
    - Same-origin POST is allowed past the origin check
    - Logout clears the session
"""
import pytest
from fastapi.testclient import TestClient

# Importing main constructs the FastAPI app and installs all middleware.
# conftest.py has set the required env vars (SESSION_SECRET, etc.) so
# the C3 startup validation would not raise if the app were started.
import main

CORRECT_USER = "testadmin"
CORRECT_PASS = "testpassword123"


@pytest.fixture
def client():
    """Function-scoped TestClient so cookies (and any other per-test state)
    don't leak across tests."""
    return TestClient(main.app, raise_server_exceptions=False)


# ── /api/auth/* — public ─────────────────────────────────────────────────

class TestAuthEndpointsPublic:
    def test_login_wrong_password_returns_401(self, client):
        r = client.post("/api/auth/login", json={
            "username": CORRECT_USER, "password": "WRONG",
        })
        assert r.status_code == 401

    def test_login_unknown_user_returns_401(self, client):
        r = client.post("/api/auth/login", json={
            "username": "nobody", "password": CORRECT_PASS,
        })
        assert r.status_code == 401

    def test_login_correct_credentials_returns_200_and_sets_cookie(self, client):
        r = client.post("/api/auth/login", json={
            "username": CORRECT_USER, "password": CORRECT_PASS,
        })
        assert r.status_code == 200, r.text
        body = r.json()
        assert body.get("success") is True
        assert body.get("user") == CORRECT_USER
        # The session cookie should be set on the response
        assert "sap_session" in r.cookies

    def test_me_without_cookie_returns_401(self, client):
        r = client.get("/api/auth/me")
        assert r.status_code == 401


# ── Protected routes are gated ───────────────────────────────────────────

class TestProtectedRoutesGated:
    """Pick a few representative protected endpoints. We don't care about
    their actual response payload (they may 200, 422, 500 depending on
    missing test fixtures) — only that the auth gate is REACHED."""

    @pytest.mark.parametrize("path", [
        "/api/clients",
        "/api/table-configs",
        "/api/sync/upload",
        "/api/sync/upload/progress/nonexistent",
        "/api/rfc/configs",
    ])
    def test_protected_get_without_cookie_returns_401(self, client, path):
        r = client.get(path)
        assert r.status_code == 401, f"GET {path} should be 401 without cookie, got {r.status_code}"
        assert r.json().get("detail") == "Not authenticated"

    def test_protected_post_without_cookie_returns_401(self, client):
        r = client.post("/api/clients", json={})
        assert r.status_code == 401

    def test_protected_get_with_cookie_reaches_handler(self, client):
        """Log in, then a protected GET should pass the auth gate. The
        handler itself may fail (e.g. DB not connected) but it should NOT
        be 401."""
        # Login
        login = client.post("/api/auth/login", json={
            "username": CORRECT_USER, "password": CORRECT_PASS,
        })
        assert login.status_code == 200
        # Use the session cookie in the next request
        r = client.get("/api/clients")
        assert r.status_code != 401, f"Got 401 with valid cookie: {r.text}"


# ── Same-origin / cross-origin checks ────────────────────────────────────

class TestOriginCheck:
    def test_cross_origin_post_returns_403(self, client):
        """POST/PUT/DELETE/PATCH from a different origin must be rejected
        with 403, regardless of authentication state."""
        # Login first to make sure we have a valid session
        client.post("/api/auth/login", json={
            "username": CORRECT_USER, "password": CORRECT_PASS,
        })
        r = client.post(
            "/api/clients",
            json={"name": "evil"},
            headers={"Origin": "http://evil.com"},
        )
        assert r.status_code == 403, f"Cross-origin POST should be 403, got {r.status_code}: {r.text}"
        assert "Cross-origin" in r.json().get("detail", "")

    def test_same_origin_post_passes_origin_check(self, client):
        """POST with an Origin matching the Host should pass the origin
        check. (It may then fail with 401 if no cookie, or hit the handler
        and return 200/422/etc.)"""
        r = client.post(
            "/api/clients",
            json={"name": "good"},
            headers={"Origin": "http://testserver"},
        )
        # We're not asserting 200 because the handler may 422/500 on bad
        # payload, but we ARE asserting it's not 403.
        assert r.status_code != 403, f"Same-origin POST should not be 403, got {r.text}"

    def test_cross_origin_get_is_not_origin_checked(self, client):
        """The Origin check only applies to state-changing methods (POST/PUT/
        DELETE/PATCH). GET cross-origin is allowed by the origin middleware
        (the auth gate then handles auth)."""
        r = client.get(
            "/api/clients",
            headers={"Origin": "http://evil.com"},
        )
        # Cross-origin GET bypasses origin check, hits auth gate, returns 401
        assert r.status_code == 401


# ── Logout ───────────────────────────────────────────────────────────────

class TestLogout:
    def test_logout_clears_session(self, client):
        # Login
        client.post("/api/auth/login", json={
            "username": CORRECT_USER, "password": CORRECT_PASS,
        })
        # Verify /me works
        me1 = client.get("/api/auth/me")
        assert me1.status_code == 200
        # Logout
        logout = client.post("/api/auth/logout")
        assert logout.status_code == 200
        # /me should now be 401
        me2 = client.get("/api/auth/me")
        assert me2.status_code == 401
