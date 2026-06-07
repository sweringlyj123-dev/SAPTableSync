"""
SAPTableSync — FastAPI Backend
Serves API endpoints and static frontend files.
Uses SAP standard RFC_READ_TABLE for data extraction.
"""

import os
import sys

# Add SAP NW RFC SDK DLL path on Windows (before pyrfc import)
if sys.platform == "win32":
    nwrfcsdk_home = os.environ.get("SAPNWRFC_HOME", r"C:\nwrfcsdk")
    dll_path = os.path.join(nwrfcsdk_home, "lib")
    if os.path.exists(dll_path):
        os.add_dll_directory(dll_path)

import json
import uuid
import logging
import datetime
import threading
import time
import traceback
from pathlib import Path
from typing import Optional, List, Dict, Any, Union

from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import RedirectResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

import auth
from config import (
    SAP_DEFAULTS, DB_DEFAULTS, SAP_TYPE_TO_SQL,
    DEFAULT_ROWCOUNT, MAX_TOTAL_ROWS, SQL_BATCH_SIZE,
    SAP_RETRY_DELAYS, SAP_RETRY_MAX,
)
from sap_client import (
    build_options_from_template,
    build_options_for_multi_bukrs,
    call_sap_read_table,
    call_sap_read_table_smart,
    call_sap_read_table_all,
    get_sap_table_fields,
    estimate_wa_width,
    discover_rfc_interface,
    call_rfc_generic,
)
from db_client import DatabaseClient

# ─── Logging ──────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# ─── Paths ────────────────────────────────────────────────────────────────────

BASE_DIR = Path(__file__).parent.resolve()
STATIC_DIR = BASE_DIR / "static"
CLIENTS_FILE = BASE_DIR / "clients.json"
CONFIG_FILE = BASE_DIR / "config.json"
TABLE_CONFIGS_FILE = BASE_DIR / "table_configs.json"
SYNC_LOG_FILE = BASE_DIR / "sync_logs.json"
SCHEDULED_TASKS_FILE = BASE_DIR / "scheduled_tasks.json"
SCHEDULED_TASK_LOGS_DIR = BASE_DIR / "scheduled_task_logs"
SCHEDULED_TASK_LOGS_DIR.mkdir(exist_ok=True)

# ─── JSON Storage Helpers ─────────────────────────────────────────────────────

def load_json(path: Path, default: Any = None) -> Any:
    if default is None:
        default = [] if path.suffix == ".json" else {}
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                return json.load(f)
        except Exception as e:
            logger.warning(f"Failed to load {path}: {e}")
    return default

def save_json(path: Path, data: Any) -> None:
    """
    Atomically write JSON to `path` via tmp-file + os.replace.

    Crash-safe: a reader will always see either the old contents or the new
    contents, never a half-written file. On Windows, os.replace is atomic for
    files on the same volume (rename(2) replacement).
    """
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8-sig") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        # Best-effort cleanup of orphan tmp file so it does not accumulate
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        raise

def load_clients() -> List[Dict[str, Any]]:
    return load_json(CLIENTS_FILE, [])

def save_clients(clients: List[Dict[str, Any]]) -> None:
    save_json(CLIENTS_FILE, clients)

def load_config_dict() -> Dict[str, Any]:
    default = {"sap": dict(SAP_DEFAULTS), "db": dict(DB_DEFAULTS)}
    return load_json(CONFIG_FILE, default)

def save_config_dict(cfg: Dict[str, Any]) -> None:
    save_json(CONFIG_FILE, cfg)

def load_table_configs() -> List[Dict[str, Any]]:
    return load_json(TABLE_CONFIGS_FILE, [])

def save_table_configs(configs: List[Dict[str, Any]]) -> None:
    save_json(TABLE_CONFIGS_FILE, configs)

def load_sync_logs() -> List[Dict[str, Any]]:
    return load_json(SYNC_LOG_FILE, [])

def save_sync_logs(logs: List[Dict[str, Any]]) -> None:
    # Rotate if file > 5MB
    if SYNC_LOG_FILE.exists():
        size_mb = SYNC_LOG_FILE.stat().st_size / (1024 * 1024)
        if size_mb > 5:
            timestamp = datetime.datetime.now().strftime("%Y%m%d")
            rotated = SYNC_LOG_FILE.parent / f"sync_logs_{timestamp}.json"
            SYNC_LOG_FILE.rename(rotated)
            logger.info(f"[LogRotate] sync_logs.json rotated to {rotated.name} ({size_mb:.1f}MB)")
            # Clean old files (keep 10)
            rot_files = sorted(
                SYNC_LOG_FILE.parent.glob("sync_logs_*.json"),
                key=lambda p: os.path.getmtime(p), reverse=True
            )
            for old in rot_files[10:]:
                try:
                    os.remove(old)
                except Exception as e:
                    logger.warning(f"[LogRotate] Failed to remove {old}: {e}")
    save_json(SYNC_LOG_FILE, logs)

def load_scheduled_tasks() -> List[Dict[str, Any]]:
    return load_json(SCHEDULED_TASKS_FILE, [])

def save_scheduled_tasks(tasks: List[Dict[str, Any]]) -> None:
    save_json(SCHEDULED_TASKS_FILE, tasks)

def load_rfc_configs() -> List[Dict[str, Any]]:
    return load_json(RFC_CONFIGS_FILE, [])

def save_rfc_configs(configs: List[Dict[str, Any]]) -> None:
    save_json(RFC_CONFIGS_FILE, configs)

# ─── FastAPI App ──────────────────────────────────────────────────────────────

app = FastAPI(title="SAPTableSync", version="1.0.0")

# CORS — kept restrictive on purpose; auth_gate_middleware handles same-origin
# checks for state-changing requests, so allowing "*" here is safe only because
# cookies are samesite=lax and the browser will refuse to send them cross-site.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# C3 fix — install session middleware (cookie-based) and the auth gate.
# In Starlette, the LAST middleware added is the OUTERMOST. We want:
#   request → SessionMiddleware (read cookie) → auth_gate (check session) → handler
# So auth_gate is added FIRST (innermost) and SessionMiddleware SECOND (outer).
app.middleware("http")(auth.auth_gate_middleware)
auth.install_session_middleware(app)

# Auth routes (/api/auth/login, /logout, /me)
app.include_router(auth.router)

# Mount static files
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


RFC_HISTORY_FILE = BASE_DIR / "rfc_history.json"
RFC_MAPPINGS_FILE = BASE_DIR / "rfc_mappings.json"
RFC_CONFIGS_FILE = BASE_DIR / "rfc_configs.json"

upload_tasks: Dict[str, Dict[str, Any]] = {}
task_lock = threading.Lock()

# One-time task registry
one_time_tasks: Dict[str, Dict[str, Any]] = {}
one_time_lock = threading.Lock()

# ─── Generic RFC Call progress tracking ───────────────────────────────────────

rfc_upload_tasks: Dict[str, Dict[str, Any]] = {}
rfc_task_lock = threading.Lock()

# ─── RFC Execute Data Files (persistent cache for upload reuse) ────────────────
# Files are stored in a temp directory, cleaned up after successful upload.
_rfc_execute_data_dir = BASE_DIR / "rfc_execute_cache"
_rfc_execute_data_dir.mkdir(exist_ok=True)

# ─── Pydantic Models ──────────────────────────────────────────────────────────

class ClientCreate(BaseModel):
    name: str
    client: str = "200"
    user: str = "HT035"
    passwd: str = ""
    ashost: str = "192.168.10.9"
    sysnr: str = "02"
    lang: str = "ZH"
    enabled: bool = True

class ClientUpdate(BaseModel):
    name: Optional[str] = None
    client: Optional[str] = None
    user: Optional[str] = None
    passwd: Optional[str] = None
    ashost: Optional[str] = None
    sysnr: Optional[str] = None
    lang: Optional[str] = None
    enabled: Optional[bool] = None

class ConfigUpdate(BaseModel):
    sap: Optional[Dict[str, Any]] = None
    db: Optional[Dict[str, Any]] = None

class TableConfigCreate(BaseModel):
    name: str
    sap_table: str
    fields: List[str]
    where_template: str
    target_table: str
    key_fields: List[str]
    sync_mode: str = "merge"
    enabled: bool = True

class TableConfigUpdate(BaseModel):
    name: Optional[str] = None
    sap_table: Optional[str] = None
    fields: Optional[List[str]] = None
    where_template: Optional[str] = None
    target_table: Optional[str] = None
    key_fields: Optional[List[str]] = None
    sync_mode: Optional[str] = None
    enabled: Optional[bool] = None

class SyncPreviewRequest(BaseModel):
    config_id: str
    client_id: str
    params: Dict[str, str]  # e.g. {"bukrs": "9110", "date_from": "20250101", "date_to": "20250131"}

class SyncUploadRequest(BaseModel):
    config_id: str
    client_id: str
    params: Dict[str, str]
    override_max_rows: int = 0

class TableFieldsDiscoverRequest(BaseModel):
    client_id: str
    sap_table: str

class SyncExportRequest(BaseModel):
    config_id: str
    client_id: str
    params: Dict[str, str] = {}
    max_rows: int = 0

class ScheduledTaskCreate(BaseModel):
    name: str
    config_id: str
    client_id: str
    params: Dict[str, str]
    schedule_type: str = "daily"
    hour: int = 2
    minute: int = 0
    week_day: Optional[str] = None
    day_of_month: Optional[int] = None
    enabled: bool = True

class ScheduledTaskUpdate(BaseModel):
    name: Optional[str] = None
    config_id: Optional[str] = None
    client_id: Optional[str] = None
    params: Optional[Dict[str, str]] = None
    schedule_type: Optional[str] = None
    hour: Optional[int] = None
    minute: Optional[int] = None
    week_day: Optional[str] = None
    day_of_month: Optional[int] = None
    enabled: Optional[bool] = None

class OneTimeTaskCreate(BaseModel):
    name: str
    config_id: str
    client_id: str
    params: Dict[str, str]
    run_datetime: str  # "YYYY-MM-DD HH:MM:SS"


# ─── Generic RFC Models ───────────────────────────────────────────────────────

class RfcDiscoverRequest(BaseModel):
    rfc_name: str
    client_id: str


class RfcCallRequest(BaseModel):
    rfc_name: str
    client_id: str
    import_params: Optional[Dict[str, Any]] = {}
    tables_params: Optional[Dict[str, List[Dict[str, Any]]]] = {}


class RfcUploadRequest(BaseModel):
    rfc_name: str
    client_id: str
    import_params: Optional[Dict[str, Any]] = {}
    tables_params: Optional[Dict[str, List[Dict[str, Any]]]] = {}
    target_table: str
    selected_fields: List[str]  # which return table fields to upload
    result_table: str = ""      # which RFC return table to upload from
    key_fields: List[str] = []
    sync_mode: str = "merge"
    data_token: Optional[str] = None  # token to read cached execute result


class RfcConfigCreate(BaseModel):
    name: str
    rfc_name: str
    client_id: str
    import_params: Optional[Dict[str, Any]] = {}
    tables_params: Optional[Dict[str, List[Dict[str, Any]]]] = {}
    target_table: str
    key_fields: List[str] = []
    sync_mode: str = "merge"
    enabled: bool = True
    description: Optional[str] = ""
    field_descriptions: Optional[Dict[str, str]] = {}


class RfcConfigUpdate(BaseModel):
    name: Optional[str] = None
    rfc_name: Optional[str] = None
    client_id: Optional[str] = None
    import_params: Optional[Dict[str, Any]] = None
    tables_params: Optional[Dict[str, List[Dict[str, Any]]]] = None
    target_table: Optional[str] = None
    key_fields: Optional[List[str]] = None
    sync_mode: Optional[str] = None
    enabled: Optional[bool] = None
    description: Optional[str] = None
    field_descriptions: Optional[Dict[str, str]] = None


class RfcConfigExecuteRequest(BaseModel):
    client_id: Optional[str] = None
    import_params_override: Optional[Dict[str, Any]] = None
    tables_params_override: Optional[Dict[str, List[Dict[str, Any]]]] = None
    result_table: Optional[str] = None  # 指定返回哪个表格的数据
    execute_task_id: Optional[str] = None  # 可选：指定缓存ID用于后续上传


# ─── Frontend: Serve index.html ───────────────────────────────────────────────

@app.get("/")
async def serve_index():
    return RedirectResponse(url="/static/index.html")

@app.get("/login.html")
async def serve_login():
    return RedirectResponse(url="/static/login.html")


# ─── API: Config ──────────────────────────────────────────────────────────────

@app.get("/api/config")
async def get_config():
    """Get current configuration (passwords masked)."""
    cfg = load_config_dict()
    if "sap" in cfg and "passwd" in cfg["sap"]:
        cfg["sap"]["passwd"] = "******"
    if "db" in cfg and "pwd" in cfg["db"]:
        cfg["db"]["pwd"] = "******"
    return cfg

@app.post("/api/config")
async def update_config(req: ConfigUpdate):
    """Update configuration (SAP or DB section)."""
    cfg = load_config_dict()
    if req.sap is not None:
        if req.sap.get("passwd") == "******":
            req.sap.pop("passwd", None)
        cfg["sap"] = {**cfg.get("sap", {}), **req.sap}
    if req.db is not None:
        if req.db.get("pwd") == "******":
            req.db.pop("pwd", None)
        cfg["db"] = {**cfg.get("db", {}), **req.db}
    save_config_dict(cfg)
    return {"success": True, "message": "配置已保存"}

@app.post("/api/config/test/sap")
async def test_sap_connection(config_data: Optional[Dict[str, Any]] = None):
    """Test SAP connection."""
    cfg = load_config_dict()
    test_cfg = config_data if config_data else cfg.get("sap", {})
    conn, result = _create_sap_connection(test_cfg)
    if conn:
        try:
            conn.close()
        except Exception:
            pass
    return result

@app.post("/api/config/test/db")
async def test_db_connection(config_data: Optional[Dict[str, Any]] = None):
    """Test database connection."""
    cfg = load_config_dict()
    test_cfg = config_data if config_data else cfg.get("db", {})
    db = DatabaseClient()
    result = db.connect(test_cfg)
    db.close()
    return result


# ─── API: Clients ─────────────────────────────────────────────────────────────

@app.get("/api/clients")
async def list_clients():
    """Get all clients (passwords masked)."""
    clients = load_clients()
    for c in clients:
        c["passwd"] = "******"
    return clients

@app.post("/api/clients")
async def create_client(req: ClientCreate):
    """Add a new client."""
    clients = load_clients()
    new_id = str(uuid.uuid4())
    clients.append({
        "id": new_id,
        "name": req.name,
        "client": req.client,
        "user": req.user,
        "passwd": req.passwd,
        "ashost": req.ashost,
        "sysnr": req.sysnr,
        "lang": req.lang,
        "enabled": req.enabled,
    })
    save_clients(clients)
    return {"success": True, "id": new_id}

@app.put("/api/clients/{client_id}")
async def update_client(client_id: str, req: ClientCreate):
    """Update an existing client. If password is empty, keep the existing one."""
    clients = load_clients()
    for i, c in enumerate(clients):
        if c["id"] == client_id:
            passwd = req.passwd if req.passwd else c.get("passwd", "")
            clients[i] = {
                "id": client_id,
                "name": req.name,
                "client": req.client,
                "user": req.user,
                "passwd": passwd,
                "ashost": req.ashost,
                "sysnr": req.sysnr,
                "lang": req.lang,
                "enabled": req.enabled,
            }
            save_clients(clients)
            return {"success": True}
    raise HTTPException(status_code=404, detail="客户端不存在")

@app.delete("/api/clients/{client_id}")
async def delete_client(client_id: str):
    """Delete a client."""
    clients = load_clients()
    original_len = len(clients)
    clients = [c for c in clients if c["id"] != client_id]
    if len(clients) == original_len:
        raise HTTPException(status_code=404, detail="客户端不存在")
    save_clients(clients)
    return {"success": True}

@app.post("/api/clients/{client_id}/test")
async def test_client_connection(client_id: str):
    """Test SAP connection for a specific client."""
    clients = load_clients()
    client = next((c for c in clients if c["id"] == client_id), None)
    if not client:
        raise HTTPException(status_code=404, detail="客户端不存在")

    logger.info(f"[ClientTest] Testing connection for {client.get('name', client_id)}...")
    conn, result = _create_sap_connection_with_retry(client)
    if conn:
        try:
            conn.close()
        except Exception:
            pass
    return result


# ─── API: Table Configs ──────────────────────────────────────────────────────

@app.get("/api/table-configs")
async def list_table_configs():
    """Get all table configurations."""
    return load_table_configs()

@app.post("/api/table-configs")
async def create_table_config(req: TableConfigCreate):
    """Create a new table configuration."""
    configs = load_table_configs()
    config = req.model_dump()
    config["id"] = str(uuid.uuid4())
    configs.append(config)
    save_table_configs(configs)
    return {"success": True, "id": config["id"], "config": config}

@app.put("/api/table-configs/{config_id}")
async def update_table_config(config_id: str, req: TableConfigUpdate):
    """Update an existing table configuration."""
    configs = load_table_configs()
    for i, c in enumerate(configs):
        if c["id"] == config_id:
            update_data = req.model_dump(exclude_unset=True)
            configs[i].update(update_data)
            save_table_configs(configs)
            return {"success": True, "config": configs[i]}
    raise HTTPException(status_code=404, detail="表配置不存在")

@app.delete("/api/table-configs/{config_id}")
async def delete_table_config(config_id: str):
    """Delete a table configuration."""
    configs = load_table_configs()
    new_configs = [c for c in configs if c["id"] != config_id]
    if len(new_configs) == len(configs):
        raise HTTPException(status_code=404, detail="表配置不存在")
    save_table_configs(new_configs)
    return {"success": True}

@app.post("/api/table-configs/{config_id}/test")
async def test_table_config(config_id: str):
    """Test a table config: verify SAP table exists and return field metadata."""
    configs = load_table_configs()
    config = next((c for c in configs if c["id"] == config_id), None)
    if not config:
        raise HTTPException(status_code=404, detail="表配置不存在")

    cfg = load_config_dict()
    sap_config = cfg.get("sap", {})
    conn, result = _create_sap_connection(sap_config)
    if not conn:
        return result

    try:
        fields_meta = get_sap_table_fields(conn, config["sap_table"])
        if fields_meta.get("success"):
            # Check which configured fields exist in SAP
            sap_field_names = {f["FIELDNAME"] for f in fields_meta["fields"]}
            missing = [f for f in config.get("fields", []) if f not in sap_field_names]
            return {
                "success": True,
                "sap_fields": fields_meta["fields"],
                "configured_fields": config.get("fields", []),
                "missing_fields": missing,
                "message": f"SAP 表 {config['sap_table']} 存在，共 {len(fields_meta['fields'])} 个字段"
                + (f"，{len(missing)} 个配置字段在 SAP 中不存在: {', '.join(missing[:10])}" if missing else ""),
            }
        else:
            return {"success": False, "message": fields_meta.get("error", "无法获取 SAP 表结构")}
    finally:
        try:
            conn.close()
        except Exception:
            pass

@app.post("/api/table-fields/discover")
async def discover_table_fields(req: TableFieldsDiscoverRequest):
    """Fetch SAP table field metadata for table-config editing."""
    clients = load_clients()
    client = next((c for c in clients if c["id"] == req.client_id), None)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    sap_table = (req.sap_table or "").strip().upper()
    if not sap_table:
        raise HTTPException(status_code=400, detail="SAP table name is required")
    conn, result = _create_sap_connection_with_retry(client)
    if not conn:
        return result
    try:
        fields_meta = get_sap_table_fields(conn, sap_table)
        if not fields_meta.get("success"):
            return {"success": False, "message": fields_meta.get("error", "Cannot fetch SAP table structure"), "fields": []}
        return {"success": True, "sap_table": sap_table, "fields": fields_meta.get("fields", []),
                "message": f"SAP table {sap_table}: {len(fields_meta.get('fields',[]))} fields"}
    finally:
        try: conn.close()
        except Exception: pass

@app.post("/api/sync/export")
async def sync_export(req: SyncExportRequest):
    """
    Export SAP data directly to Excel (no database write).
    Reads table config, builds WHERE, calls RFC_READ_TABLE, generates Excel.
    """
    from io import BytesIO
    from fastapi.responses import StreamingResponse
    configs = load_table_configs()
    config = next((c for c in configs if c["id"] == req.config_id), None)
    if not config:
        raise HTTPException(status_code=404, detail="Table config not found")
    clients = load_clients()
    client = next((c for c in clients if c["id"] == req.client_id), None)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    conn, result = _create_sap_connection_with_retry(client)
    if not conn:
        return result
    try:
        options = build_options_from_template(config.get("where_template",""), req.params)
        # max_rows: 0 means no limit; otherwise cap at the requested count
        max_rows = req.max_rows if req.max_rows > 0 else MAX_TOTAL_ROWS
        sap_result = call_sap_read_table_all(conn, config["sap_table"], config.get("fields",[]), options, max_total=max_rows)
        # 获取字段中文描述
        field_descriptions = {}
        try:
            fields_meta = get_sap_table_fields(conn, config["sap_table"])
            if fields_meta.get("success"):
                for f in fields_meta.get("fields", []):
                    fname = f.get("FIELDNAME", "")
                    desc = f.get("DESCRIPTION", "")
                    if fname and desc:
                        field_descriptions[fname] = desc
        except Exception:
            pass  # 描述是可选的，不影响导出
    finally:
        try: conn.close()
        except Exception: pass
    if not sap_result.get("success"):
        raise HTTPException(status_code=500, detail=sap_result.get("error","RFC call failed"))
    all_fields = sap_result.get("fields", [])
    all_rows = sap_result.get("data", [])
    # Generate Excel
    import openpyxl
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = config["sap_table"][:31]
    hdr_font = Font(name='Arial', bold=True, color='FFFFFF', size=11)
    hdr_fill = PatternFill(start_color='4472C4', end_color='4472C4', fill_type='solid')
    hdr_align = Alignment(horizontal='center', vertical='center')
    thin = Border(left=Side(style='thin'), right=Side(style='thin'), top=Side(style='thin'), bottom=Side(style='thin'))
    # 写入表头：字段名 + 中文描述
    for ci, fn in enumerate(all_fields, 1):
        desc = field_descriptions.get(fn, "")
        header_name = f"{fn} {desc}" if desc else fn
        c = ws.cell(row=1, column=ci, value=header_name)
        c.font, c.fill, c.alignment, c.border = hdr_font, hdr_fill, hdr_align, thin
    row_font = Font(name='Arial', size=10)
    row_align = Alignment(horizontal='left', vertical='center')
    for ri, r in enumerate(all_rows, 2):
        for ci, fn in enumerate(all_fields, 1):
            v = r.get(fn,"")
            c = ws.cell(row=ri, column=ci)
            if isinstance(v, datetime.datetime): c.value, c.number_format = v, 'YYYY-MM-DD HH:MM:SS'
            elif isinstance(v, (int,float)): c.value = v
            elif v is None: c.value = ""
            else: c.value = str(v)
            c.font, c.alignment, c.border = row_font, row_align, thin
    ws.auto_filter.ref = f"A1:{ws.cell(row=1,column=len(all_fields)).coordinate}"
    ws.freeze_panes = 'A2'
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    fn = f"SAP_{config['sap_table']}_{ts}.xlsx"
    from urllib.parse import quote
    return StreamingResponse(buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fn)}"})

# ─── SAP Connection Helpers ───────────────────────────────────────────────────

def _create_sap_connection(client_config: Dict[str, Any]) -> tuple:
    """Create pyrfc connection. Returns (conn, result_dict)."""
    return _create_sap_connection_with_retry(client_config, max_retries=1)

def _create_sap_connection_with_retry(
    client_config: Dict[str, Any],
    max_retries: int = SAP_RETRY_MAX
) -> tuple:
    """Create pyrfc connection with retry. Returns (conn, result_dict)."""
    try:
        import pyrfc
    except ImportError:
        return None, {"success": False, "message": "pyrfc 未安装或 SAP NW RFC SDK 未配置"}

    conn_params = {
        "ashost": client_config.get("ashost", ""),
        "sysnr": client_config.get("sysnr", "00"),
        "client": client_config.get("client", "200"),
        "user": client_config.get("user", ""),
        "passwd": client_config.get("passwd", ""),
        "lang": client_config.get("lang", "ZH"),
        "codepage": client_config.get("codepage", "8400"),
    }
    conn_params = {k: v for k, v in conn_params.items() if v}

    last_error = None
    for attempt in range(max_retries):
        try:
            conn = pyrfc.Connection(**conn_params)
            return conn, {"success": True, "message": "SAP 连接成功"}
        except Exception as e:
            last_error = e
            if attempt < max_retries - 1:
                delay = SAP_RETRY_DELAYS[attempt]
                logger.warning(f"[SAP Retry] Attempt {attempt+1}/{max_retries} failed: {e}. Retrying in {delay}s...")
                time.sleep(delay)
            else:
                logger.error(f"[SAP Retry] All {max_retries} attempts failed: {e}")

    return None, {"success": False, "message": str(last_error)}


# ─── API: Sync ────────────────────────────────────────────────────────────────

@app.post("/api/sync/preview")
async def sync_preview(req: SyncPreviewRequest):
    """
    Preview data from SAP via RFC_READ_TABLE.
    Returns up to 200 rows without writing to database.
    """
    configs = load_table_configs()
    config = next((c for c in configs if c["id"] == req.config_id), None)
    if not config:
        raise HTTPException(status_code=404, detail="表配置不存在")

    clients = load_clients()
    client = next((c for c in clients if c["id"] == req.client_id), None)
    if not client:
        raise HTTPException(status_code=404, detail="客户端不存在")

    # Build WHERE options
    bukrs = req.params.get("bukrs", "")
    if bukrs and "," in bukrs:
        options = build_options_for_multi_bukrs(
            bukrs, config["where_template"], req.params
        )
    else:
        options = build_options_from_template(config["where_template"], req.params)

    # Check field count warning
    fields = config.get("fields", [])
    if fields:
        est_width = estimate_wa_width(fields)
        if est_width > 512:
            logger.warning(
                f"[Preview] Field count {len(fields)} may exceed 512-byte limit "
                f"(estimated {est_width} bytes). Consider reducing fields."
            )

    logger.info(f"[Preview] Table={config['sap_table']}, Fields={len(fields)}, Client={client.get('name')}")
    logger.info(f"[Preview] OPTIONS: {[o['TEXT'][:60] for o in options]}")

    conn, result = _create_sap_connection_with_retry(client)
    if not conn:
        return result

    try:
        result = call_sap_read_table_smart(
            conn,
            sap_table=config["sap_table"],
            fields=fields if fields else None,
            options=options,
            rowcount=200,  # Preview limit
            rowskips=0,
        )
        if result.get("success"):
            return {
                "success": True,
                "fields": result["fields"],
                "data": result["data"],
                "total": result["total"],
                "has_more": result.get("has_more", False),
                "options_used": [o["TEXT"] for o in options],
                "sap_table": config["sap_table"],
                "target_table": config["target_table"],
            }
        else:
            return {"success": False, "message": result.get("error", "RFC_READ_TABLE 失败")}
    finally:
        try:
            conn.close()
        except Exception:
            pass


@app.post("/api/sync/upload")
async def sync_upload(req: SyncUploadRequest):
    """Start background upload, return task_id immediately."""
    configs = load_table_configs()
    config = next((c for c in configs if c["id"] == req.config_id), None)
    if not config:
        raise HTTPException(status_code=404, detail="表配置不存在")

    clients = load_clients()
    client = next((c for c in clients if c["id"] == req.client_id), None)
    if not client:
        raise HTTPException(status_code=404, detail="客户端不存在")

    task_id = str(uuid.uuid4())
    thread = threading.Thread(
        target=_run_upload_task,
        args=(task_id, config, client, req.params, req.override_max_rows),
        daemon=True,
    )
    thread.start()

    return {
        "success": True,
        "task_id": task_id,
        "message": "上传任务已启动",
    }


def _run_upload_task(
    task_id: str,
    config: Dict[str, Any],
    client: Dict[str, Any],
    params: Dict[str, str],
    override_max_rows: int = 0,
):
    """Background worker: read SAP → write SQL Server → update progress."""
    with task_lock:
        upload_tasks[task_id] = {
            "status": "running",
            "progress": 0,
            "phase": "Initializing...",
            # C6 — honest counter schema. See db_client.merge_upsert /
            # delete_and_insert docstrings for the field semantics.
            "mode": None,                 # "merge" | "replace" — set on completion
            "total_processed": 0,          # rows the write op touched (canonical)
            "total_inserted": 0,          # real inserts (replace mode only)
            "total_deleted": 0,           # real deletes (replace mode only)
            "total_updated": 0,           # DEPRECATED — kept 0; see PROJECT.md C6
            "result": None,
            "error": None,
        }

    def _update(progress: int, phase: str, **kw):
        with task_lock:
            t = upload_tasks.get(task_id, {})
            t["progress"] = progress
            t["phase"] = phase
            for k, v in kw.items():
                t[k] = v

    try:
        _update(5, "Connecting to SAP...")
        conn, sap_result = _create_sap_connection_with_retry(client)
        if not conn:
            _update(0, "SAP connection failed", status="error",
                    error=sap_result.get("message", "SAP connection failed"))
            return

        # Build WHERE options for SAP
        bukrs = params.get("bukrs", "")
        if bukrs and "," in bukrs:
            options = build_options_for_multi_bukrs(bukrs, config["where_template"], params)
        else:
            options = build_options_from_template(config["where_template"], params)

        _update(15, "Reading data from SAP...")
        max_rows = override_max_rows if override_max_rows > 0 else MAX_TOTAL_ROWS
        result = call_sap_read_table_all(
            conn,
            sap_table=config["sap_table"],
            fields=config.get("fields"),
            options=options,
            max_total=max_rows,
        )
        try:
            conn.close()
        except Exception:
            pass

        if not result["success"]:
            _update(0, "SAP read failed", status="error", error=result.get("error", "Unknown error"))
            return

        total = result["total"]
        _update(40, f"SAP read complete: {total} rows", total=total)

        # Build DELETE WHERE conditions from SAP WHERE fields + actual data values.
        # C4: values are no longer f-string'd into SQL. We build a structured
        # list that db_client.delete_and_insert() converts to ?-parameterized
        # statements, with field-name + operator validation at the boundary.
        import re as _re2
        where_text = " ".join(o.get("TEXT", "") for o in options)
        SQL_KW = {"AND", "OR", "NOT", "WHERE", "LIKE", "IN", "BETWEEN", "IS", "NULL", "AS"}
        raw_matches = _re2.findall(r'\b([A-Z][A-Z0-9_]{1,9})\b', where_text)
        where_field_names = list(dict.fromkeys(m for m in raw_matches if m not in SQL_KW))
        delete_conditions: List[Dict[str, Any]] = []
        for wf in where_field_names:
            distinct_vals = list(dict.fromkeys(row.get(wf) for row in result["data"] if row.get(wf) is not None))
            if not distinct_vals:
                continue
            if len(distinct_vals) <= 10:
                delete_conditions.append({"field": wf, "op": "IN", "values": distinct_vals})
            else:
                # Fall back to a min/max range. Note: this is lex/min comparison
                # in SQL Server, which matches the pre-C4 behavior. For string
                # fields, "min" picks the alphabetically smallest value, which
                # is the same as a range-bounded deletion.
                delete_conditions.append({"field": wf, "op": ">=", "values": [min(distinct_vals)]})
                delete_conditions.append({"field": wf, "op": "<=", "values": [max(distinct_vals)]})

        # Connect to database
        _update(45, "Connecting to SQL Server...")
        cfg = load_config_dict()
        db_config = cfg.get("db", {})
        db = DatabaseClient()
        db_result = db.connect(db_config)
        if not db_result["success"]:
            _update(0, "DB connection failed", status="error", error=db_result.get("message", "Unknown"))

            try:
                conn.close()
            except Exception:
                pass
            return

        # Auto-create target table if needed
        _update(50, "Checking target table...")
        if not db.table_exists(config["target_table"]):
            _update(53, "Creating target table...")
            sap_conn, _ = _create_sap_connection_with_retry(client)
            if sap_conn:
                fields_meta = get_sap_table_fields(sap_conn, config["sap_table"])
                try:
                    sap_conn.close()
                except Exception:
                    pass
                if fields_meta.get("success"):
                    # Build field metadata dict keyed by field name for quick lookup
                    meta_by_name = {f["FIELDNAME"]: f for f in fields_meta["fields"]}
                    # Use config fields as authoritative order (not SAP metadata order)
                    configured_fields = config.get("fields", [])
                    # Build filtered + ordered field list for table creation
                    filtered_fields = [
                        meta_by_name[fname]
                        for fname in configured_fields
                        if fname in meta_by_name
                    ]
                    create_result = db.create_table_from_sap_fields(
                        config["target_table"], filtered_fields
                    )
                    if not create_result["success"]:
                        _update(0, "Failed to create table", status="error",
                                error=create_result.get("message", "Unknown"))
                        db.close()
                        return

        # Write data — use config fields as authoritative order (consistent with table schema)
        all_fields = list(config.get("fields", []))
        key_fields = config.get("key_fields", [])
        sync_mode = config.get("sync_mode", "merge")
        batch_size = SQL_BATCH_SIZE

        if sync_mode == "replace":
            _update(55, "Writing to DB (replace mode)...")
            write_result = db.delete_and_insert(
                config["target_table"], all_fields, result["data"],
                delete_conditions=delete_conditions, batch_size=batch_size,
            )
        else:
            _update(55, "Writing to DB (merge mode)...")
            write_result = db.merge_upsert(
                config["target_table"], key_fields, all_fields,
                result["data"], batch_size=batch_size,
            )

        db.close()

        if not write_result.get("success"):
            _update(0, "Write failed", status="error",
                    error=write_result.get("message", "Unknown error"))
            return

        # C6 — read the new honest counter fields from db_client.
        mode = write_result.get("mode", sync_mode)
        processed = write_result.get("processed", 0)
        inserted = write_result.get("inserted", 0)   # 0 in merge mode (honest)
        deleted = write_result.get("deleted", 0)     # 0 in merge mode
        if mode == "replace":
            msg = f"替换完成：删除 {deleted} 条，插入 {inserted} 条"
        else:
            msg = f"同步完成：merge 处理 {processed} 条（插入+更新合计）"
        _update(100, f"Sync complete: {processed} rows", status="completed",
                mode=mode,
                total_processed=processed,
                total_inserted=inserted,
                total_deleted=deleted,
                # total_updated intentionally NOT updated — deprecated, always 0
                result={"success": True, "message": msg})

        # Log to sync history (use processed for the "records" column)
        _log_sync(config["id"], client.get("name", ""), config["target_table"],
                  processed, "success", "")

    except Exception as e:
        logger.error(f"[Upload] Task {task_id} error: {e}")
        logger.error(traceback.format_exc())
        _update(0, f"Error: {e}", status="error", error=str(e))
        try:
            _log_sync(config.get("id", ""), client.get("name", ""),
                      config.get("target_table", ""), 0, "error", str(e))
        except Exception:
            pass


def _log_sync(config_id: str, client_name: str, table_name: str,
              records: int, status: str, message: str):
    """Append an entry to sync_logs.json."""
    try:
        logs = load_sync_logs()
        logs.insert(0, {
            "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "config_id": config_id,
            "client_name": client_name,
            "table": table_name,
            "records": records,
            "status": status,
            "message": message,
        })
        logs = logs[:200]
        save_sync_logs(logs)
    except Exception as e:
        logger.error(f"[Log] Failed to save sync log: {e}")


@app.get("/api/sync/upload/progress/{task_id}")
async def get_upload_progress(task_id: str):
    """Poll upload progress by task_id."""
    with task_lock:
        task = upload_tasks.get(task_id)
    if not task:
        return {"success": False, "message": "Task not found or expired"}
    return {"success": True, **task}

@app.delete("/api/sync/upload/{task_id}")
async def cancel_upload_task(task_id: str):
    """Cancel a running upload task."""
    with task_lock:
        task = upload_tasks.get(task_id)
    if not task:
        return {"success": False, "message": "Task not found"}
    if task.get("status") != "running":
        return {"success": False, "message": f"Task is not running (status: {task.get('status')})"}
    with task_lock:
        upload_tasks[task_id]["cancelled"] = True
    return {"success": True, "message": "Cancel requested"}

@app.get("/api/sync/logs")
async def get_sync_logs(limit: int = 50):
    """Get sync history logs."""
    logs = load_sync_logs()
    return logs[:limit]


# ─── API: Query & Export ─────────────────────────────────────────────────────

@app.get("/api/query/tables")
async def query_tables():
    """Get list of target tables that have been synced (from table_configs)."""
    configs = load_table_configs()
    return [
        {"target_table": c["target_table"], "name": c["name"],
         "sap_table": c["sap_table"], "config_id": c["id"],
         "fields": c.get("fields", [])}
        for c in configs if c.get("enabled", True)
    ]

@app.get("/api/query/fields")
async def query_fields(table: str):
    """Get field list for a target table."""
    configs = load_table_configs()
    config = next((c for c in configs if c["target_table"] == table), None)
    if not config:
        raise HTTPException(status_code=404, detail="表未找到")
    return {"fields": config.get("fields", []), "target_table": table, "sap_table": config["sap_table"]}

@app.get("/api/query/data")
async def query_data(
    table: str,
    request: Request,
):
    """
    Query synced data from a target table.
    Dynamic WHERE conditions from query params (excluding 'table', '_').
    """
    configs = load_table_configs()
    config = next((c for c in configs if c["target_table"] == table), None)
    if not config:
        raise HTTPException(status_code=404, detail="表未找到")

    valid_fields = set(config.get("fields", []))
    where_params = {}
    for key, val in request.query_params.items():
        if key in ("table", "_") or not val:
            continue
        if key not in valid_fields:
            raise HTTPException(400, detail=f"未知字段: {key}")
        where_params[key] = val

    cfg = load_config_dict()
    db_config = cfg.get("db", {})
    db = DatabaseClient()
    db_result = db.connect(db_config)
    if not db_result["success"]:
        return db_result

    try:
        # Build dynamic WHERE
        conditions = []
        params = []
        for key, val in where_params.items():
            val = val.strip()
            if val.startswith("*") and val.endswith("*"):
                conditions.append(f"[{key}] LIKE ?")
                params.append(f"%{val.strip('*')}%")
            elif val.startswith("*"):
                conditions.append(f"[{key}] LIKE ?")
                params.append(f"%{val.strip('*')}")
            elif val.endswith("*"):
                conditions.append(f"[{key}] LIKE ?")
                params.append(f"{val.strip('*')}%")
            elif val.startswith(">="):
                conditions.append(f"[{key}] >= ?")
                params.append(val[2:].strip())
            elif val.startswith("<="):
                conditions.append(f"[{key}] <= ?")
                params.append(val[2:].strip())
            elif val.startswith(">"):
                conditions.append(f"[{key}] > ?")
                params.append(val[1:].strip())
            elif val.startswith("<"):
                conditions.append(f"[{key}] < ?")
                params.append(val[1:].strip())
            else:
                conditions.append(f"[{key}] = ?")
                params.append(val)

        cols = ", ".join(f"[{f}]" for f in valid_fields)
        where_clause = " AND ".join(conditions) if conditions else "1=1"
        sql = f"SELECT TOP 2000 {cols} FROM [{table}] WHERE {where_clause}"

        cursor = db.cursor
        cursor.execute(sql, params)
        columns = [col[0] for col in cursor.description]
        rows = cursor.fetchall()
        data = []
        for row in rows:
            rec = {}
            for i, col in enumerate(columns):
                val = row[i]
                if isinstance(val, datetime.datetime):
                    rec[col] = val.strftime("%Y-%m-%d %H:%M:%S")
                elif isinstance(val, (int, float)):
                    rec[col] = val
                else:
                    rec[col] = str(val) if val is not None else ""
            data.append(rec)

        db.close()
        return {"success": True, "data": data, "total": len(data), "columns": columns}
    except Exception as e:
        logger.error(f"query_data error: {e}")
        db.close()
        return {"success": False, "message": str(e)}


@app.get("/api/query/export")
async def query_export(
    table: str,
    request: Request,
):
    """Export query results as Excel file."""
    from io import BytesIO

    configs = load_table_configs()
    config = next((c for c in configs if c["target_table"] == table), None)
    if not config:
        raise HTTPException(status_code=404, detail="表未找到")

    valid_fields = set(config.get("fields", []))
    where_params = {}
    for key, val in request.query_params.items():
        if key in ("table", "_") or not val:
            continue
        if key not in valid_fields:
            raise HTTPException(400, detail=f"未知字段: {key}")
        where_params[key] = val

    cfg = load_config_dict()
    db_config = cfg.get("db", {})
    db = DatabaseClient()
    db_result = db.connect(db_config)
    if not db_result["success"]:
        return db_result

    try:
        conditions = []
        params = []
        for key, val in where_params.items():
            val = val.strip()
            if val.startswith("*") and val.endswith("*"):
                conditions.append(f"[{key}] LIKE ?")
                params.append(f"%{val.strip('*')}%")
            elif val.startswith("*"):
                conditions.append(f"[{key}] LIKE ?")
                params.append(f"%{val.strip('*')}")
            elif val.endswith("*"):
                conditions.append(f"[{key}] LIKE ?")
                params.append(f"{val.strip('*')}%")
            elif val.startswith(">="):
                conditions.append(f"[{key}] >= ?")
                params.append(val[2:].strip())
            elif val.startswith("<="):
                conditions.append(f"[{key}] <= ?")
                params.append(val[2:].strip())
            else:
                conditions.append(f"[{key}] = ?")
                params.append(val)

        cols = ", ".join(f"[{f}]" for f in valid_fields)
        where_clause = " AND ".join(conditions) if conditions else "1=1"
        sql = f"SELECT {cols} FROM [{table}] WHERE {where_clause}"

        cursor = db.cursor
        cursor.execute(sql, params)
        columns = [col[0] for col in cursor.description]
        rows = cursor.fetchall()
        db.close()

        # Build Excel
        try:
            import openpyxl
            from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
        except ImportError:
            # Fallback: CSV
            import csv
            from io import StringIO
            output = StringIO()
            writer = csv.writer(output)
            writer.writerow(columns)
            for row in rows:
                writer.writerow([str(v) if v is not None else "" for v in row])
            output.seek(0)
            return StreamingResponse(
                iter([output.getvalue().encode('utf-8-sig')]),
                media_type='text/csv',
                headers={"Content-Disposition": f"attachment; filename={table}_{datetime.date.today()}.csv"}
            )

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = table

        hdr_font = Font(name='微软雅黑', bold=True, color='FFFFFF', size=11)
        hdr_fill = PatternFill(start_color='4472C4', end_color='4472C4', fill_type='solid')
        hdr_align = Alignment(horizontal='center', vertical='center', wrap_text=True)
        thin = Border(
            left=Side(style='thin'), right=Side(style='thin'),
            top=Side(style='thin'), bottom=Side(style='thin')
        )

        for col_idx, col_name in enumerate(columns, 1):
            cell = ws.cell(row=1, column=col_idx, value=col_name)
            cell.font = hdr_font
            cell.fill = hdr_fill
            cell.alignment = hdr_align
            cell.border = thin

        row_font = Font(name='微软雅黑', size=10)
        row_align = Alignment(horizontal='left', vertical='center')
        for row_idx, row in enumerate(rows, 2):
            for col_idx, val in enumerate(row, 1):
                cell = ws.cell(row=row_idx, column=col_idx)
                if isinstance(val, datetime.datetime):
                    cell.value = val
                    cell.number_format = 'YYYY-MM-DD HH:MM:SS'
                elif isinstance(val, float):
                    cell.value = round(val, 2)
                    cell.number_format = '#,##0.00'
                elif isinstance(val, int):
                    cell.value = val
                elif val is None:
                    cell.value = ''
                else:
                    cell.value = str(val)
                cell.font = row_font
                cell.alignment = row_align
                cell.border = thin

        ws.auto_filter.ref = f"A1:{ws.cell(row=1, column=len(columns)).coordinate}"
        ws.freeze_panes = 'A2'

        for col_idx, col_name in enumerate(columns, 1):
            max_len = len(str(col_name))
            for row in ws.iter_rows(min_row=2, max_row=min(1000, len(rows)+1), min_col=col_idx, max_col=col_idx):
                for cell in row:
                    if cell.value:
                        max_len = max(max_len, len(str(cell.value)))
            ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = min(max_len + 2, 30)

        output = BytesIO()
        wb.save(output)
        output.seek(0)

        filename = f"{table}_{datetime.date.today().isoformat()}.xlsx"
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"}
        )

    except Exception as e:
        logger.error(f"query_export error: {e}")
        try:
            db.close()
        except Exception:
            pass
        return {"success": False, "message": str(e)}


# ─── Scheduler ───────────────────────────────────────────────────────────────

scheduler = BackgroundScheduler(timezone=ZoneInfo("Asia/Shanghai"))


def build_cron_trigger(task: Dict[str, Any]) -> CronTrigger:
    """Build APScheduler CronTrigger from task config."""
    trigger_kwargs = {
        "hour": task.get("hour", 2),
        "minute": task.get("minute", 0),
    }
    schedule_type = task.get("schedule_type", "daily")
    if schedule_type == "daily":
        return CronTrigger(**trigger_kwargs)
    elif schedule_type == "weekly":
        trigger_kwargs["day_of_week"] = task.get("week_day", "mon")
        return CronTrigger(**trigger_kwargs)
    elif schedule_type == "monthly":
        trigger_kwargs["day"] = task.get("day_of_month", 1)
        return CronTrigger(**trigger_kwargs)
    return CronTrigger(**trigger_kwargs)


def run_scheduled_sync_task(task_id: str) -> None:
    """Execute a scheduled sync task."""
    tasks = load_scheduled_tasks()
    task = next((t for t in tasks if t["id"] == task_id), None)
    if not task:
        logger.warning(f"[Scheduler] Task {task_id} not found")
        return

    logger.info(f"[Scheduler] Starting task: {task['name']}")
    try:
        configs = load_table_configs()
        config = next((c for c in configs if c["id"] == task["config_id"]), None)
        clients = load_clients()
        client = next((c for c in clients if c["id"] == task["client_id"]), None)
        if not config or not client:
            logger.error(f"[Scheduler] Config or client not found for task {task['name']}")
            return

        upload_id = str(uuid.uuid4())
        _run_upload_task(upload_id, config, client, task.get("params", {}), 0)

        # Wait for task completion
        max_wait = 600  # 10 min timeout
        waited = 0
        while waited < max_wait:
            with task_lock:
                t = upload_tasks.get(upload_id, {})
            status = t.get("status", "")
            if status in ("completed", "error", "cancelled"):
                break
            time.sleep(2)
            waited += 2

        with task_lock:
            t = upload_tasks.get(upload_id, {})

        # Write task execution log
        log_entry = {
            "task_id": task_id,
            "task_name": task["name"],
            "run_time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "success": t.get("status") == "completed",
            "message": t.get("phase", ""),
            "records": t.get("total_processed", t.get("total_inserted", 0)),
        }
        log_file = SCHEDULED_TASK_LOGS_DIR / f"{task_id}.json"
        existing = load_json(log_file, [])
        existing.insert(0, log_entry)
        existing = existing[:50]
        save_json(log_file, existing)

        logger.info(f"[Scheduler] Task {task['name']} completed: {log_entry['message']}")
    except Exception as e:
        logger.error(f"[Scheduler] Task {task_id} error: {e}")
        logger.error(traceback.format_exc())


def add_task_to_scheduler(task: Dict[str, Any]) -> None:
    """Register a task with APScheduler."""
    job_ids = [j.id for j in scheduler.get_jobs()]
    if task["id"] in job_ids:
        scheduler.remove_job(task["id"])
    if not task.get("enabled", True):
        return
    trigger = build_cron_trigger(task)
    scheduler.add_job(
        run_scheduled_sync_task,
        trigger=trigger,
        id=task["id"],
        args=[task["id"]],
        replace_existing=True,
        misfire_grace_time=3600,
    )


def remove_task_from_scheduler(task_id: str) -> None:
    """Remove a task from APScheduler."""
    job_ids = [j.id for j in scheduler.get_jobs()]
    if task_id in job_ids:
        scheduler.remove_job(task_id)


# ─── API: Scheduled Tasks ────────────────────────────────────────────────────

@app.get("/api/scheduled-tasks", tags=["scheduled-tasks"])
async def list_scheduled_tasks():
    """List all scheduled tasks with next_run times."""
    tasks = load_scheduled_tasks()
    result = []
    for t in tasks:
        t = dict(t)
        job = scheduler.get_job(t["id"])
        t["next_run"] = job.next_run_time.isoformat() if job and job.next_run_time else None
        result.append(t)
    return result

@app.post("/api/scheduled-tasks", tags=["scheduled-tasks"])
async def create_scheduled_task(data: ScheduledTaskCreate):
    """Create a new scheduled task."""
    tasks = load_scheduled_tasks()
    task = data.model_dump()
    task["id"] = str(uuid.uuid4())
    tasks.append(task)
    save_scheduled_tasks(tasks)
    if task.get("enabled", True):
        add_task_to_scheduler(task)
    return task

@app.put("/api/scheduled-tasks/{task_id}", tags=["scheduled-tasks"])
async def update_scheduled_task(task_id: str, data: ScheduledTaskUpdate):
    """Update a scheduled task."""
    tasks = load_scheduled_tasks()
    for i, t in enumerate(tasks):
        if t["id"] == task_id:
            update_data = data.model_dump(exclude_unset=True)
            tasks[i].update(update_data)
            save_scheduled_tasks(tasks)
            remove_task_from_scheduler(task_id)
            if tasks[i].get("enabled", True):
                add_task_to_scheduler(tasks[i])
            return tasks[i]
    raise HTTPException(status_code=404, detail="Task not found")

@app.delete("/api/scheduled-tasks/{task_id}", tags=["scheduled-tasks"])
async def delete_scheduled_task(task_id: str):
    """Delete a scheduled task."""
    tasks = load_scheduled_tasks()
    new_tasks = [t for t in tasks if t["id"] != task_id]
    if len(new_tasks) == len(tasks):
        raise HTTPException(status_code=404, detail="Task not found")
    save_scheduled_tasks(new_tasks)
    remove_task_from_scheduler(task_id)
    return {"success": True}

@app.post("/api/scheduled-tasks/{task_id}/run", tags=["scheduled-tasks"])
async def run_scheduled_task_now(task_id: str):
    """Manually trigger a scheduled task immediately."""
    tasks = load_scheduled_tasks()
    task = next((t for t in tasks if t["id"] == task_id), None)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(run_scheduled_sync_task, task_id)
    return {"success": True, "message": f"任务 '{task['name']}' 已提交执行"}

@app.get("/api/scheduled-tasks/{task_id}/logs", tags=["scheduled-tasks"])
async def get_task_logs(task_id: str, limit: int = 20):
    """Get execution logs for a scheduled task."""
    log_file = SCHEDULED_TASK_LOGS_DIR / f"{task_id}.json"
    if not log_file.exists():
        return []
    logs = load_json(log_file, [])
    return logs[:limit]


# ─── API: One-time / Ad-hoc Tasks ─────────────────────────────────────────────

@app.post("/api/tasks/once", tags=["one-time-task"])
async def create_one_time_task(data: OneTimeTaskCreate):
    """Create a one-time sync task scheduled for a specific date/time."""
    task_id = "once_" + str(uuid.uuid4())

    configs = load_table_configs()
    config = next((c for c in configs if c["id"] == data.config_id), None)
    if not config:
        raise HTTPException(status_code=404, detail="表配置不存在")

    clients = load_clients()
    client = next((c for c in clients if c["id"] == data.client_id), None)
    if not client:
        raise HTTPException(status_code=404, detail="客户端不存在")

    try:
        run_dt = datetime.datetime.fromisoformat(data.run_datetime)
        run_dt_tz = run_dt.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    except Exception:
        return {"success": False, "message": f"日期格式错误: {data.run_datetime}，应为 YYYY-MM-DD HH:MM:SS"}

    if run_dt_tz <= datetime.datetime.now(ZoneInfo("Asia/Shanghai")):
        return {"success": False, "message": "执行时间必须晚于当前时间"}

    trigger = DateTrigger(run_date=run_dt_tz)
    scheduler.add_job(
        _run_upload_task,
        trigger=trigger,
        id=task_id,
        args=[task_id, config, client, data.params, 0],
        replace_existing=True,
        misfire_grace_time=3600,
    )

    with one_time_lock:
        one_time_tasks[task_id] = {
            "id": task_id,
            "name": data.name,
            "config_id": data.config_id,
            "client_id": data.client_id,
            "client_name": client.get("name", data.client_id),
            "params": data.params,
            "run_datetime": run_dt_tz.strftime("%Y-%m-%d %H:%M:%S"),
            "status": "pending",
        }

    logger.info(f"[OneTime] Task '{data.name}' scheduled for {run_dt_tz}")
    return {"success": True, "task_id": task_id, "message": f"任务将于 {run_dt_tz.strftime('%Y-%m-%d %H:%M')} 执行"}

@app.get("/api/tasks/once", tags=["one-time-task"])
async def list_one_time_tasks():
    """List all one-time tasks with real-time status."""
    with one_time_lock:
        tasks = list(one_time_tasks.values())
    result = []
    for t in tasks:
        task_id = t["id"]
        with task_lock:
            upload_status = upload_tasks.get(task_id, {}).get("status", "pending")
        result.append({
            **t,
            "status": upload_status if upload_status != "pending" else t.get("status", "pending")
        })
    result.sort(key=lambda x: x.get("run_datetime", ""), reverse=True)
    return result

@app.delete("/api/tasks/once/{task_id}", tags=["one-time-task"])
async def cancel_one_time_task(task_id: str):
    """Cancel a pending one-time task."""
    if not task_id.startswith("once_"):
        raise HTTPException(status_code=404, detail="任务不存在")
    with one_time_lock:
        if task_id not in one_time_tasks:
            raise HTTPException(status_code=404, detail="任务不存在")

    job_ids = [j.id for j in scheduler.get_jobs()]
    if task_id in job_ids:
        scheduler.remove_job(task_id)

    with one_time_lock:
        one_time_tasks[task_id]["status"] = "cancelled"
    return {"success": True, "message": "任务已取消"}


# ─── API: Generic RFC ─────────────────────────────────────────────────────────

@app.post("/api/rfc/discover")
async def rfc_discover(req: RfcDiscoverRequest):
    """
    Discover the interface metadata for an RFC function.
    Returns IMPORT/EXPORT/TABLES parameter definitions.
    """
    clients = load_clients()
    client = next((c for c in clients if c["id"] == req.client_id), None)
    if not client:
        raise HTTPException(status_code=404, detail="客户端不存在")

    conn, result = _create_sap_connection_with_retry(client)
    if not conn:
        logger.warning(f"[RFC Discover] Connection failed for client {req.client_id}: {result}")
        return result

    try:
        logger.info(f"[RFC Discover] Calling discover_rfc_interface for {req.rfc_name}")
        meta = discover_rfc_interface(conn, req.rfc_name)
        if not meta.get("success"):
            logger.warning(f"[RFC Discover] Failed: {meta.get('error')}")
        return meta
    except Exception as e:
        logger.error(f"[RFC Discover] Exception: {e}")
        return {"success": False, "error": str(e), "detail": str(e)}
    finally:
        try:
            conn.close()
        except Exception:
            pass


@app.post("/api/rfc/call")
async def rfc_call(req: RfcCallRequest):
    """
    Execute an RFC call and return preview data (up to 200 rows per table).
    No database write — purely for preview.
    """
    clients = load_clients()
    client = next((c for c in clients if c["id"] == req.client_id), None)
    if not client:
        raise HTTPException(status_code=404, detail="客户端不存在")

    conn, result = _create_sap_connection_with_retry(client)
    if not conn:
        return result

    try:
        r = call_rfc_generic(
            conn,
            rfc_name=req.rfc_name,
            import_params=req.import_params,
            tables_params=req.tables_params,
        )
        if not r.get("success"):
            return {"success": False, "message": r.get("error", "RFC call failed")}

        # Trim each table to 200 rows for preview
        tables = {}
        for name, t in r.get("tables", {}).items():
            rows = t.get("rows", [])[:200]
            tables[name] = {
                "fields": t.get("fields", []),
                "rows": rows,
                "total": len(t.get("rows", [])),
                "has_more": len(t.get("rows", [])) > 200,
            }

        # Log to history
        _log_rfc_call(req.rfc_name, req.client_id, client.get("name", ""),
                      {k: len(v.get("rows", [])) for k, v in tables.items()},
                      "success", "")

        return {
            "success": True,
            "exports": r.get("exports", {}),
            "tables": tables,
            "rfc_name": req.rfc_name,
        }
    except Exception as e:
        logger.error(f"rfc_call error: {e}")
        logger.error(traceback.format_exc())
        _log_rfc_call(req.rfc_name, req.client_id, client.get("name", ""),
                      {}, "error", str(e))
        return {"success": False, "message": str(e)}
    finally:
        try:
            conn.close()
        except Exception:
            pass


@app.post("/api/rfc/upload")
async def rfc_upload(req: RfcUploadRequest):
    """
    Execute RFC call + upload results to database in background.
    Returns task_id for progress polling.
    """
    # Try to read cached data from the execute data file
    cached_data = None
    data_token = req.data_token

    if data_token:
        cache_file = _rfc_execute_data_dir / f"{data_token}.json"
        if cache_file.exists():
            cached_data = load_json(cache_file, None)
            if cached_data:
                logger.info(f"[RFC Upload API] Loaded cached data from {data_token}.json, tables={list(cached_data.get('tables', {}).keys())}")
                total_cached_rows = sum(len(t['rows']) for t in cached_data.get('tables', {}).values())
                logger.info(f"[RFC Upload API] Cached total rows: {total_cached_rows}")
            else:
                logger.warning(f"[RFC Upload API] Failed to load cache file {data_token}.json")
        else:
            logger.warning(f"[RFC Upload API] Cache file not found: {data_token}.json")
    else:
        logger.warning(f"[RFC Upload API] No data_token provided, cannot use cached data")

    logger.info(f"[RFC Upload API] result_table='{req.result_table}', cached={'Yes' if cached_data else 'No'}")

    task_id = str(uuid.uuid4())

    with rfc_task_lock:
        rfc_upload_tasks[task_id] = {
            "status": "running",
            "progress": 0,
            "phase": "Initializing...",
            "result": None,
            "error": None,
        }

    thread = threading.Thread(
        target=_run_rfc_upload_task,
        args=(task_id, req.rfc_name, req.client_id, req.import_params,
              req.tables_params, req.target_table, req.selected_fields,
              req.result_table, req.key_fields, req.sync_mode, cached_data, data_token),
        daemon=True,
    )
    thread.start()

    return {"success": True, "task_id": task_id, "message": "RFC 上传任务已启动"}


def _run_rfc_upload_task(
    task_id: str,
    rfc_name: str,
    client_id: str,
    import_params: Dict[str, Any],
    tables_params: Dict[str, List[Dict[str, Any]]],
    target_table: str,
    selected_fields: List[str],
    result_table: str,
    key_fields: List[str],
    sync_mode: str,
    cached_data: Optional[Dict[str, Any]] = None,
    data_token: Optional[str] = None,
):
    """Background worker: call RFC → write to SQL Server → update progress.

    If cached_data is provided (from a prior execute call), use that instead of re-calling RFC.
    This ensures the upload uses the exact same data as the preview.
    """
    logger.info(f"[RFC Upload] Task started: rfc_name={rfc_name}, result_table='{result_table}', target={target_table}, has_cached={'Yes' if cached_data else 'No'}, data_token={data_token}")
    if cached_data:
        logger.info(f"[RFC Upload] Using cached data: tables={list(cached_data.get('tables', {}).keys())}")
    def _update(progress: int, phase: str, **kw):
        with rfc_task_lock:
            t = rfc_upload_tasks.get(task_id, {})
            t["progress"] = progress
            t["phase"] = phase
            for k, v in kw.items():
                t[k] = v

    try:
        _update(5, "Connecting to SAP...")

        # If we have cached data from a prior execute, use it instead of re-calling RFC
        if cached_data:
            logger.info(f"[RFC Upload] Using cached data instead of re-calling RFC")
            tables_from_rfc = cached_data.get("tables", {})
            if not tables_from_rfc:
                _update(0, "No cached table data", status="error", error="Cached data has no tables")
                return

            logger.info(f"[RFC Upload] Cached tables keys={list(tables_from_rfc.keys())}")
            for tk, tv in tables_from_rfc.items():
                logger.info(f"[RFC Upload]   cached table '{tk}': fields={tv.get('fields', [])[:5]}, rows={len(tv.get('rows', []))}")

            # Determine which table to use
            if result_table and result_table in tables_from_rfc:
                table_name = result_table
            else:
                table_name = next((k for k, v in tables_from_rfc.items() if v.get("rows")), None)

            if not table_name:
                _update(0, "All cached tables empty", status="error", error="All cached tables are empty")
                return

            table_data = tables_from_rfc[table_name]
            all_fields = list(table_data.get("fields", []))
            all_rows = list(table_data.get("rows", []))
            total = len(all_rows)
            _update(30, f"Using cached data: {total} rows from table {table_name}", total=total)

            # Direct DB write (reuse the same logic below)
            _update(40, "Connecting to SQL Server...")
            cfg = load_config_dict()
            db_config = cfg.get("db", {})
            db = DatabaseClient()
            db_result = db.connect(db_config)
            if not db_result["success"]:
                _update(0, "DB connection failed", status="error", error=db_result.get("message", "Unknown"))
                return

            _update(50, "Checking target table...")
            if not db.table_exists(target_table):
                if not all_fields:
                    _update(0, "No fields to create", status="error", error="No fields available")
                    db.close()
                    return
                # Scan all rows for field lengths
                max_lens = {f: 0 for f in all_fields}
                for row in all_rows:
                    for f in all_fields:
                        v = row.get(f)
                        if isinstance(v, int): max_lens[f] = max(max_lens[f], 10)
                        elif isinstance(v, float): max_lens[f] = max(max_lens[f], 13)
                        elif isinstance(v, str): max_lens[f] = max(max_lens[f], len(v))
                sap_fields = []
                for fname in all_fields:
                    val = (all_rows[0] if all_rows else {}).get(fname, "")
                    if isinstance(val, int): stype, slen = "INT", "10"
                    elif isinstance(val, float): stype, slen = "DEC", "13"
                    else:
                        s = str(val)
                        computed_len = max_lens.get(fname, 0)
                        actual_len = max(len(s), computed_len)
                        slen = str(min(max(actual_len, 1), 4000))
                        stype = "CHAR"
                    sap_fields.append({"FIELDNAME": fname, "TYPE": stype, "LENGTH": slen})
                create_result = db.create_table_from_sap_fields(target_table, sap_fields)
                if not create_result["success"]:
                    _update(0, "Failed to create table", status="error", error=create_result.get("message", "Unknown"))
                    db.close()
                    return
            else:
                # Table exists - ensure columns are wide enough for the data
                _update(50, "Ensuring column widths...")
                alter_result = db.ensure_column_widths(target_table, all_fields, all_rows)
                if not alter_result.get("success"):
                    err_msg = alter_result.get("message", "Unknown alter failure")
                    _update(0, "Column alter failed", status="error", error=err_msg)
                    db.close()
                    return
                if alter_result.get("altered"):
                    logger.info(f"Altered columns: {alter_result['altered']}")

            _update(70, "Writing to database...")
            batch_size = SQL_BATCH_SIZE
            if sync_mode == "replace":
                # C4-regression-fix: the old `delete_where=""` (positional 4th arg)
                # silently disabled the DELETE. After C4 the param is
                # `delete_conditions: Optional[List[Dict]]` — pass None to keep
                # the old "INSERT only, no clear" behavior for the RFC path.
                # (RFC upload has no SAP WHERE template to derive conditions from.)
                write_result = db.delete_and_insert(
                    target_table, all_fields, all_rows,
                    delete_conditions=None, batch_size=batch_size,
                )
            else:
                write_result = db.merge_upsert(target_table, key_fields if key_fields else [], all_fields, all_rows, batch_size=batch_size)

            db.close()
            if not write_result.get("success"):
                _update(0, "Write failed", status="error", error=write_result.get("message", "Unknown error"))
                return

            mode = write_result.get("mode", sync_mode)
            processed = write_result.get("processed", 0)
            inserted = write_result.get("inserted", 0)
            deleted = write_result.get("deleted", 0)
            if mode == "replace":
                msg = f"替换完成：删除 {deleted} 条，插入 {inserted} 条"
            else:
                msg = f"上传完成：merge 处理 {processed} 条"
            _update(100, f"Upload complete: {processed} rows", status="completed",
                    mode=mode,
                    total_processed=processed,
                    total_inserted=inserted,
                    total_deleted=deleted,
                    result={"success": True, "message": msg})
            _log_rfc_call(rfc_name, client_id, "", {table_name: total}, "success", "")
            # Clean up cache file
            if data_token:
                cached_file = _rfc_execute_data_dir / f"{data_token}.json"
                try:
                    cached_file.unlink()
                    logger.info(f"[RFC Upload] Cleaned up cache file {data_token}.json")
                except Exception as e:
                    logger.warning(f"[RFC Upload] Failed to cleanup cache: {e}")
            return

        # No cached data - call RFC directly (original logic)
        clients = load_clients()
        client = next((c for c in clients if c["id"] == client_id), None)
        if not client:
            _update(0, "Client not found", status="error", error="Client not found")
            return

        conn, sap_result = _create_sap_connection_with_retry(client)
        if not conn:
            _update(0, "SAP connection failed", status="error",
                    error=sap_result.get("message", "SAP connection failed"))
            return

        _update(15, "Calling RFC...")
        r = call_rfc_generic(conn, rfc_name, import_params, tables_params)

        # Log full RFC call result
        logger.info(f"[RFC Upload] RFC call result: success={r.get('success')}, tables_keys={list(r.get('tables', {}).keys())}")
        for tk, tv in r.get("tables", {}).items():
            logger.info(f"[RFC Upload]   returned table '{tk}': total_rows={len(tv.get('rows', []))}, fields={tv.get('fields', [])[:3]}")
        if not r.get("success"):
            logger.error(f"[RFC Upload] RFC call failed: {r.get('error')}")

        # Retry once if the target table came back empty (SAP may return empty tables on first call)
        target_table_data = r.get("tables", {}).get(result_table, {})
        if r.get("success") and not target_table_data.get("fields") and not target_table_data.get("rows"):
            logger.info(f"[RFC Upload] {result_table} empty on first call (fields={target_table_data.get('fields')}, rows={len(target_table_data.get('rows', []))}), retrying...")
            try:
                conn.close()
            except Exception:
                pass
            conn2, _ = _create_sap_connection_with_retry(client)
            if conn2:
                logger.info(f"[RFC Upload] RETRY: calling {rfc_name} again with same params. import_params={import_params}, tables_params={tables_params}")
                r2 = call_rfc_generic(conn2, rfc_name, import_params, tables_params)
                logger.info(f"[RFC Upload] RETRY r2.success={r2.get('success')}, r2.tables={list(r2.get('tables', {}).keys())}")
                for _tk2, _tv2 in r2.get("tables", {}).items():
                    logger.info(f"[RFC Upload]   RETRY table '{_tk2}': fields={_tv2.get('fields', [])[:3]}, rows={len(_tv2.get('rows', []))}")
                try:
                    conn2.close()
                except Exception:
                    pass
                if r2.get("success"):
                    r = r2
                    conn = conn2  # use the new connection going forward
                else:
                    conn = None
            else:
                conn = None

        tables_from_rfc = r.get("tables", {})
        logger.info(f"[RFC Upload] after call_rfc_generic, tables_from_rfc keys={list(tables_from_rfc.keys())}")
        for tk, tv in tables_from_rfc.items():
            logger.info(f"[RFC Upload]   table '{tk}': fields={tv.get('fields', [])[:5]}, rows={len(tv.get('rows', []))}")
        if not r.get("success"):
            _update(0, "RFC call failed", status="error", error=r.get("error", "Unknown"))
            try:
                conn.close()
            except Exception:
                pass
            return

        # Use first table as upload source
        all_tables = r.get("tables", {})
        if not all_tables:
            _update(0, "No table data returned", status="error",
                    error="RFC returned no TABLE parameters")
            try:
                conn.close()
            except Exception:
                pass
            return

        # Let user pick which table to upload via result_table parameter
        # Default: first table with data
        logger.info(f"[RFC Upload] result_table='{result_table}', all_table_keys={list(all_tables.keys())}")
        for _tk, _tv in all_tables.items():
            logger.info(f"[RFC Upload]   all_tables['{_tk}']: fields={_tv.get('fields', [])[:3]}, rows={len(_tv.get('rows', []))}, keys={list(_tv.keys())}")
        if result_table and result_table in all_tables:
            table_name = result_table
        else:
            table_name = next((k for k, v in all_tables.items() if v.get("rows")), None)
        if not table_name:
            _update(0, "All tables empty", status="error", error="All TABLE parameters are empty")
            try:
                conn.close()
            except Exception:
                pass
            return

        table_data = all_tables[table_name]
        all_fields = list(table_data.get("fields", []))
        all_rows = list(table_data.get("rows", []))

        logger.info(f"[RFC Upload] table={table_name}, table_data_keys={list(table_data.keys())}, raw_fields={all_fields}, raw_rows={len(all_rows)}")

        # Filter to selected fields
        if selected_fields:
            logger.info(f"[RFC Upload] Filtering with selected_fields={selected_fields}")
            # Preserve order of selected_fields
            all_fields = [f for f in selected_fields if f in all_fields]
            logger.info(f"[RFC Upload] After filter: all_fields={all_fields}")
            all_rows = [
                {k: v for k, v in row.items() if k in all_fields}
                for row in all_rows
            ]
        else:
            logger.info(f"[RFC Upload] No selected_fields, keeping all fields={all_fields}")

        # Close SAP connection only after we've retrieved all needed data
        # (we may need it again for discover_rfc_interface if target table doesn't exist)
        try:
            conn.close()
        except Exception:
            pass

        total = len(all_rows)
        _update(30, f"RFC returned {total} rows", total=total)

        # Connect to DB
        _update(40, "Connecting to SQL Server...")
        cfg = load_config_dict()
        db_config = cfg.get("db", {})
        db = DatabaseClient()
        db_result = db.connect(db_config)
        if not db_result["success"]:
            _update(0, "DB connection failed", status="error",
                    error=db_result.get("message", "Unknown"))
            return

        # Auto-create target table if needed
        _update(50, "Checking target table...")
        if not db.table_exists(target_table):
            logger.info(f"[RFC Upload] Target table {target_table} does not exist, creating. all_fields={all_fields}")
            if not all_fields:
                _update(0, "No fields to create", status="error",
                        error="No fields available to create table")
                db.close()
                return

            # Reconnect to SAP to get field metadata (we closed conn above)
            sap_conn, _ = _create_sap_connection_with_retry(client)
            sap_fields = None
            if sap_conn:
                try:
                    # Try RFC interface metadata first
                    meta = discover_rfc_interface(sap_conn, rfc_name)
                    if meta.get("success"):
                        for t in meta.get("tables", []):
                            if t.get("name") == table_name and t.get("fields"):
                                sap_fields = [
                                    {"FIELDNAME": f["name"], "TYPE": f.get("type", "CHAR"), "LENGTH": f.get("length", "255")}
                                    for f in t["fields"]
                                ]
                                logger.info(f"[RFC Upload] Using RFC interface metadata for {table_name}: {len(sap_fields)} fields")
                                break
                    if not sap_fields:
                        # Fallback: get SAP table fields via RFC_READ_TABLE NO_DATA
                        fields_meta = get_sap_table_fields(sap_conn, rfc_name)
                        if fields_meta.get("success"):
                            meta_by_name = {f["FIELDNAME"]: f for f in fields_meta["fields"]}
                            sap_fields = [
                                {"FIELDNAME": fname, "TYPE": meta_by_name[fname].get("TYPE", "CHAR"), "LENGTH": meta_by_name[fname].get("LENGTH", "255")}
                                for fname in all_fields if fname in meta_by_name
                            ]
                            logger.info(f"[RFC Upload] Using get_sap_table_fields fallback: {len(sap_fields)} fields")
                except Exception as e:
                    logger.warning(f"[RFC Upload] SAP metadata lookup failed: {e}")
                finally:
                    try:
                        sap_conn.close()
                    except Exception:
                        pass

            if not sap_fields:
                # Last fallback: scan ALL rows to find maximum field lengths
                # (first row may not have the longest values, especially with capped previews)
                logger.info("[RFC Upload] Scanning all rows for max field lengths")
                max_lens = {f: 0 for f in all_fields}
                for row in all_rows:
                    for f in all_fields:
                        v = row.get(f)
                        if isinstance(v, int):
                            max_lens[f] = max(max_lens[f], 10)  # INT
                        elif isinstance(v, float):
                            max_lens[f] = max(max_lens[f], 13)  # DECIMAL
                        elif isinstance(v, str):
                            max_lens[f] = max(max_lens[f], len(v))
                sap_fields = []
                for fname in all_fields:
                    val = (all_rows[0] if all_rows else {}).get(fname, "")
                    if isinstance(val, int):
                        stype, slen = "INT", "10"
                    elif isinstance(val, float):
                        stype, slen = "DEC", "13"
                    else:
                        s = str(val)
                        # Use max of sample length and computed max length, min 1, max 4000
                        computed_len = max_lens.get(fname, 0)
                        actual_len = max(len(s), computed_len)
                        slen = str(min(max(actual_len, 1), 4000))
                        stype = "CHAR"
                    sap_fields.append({"FIELDNAME": fname, "TYPE": stype, "LENGTH": slen})
                logger.info(f"[RFC Upload] Field lengths from full scan: {json.dumps(max_lens, ensure_ascii=False)}")

            create_result = db.create_table_from_sap_fields(target_table, sap_fields)
            if not create_result["success"]:
                _update(0, "Failed to create table", status="error",
                        error=create_result.get("message", "Unknown"))
                db.close()
                return
        else:
            # Table exists - ensure columns are wide enough for the data
            _update(50, "Ensuring column widths...")
            alter_result = db.ensure_column_widths(target_table, all_fields, all_rows)
            if not alter_result.get("success"):
                err_msg = alter_result.get("message", "Unknown alter failure")
                _update(0, "Column alter failed", status="error", error=err_msg)
                db.close()
                return
            if alter_result.get("altered"):
                logger.info(f"Altered columns: {alter_result['altered']}")

        _update(70, "Writing to database...")
        batch_size = SQL_BATCH_SIZE

        if sync_mode == "replace":
            # C4-regression-fix: see comment at the first RFC call site.
            write_result = db.delete_and_insert(
                target_table, all_fields, all_rows,
                delete_conditions=None, batch_size=batch_size,
            )
        else:
            write_result = db.merge_upsert(
                target_table,
                key_fields if key_fields else [],
                all_fields,
                all_rows,
                batch_size=batch_size,
            )

        db.close()

        if not write_result.get("success"):
            _update(0, "Write failed", status="error",
                    error=write_result.get("message", "Unknown error"))
            return

        mode = write_result.get("mode", sync_mode)
        processed = write_result.get("processed", 0)
        inserted = write_result.get("inserted", 0)
        deleted = write_result.get("deleted", 0)
        if mode == "replace":
            msg = f"替换完成：删除 {deleted} 条，插入 {inserted} 条"
        else:
            msg = f"上传完成：merge 处理 {processed} 条"
        _update(100, f"Upload complete: {processed} rows",
                status="completed",
                mode=mode,
                total_processed=processed,
                total_inserted=inserted,
                total_deleted=deleted,
                result={"success": True, "message": msg})

        _log_rfc_call(rfc_name, client_id, client.get("name", ""),
                      {table_name: total}, "success", "")

    except Exception as e:
        logger.error(f"[RFC Upload] Task {task_id} error: {e}")
        logger.error(traceback.format_exc())
        _update(0, f"Error: {e}", status="error", error=str(e))
        _log_rfc_call(rfc_name, client_id, client.get("name", "") if client else "",
                      {}, "error", str(e))


@app.get("/api/rfc/upload/progress/{task_id}")
async def get_rfc_upload_progress(task_id: str):
    """Poll RFC upload progress."""
    with rfc_task_lock:
        task = rfc_upload_tasks.get(task_id)
    if not task:
        return {"success": False, "message": "Task not found or expired"}
    return {"success": True, **task}


# ─── API: RFC Export to Excel ──────────────────────────────────────────────────


class RfcExportRequest(BaseModel):
    data_token: str
    result_table: str = ""


def _get_field_descriptions_by_name(conn, fields: list) -> dict:
    """
    Get field descriptions using DDIF_FIELDINFO_GET for a dummy table that contains
    these fields. This works because DDIF_FIELDINFO_GET can find descriptions for
    individual fields regardless of which table they belong to.
    Returns dict: {FIELDNAME: DESCRIPTION}
    """
    if not fields:
        return {}

    texts = {}
    # Try DDIF_FIELDINFO_GET with common table names that might contain these fields
    # This function returns field descriptions from data elements
    for lang in ["ZH", "E"]:
        try:
            # Use DDIF_FIELDINFO_GET which returns field descriptions properly encoded
            # We try with common SAP table names that might contain the fields
            common_tables = ["T001", "VBAK", "VBRK", "LFA1", "KNA1", "MARA", "BSEG"]

            for table_name in common_tables:
                try:
                    result = conn.call(
                        "DDIF_FIELDINFO_GET",
                        TABNAME=table_name,
                        LANGU=lang,
                        LFIELDNAME="",
                    )

                    dfies_tab = result.get("DFIES_TAB", [])
                    found_any = False
                    for item in dfies_tab:
                        fname = (item.get("FIELDNAME") or "").strip()
                        if fname in fields:
                            desc = (item.get("SCRTEXT_L") or item.get("SCRTEXT_M") or
                                    item.get("SCRTEXT_S") or item.get("REPTEXT") or "").strip()
                            if desc and fname not in texts:
                                texts[fname] = desc
                                found_any = True

                    if found_any:
                        logger.info(f"[RFC Export] Got {len(texts)} descriptions from DDIF_FIELDINFO_GET on {table_name} (lang={lang})")

                except Exception:
                    continue

            if texts:
                return texts

        except Exception as e:
            logger.debug(f"DDIF_FIELDINFO_GET failed: {e}")
            continue

    return {}


@app.post("/api/rfc/export")
async def rfc_export(req: RfcExportRequest):
    """
    Export RFC query result directly to Excel (no upload to SQL Server).
    Reads cached data from the execute data file.
    """
    from io import BytesIO

    if not req.data_token:
        raise HTTPException(status_code=400, detail="缺少 data_token，请先执行 RFC")

    cache_file = _rfc_execute_data_dir / f"{req.data_token}.json"
    if not cache_file.exists():
        raise HTTPException(status_code=404, detail="缓存数据已过期，请重新执行 RFC")

    cached = load_json(cache_file, None)
    if not cached:
        raise HTTPException(status_code=404, detail="缓存数据无效")

    tables = cached.get("tables", {})
    if not tables:
        raise HTTPException(status_code=400, detail="缓存中无表格数据")

    # Pick the right table
    if req.result_table and req.result_table in tables:
        table_name = req.result_table
    else:
        table_name = next((k for k, v in tables.items() if v.get("rows")), None)
    if not table_name:
        raise HTTPException(status_code=400, detail="无数据可导出")

    table_data = tables[table_name]
    fields = table_data.get("fields", [])
    rows = table_data.get("rows", [])

    # 获取字段中文描述
    # 优先级：用户在 RFC 配置中手动填写的描述 > SAP 端回查
    # 对通用 RFC 来说（没有 QUERY_TABLE 等表名），SAP 端回查常常拿不到结果，
    # 只能依赖用户在配置表单里填的 field_descriptions（与 UI 查询显示保持一致）。
    field_descriptions = dict(cached.get("field_descriptions", {}) or {})

    missing_fields = [f for f in fields if f and f not in field_descriptions]
    clients = load_clients()
    client_id = cached.get("client_id", "")

    if missing_fields and client_id and fields:
        client = next((c for c in clients if c["id"] == client_id), None)
        if client:
            conn, result = _create_sap_connection_with_retry(client)
            if conn:
                try:
                    # 方法1：尝试用QUERY_TABLE获取描述（适用于RFC_READ_TABLE）
                    import_params = cached.get("import_params", {})
                    sap_table = ""
                    for key in ("QUERY_TABLE", "TABNAME", "TABLE_NAME"):
                        val = import_params.get(key, "")
                        if val and val.strip():
                            sap_table = val.strip().upper()
                            break

                    if sap_table:
                        # 用表名获取描述（更准确）
                        fields_meta = get_sap_table_fields(conn, sap_table)
                        if fields_meta.get("success"):
                            for f in fields_meta.get("fields", []):
                                fname = f.get("FIELDNAME", "")
                                desc = f.get("DESCRIPTION", "")
                                if fname and desc and fname not in field_descriptions:
                                    field_descriptions[fname] = desc
                            logger.info(f"[RFC Export] Got {len(field_descriptions)} descriptions from table {sap_table}")

                    # 方法2：如果方法1没有获取到足够的描述，使用DD03T查询
                    still_missing = [f for f in fields if f and f not in field_descriptions]
                    if still_missing:
                        dd03t_desc = _get_field_descriptions_by_name(conn, still_missing)
                        for fname, desc in dd03t_desc.items():
                            if fname not in field_descriptions:
                                field_descriptions[fname] = desc
                        if dd03t_desc:
                            logger.info(f"[RFC Export] Got {len(dd03t_desc)} more descriptions from DD03T")

                finally:
                    try:
                        conn.close()
                    except Exception:
                        pass

    try:
        import openpyxl
        from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
    except ImportError:
        # Fallback: CSV
        import csv
        from io import StringIO
        output = StringIO()
        writer = csv.writer(output)
        # 带描述的字段名
        header_fields = [f"{fn} {field_descriptions.get(fn, '')}" if field_descriptions.get(fn) else fn for fn in fields]
        writer.writerow(header_fields)
        for row in rows:
            writer.writerow([str(row.get(f, "")) for f in fields])
        output.seek(0)
        filename = f"RFC_{table_name}_{datetime.date.today()}.csv"
        return StreamingResponse(
            iter([output.getvalue().encode('utf-8-sig')]),
            media_type='text/csv',
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"}
        )

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = table_name[:31]

    hdr_font = Font(name='微软雅黑', bold=True, color='FFFFFF', size=11)
    hdr_fill = PatternFill(start_color='4472C4', end_color='4472C4', fill_type='solid')
    hdr_align = Alignment(horizontal='center', vertical='center', wrap_text=True)
    thin = Border(
        left=Side(style='thin'), right=Side(style='thin'),
        top=Side(style='thin'), bottom=Side(style='thin')
    )

    # 写入表头：字段名 + 中文描述
    for col_idx, fname in enumerate(fields, 1):
        desc = field_descriptions.get(fname, "")
        header_name = f"{fname} {desc}" if desc else fname
        cell = ws.cell(row=1, column=col_idx, value=header_name)
        cell.font = hdr_font
        cell.fill = hdr_fill
        cell.alignment = hdr_align
        cell.border = thin

    row_font = Font(name='微软雅黑', size=10)
    row_align = Alignment(horizontal='left', vertical='center')
    for row_idx, row in enumerate(rows, 2):
        for col_idx, fname in enumerate(fields, 1):
            val = row.get(fname, "")
            cell = ws.cell(row=row_idx, column=col_idx)
            if isinstance(val, datetime.datetime):
                cell.value = val
                cell.number_format = 'YYYY-MM-DD HH:MM:SS'
            elif isinstance(val, (int, float)):
                cell.value = val
            elif val is None or val == "":
                cell.value = ""
            else:
                cell.value = str(val)
            cell.font = row_font
            cell.alignment = row_align
            cell.border = thin

    ws.auto_filter.ref = f"A1:{ws.cell(row=1, column=len(fields)).coordinate}"
    ws.freeze_panes = 'A2'

    for col_idx, col_name in enumerate(fields, 1):
        max_len = len(str(col_name))
        for row in ws.iter_rows(min_row=2, max_row=min(1000, len(rows)+1), min_col=col_idx, max_col=col_idx):
            for cell in row:
                if cell.value:
                    max_len = max(max_len, len(str(cell.value)))
        ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = min(max_len + 2, 40)

    output = BytesIO()
    wb.save(output)
    output.seek(0)

    filename = f"RFC_{table_name}_{datetime.date.today().isoformat()}.xlsx"
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"}
    )


# ─── RFC Scheduled & One-time Tasks ────────────────────────────────────────────

RFC_SCHEDULED_TASKS_FILE = BASE_DIR / "rfc_scheduled_tasks.json"
RFC_SCHEDULED_TASK_LOGS_DIR = BASE_DIR / "rfc_scheduled_task_logs"
RFC_SCHEDULED_TASK_LOGS_DIR.mkdir(exist_ok=True)
RFC_ONE_TIME_TASKS_FILE = BASE_DIR / "rfc_one_time_tasks.json"
# Excel exports directory for scheduled tasks
RFC_EXPORT_DIR = BASE_DIR / "rfc_exports"
RFC_EXPORT_DIR.mkdir(exist_ok=True)


class RfcScheduledTaskCreate(BaseModel):
    name: str
    rfc_config_id: str
    schedule_type: str = "daily"  # daily / weekly / monthly
    hour: int = 2
    minute: int = 0
    week_day: Optional[str] = None  # mon/tue/wed/thu/fri/sat/sun
    day_of_month: Optional[int] = None
    output_mode: str = "upload"  # upload / export
    export_dir: Optional[str] = None  # custom Excel output directory
    enabled: bool = True


class RfcScheduledTaskUpdate(BaseModel):
    name: Optional[str] = None
    rfc_config_id: Optional[str] = None
    schedule_type: Optional[str] = None
    hour: Optional[int] = None
    minute: Optional[int] = None
    week_day: Optional[str] = None
    day_of_month: Optional[int] = None
    output_mode: Optional[str] = None
    export_dir: Optional[str] = None
    enabled: Optional[bool] = None


class RfcOneTimeTaskCreate(BaseModel):
    name: str
    rfc_config_id: str
    run_datetime: str  # "YYYY-MM-DD HH:MM:SS"
    output_mode: str = "upload"  # upload / export
    target_table_override: Optional[str] = None
    export_dir: Optional[str] = None  # custom Excel output directory


def load_rfc_scheduled_tasks() -> List[Dict[str, Any]]:
    return load_json(RFC_SCHEDULED_TASKS_FILE, [])


def save_rfc_scheduled_tasks(tasks: List[Dict[str, Any]]) -> None:
    save_json(RFC_SCHEDULED_TASKS_FILE, tasks)


def load_rfc_one_time_tasks() -> List[Dict[str, Any]]:
    return load_json(RFC_ONE_TIME_TASKS_FILE, [])


def save_rfc_one_time_tasks(tasks: List[Dict[str, Any]]) -> None:
    save_json(RFC_ONE_TIME_TASKS_FILE, tasks)


def _execute_rfc_task(rfc_config_id: str, output_mode: str, target_table_override: str = "", export_dir: str = "") -> Dict[str, Any]:
    """
    Shared execution logic for RFC scheduled/one-time tasks.
    Loads config, executes RFC, then either uploads or exports.
    Returns {"success": True/False, "records": N, "file": "path" | None, "message": "..."}
    """
    configs = load_rfc_configs()
    config = next((c for c in configs if c["id"] == rfc_config_id), None)
    if not config:
        return {"success": False, "message": "RFC配置不存在"}

    # Get client
    clients = load_clients()
    client = next((c for c in clients if c["id"] == config["client_id"]), None)
    if not client:
        return {"success": False, "message": "客户端不存在"}

    # Connect to SAP
    conn, sap_result = _create_sap_connection_with_retry(client)
    if not conn:
        return {"success": False, "message": f"SAP连接失败: {sap_result.get('message', '')}"}

    try:
        r = call_rfc_generic(
            conn,
            rfc_name=config["rfc_name"],
            import_params=config.get("import_params", {}),
            tables_params=config.get("tables_params", {}),
        )
    finally:
        try:
            conn.close()
        except Exception:
            pass

    if not r.get("success"):
        return {"success": False, "message": f"RFC调用失败: {r.get('error', '')}"}

    # Pick the first table with data
    all_tables = r.get("tables", {})
    table_name = next((k for k, v in all_tables.items() if v.get("rows")), None)
    if not table_name:
        return {"success": False, "message": "RFC 返回空数据"}

    table_data = all_tables[table_name]
    all_fields = list(table_data.get("fields", []))
    all_rows = list(table_data.get("rows", []))
    total = len(all_rows)

    if output_mode == "export":
        # Generate Excel file
        try:
            import openpyxl
            from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
        except ImportError:
            return {"success": False, "message": "openpyxl 未安装"}

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = table_name[:31]
        hdr_font = Font(name='微软雅黑', bold=True, color='FFFFFF', size=11)
        hdr_fill = PatternFill(start_color='4472C4', end_color='4472C4', fill_type='solid')
        hdr_align = Alignment(horizontal='center', vertical='center', wrap_text=True)
        thin = Border(left=Side(style='thin'), right=Side(style='thin'), top=Side(style='thin'), bottom=Side(style='thin'))

        # Use the user-entered field descriptions from the RFC config so the
        # header carries the Chinese description when one is configured.
        field_descriptions = config.get("field_descriptions", {}) or {}
        for col_idx, col_name in enumerate(all_fields, 1):
            desc = field_descriptions.get(col_name, "")
            header = f"{col_name} {desc}" if desc else col_name
            cell = ws.cell(row=1, column=col_idx, value=header)
            cell.font = hdr_font; cell.fill = hdr_fill; cell.alignment = hdr_align; cell.border = thin

        row_font = Font(name='微软雅黑', size=10)
        row_align = Alignment(horizontal='left', vertical='center')
        for row_idx, row in enumerate(all_rows, 2):
            for col_idx, fname in enumerate(all_fields, 1):
                val = row.get(fname, "")
                cell = ws.cell(row=row_idx, column=col_idx)
                if isinstance(val, datetime.datetime):
                    cell.value = val; cell.number_format = 'YYYY-MM-DD HH:MM:SS'
                elif isinstance(val, (int, float)):
                    cell.value = val
                elif val is None or val == "":
                    cell.value = ""
                else:
                    cell.value = str(val)
                cell.font = row_font; cell.alignment = row_align; cell.border = thin

        ws.auto_filter.ref = f"A1:{ws.cell(row=1, column=len(all_fields)).coordinate}"
        ws.freeze_panes = 'A2'

        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"RFC_{config['rfc_name']}_{ts}.xlsx"
        # Use custom export directory if provided, otherwise default
        if export_dir:
            out_dir = Path(export_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
        else:
            out_dir = RFC_EXPORT_DIR
        filepath = out_dir / filename
        wb.save(str(filepath))
        logger.info(f"[RFC Task] Export saved: {filepath} ({total} rows)")

        return {"success": True, "records": total, "file": str(filepath), "message": f"导出完成，{total} 行"}
    else:
        # Upload to database
        target_table = target_table_override or config.get("target_table", "")
        if not target_table:
            return {"success": False, "message": "未指定目标表"}

        cfg = load_config_dict()
        db_config = cfg.get("db", {})
        db = DatabaseClient()
        db_result = db.connect(db_config)
        if not db_result["success"]:
            return {"success": False, "message": f"数据库连接失败: {db_result.get('message', '')}"}

        # Auto-create table if needed
        if not db.table_exists(target_table):
            max_lens = {f: 0 for f in all_fields}
            for row in all_rows:
                for f in all_fields:
                    v = row.get(f)
                    if isinstance(v, str): max_lens[f] = max(max_lens.get(f, 0), len(v))
            sap_fields = []
            for fname in all_fields:
                val = (all_rows[0] if all_rows else {}).get(fname, "")
                if isinstance(val, int): stype, slen = "INT", "10"
                elif isinstance(val, float): stype, slen = "DEC", "13"
                else:
                    slen = str(min(max(max(len(str(val)), max_lens.get(fname, 0)), 1), 4000))
                    stype = "CHAR"
                sap_fields.append({"FIELDNAME": fname, "TYPE": stype, "LENGTH": slen})
            create_result = db.create_table_from_sap_fields(target_table, sap_fields)
            if not create_result["success"]:
                db.close()
                return {"success": False, "message": f"建表失败: {create_result.get('message', '')}"}
        else:
            alter_result = db.ensure_column_widths(target_table, all_fields, all_rows)
            if not alter_result.get("success"):
                db.close()
                return {"success": False, "message": f"列宽调整失败: {alter_result.get('message', '')}"}

        key_fields = config.get("key_fields", [])
        sync_mode = config.get("sync_mode", "merge")
        if sync_mode == "replace":
            # C4-regression-fix: see comment at the other RFC call site.
            write_result = db.delete_and_insert(
                target_table, all_fields, all_rows,
                delete_conditions=None, batch_size=SQL_BATCH_SIZE,
            )
        else:
            write_result = db.merge_upsert(target_table, key_fields if key_fields else [], all_fields, all_rows, SQL_BATCH_SIZE)
        db.close()

        if not write_result.get("success"):
            return {"success": False, "message": f"写入失败: {write_result.get('message', '')}"}

        # C6 — use the new "processed" field, fall back to "inserted" for safety.
        records = write_result.get("processed", write_result.get("inserted", 0))
        mode = write_result.get("mode", sync_mode)
        if mode == "replace":
            msg = f"替换完成：删除 {write_result.get('deleted', 0)} 条，插入 {write_result.get('inserted', 0)} 条"
        else:
            msg = f"上传完成：merge 处理 {records} 条"
        return {"success": True, "records": records, "file": None, "message": msg}


# ── Scheduled Tasks API ──────────────────────────────────────────────────────

@app.get("/api/rfc/scheduled-tasks", tags=["rfc-scheduled-tasks"])
async def list_rfc_scheduled_tasks():
    """List all RFC scheduled tasks with next_run times."""
    tasks = load_rfc_scheduled_tasks()
    result = []
    for t in tasks:
        t = dict(t)
        job = scheduler.get_job("rfc_sched_" + t["id"])
        t["next_run"] = job.next_run_time.isoformat() if job and job.next_run_time else None
        result.append(t)
    return result


@app.post("/api/rfc/scheduled-tasks", tags=["rfc-scheduled-tasks"])
async def create_rfc_scheduled_task(data: RfcScheduledTaskCreate):
    """Create a new RFC scheduled task."""
    tasks = load_rfc_scheduled_tasks()
    task = {
        "id": str(uuid.uuid4()),
        "name": data.name,
        "rfc_config_id": data.rfc_config_id,
        "schedule_type": data.schedule_type,
        "hour": data.hour,
        "minute": data.minute,
        "week_day": data.week_day,
        "day_of_month": data.day_of_month,
        "output_mode": data.output_mode,
        "export_dir": data.export_dir,
        "enabled": data.enabled,
    }
    tasks.append(task)
    save_rfc_scheduled_tasks(tasks)
    if task.get("enabled", True):
        _add_rfc_task_to_scheduler(task)
    return task


@app.put("/api/rfc/scheduled-tasks/{task_id}", tags=["rfc-scheduled-tasks"])
async def update_rfc_scheduled_task(task_id: str, data: RfcScheduledTaskUpdate):
    """Update an RFC scheduled task."""
    tasks = load_rfc_scheduled_tasks()
    for i, t in enumerate(tasks):
        if t["id"] == task_id:
            update_data = data.model_dump(exclude_unset=True)
            tasks[i].update(update_data)
            save_rfc_scheduled_tasks(tasks)
            _remove_rfc_task_from_scheduler(task_id)
            if tasks[i].get("enabled", True):
                _add_rfc_task_to_scheduler(tasks[i])
            return tasks[i]
    raise HTTPException(status_code=404, detail="Task not found")


@app.delete("/api/rfc/scheduled-tasks/{task_id}", tags=["rfc-scheduled-tasks"])
async def delete_rfc_scheduled_task(task_id: str):
    """Delete an RFC scheduled task."""
    tasks = load_rfc_scheduled_tasks()
    new_tasks = [t for t in tasks if t["id"] != task_id]
    if len(new_tasks) == len(tasks):
        raise HTTPException(status_code=404, detail="Task not found")
    save_rfc_scheduled_tasks(new_tasks)
    _remove_rfc_task_from_scheduler(task_id)
    return {"success": True}


@app.post("/api/rfc/scheduled-tasks/{task_id}/run", tags=["rfc-scheduled-tasks"])
async def run_rfc_scheduled_task_now(task_id: str):
    """Manually trigger an RFC scheduled task immediately."""
    tasks = load_rfc_scheduled_tasks()
    task = next((t for t in tasks if t["id"] == task_id), None)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(_run_rfc_scheduled_task, task_id)
    return {"success": True, "message": f"任务 '{task['name']}' 已提交执行"}


@app.get("/api/rfc/scheduled-tasks/{task_id}/logs", tags=["rfc-scheduled-tasks"])
async def get_rfc_task_logs(task_id: str, limit: int = 20):
    """Get execution logs for an RFC scheduled task."""
    log_file = RFC_SCHEDULED_TASK_LOGS_DIR / f"{task_id}.json"
    if not log_file.exists():
        return []
    logs = load_json(log_file, [])
    return logs[:limit]


# ── One-time Tasks API ───────────────────────────────────────────────────────

@app.post("/api/rfc/tasks/once", tags=["rfc-one-time-task"])
async def create_rfc_one_time_task(data: RfcOneTimeTaskCreate):
    """Create a one-time RFC task scheduled for a specific date/time."""
    task_id = "rfc_once_" + str(uuid.uuid4())

    try:
        run_dt = datetime.datetime.fromisoformat(data.run_datetime)
        run_dt_tz = run_dt.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    except Exception:
        return {"success": False, "message": f"日期格式错误: {data.run_datetime}，应为 YYYY-MM-DD HH:MM:SS"}

    if run_dt_tz <= datetime.datetime.now(ZoneInfo("Asia/Shanghai")):
        return {"success": False, "message": "执行时间必须晚于当前时间"}

    trigger = DateTrigger(run_date=run_dt_tz)
    scheduler.add_job(
        _run_rfc_one_time_task,
        trigger=trigger,
        id=task_id,
        args=[task_id, data.rfc_config_id, data.output_mode, data.target_table_override or "", data.export_dir or ""],
        replace_existing=True,
        misfire_grace_time=3600,
    )

    with one_time_lock:
        one_time_tasks[task_id] = {
            "id": task_id,
            "name": data.name,
            "rfc_config_id": data.rfc_config_id,
            "output_mode": data.output_mode,
            "export_dir": data.export_dir,
            "run_datetime": run_dt_tz.strftime("%Y-%m-%d %H:%M:%S"),
            "status": "pending",
            "type": "rfc",
        }

    logger.info(f"[RFC OneTime] Task '{data.name}' scheduled for {run_dt_tz}")
    return {"success": True, "task_id": task_id, "message": f"任务将于 {run_dt_tz.strftime('%Y-%m-%d %H:%M')} 执行"}


@app.get("/api/rfc/tasks/once", tags=["rfc-one-time-task"])
async def list_rfc_one_time_tasks():
    """List all RFC one-time tasks."""
    with one_time_lock:
        all_tasks = list(one_time_tasks.values())
    # Filter RFC-only tasks
    rfc_tasks = [t for t in all_tasks if t.get("type") == "rfc"]
    result = []
    for t in rfc_tasks:
        task_id = t["id"]
        with task_lock:
            upload_status = upload_tasks.get(task_id, {}).get("status", "pending")
        result.append({**t, "status": upload_status if upload_status != "pending" else t.get("status", "pending")})
    result.sort(key=lambda x: x.get("run_datetime", ""), reverse=True)
    return result


@app.delete("/api/rfc/tasks/once/{task_id}", tags=["rfc-one-time-task"])
async def cancel_rfc_one_time_task(task_id: str):
    """Cancel a pending RFC one-time task."""
    if not task_id.startswith("rfc_once_"):
        raise HTTPException(status_code=404, detail="任务不存在")
    with one_time_lock:
        if task_id not in one_time_tasks:
            raise HTTPException(status_code=404, detail="任务不存在")

    job_ids = [j.id for j in scheduler.get_jobs()]
    if task_id in job_ids:
        scheduler.remove_job(task_id)

    with one_time_lock:
        one_time_tasks[task_id]["status"] = "cancelled"
    return {"success": True, "message": "任务已取消"}


# ── RFC Task Scheduler Helpers ─────────────────────────────────────────────

def _add_rfc_task_to_scheduler(task: Dict[str, Any]) -> None:
    """Register an RFC scheduled task with APScheduler."""
    job_ids = [j.id for j in scheduler.get_jobs()]
    sched_job_id = "rfc_sched_" + task["id"]
    if sched_job_id in job_ids:
        scheduler.remove_job(sched_job_id)
    if not task.get("enabled", True):
        return
    trigger_kwargs = {"hour": task.get("hour", 2), "minute": task.get("minute", 0)}
    schedule_type = task.get("schedule_type", "daily")
    if schedule_type == "daily":
        trigger = CronTrigger(**trigger_kwargs)
    elif schedule_type == "weekly":
        trigger_kwargs["day_of_week"] = task.get("week_day", "mon")
        trigger = CronTrigger(**trigger_kwargs)
    elif schedule_type == "monthly":
        trigger_kwargs["day"] = task.get("day_of_month", 1)
        trigger = CronTrigger(**trigger_kwargs)
    else:
        trigger = CronTrigger(**trigger_kwargs)
    scheduler.add_job(
        _run_rfc_scheduled_task,
        trigger=trigger,
        id=sched_job_id,
        args=[task["id"]],
        replace_existing=True,
        misfire_grace_time=3600,
    )


def _remove_rfc_task_from_scheduler(task_id: str) -> None:
    """Remove an RFC scheduled task from APScheduler."""
    job_ids = [j.id for j in scheduler.get_jobs()]
    sched_job_id = "rfc_sched_" + task_id
    if sched_job_id in job_ids:
        scheduler.remove_job(sched_job_id)


def _run_rfc_scheduled_task(task_id: str) -> None:
    """Execute a scheduled RFC task."""
    tasks = load_rfc_scheduled_tasks()
    task = next((t for t in tasks if t["id"] == task_id), None)
    if not task:
        logger.warning(f"[RFC Scheduler] Task {task_id} not found")
        return

    rfc_config_id = task.get("rfc_config_id", "")
    output_mode = task.get("output_mode", "upload")
    export_dir = task.get("export_dir", "") or ""
    logger.info(f"[RFC Scheduler] Starting task: {task['name']} (mode={output_mode})")

    try:
        result = _execute_rfc_task(rfc_config_id, output_mode, "", export_dir)
        log_entry = {
            "task_id": task_id,
            "task_name": task["name"],
            "run_time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "success": result.get("success", False),
            "message": result.get("message", ""),
            "records": result.get("records", 0),
            "file": result.get("file", ""),
            "output_mode": output_mode,
        }
        log_file = RFC_SCHEDULED_TASK_LOGS_DIR / f"{task_id}.json"
        existing = load_json(log_file, [])
        existing.insert(0, log_entry)
        existing = existing[:50]
        save_json(log_file, existing)
        logger.info(f"[RFC Scheduler] Task {task['name']} completed: {log_entry['message']}")
    except Exception as e:
        logger.error(f"[RFC Scheduler] Task {task_id} error: {e}")
        logger.error(traceback.format_exc())


def _run_rfc_one_time_task(task_id: str, rfc_config_id: str, output_mode: str, target_table_override: str, export_dir: str = "") -> None:
    """Execute a one-time RFC task."""
    logger.info(f"[RFC OneTime] Starting task {task_id} (mode={output_mode})")
    try:
        result = _execute_rfc_task(rfc_config_id, output_mode, target_table_override, export_dir)
        with one_time_lock:
            if task_id in one_time_tasks:
                one_time_tasks[task_id]["status"] = "completed" if result.get("success") else "error"
                one_time_tasks[task_id]["result"] = result.get("message", "")
        logger.info(f"[RFC OneTime] Task {task_id} completed: {result.get('message', '')}")
    except Exception as e:
        logger.error(f"[RFC OneTime] Task {task_id} error: {e}")
        logger.error(traceback.format_exc())
        with one_time_lock:
            if task_id in one_time_tasks:
                one_time_tasks[task_id]["status"] = "error"
                one_time_tasks[task_id]["result"] = str(e)


# ─── API: RFC Configs ─────────────────────────────────────────────────────────

@app.get("/api/rfc/configs")
async def list_rfc_configs():
    """Get all RFC configurations."""
    return load_rfc_configs()


@app.post("/api/rfc/configs")
async def create_rfc_config(req: RfcConfigCreate):
    """Create a new RFC configuration."""
    configs = load_rfc_configs()
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    config = {
        "id": str(uuid.uuid4()),
        "name": req.name,
        "rfc_name": req.rfc_name,
        "client_id": req.client_id,
        "import_params": req.import_params or {},
        "tables_params": req.tables_params or {},
        "target_table": req.target_table,
        "key_fields": req.key_fields or [],
        "sync_mode": req.sync_mode or "merge",
        "enabled": req.enabled,
        "description": req.description or "",
        "field_descriptions": req.field_descriptions or {},
        "created_at": now,
        "updated_at": now,
    }
    configs.append(config)
    save_rfc_configs(configs)
    return {"success": True, "id": config["id"], "config": config}


@app.put("/api/rfc/configs/{config_id}")
async def update_rfc_config(config_id: str, req: RfcConfigUpdate):
    """Update an existing RFC configuration."""
    configs = load_rfc_configs()
    for i, c in enumerate(configs):
        if c["id"] == config_id:
            update_data = req.model_dump(exclude_unset=True)
            configs[i].update(update_data)
            configs[i]["updated_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            save_rfc_configs(configs)
            return {"success": True, "config": configs[i]}
    raise HTTPException(status_code=404, detail="RFC配置不存在")


@app.delete("/api/rfc/configs/{config_id}")
async def delete_rfc_config(config_id: str):
    """Delete an RFC configuration."""
    configs = load_rfc_configs()
    new_configs = [c for c in configs if c["id"] != config_id]
    if len(new_configs) == len(configs):
        raise HTTPException(status_code=404, detail="RFC配置不存在")
    save_rfc_configs(new_configs)
    return {"success": True}


@app.post("/api/rfc/configs/{config_id}/execute")
async def execute_rfc_config(config_id: str, req: RfcConfigExecuteRequest):
    """Execute an RFC call using a saved configuration."""
    configs = load_rfc_configs()
    config = next((c for c in configs if c["id"] == config_id), None)
    if not config:
        raise HTTPException(status_code=404, detail="RFC配置不存在")

    # Determine client
    client_id = req.client_id or config["client_id"]
    clients = load_clients()
    client = next((c for c in clients if c["id"] == client_id), None)
    if not client:
        raise HTTPException(status_code=404, detail="客户端不存在")

    # Merge parameters: config defaults + overrides
    import_params = dict(config.get("import_params", {}))
    if req.import_params_override:
        import_params.update(req.import_params_override)

    tables_params = dict(config.get("tables_params", {}))
    if req.tables_params_override:
        for table_name, rows in req.tables_params_override.items():
            if table_name in tables_params and rows:
                tables_params[table_name] = rows

    conn, result = _create_sap_connection_with_retry(client)
    if not conn:
        return result

    try:
        r = call_rfc_generic(
            conn,
            rfc_name=config["rfc_name"],
            import_params=import_params,
            tables_params=tables_params,
        )
        if not r.get("success"):
            return {"success": False, "message": r.get("error", "RFC call failed")}

        # Save full result to disk for upload reuse
        data_token = str(uuid.uuid4())
        cache_data = {
            "rfc_name": config["rfc_name"],
            "import_params": import_params,
            "tables_params": tables_params,
            "field_descriptions": config.get("field_descriptions", {}),
            "tables": {},  # Full tables data
            "client_id": client_id,
        }
        for name, t in r.get("tables", {}).items():
            cache_data["tables"][name] = {
                "fields": t.get("fields", []),
                "rows": t.get("rows", []),  # All rows
                "total": len(t.get("rows", [])),
            }
        cache_file = _rfc_execute_data_dir / f"{data_token}.json"
        save_json(cache_file, cache_data)
        total_rows = sum(len(t['rows']) for t in cache_data['tables'].values())
        logger.info(f"[Execute RFC] Saved to {data_token}.json, tables={list(cache_data['tables'].keys())}, total_rows={total_rows}")

        # Trim for preview (200 rows per table)
        all_tables = {}
        for name, t in r.get("tables", {}).items():
            rows = t.get("rows", [])[:200]
            all_tables[name] = {
                "fields": t.get("fields", []),
                "rows": rows,
                "total": len(t.get("rows", [])),
                "has_more": len(t.get("rows", [])) > 200,
            }

        # Determine which table to use for result
        available_tables = list(all_tables.keys())
        if not available_tables:
            return {
                "success": True,
                "exports": r.get("exports", {}),
                "tables": {},
                "available_tables": [],
                "selected_table": None,
                "rfc_name": config["rfc_name"],
                "target_table": config["target_table"],
                "key_fields": config.get("key_fields", []),
                "sync_mode": config.get("sync_mode", "merge"),
                "field_descriptions": config.get("field_descriptions", {}),
                "data_token": data_token,
            }

        # User can specify which table they want, or use first non-empty
        selected_table = req.result_table if req.result_table and req.result_table in all_tables else available_tables[0]

        _log_rfc_call(config["rfc_name"], client_id, client.get("name", ""),
                      {k: len(v.get("rows", [])) for k, v in all_tables.items()},
                      "success", "")

        return {
            "success": True,
            "exports": r.get("exports", {}),
            "tables": all_tables,
            "available_tables": available_tables,
            "selected_table": selected_table,
            "rfc_name": config["rfc_name"],
            "target_table": config["target_table"],
            "key_fields": config.get("key_fields", []),
            "sync_mode": config.get("sync_mode", "merge"),
                "field_descriptions": config.get("field_descriptions", {}),
            "data_token": data_token,
        }
    except Exception as e:
        logger.error(f"execute_rfc_config error: {e}")
        _log_rfc_call(config["rfc_name"], client_id, client.get("name", ""),
                      {}, "error", str(e))
        return {"success": False, "message": str(e)}
    finally:
        try:
            conn.close()
        except Exception:
            pass


@app.get("/api/rfc/configs/{config_id}/interface")
async def get_rfc_config_interface(config_id: str):
    """Get the RFC interface metadata for a saved config's RFC function."""
    configs = load_rfc_configs()
    config = next((c for c in configs if c["id"] == config_id), None)
    if not config:
        raise HTTPException(status_code=404, detail="RFC配置不存在")

    clients = load_clients()
    client = next((c for c in clients if c["id"] == config["client_id"]), None)
    if not client:
        raise HTTPException(status_code=404, detail="客户端不存在")

    conn, result = _create_sap_connection_with_retry(client)
    if not conn:
        return result

    try:
        meta = discover_rfc_interface(conn, config["rfc_name"])
        return meta
    finally:
        try:
            conn.close()
        except Exception:
            pass


@app.get("/api/rfc/history")
async def get_rfc_history(limit: int = 50):
    """Get RFC call history."""
    return load_json(RFC_HISTORY_FILE, [])[:limit]


def _log_rfc_call(
    rfc_name: str,
    client_id: str,
    client_name: str,
    table_rows: Dict[str, int],
    status: str,
    error: str,
):
    """Append to RFC call history."""
    try:
        history = load_json(RFC_HISTORY_FILE, [])
        history.insert(0, {
            "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "rfc_name": rfc_name,
            "client_id": client_id,
            "client_name": client_name,
            "table_rows": table_rows,
            "status": status,
            "error": error,
        })
        history = history[:200]
        save_json(RFC_HISTORY_FILE, history)
    except Exception as e:
        logger.error(f"[Log] Failed to save RFC history: {e}")


# ─── Startup ─────────────────────────────────────────────────────────────────

@app.on_event("startup")
def on_startup():
    # C3 — refuse to start if auth env is incomplete
    auth.validate_on_startup()
    logger.info(f"[C3 auth] Login as '{auth.ADMIN_USERNAME}' (cookie secure={auth.COOKIE_SECURE}, max_age={auth.SESSION_MAX_AGE}s)")

    logger.info("[Startup] Loading scheduled tasks...")
    tasks = load_scheduled_tasks()
    for task in tasks:
        if task.get("enabled", True):
            add_task_to_scheduler(task)
            logger.info(f"[Startup] Registered: {task['name']} ({task['id']})")
    logger.info("[Startup] Loading RFC scheduled tasks...")
    rfc_tasks = load_rfc_scheduled_tasks()
    for task in rfc_tasks:
        if task.get("enabled", True):
            _add_rfc_task_to_scheduler(task)
            logger.info(f"[Startup] Registered RFC: {task['name']} ({task['id']})")
    scheduler.start()
    logger.info("[Startup] APScheduler started")


# ─── Start ───────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn

    if not STATIC_DIR.exists():
        print(f"ERROR: Static directory not found: {STATIC_DIR}")
        sys.exit(1)

    print(f"SAPTableSync starting...")
    print(f"Base directory: {BASE_DIR}")
    print(f"Server: http://localhost:8001")

    uvicorn.run(app, host="0.0.0.0", port=8001, log_level="info")
