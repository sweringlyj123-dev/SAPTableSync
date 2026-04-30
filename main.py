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
    with open(path, "w", encoding="utf-8-sig") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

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

# ─── FastAPI App ──────────────────────────────────────────────────────────────

app = FastAPI(title="SAPTableSync", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount static files
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# ─── Upload progress tracking ─────────────────────────────────────────────────

upload_tasks: Dict[str, Dict[str, Any]] = {}
task_lock = threading.Lock()

# One-time task registry
one_time_tasks: Dict[str, Dict[str, Any]] = {}
one_time_lock = threading.Lock()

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


# ─── Frontend: Serve index.html ───────────────────────────────────────────────

@app.get("/")
async def serve_index():
    return RedirectResponse(url="/static/index.html")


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
    """Update an existing client."""
    clients = load_clients()
    for i, c in enumerate(clients):
        if c["id"] == client_id:
            clients[i] = {
                "id": client_id,
                "name": req.name,
                "client": req.client,
                "user": req.user,
                "passwd": req.passwd,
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
            "total_inserted": 0,
            "total_updated": 0,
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

        # Build DELETE WHERE from SAP WHERE fields + actual data values
        import re as _re2
        where_text = " ".join(o.get("TEXT", "") for o in options)
        SQL_KW = {"AND", "OR", "NOT", "WHERE", "LIKE", "IN", "BETWEEN", "IS", "NULL", "AS"}
        raw_matches = _re2.findall(r'\b([A-Z][A-Z0-9_]{1,9})\b', where_text)
        where_field_names = list(dict.fromkeys(m for m in raw_matches if m not in SQL_KW))
        delete_parts = []
        for wf in where_field_names:
            distinct_vals = list(dict.fromkeys(row.get(wf) for row in result["data"] if row.get(wf) is not None))
            if not distinct_vals:
                continue
            if len(distinct_vals) <= 10:
                quoted = ", ".join(f"'{v}'" for v in distinct_vals)
                delete_parts.append(f"[{wf}] IN ({quoted})")
            else:
                delete_parts.append(f"[{wf}] >= '{min(distinct_vals)}' AND [{wf}] <= '{max(distinct_vals)}'")
        delete_where = " AND ".join(delete_parts) if delete_parts else "1=1"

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
                delete_where=delete_where, batch_size=batch_size,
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

        inserted = write_result.get("inserted", 0)
        _update(100, f"Sync complete: {inserted} rows", status="completed",
                total_inserted=inserted, total_updated=write_result.get("updated", 0),
                result={"success": True, "message": f"同步完成，{inserted} 行"})

        # Log to sync history
        _log_sync(config["id"], client.get("name", ""), config["target_table"],
                  inserted, "success", "")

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
            "records": t.get("total_inserted", 0),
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


# ─── Startup ─────────────────────────────────────────────────────────────────

@app.on_event("startup")
def on_startup():
    logger.info("[Startup] Loading scheduled tasks...")
    tasks = load_scheduled_tasks()
    for task in tasks:
        if task.get("enabled", True):
            add_task_to_scheduler(task)
            logger.info(f"[Startup] Registered: {task['name']} ({task['id']})")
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
