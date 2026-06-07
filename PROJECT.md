# SAPTableSync 项目文档

> **路径说明**
> 目录：`C:\Users\sweri\.openclaw\workspace\SAPTableSync`
> **所有 Python/Claude Code 命令必须用绝对路径**，绝不能 cd 进去执行！
> **本机 Python（项目用）**：`C:\Users\sweri\AppData\Local\Programs\Python\Python311\python.exe`（fastapi 等依赖在此版本）
> **本机开发端口**：`http://localhost:8001`（避开 SAPSyncWeb 的 8000 端口）

---

## 项目概述

SAPTableSync 是一个基于 **RFC_READ_TABLE** 的 SAP 数据同步工具，FastAPI + 纯前端。

与 SAPSyncWeb 不同：SAPSyncWeb 调用的是客户自定义函数 `ZCWPZ_IF_RFC`（写死的参数和返回格式），本项目使用 SAP **标准** RFC 函数 `RFC_READ_TABLE`，可以读取 **任意 SAP 数据库表**，通用性更强。

### 核心功能
1. **表配置管理** — 预定义要同步的 SAP 表（表名 + 字段列表 + WHERE 条件模板），增删改查
2. **数据预览** — 调用 RFC_READ_TABLE 拉取数据，前端展示（不写库）
3. **数据同步** — SAP → 预览 → 确认写入 SQL Server（支持分批、进度跟踪）
4. **数据查询** — 从数据库查询已同步的历史数据，含 Excel 导出
5. **客户端管理** — 管理多个 SAP 系统连接配置（增删改查 + 连接测试）
6. **定时任务** — 定时自动同步（每天/每周/每月）
7. **临时任务** — 指定日期时间的一次性同步

### 技术栈
- **后端**：Python 3.11 + FastAPI + Uvicorn
- **调度器**：APScheduler
- **SAP 连接**：pyrfc（需 SAP NW RFC SDK）
- **数据库**：pyodbc（连接 SQL Server）
- **Excel 导出**：openpyxl
- **前端**：纯 HTML/CSS/JS（静态文件）

---

## RFC_READ_TABLE 用法详解

### 函数签名

`RFC_READ_TABLE` 是 SAP 标准函数，可以读取任意 SAP 数据库表。

| 参数 | 方向 | 类型 | 说明 |
|------|------|------|------|
| `QUERY_TABLE` | 输入 | CHAR(30) | SAP 表名，如 `BSEG`、`BKPF`、`MARA` |
| `DELIMITER` | 输入 | CHAR(1) | 返回数据的分隔符，推荐 `\|` |
| `NO_DATA` | 输入 | CHAR(1) | `'X'` = 只返回表结构，不返回数据 |
| `ROWCOUNT` | 输入 | INT | 最大返回行数，0 = 不限制 |
| `ROWSKIPS` | 输入 | INT | 跳过的行数（分页用） |
| `FIELDS` | 输入 | 内表 | `[{FIELDNAME: 'BUKRS'}, ...]`，空 = 返回所有字段 |
| `OPTIONS` | 输入 | 内表 | `[{TEXT: 'BUKRS = ' '9110' ' '}]`，WHERE 条件 |
| `DATA` | **输出** | 内表 | `[{WA: '9110\|10000001\|2025\|...'}, ...]`，每行是分隔符拼接的字符串 |
| `FIELDS` | **输出** | 内表 | `[{FIELDNAME: 'BUKRS', TYPE: 'CHAR', LENGTH: '4'}, ...]`，字段元数据 |

### 关键限制

| 限制 | 值 | 应对策略 |
|------|-----|---------|
| 每行 WA 最大宽度 | **512 字节** | 智能分块（按字段长度计算，每块 ≤ 480 字节），宽表自动拆分 |
| OPTIONS 每行最大 | **72 字符** | WHERE 条件拆分多行，每行加 AND/OR 前缀 |
| 单次最大行数 | 取决于内存 | 设置 ROWCOUNT 分页，循环读取 |
| 不支持 JOIN | — | 只能读单表，如需关联在 Python 侧处理 |

### pyrfc 调用示例

```python
try:
    result = conn.call(
        "RFC_READ_TABLE",
        QUERY_TABLE="BSEG",
        DELIMITER="|",
        FIELDS=[{"FIELDNAME": "BUKRS"}, {"FIELDNAME": "BELNR"}, {"FIELDNAME": "GJAHR"},
                {"FIELDNAME": "BUZEI"}, {"FIELDNAME": "HKONT"}, {"FIELDNAME": "DMBTR"}],
        OPTIONS=[
            {"TEXT": "BUKRS = '9110'"},
            {"TEXT": "AND GJAHR = '2025'"},
            {"TEXT": "AND MONAT IN ('01', '02', '03')"},
        ],
        ROWCOUNT=5000,
        ROWSKIPS=0,
    )
except Exception as e:
    print(f"SAP RFC 调用失败: {e}")
    raise

# 解析返回数据
fields_out = [f["FIELDNAME"] for f in result["FIELDS"]]
rows = []
for row in result.get("DATA", []):
    values = row.get("WA", "").strip().split("|")
    if len(values) == len(fields_out):
        rows.append(dict(zip(fields_out, values)))
```

### OPTIONS（WHERE 条件）编写规则

```
每条 TEXT 最多 72 字符。
SAP 会把所有 TEXT 行拼接成一个 WHERE 子句。
需要在非首行的 TEXT 开头显式加 AND / OR。

正确示例（每个条件独立一行）：
  {"TEXT": "BUKRS = '9110'"}
  {"TEXT": "AND BLDAT >= '20250101'"}
  {"TEXT": "AND BLDAT <= '20250131'"}
  {"TEXT": "AND SHKZG = 'S'"}

错误示例（一行太长会被截断）：
  {"TEXT": "BUKRS = '9110' AND BLDAT >= '20250101' AND BLDAT <= '20250131'"}  ← 超过72字符！
```

**重要：运算符空格规范化**

`build_options_from_template()` 会自动在比较运算符前后添加空格：

```
模板：DZYEAR='2026'            → SAP 需要 DZYEAR = '2026'
模板：DZYEAR>='2026'           → SAP 需要 DZYEAR >= '2026'
```

SAP Open SQL 解析器要求运算符与操作数之间有空格，否则会将 `DZYEAR='2026'` 整体识别为非法标识符（`SAPSQL_INVALID_FIELDNAME`）。后端通过正则自动规范化，用户无需关心空格细节。

---

## 与 SAPSyncWeb 的核心区别

| 维度 | SAPSyncWeb (ZCWPZ_IF_RFC) | SAPTableSync (RFC_READ_TABLE) |
|------|---------------------------|-------------------------------|
| **RFC 函数** | 客户自定义 Z-function | SAP 标准函数 |
| **适用范围** | 仅限特定客户的 SAP 系统 | 任何 SAP 系统 |
| **返回格式** | 命名字段 dict `{BUKRS: "9110", ...}` | 分隔符字符串 `WA: "9110\|1001\|..."` |
| **可读表** | 写死一张表/SHOWLIST | **任意 SAP 表** |
| **字段选择** | 固定全部字段 | 每次调用指定字段列表 |
| **WHERE** | K_BUDAT / J_BUDAT / T_BUKRS | 自由 WHERE 条件 |
| **行宽限制** | 无（自定义函数） | 512 字节/行 |
| **配置复杂度** | 低（固定参数） | 中（需要配置表名、字段、条件） |
| **解析难度** | 低（dict 直接取） | 中（需按分隔符拆分 WA） |

---

## 目录结构

```
SAPTableSync\
├── main.py                  # 主程序（FastAPI + 全部路由）
├── sap_client.py            # SAP RFC_READ_TABLE 客户端封装
├── db_client.py             # SQL Server 数据库客户端
├── config.py                # 配置常量（默认 SAP/DB 参数）
├── table_configs.json       # 表配置存储（运行时生成）
├── clients.json             # 客户端配置存储（运行时生成）
├── config.json              # 全局配置存储（运行时生成）
├── scheduled_tasks.json     # 定时任务配置（运行时生成）
├── scheduled_task_logs/     # 定时任务执行日志目录
├── sync_logs.json           # 同步历史日志
├── static\
│   ├── index.html           # 主页面
│   ├── app.js               # 前端 JavaScript（IIFE 模式）
│   └── styles.css           # 样式文件
├── rfc_history.json         # RFC 调用历史存储（运行时生成）
├── rfc_mappings.json        # RFC→表映射配置（运行时生成，Phase 4）
└── requirements.txt         # Python 依赖
```

---

## 核心数据流

### 1. 表配置管理

用户先在「表配置管理」页面定义要同步的 SAP 表，每条配置包含：
- `name`: 配置名称，如 "凭证行项目"
- `sap_table`: SAP 表名，如 `BSEG`
- `fields`: 要读取的字段列表，如 `["BUKRS","BELNR","GJAHR","BUZEI","HKONT","DMBTR"]`
- `where_template`: WHERE 条件模板，支持占位符 `{bukrs}`、`{date_from}`、`{date_to}`
- `target_table`: SQL Server 目标表名，如 `SAP_BSEG`
- `key_fields`: 唯一键，如 `["BUKRS","BELNR","GJAHR","BUZEI"]`，用于 MERGE

### 2. 数据同步流程（预览 → 上传）

**步骤：**
1. 前端：选择表配置 → 选择客户端 → 点击「预览数据」
2. 后端：`build_options_from_template()` 拼接 OPTIONS → `call_sap_read_table_smart()` 智能分块读取
3. 后端：解析 WA 字符串（maxsplit 方式保留尾部空字段） → 返回 `fields[] + data[] + total`
4. 前端：`renderPreviewTable()` 渲染前 200 行
5. 用户确认无误 → 点击「确认上传」
6. 后端：启动后台线程 → `call_sap_read_table_all()` 全量读取 → 目标表不存在则自动建表 → DELETE 后 INSERT（或 MERGE） → 更新进度
7. 前端：`pollProgress()` 轮询进度弹窗

**后台线程 `_run_upload_task` 逻辑（详见上文修复 7）：**
1. 连接 SAP（3 次重试）
2. `build_options_from_template()` 构建 WHERE OPTIONS → `call_sap_read_table_all()` 全量读取
3. 从实际 SAP 数据值构建 DELETE WHERE 条件
4. 连接 SQL Server
5. 目标表不存在 → `get_sap_table_fields()` → `create_table_from_sap_fields()` 按 SAP 元数据建表
6. REPLACE 模式：DELETE WHERE → 逐行 INSERT；MERGE 模式：MERGE INTO
7. 更新 `upload_tasks[task_id]` 进度 → 记录同步日志

### 3. 数据查询流程

1. 前端：选择目标表（下拉：已同步的所有表）
2. 动态生成查询字段（从表配置的 `fields` 自动生成）
3. 填写查询条件 → `GET /api/query/data?table=xxx&field1=xxx&...`
4. 后端：动态构建 `SELECT TOP 2000 * FROM [目标表] WHERE ...`
5. 前端：`renderQueryTable()` 渲染
6. 点击「Excel 导出」→ `GET /api/query/export` → openpyxl 生成流式下载

### 4. 多公司代码前后端交互

前端传入公司代码字段支持两种格式：

**逗号分隔（推荐）：** `9110, 9120`
```
后端处理：
bukrs_list = [x.strip() for x in bukrs_input.split(",")]
if len(bukrs_list) == 1:
    options = [{"TEXT": f"BUKRS = '{bukrs_list[0]}'"}]
else:
    in_clause = " OR ".join(f"BUKRS = '{b}'" for b in bukrs_list)
    options = [{"TEXT": f"( {in_clause} )"}]
```

**传参示例（预览）：**
```
POST /api/sync/preview
{
  "config_id": "uuid-1",
  "client_id": "uuid-client",
  "params": {
    "bukrs": "9110, 9120",
    "date_from": "20250101",
    "date_to": "20250131"
  }
}
```

---

## sap_client.py — RFC_READ_TABLE 封装

```python
# sap_client.py — 核心封装

import re
from typing import List, Dict, Any, Optional

def build_options_from_template(
    where_template: str,
    params: Dict[str, str]
) -> List[Dict[str, str]]:
    """
    将 where_template 中的占位符替换为实际值，
    然后按 72 字符限制拆分为多条 OPTIONS。

    示例：
      where_template = "BUKRS = '{bukrs}' AND BLDAT >= '{date_from}' AND BLDAT <= '{date_to}'"
      params = {"bukrs": "9110", "date_from": "20250101", "date_to": "20250131"}

    输出：
      [{"TEXT": "BUKRS = '9110'"},
       {"TEXT": "AND BLDAT >= '20250101'"},
       {"TEXT": "AND BLDAT <= '20250131'"}]

    注意：引号内的 AND/OR 不会被当作分割符，会被整体保留。
    """
    # 替换占位符
    where_str = where_template
    for key, val in params.items():
        where_str = where_str.replace(f"{{{key}}}", val)

    # 保护引号内的 AND/OR：用占位符替换，拆分后再还原
    # 匹配单引号内的内容（包括 AND/OR）
    protected = []
    def protect(m):
        idx = len(protected)
        protected.append(m.group(0))
        return f"\x00{idx}\x00"
    safe = re.sub(r"'[^']*'", protect, where_str)

    # 按 AND/OR 拆分为子句
    parts = re.split(r'\s+(AND|OR)\s+', safe, flags=re.IGNORECASE)
    # parts 类似 ['BUKRS = \x001\x00', 'AND', 'BLDAT >= ...', ...]

    options = []
    prefix = ""
    for part in parts:
        restored = part
        for idx, ph in enumerate(protected):
            restored = restored.replace(f"\x00{idx}\x00", ph)

        stripped = restored.strip()
        if not stripped:
            continue
        upper = stripped.upper()
        if upper == "AND":
            prefix = "AND "
            continue
        if upper == "OR":
            prefix = "OR "
            continue

        text = (prefix + stripped) if prefix and options else stripped
        # 警告：超长行（但不做截断，避免破坏 SQL）
        if len(text) > 72:
            import logging
            logging.warning(f"OPTIONS TEXT 超过 72 字符: {text[:72]}...")
        options.append({"TEXT": text})
        prefix = "AND "

    return options


def call_sap_read_table(
    conn,
    sap_table: str,
    fields: List[str],
    options: List[Dict[str, str]],
    rowcount: int = 5000,
    rowskips: int = 0,
    delimiter: str = "|",
) -> Dict[str, Any]:
    """
    调用 RFC_READ_TABLE 读取 SAP 数据。

    参数：
      conn: pyrfc.Connection
      sap_table: SAP 表名，如 "BSEG"
      fields: 字段名列表，如 ["BUKRS", "BELNR"]
      options: WHERE 条件列表，每项 {"TEXT": "..."}
      rowcount: 最大行数
      rowskips: 跳过行数

    返回：
      {"success": True,
       "fields": ["BUKRS", "BELNR", ...],
       "data": [{"BUKRS": "9110", ...}, ...],
       "total": 1500,
       "has_more": False}

    失败时返回：
      {"success": False,
       "error": "错误描述",
       "error_code": "ABAP_RUNTIME_ERROR"}
    """
    fields_param = [{"FIELDNAME": f} for f in fields] if fields else []

    try:
        result = conn.call(
            "RFC_READ_TABLE",
            QUERY_TABLE=sap_table,
            DELIMITER=delimiter,
            FIELDS=fields_param,
            OPTIONS=options,
            ROWCOUNT=rowcount,
            ROWSKIPS=rowskips,
        )
    except Exception as e:
        error_code = getattr(e, 'code', None) or str(type(e).__name__)
        return {
            "success": False,
            "error": str(e),
            "error_code": error_code,
        }

    # 从输出 FIELDS 表获取字段名（保持 SAP 顺序）
    output_fields = [f["FIELDNAME"] for f in result.get("FIELDS", [])]

    # 解析 DATA 表：每行的 WA 字符串按分隔符拆分
    data = []
    for row in result.get("DATA", []):
        wa = row.get("WA", "")
        values = wa.strip().rstrip(delimiter).split(delimiter)
        if len(values) == len(output_fields):
            data.append(dict(zip(output_fields, values)))

    total = len(data)
    has_more = (total == rowcount)

    return {
        "success": True,
        "fields": output_fields,
        "data": data,
        "total": total,
        "has_more": has_more,
    }


def call_sap_read_table_all(
    conn,
    sap_table: str,
    fields: List[str],
    options: List[Dict[str, str]],
    max_total: int = 50000,
    batch_size: int = 5000,
) -> Dict[str, Any]:
    """
    分页读取全量数据（自动循环直到读完或达到上限）。
    遇到错误直接返回，不再继续。
    """
    all_data = []
    offset = 0
    while len(all_data) < max_total:
        result = call_sap_read_table(
            conn, sap_table, fields, options,
            rowcount=batch_size, rowskips=offset
        )
        if not result["success"]:
            return result
        all_data.extend(result["data"])
        offset += result["total"]
        if not result["has_more"] or result["total"] == 0:
            break
    return {
        "success": True,
        "fields": result["fields"] if all_data else fields,
        "data": all_data,
        "total": len(all_data),
        "has_more": len(all_data) >= max_total,
    }
```

---

## 表配置结构（table_configs.json）

```json
[
  {
    "id": "uuid-1",
    "name": "会计凭证行项目",
    "sap_table": "BSEG",
    "fields": [
      "BUKRS", "BELNR", "GJAHR", "BUZEI",
      "BLDAT", "BUDAT", "MONAT", "BLART",
      "HKONT", "DMBTR", "SHKZG", "SGTXT",
      "KOSTL", "ZUONR", "MATNR", "MENGE",
      "KUNNR", "LIFNR", "XBLNR", "BKTXT"
    ],
    "where_template": "BUKRS = '{bukrs}' AND BLDAT >= '{date_from}' AND BLDAT <= '{date_to}'",
    "target_table": "SAP_BSEG",
    "key_fields": ["BUKRS", "BELNR", "GJAHR", "BUZEI"],
    "sync_mode": "merge",
    "enabled": true
  },
  {
    "id": "uuid-2",
    "name": "凭证抬头",
    "sap_table": "BKPF",
    "fields": [
      "BUKRS", "BELNR", "GJAHR", "BLART",
      "BLDAT", "BUDAT", "MONAT", "CPUDT",
      "CPUTM", "USNAM", "TCODE", "XBLNR",
      "BKTXT", "WAERS", "KURSF"
    ],
    "where_template": "BUKRS = '{bukrs}' AND BLDAT >= '{date_from}' AND BLDAT <= '{date_to}'",
    "target_table": "SAP_BKPF",
    "key_fields": ["BUKRS", "BELNR", "GJAHR"],
    "sync_mode": "merge",
    "enabled": true
  },
  {
    "id": "uuid-3",
    "name": "成本中心主数据",
    "sap_table": "CSKS",
    "fields": [
      "KOKRS", "KOSTL", "DATBI", "DATAB",
      "KTEXT", "LTEXT", "KOSAR", "VERAK",
      "BUKRS", "GSBER", "PRCTR"
    ],
    "where_template": "KOKRS = '{kokrs}'",
    "target_table": "SAP_CSKS",
    "key_fields": ["KOKRS", "KOSTL", "DATBI"],
    "sync_mode": "merge",
    "enabled": false
  }
]
```

### 表配置字段说明

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | UUID | 唯一标识 |
| `name` | string | 配置名称（显示用） |
| `sap_table` | string | SAP 源表名 |
| `fields` | string[] | 要读取的 SAP 字段列表 |
| `where_template` | string | WHERE 条件模板，含 `{bukrs}`, `{date_from}`, `{date_to}` 占位符 |
| `target_table` | string | SQL Server 目标表名 |
| `key_fields` | string[] | 唯一键字段（MERGE 时用） |
| `sync_mode` | string | `"merge"` = UPSERT, `"replace"` = DELETE+INSERT |
| `enabled` | bool | 是否启用 |

---

## 同步模式说明

### merge 模式（推荐）
```sql
-- 假设目标表 SAP_BSEG 字段: BUKRS, BELNR, GJAHR, BUZEI, BLDAT, BUDAT, HKONT, DMBTR
-- key_fields: [BUKRS, BELNR, GJAHR, BUZEI]
MERGE INTO SAP_BSEG AS target
USING (VALUES
    (@BUKRS, @BELNR, @GJAHR, @BUZEI, @BLDAT, @BUDAT, @HKONT, @DMBTR)
) AS source (BUKRS, BELNR, GJAHR, BUZEI, BLDAT, BUDAT, HKONT, DMBTR)
ON target.BUKRS = source.BUKRS
 AND target.BELNR = source.BELNR
 AND target.GJAHR = source.GJAHR
 AND target.BUZEI = source.BUZEI
WHEN MATCHED THEN UPDATE SET
    target.BLDAT = source.BLDAT,
    target.BUDAT = source.BUDAT,
    target.HKONT = source.HKONT,
    target.DMBTR = source.DMBTR
WHEN NOT MATCHED THEN INSERT
    (BUKRS, BELNR, GJAHR, BUZEI, BLDAT, BUDAT, HKONT, DMBTR)
VALUES
    (source.BUKRS, source.BELNR, source.GJAHR, source.BUZEI,
     source.BLDAT, source.BUDAT, source.HKONT, source.DMBTR);
```
- 不存在则插入，存在则更新
- 不会丢失历史数据
- 字段顺序与 `fields` 列表一一对应，@参数名即字段名

### replace 模式
```sql
DELETE FROM SAP_BSEG WHERE BUKRS = ? AND BLDAT BETWEEN ? AND ?;
INSERT INTO SAP_BSEG (...) VALUES (...);
```
- 先删后插（与 SAPSyncWeb 一样）
- 简单但可能丢失被删除之外的数据

---

## API 接口速查

### 表配置管理
| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/table-configs` | 获取所有表配置 |
| POST | `/api/table-configs` | 新增表配置 |
| PUT | `/api/table-configs/{id}` | 更新表配置 |
| DELETE | `/api/table-configs/{id}` | 删除表配置 |

### 数据预览 & 同步
| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/sync/preview` | RFC_READ_TABLE 预览 |
| POST | `/api/sync/upload` | 后台上传 |
| GET | `/api/sync/upload/progress/{task_id}` | 轮询进度 |
| DELETE | `/api/sync/upload/{task_id}` | 取消上传 |
| GET | `/api/sync/logs` | 同步历史日志 |

### 数据查询
| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/query/tables` | 获取可查询的目标表列表 |
| GET | `/api/query/fields?table=xxx` | 获取目标表的字段列表 |
| GET | `/api/query/data` | 查询已同步数据 |
| GET | `/api/query/export` | Excel 导出 |

### 客户端管理（与 SAPSyncWeb 相同）
| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/clients` | 获取所有客户端 |
| POST | `/api/clients` | 新增客户端 |
| PUT | `/api/clients/{id}` | 更新客户端 |
| DELETE | `/api/clients/{id}` | 删除客户端 |
| POST | `/api/clients/{id}/test` | 测试连接 |

### 定时任务
| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/scheduled-tasks` | 列表 |
| POST | `/api/scheduled-tasks` | 创建 |
| PUT | `/api/scheduled-tasks/{id}` | 更新 |
| DELETE | `/api/scheduled-tasks/{id}` | 删除 |
| POST | `/api/scheduled-tasks/{id}/run` | 手动执行 |
| GET | `/api/scheduled-tasks/{id}/logs` | 执行日志 |

### 临时任务
| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/tasks/once` | 列表 |
| POST | `/api/tasks/once` | 创建一次性任务 |
| DELETE | `/api/tasks/once/{task_id}` | 取消 |

### 通用 RFC
| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/rfc/discover` | 获取 RFC 函数接口元数据 |
| POST | `/api/rfc/call` | 执行 RFC 调用（预览） |
| POST | `/api/rfc/upload` | 后台上传至数据库 |
| GET | `/api/rfc/upload/progress/{task_id}` | 轮询上传进度 |
| GET | `/api/rfc/history` | 调用历史记录 |

---

## WHERE 条件构建规则（关键）

### 自动化拆分

后端 `build_options_from_template()` 负责：
1. 将模板字符串中的 `{bukrs}`、`{date_from}`、`{date_to}` 替换为实际值
2. 按 `AND`/`OR` 关键字拆分 WHERE 条件
3. 每个子句独立包装为 `{"TEXT": "..."}`
4. 每个 TEXT 确保不超过 72 字符（超过则警告）

### 参数映射

同步请求传入的运行时参数：

| 参数键 | 来源 | 示例值 |
|--------|------|--------|
| `{bukrs}` | 前端输入的公司代码 | `9110`, `9110,9120` |
| `{date_from}` | 前端选择的开始日期 | `20250101` |
| `{date_to}` | 前端选择的结束日期 | `20250131` |
| `{gjahr}` | 前端输入的会计年度 | `2025` |
| `{monat}` | 前端输入的会计期间 | `01` |

### 多公司代码处理

当用户输入 `9110, 9120` 时，自动生成：

```python
options = [
    {"TEXT": "( BUKRS = '9110' OR BUKRS = '9120' )"},
    {"TEXT": "AND BLDAT >= '20250101'"},
    {"TEXT": "AND BLDAT <= '20250131'"},
]
```

---

## 前端页面架构

### 页面导航
所有页面在同一个 HTML 文件中，通过 `showPage('pageName')` 切换：

| data-page | 页面 ID | 说明 |
|-----------|---------|------|
| sync | page-sync | 数据同步（选择表配置 → 填写参数 → 预览 → 上传） |
| tables | page-tables | 表配置管理（定义要同步的 SAP 表、字段、条件模板） |
| query | page-query | 数据查询 + Excel 导出 |
| config | page-config | SAP/DB 连接参数配置 |
| clients | page-clients | 客户端管理（CRUD + 测试连接） |
| scheduler | page-scheduler | 定时任务 + 临时任务 |
| monitor | page-monitor | 监控面板 |
| **rfc** | **page-rfc** | **通用RFC（任意RFC函数调用 + 数据库上传）** |

### 同步页面 UI 流程

```
┌──────────────────────────────────────────────────────┐
│  数据同步                                            │
│                                                      │
│  选择表配置：[▾ 会计凭证行项目 (BSEG→SAP_BSEG)]      │
│                                                      │
│  选择客户端：[▾ 华电DEV (192.168.10.9)]              │
│                                                      │
│  公司代码：  [9110, 9120      ] 逗号分隔             │
│  开始日期：  [2025-01-01     ]                       │
│  结束日期：  [2025-01-31     ]                       │
│                                                      │
│  ── 高级选项（可折叠）──                             │
│  最大行数：  [10000          ]                       │
│  WHERE 覆盖：[________________] 留空使用模板          │
│                                                      │
│  [预览数据]  [确认上传]                              │
│                                                      │
│  ┌─ WHERE 预览 ──────────────────────┐              │
│  │ RFC_READ_TABLE: BSEG              │              │
│  │ Fields: BUKRS, BELNR, GJAHR, ... │              │
│  │ WHERE:                            │              │
│  │   (BUKRS='9110' OR BUKRS='9120') │              │
│  │   AND BLDAT >= '20250101'        │              │
│  │   AND BLDAT <= '20250131'        │              │
│  └────────────────────────────────────┘              │
└──────────────────────────────────────────────────────┘
```

---

## 关键设计决策

### 1. 为什么需要 "表配置" 中间层

`RFC_READ_TABLE` 是通用函数，不像 `ZCWPZ_IF_RFC` 那样写死了字段和逻辑。需要一个配置层来告诉系统：
- 读哪个 SAP 表
- 读哪些字段
- WHERE 条件怎么写
- 写入哪个 SQL Server 表
- 用什么唯一键做 UPSERT

### 2. 512 字节行宽的处理

SAP `RFC_READ_TABLE` 限制每行返回数据总宽度 ≤ 512 字节。

**实际触发阈值**：WA 缓冲区名义上限 512 字节，但实际约 480 字节处就开始触发 `DATA_BUFFER_EXCEEDED`。

**应对策略**：
- `call_sap_read_table_smart()` 先通过 `get_sap_table_fields()` 获取每个字段的 SAP 实际长度，计算总 WA 宽度
- 若总宽度 > 480 字节，按字段长度拆分为多个 chunk（每个 ≤ 480 字节）
- WHERE 子句引用的字段**在每个 chunk 中都要包含**，避免 `SAPSQL_INVALID_FIELDNAME`
- 每个 chunk 独立调用 RFC，结果按行索引合并（`data[j].update(row)`）
- 若单字段仍超 480 字节，回退到 `_call_sap_read_table_inner()` 的递归对半拆分
- 表配置中的 fields 建议不超过 20-25 个字段，过多字段会触发分块

### 3. OPTIONS 72 字符限制

后端自动拆分 WHERE 子句，确保每条 TEXT ≤ 72 字符。

### 4. 目标表自动建表

同步前检查 SQL Server 中目标表是否存在：
- 不存在 → 根据 SAP FIELDS 返回的元数据（TYPE, LENGTH）自动 CREATE TABLE
- 存在 → 检查字段是否匹配，不匹配则警告

### 5. 与 SAPSyncWeb 共存

- 不同端口（8001 vs 8000）
- 不同目录
- 共用同一套 SAP NW RFC SDK
- 可同时运行

---

## 数据清洗规则

与 SAPSyncWeb 类似，但增加 SAP 类型转换：

| SAP 类型 | Python 处理 | SQL Server 类型 |
|----------|-------------|-----------------|
| CHAR / NUMC / C / N | `str.strip()` | NVARCHAR(n) |
| DATS / D (YYYYMMDD) | `str → YYYY-MM-DD` | DATE |
| TIMS / T (HHMMSS) | `str → HH:MM:SS` | TIME |
| DEC / CURR / QUAN / P | 去前导零，保留符号 | DECIMAL(18,2) |
| INT4 / I | `int()` | INT |
| FLTP / F | `float()` | FLOAT |
| RAW / X | `bytes.hex()` | NVARCHAR(max) / VARBINARY |
| LANG | `str.strip()` | NVARCHAR(2) |
| CLNT | `str.strip()` | NVARCHAR(3) |

```python
# SAP 类型 → SQL 类型映射（含数据元素类型 + ABAP Dictionary 内部类型）
SAP_TYPE_TO_SQL = {
    # 数据元素类型名
    "CHAR": "NVARCHAR({length})",
    "NUMC": "NVARCHAR({length})",
    "DATS": "DATE",
    "TIMS": "TIME",
    "DEC": "DECIMAL(18,2)",
    "CURR": "DECIMAL(18,2)",
    "QUAN": "DECIMAL(18,2)",
    "INT4": "INT",
    "INT2": "SMALLINT",
    "INT1": "TINYINT",
    "FLTP": "FLOAT",
    "RAW": "NVARCHAR(max)",
    "LANG": "NVARCHAR(2)",
    "CLNT": "NVARCHAR(3)",
    "UNIT": "NVARCHAR(3)",
    "CUKY": "NVARCHAR(5)",
    # ABAP Dictionary 内部类型（RFC_READ_TABLE FIELDS 输出使用）
    "C": "NVARCHAR({length})",   # Character
    "N": "NVARCHAR({length})",   # Numeric text
    "D": "DATE",                 # Date
    "I": "INT",                  # Integer
    "P": "DECIMAL(18,2)",        # Packed decimal
    "F": "FLOAT",                # Float
    "T": "TIME",                 # Time
    "X": "VARBINARY({length})",  # Binary
}
```

---

## 错误处理

### SAP 连接失败
- **重试机制**：3 次重试，间隔 10s → 20s → 30s
- **单次超时**：60s（pyrfc 默认）
- **失败记录**：写入 `sync_logs.json`，包含 client_id、错误信息、时间戳

### SQL Server 写入失败
- **批量写入**：每批 500 条，失败则回滚该批次，不影响已提交批次
- **失败记录**：写入 `sync_logs.json`，包含失败行的 key_fields 值
- **MERGE 失败**：打印错误，继续处理下一条（不应整体中止同步）

### RFC_READ_TABLE 返回空 WA
- **原因排查**：OPTIONS 条件过严 / SAP 权限不足 / 表为空
- **处理**：记录到日志，前端显示 "SAP 返回 0 条数据"，不报异常

### 数据截断（512 字节限制）
- **检测**：每行 WA 实际宽度超过 512 字节时 SAP 截断，不报错
- **应对**：前端显示警告「检测到宽字段，建议减少字段数量」
- **日志**：记录触发截断的字段组合（字段数 × 平均长度）

### 后台上传任务异常
- 任务线程内所有异常捕获后写入 `upload_tasks[task_id].error`
- 前端 poll 时返回 `status: error` + error 信息
- 任务不自动重试，由用户手动重试

---

## 安全注意事项

- **凭证存储**：`clients.json` 包含 SAP 密码/用户名，禁止提交到 Git（已加入 `.gitignore`）
- **生产建议**：将 SAP/DB 密码移至环境变量或密钥管理服务，不要明文写在 JSON 里
- **前端认证**：目前无内置认证，生产部署需自行加 Auth（Nginx 基础认证 / JWT 中间件）
- **SQL Injection**：API 参数化查询，但动态字段名（如 `SELECT @{field}`）需严格校验，只允许字母数字和下划线

---

## 前端状态管理

- **全局 state**：`window.state = { currentPage, selectedClient, selectedConfig, previewData, ... }`
- **API 调用**：`window.apiCall(method, url, body)` 封装 fetch，统一处理错误和401
- **页面切换**：`showPage(name)` 切换 div display，显隐对应面板（display:none / block）
- **进度轮询**：`pollProgress(taskId, interval=2000)` 定时 GET `/api/sync/upload/progress/{task_id}`
- **预览数据**：缓存在 `window.state.previewData`，上传时直接提交，不重新拉取

---

## 启动与重启

### 本机启动
```powershell
"C:\Users\sweri\AppData\Local\Programs\Python\Python311\python.exe" "C:\Users\sweri\.openclaw\workspace\SAPTableSync\main.py"
```

### 重启流程
```powershell
taskkill /F /FI "IMAGENAME eq python.exe" 2>$null
Start-Sleep -Seconds 3
Remove-Item "C:\Users\sweri\.openclaw\workspace\SAPTableSync\__pycache__" -Recurse -Force -EA SilentlyContinue
"C:\Users\sweri\AppData\Local\Programs\Python\Python311\python.exe" "C:\Users\sweri\.openclaw\workspace\SAPTableSync\main.py"
```

### 端口
- 本机：`http://localhost:8001`
- 与 SAPSyncWeb（8000）不冲突

---

## 实现计划

| Phase | 内容 | 验收标准 | 负责人 |
|-------|------|---------|--------|
| **P1** | 核心后端（sap_client.py + main.py 骨架） | `call_sap_read_table()` 成功返回数据；`conn.call('RFC_READ_TABLE')` 无异常；连接测试 API 返回 200 | — |
| **P2** | 表配置管理 CRUD | 表配置增删改查走通，JSON 持久化，重启后配置不丢失 | — |
| **P3** | 数据预览 & 同步 | 预览返回 ≤200 行，上传成功写入 SQL Server，进度弹窗实时更新 | — |
| **P4** | 数据查询 & 导出 | 查询返回结果，Excel 下载后能用 Excel 打开 | — |
| **P5** | 定时任务 & 监控 | APScheduler 定时触发，sync_logs.json 有记录，监控面板显示最近5条同步结果 | — |

### Phase 1：核心后端（sap_client.py → main.py 骨架）
1. `sap_client.py` — RFC_READ_TABLE 封装（build_options, call_sap_read_table, 分页，含异常处理）
2. `main.py` 骨架 — FastAPI app, 静态文件挂载, 配置加载
3. 客户端管理 API（从 SAPSyncWeb 移植）
4. 连接测试 API

### Phase 2：表配置管理
5. 表配置 CRUD API
6. 表配置管理前端页面
7. 表配置 JSON 存储

### Phase 3：数据预览 & 同步
8. 同步预览 API（调用 RFC_READ_TABLE + 解析 WA）
9. 同步上传 API（后台线程 + 进度）
10. 自动建表逻辑（目标表不存在时根据 SAP FIELDS 元数据 CREATE TABLE）
11. MERGE / REPLACE 写入逻辑（含批量提交和失败回滚）
12. 前端同步页面（表选择 → 参数 → 预览 → 上传进度弹窗）

### Phase 4：数据查询
13. 查询 API（动态字段，支持 LIKE / = / BETWEEN 等条件）
14. Excel 导出 API（openpyxl 流式生成，Content-Disposition 下载）
15. 前端查询页面（字段选择器 + 条件输入 + 结果分页）

### Phase 5：定时任务 & 监控
16. 定时任务 API + 前端（APScheduler cron 表达式，每天/每周/每月）
17. 临时任务 API + 前端（指定日期时间一次性执行）
18. 同步日志 & 监控面板（最近同步结果 + 错误汇总 + 执行时长）
19. 全局配置管理页面（SAP/DB 参数、默认 ROWCOUNT、日志保留天数）

---

*文档创建：2026-04-24 — 初始设计，基于 RFC_READ_TABLE 标准函数*
*文档更新：2026-04-24 — 补充错误处理、安全注意事项、前端状态管理、多公司代码交互、build_options 引号保护、MERGE SQL 完整示例、实现计划验收标准*
*文档更新：2026-04-29 — SQL Server TIME 类型字段检测修复（Error 241）、UI Logo 与中文标题更新*
*文档更新：2026-04-25 — 补充 DATA_BUFFER_EXCEEDED 解决方案（智能分块 + WHERE 字段注入）、WA 解析修复（maxsplit 保留尾部空字段）、ABAP Dictionary 内部类型映射（C/N/D/I/P/F/T/X）、DELETE-then-INSERT 机制（基于实际 SAP 数据值）、UI 简化（移除公司代码/日期输入框）、运算符空格规范化、多层字段去重保护*
*文档更新：2026-05-02 — 新增通用 RFC 函数接口平台：discover_rfc_interface()、call_rfc_generic()、/api/rfc/* 系列 API、page-rfc 前端页面*

---

## 2026-04-29 重要修复与改进

### 修复 1：SQL Server TIME 类型字段未检测导致 Error 241

**症状**：`('22007', '[Microsoft][ODBC SQL Server Driver][SQL Server]从字符串转换日期和/或时间时，转换失败。 (241)')` — 数据上传时 INSERT 报错

**根因**：
- `ZPLMPMTAB` 表含 SAP TIMS 类型字段 `LASTT`（HHMMSS 格式）
- `LASTT` 字段值为 `'125932'`
- `_detect_date_columns()` 的 `date_time_types` 集合**缺少 `'time'`**，导致 SQL Server 的 `TIME` 类型列未被识别
- `_convert_row_dates()` 只处理了 DATE 列的 YYYYMMDD→YYYY-MM-DD 转换，**未处理 TIME 列的 HHMMSS→HH:MM:SS 转换**
- 结果：`'125932'`（字符串）直接写入 SQL Server TIME 列，触发 241 错误

**影响范围**：所有含 TIMS 类型字段的表（ZPLMPMTAB、ZDZP_JSB 等）

**解决方案**：

1. `db_client.py` `_detect_date_columns()` 补全 `date_time_types`：

```python
date_time_types = {
    'date', 'datetime', 'datetime2', 'smalldatetime',
    'datetimeoffset', 'timestamp', 'time'  # ← 新增 'time'
}
```

2. 新增 `_is_valid_sap_time()` 验证 HHMMSS 格式：

```python
def _is_valid_sap_time(self, s: str) -> bool:
    if not isinstance(s, str) or len(s) != 6 or not s.isdigit():
        return False
    try:
        h, m, sec = int(s[:2]), int(s[2:4]), int(s[4:6])
        return 0 <= h <= 23 and 0 <= m <= 59 and 0 <= sec <= 59
    except Exception:
        return False
```

3. `_convert_row_dates()` 增加 TIME 列转换逻辑：

```python
if field_upper in date_cols:
    if self._is_valid_sap_date(v_stripped):
        # DATE: YYYYMMDD → YYYY-MM-DD
        converted_val = f"{v_stripped[:4]}-{v_stripped[4:6]}-{v_stripped[6:8]}"
        converted.append(converted_val)
    elif self._is_valid_sap_time(v_stripped):
        # TIME: HHMMSS → HH:MM:SS  ← 新增分支
        converted_val = f"{v_stripped[:2]}:{v_stripped[2:4]}:{v_stripped[4:6]}"
        converted.append(converted_val)
    else:
        converted.append(v)  # 格式不符，保持原值
```

**验证**：修复后 ZPLMPMTAB 2628 行数据上传成功。

---

### 修复 2：UI Logo 与中文标题

**背景**：用户要求将侧边栏左上角 "SAPTableSync" 文字改为 "SAP表通用上传平台"，并显示 LOGO 图片

**变更文件**：

1. `static/index.html`：
   - 页面标题 `<title>` 从 `SAPTableSync - RFC_READ_TABLE 数据同步` 改为 `SAP表通用上传平台`
   - 侧边栏 logo 区从纯文字改为图片 + 中文标题：

```html
<!-- 旧 -->
<div class="logo">SAPTableSync<small>基于 RFC_READ_TABLE</small></div>

<!-- 新 -->
<div class="logo">
    <img src="/static/LOGO.png" alt="LOGO" style="width:180px;max-width:100%;margin-bottom:6px;">
    <div>SAP表通用上传平台</div>
</div>
```

2. `static/styles.css` `.sidebar .logo`：
   - `text-align: center` + `font-size: 16px` → `display: flex; flex-direction: column; align-items: center; font-size: 14px`
   - 配合 `width:180px; max-width:100%` 限制 LOGO 图片宽度不超出侧边栏

---

## 2026-04-25 重要修复与改进

### 修复 1：DATA_BUFFER_EXCEEDED（行宽超限）

**症状**：`DATA_BUFFER_EXCEEDED (rc=5)` — SAP 返回行宽超过 512 字节

**根因**：ZDZP_JSB 表 28 个字段，估算总宽度 ~979 字节，远超 SAP 512 字节限制

**解决方案**：新增 `call_sap_read_table_smart()` 函数，主动分块：

1. 先通过 `get_sap_table_fields()` 获取 SAP 字段的实际长度（CHAR 字段=字段长, DEC=13, INT=10 等）
2. 计算总 WA 宽度，若 > 480 则拆分为多个 chunk，每个 chunk ≤ 480 字节
3. WHERE 子句引用的字段（如 DZYEAR, DZMONTH）**必须出现在每个 chunk 的 FIELDS 列表中**，否则 SAP 报 `SAPSQL_INVALID_FIELDNAME (rc=3)`
4. 每个 chunk 调用一次 `call_sap_read_table`，结果按行索引合并（`data[j].update(row)`）
5. 合并后的 field 列表用 `list(dict.fromkeys(...))` 去重

```python
# 分块策略
chunks = []
current = list(where_fields)  # WHERE 字段在每个 chunk 中
current_w = sum(field_lengths.get(f, 20) + 1 for f in where_fields)
for f in fields:
    if f in set(where_fields):
        continue  # 已在 chunk 开头
    fw = field_lengths.get(f, 20) + 1
    if current and current_w + fw > 480:
        chunks.append(current)
        current = list(where_fields)
        current_w = sum(field_lengths.get(f, 20) + 1 for f in where_fields)
    current.append(f)
    current_w += fw
```

### 修复 2：SAPSQL_INVALID_FIELDNAME（字段名无效）

**症状**：`SAPSQL_INVALID_FIELDNAME (rc=3)` — "A dynamically specified column name is unknown"

**根因 1**：WHERE 子句中 `=` 运算符前后缺少空格，SAP Open SQL 解析器将 `DZYEAR='2026'` 整体解释为非法标识符

**根因 2**：字段分块后，WHERE 引用的字段未包含在某些 chunk 的 FIELDS 列表中

**解决方案**：

1. 在 `build_options_from_template()` 中增加**运算符规范化**，自动在 `=`, `<`, `>`, `>=`, `<=`, `<>` 等运算符前后添加空格：

```python
# 在字母数字后、运算符前加空格
where_str = re.sub(r'([A-Za-z0-9_])(>=|<=|<>|EQ|NE|LT|GT|LE|GE|=|<|>)', r'\1 \2', where_str)
# 在运算符后、字母数字前加空格
where_str = re.sub(r'(>=|<=|<>|EQ|NE|LT|GT|LE|GE|=|<|>)([\'A-Za-z0-9])', r'\1 \2', where_str)
# 清理多余空格
where_str = re.sub(r'  +', ' ', where_str)
```

效果：`DZYEAR='2026'` → `DZYEAR = '2026'` ✓（正则巧妙利用匹配位置，替换 `R=` → `R = `，字段名 `DZYEAR` 因 `R` 被放回而完整保留）

2. WHERE 字段在每个 chunk 中强制包含（见修复 1 第 3 点）

### 修复 3：INSERT 重复列名

**症状**：SQL Server 报错 "在 INSERT 的 SET 子句或列列表中多次指定了列名 DZYEAR/DZMONTH"

**根因**：字段分块后合并时，WHERE 字段（DZYEAR, DZMONTH）在每个 chunk 返回的 fields 列表中出现，`all_fields_res.extend(...)` 产生重复

**解决方案**：在 4 个层面添加去重保护：

| 位置 | 代码 |
|------|------|
| `call_sap_read_table_smart` 返回处 | `"fields": list(dict.fromkeys(all_fields_res))` |
| `_call_sap_read_table_inner` 合并处 | `"fields": list(dict.fromkeys(result_a["fields"] + result_b["fields"]))` |
| `main.py` `_run_upload_task` 写入前 | `all_fields = list(dict.fromkeys(...))` |
| `db_client.py` `merge_upsert` / `delete_and_insert` | `all_fields = list(dict.fromkeys(all_fields))` |

### 修复 4：WA 解析丢失尾部空字段

**症状**：日志大量 `WA value count mismatch: got 3, expected 4`，尾部分块字段全部为空时解析丢失

**根因**：旧代码 `wa.strip().rstrip(delimiter).split(delimiter)` —— `strip()` 会删除所有尾部空白（包括空字段的填充空格），导致拆分出的值少于预期

**示例**：WA = `2026|04|                                                        `（两个空字段的填充空格连在一起）
- 旧方式：`strip()` → `2026|04` → split → `['2026', '04']`（2个值，预期4个）
- 新方式：`split('|', maxsplit=3)` → `['2026', '04', '                                                        ']` → strip 每项 → `['2026', '04', '']` → 补空 → `['2026', '04', '', '']` ✓

**解决方案**：

```python
n = len(output_fields)
raw_values = wa.split(delimiter, maxsplit=n - 1) if n > 1 else [wa]
values = [v.strip() for v in raw_values]
while len(values) < n:
    values.append("")  # 补齐尾部空字段
```

### 修复 5：ABAP Dictionary 内部类型映射

**症状**：建表时所有字段都映射为 `NVARCHAR`（包括日期、整数、金额等）

**根因**：`SAP_TYPE_TO_SQL` 映射表只包含数据元素类型名（CHAR, NUMC, DATS 等），但 `RFC_READ_TABLE` 的 `FIELDS` 输出返回的是 **ABAP Dictionary 内部类型码**（C, N, D, I, P, F, T）

**解决方案**：补充 ABAP Dictionary 内部类型映射：

```python
SAP_TYPE_TO_SQL = {
    # 数据元素类型名（保留）
    "CHAR": "NVARCHAR({length})", "NUMC": "NVARCHAR({length})",
    "DATS": "DATE", "TIMS": "TIME", "DEC": "DECIMAL(18,2)", ...
    # ABAP Dictionary 内部类型（新增）
    "C": "NVARCHAR({length})",   # Character → NVARCHAR
    "N": "NVARCHAR({length})",   # Numeric text → NVARCHAR
    "D": "DATE",                 # Date → DATE
    "I": "INT",                  # Integer → INT
    "P": "DECIMAL(18,2)",        # Packed decimal → DECIMAL
    "F": "FLOAT",                # Float → FLOAT
    "T": "TIME",                 # Time → TIME
    "X": "VARBINARY({length})",  # Binary → VARBINARY
}
```

建表结果对比：

| 字段 | 旧类型 | 新类型 |
|------|--------|--------|
| JHFXYY (C, 100) | NVARCHAR(50) ← 默认值错误 | NVARCHAR(100) ✓ |
| DANJIA (P, 11) | NVARCHAR(11) | DECIMAL(18,2) ✓ |
| DZSC (I, 10) | NVARCHAR(10) | INT ✓ |
| ERSDA (D, 8) | NVARCHAR(8) | DATE ✓ |

### 修复 6：REPLACE 模式 DELETE 不生效

**症状**：同一配置多次上传后，数据库中行数不断累加（被重复插入）

**根因 1**：DELETE SQL 拼接有两个问题：
1. OPTIONS 中每条 TEXT 自带 AND/OR 前缀，直接 `" AND ".join(...)` 会产生 `AND AND` 的双重关键字
2. WHERE 模板中 `{2026}`、`{4}` 在 SQL Server 中是字面量 `'{2026}'`、`'{4}'`，不会匹配实际值 `'2026'`、`'04'`（缺少前导零）

**解决方案**：改为从 SAP 返回的**实际数据值**构建 DELETE WHERE：

```python
# 提取 WHERE 子句引用的字段名
where_text = " ".join(o.get("TEXT", "") for o in options)
where_field_names = list(dict.fromkeys(m for m in raw_matches if m not in SQL_KW))

# 从实际 SAP 数据中取去重值，构建精确 DELETE 条件
for wf in where_field_names:
    distinct_vals = list(dict.fromkeys(row.get(wf) for row in result["data"]))
    if len(distinct_vals) <= 10:
        delete_parts.append(f"[{wf}] IN ({', '.join(f"'{v}'" for v in distinct_vals)})")
    else:
        delete_parts.append(f"[{wf}] >= '{min(distinct_vals)}' AND [{wf}] <= '{max(distinct_vals)}'")
delete_where = " AND ".join(delete_parts)
# 结果：DELETE FROM [SAP_ZDZP_JSB] WHERE [DZYEAR] IN ('2026') AND [DZMONTH] IN ('04')
```

同时将 `delete_and_insert()` 参数从 `where_conditions: List[Dict]` 简化为 `delete_where: str`。

### 修复 7：UI 简化

**背景**：`RFC_READ_TABLE` 函数不需要 公司代码/开始日期/结束日期 作为独立参数——这些条件已通过 `where_template` 自由定义

**变更**：
- 数据同步页面：移除 公司代码、开始日期、结束日期 三个输入框
- 定时任务页面：移除 公司代码、日期偏移 字段
- 临时任务表单：移除 公司代码、开始/结束日期 字段

### `_run_upload_task` 最终流程

```
 5%  → 初始化任务状态（upload_tasks dict）
 5%  → 连接 SAP（_create_sap_connection_with_retry, 3 次重试）
       ↓ 失败 → 终止
15%  → 构建 WHERE OPTIONS（build_options_from_template）
       调用 call_sap_read_table_all（每批 5000 行，首次用 smart_split）
       ↓ 失败 → 终止
40%  → 关闭 SAP 连接
       从实际 SAP 数据值构建 DELETE WHERE 条件
       ↓
45%  → 连接 SQL Server
       ↓ 失败 → 终止
50%  → 检查目标表是否存在
53%      不存在 → 重连 SAP → get_sap_table_fields(元数据)
          → create_table_from_sap_fields(按 SAP 类型/长度建表)
          ↓ 失败 → 终止
55%  → 写入数据：
       MERGE 模式 → merge_upsert(按 key_fields)
       REPLACE 模式 → DELETE FROM [目标表] WHERE <delete_where>
                     → INSERT INTO [目标表] (逐行参数化)
       ↓ 失败 → 终止
100% → 记录同步日志（sync_logs.json）
```

---

## 2026-05-02 通用 RFC 函数接口平台

### 概述

基于 SAPTableSync 现有架构，扩展为**通用 RFC 函数调用平台**，支持用户自定义输入任意 RFC 函数及其参数，获取 SAP 返回数据表并上传到数据库。

与现有「数据同步」的区别：

| 维度 | 数据同步 (RFC_READ_TABLE) | 通用 RFC |
|------|--------------------------|----------|
| 函数 | 固定 `RFC_READ_TABLE` | **任意 RFC 函数** |
| 参数 | 固定的 FIELDS/OPTIONS/ROWCOUNT | **动态参数**（IMPORT/TABLES/STRUCT） |
| 返回 | 固定 DATA + FIELDS 表 | **任意输出结构**（TABLE/EXPORT） |
| 表配置 | 预先配置表+字段+WHERE | **运行时指定** |

---

### 页面入口

侧边栏新增「**通用RFC**」Tab，页面流程：

```
① 选择客户端 → 输入RFC函数名 → 查询接口
    ↓
② 查看接口定义（IMPORT/TABLES/EXPORT 参数列表）
    ↓
③ 填写参数（动态表单） → 执行调用
    ↓
④ 预览返回数据 → 选择目标表 → 上传数据库
```

---

### 新增 API

| 方法 | 路径 | 说明 |
|------|------|------|
| `POST` | `/api/rfc/discover` | 获取 RFC 函数接口元数据（IMPORT/TABLES/EXPORT 参数定义） |
| `POST` | `/api/rfc/call` | 执行 RFC 调用（预览，最多 200 行/表） |
| `POST` | `/api/rfc/upload` | 后台执行 RFC + 上传到 SQL Server |
| `GET` | `/api/rfc/upload/progress/{task_id}` | 轮询上传进度 |
| `GET` | `/api/rfc/history` | RFC 调用历史记录 |

---

### 核心函数（sap_client.py）

#### discover_rfc_interface(conn, rfc_name)

调用 `RFC_GET_FUNCTION_INTERFACE` 获取函数接口元数据：

```python
def discover_rfc_interface(conn, rfc_name: str) -> Dict[str, Any]:
    result = conn.call("RFC_GET_FUNCTION_INTERFACE", FUNCTIONNAME=rfc_name)
    # 解析 PARAMETER + FIELDS 子结构
    # 按 PARAMCLAS 分类：X=IMPORT, E=EXPORT, T=TABLES
    return {
        "success": True,
        "name": rfc_name,
        "import": [{"name": "...", "type": "CHAR", "length": "30", "optional": False, "default": ""}],
        "export": [{"name": "...", "type": "CHAR", "length": "30"}],
        "tables": [{"name": "...", "type": "TABLE", "fields": [{"name": "...", "type": "CHAR", "length": "10"}]}],
    }
```

#### call_rfc_generic(conn, rfc_name, import_params, tables_params)

通用 RFC 调用，参数和返回结构完全动态：

```python
r = call_rfc_generic(
    conn,
    rfc_name="BAPI_SALESORDER_GETLIST",
    import_params={"SALESORGANIZATION": "1000", "DISTR_CHAN": "10"},
    tables_params={"SALES_ORDERS": [{"CUSTOMER_NUMBER": "0000001000"}]}
)
# 返回标准化格式：
# {
#   "success": True,
#   "exports": {"RETURN": [...]},        # 导出参数
#   "tables": {
#       "SALES_ORDERS": {"fields": [...], "rows": [...]},
#       "RETURN": {"fields": [...], "rows": [...]}
#   }
# }
```

**注意**：如果 SAP 系统不允许 `RFC_GET_FUNCTION_INTERFACE`，discover 会失败。此时前端可降级为手动输入参数结构（后续扩展）。

---

### 后台上传流程（_run_rfc_upload_task）

```
 5%  → 连接 SAP
15%  → call_rfc_generic() 执行 RFC
      ↓ 失败 → 终止
30%  → 解析返回 tables，取第一个非空表作为数据源
      ↓ 无数据 → 终止
40%  → 连接 SQL Server
50%  → 目标表不存在 → 从返回字段推断类型建表
      ↓
70%  → 写入数据（MERGE 或 REPLACE 模式）
100% → 记录 RFC 调用历史（rfc_history.json）
```

---

### 字段类型推断（自动建表）

当目标表不存在时，从 RFC 返回的实际数据值推断 SQL 类型：

| Python 类型 | SAP 推断类型 | SQL Server |
|-------------|-------------|------------|
| `int` | INT | INT |
| `float` | DEC | DECIMAL(18,2) |
| `str` | CHAR | NVARCHAR(255) |

---

### 新增文件

| 文件 | 说明 |
|------|------|
| `rfc_history.json` | RFC 调用历史记录存储 |
| `rfc_mappings.json` | RFC→表映射配置（预留 Phase 4） |

---

### 前端新增页面（static/index.html — page-rfc）

```html
<!-- 通用RFC Tab -->
<div id="page-rfc" class="page">
  <!-- RFC 函数发现 -->
  <div class="card" id="rfc-interface-card" style="display:none;">
    <!-- IMPORT 参数 → 文本框 -->
    <!-- TABLES 参数 → 可编辑表格（点击表头添加行） -->
  </div>

  <!-- 调用结果 -->
  <div class="card" id="rfc-result-card" style="display:none;">
    <!-- 第一个非空 TABLE 的前 200 行预览 -->
  </div>

  <!-- 上传配置 -->
  <div class="card" id="rfc-upload-card" style="display:none;">
    <!-- 目标表名 / 同步模式 / 唯一键选择 -->
  </div>
</div>
```

**关键交互**：
- 点击表头 `+` 按钮添加 TABLES 参数行（`addRfcTableRow()`）
- 执行调用后自动显示上传配置，并从第一个返回表名字生成建议目标表名 `SAP_<TABLE_NAME>`
- 唯一键字段通过复选框选择（M собойGE 模式必填）

---

### 与现有模块的复用关系

| 已有组件 | 复用方式 |
|---------|---------|
| `db_client.merge_upsert()` | 直接复用 |
| `db_client.delete_and_insert()` | 直接复用 |
| `db_client.create_table_from_sap_fields()` | 直接复用（字段类型推断建表） |
| `DatabaseClient` | 直接复用 |
| 进度弹窗 Modal | 复用同一 `progress-modal`，通过不同 title 区分 |
| 客户端选择 | 复用 `loadClients()` 逻辑 |

---

### Phase 4 已实现：RFC 配置管理

**功能概述**：将"通用RFC"改造为配置驱动的管理模式，支持保存/编辑/删除 RFC 调用配置。

**核心功能**：
1. **配置列表** — 显示所有已保存的 RFC 配置，支持搜索
2. **配置管理** — 新建/编辑/删除配置
3. **接口发现** — 点击"发现接口"自动获取 RFC 函数参数定义
4. **参数配置** — 支持导入参数默认值、表格参数多行配置
5. **执行调用** — 选择配置后可覆盖参数值，执行 RFC 调用
6. **数据库上传** — 调用结果可一键上传到 SQL Server

**RFC 配置数据结构** (`rfc_configs.json`)：
```json
{
  "id": "uuid",
  "name": "配置名称",
  "rfc_name": "BAPI_SALESORDER_GETLIST",
  "client_id": "uuid-client",
  "import_params": {"PARAM1": "value1"},
  "tables_params": {"TABLE1": [{"FIELD1": "val1"}]},
  "target_table": "SAP_SALES_ORDERS",
  "key_fields": ["VBELN"],
  "sync_mode": "merge",
  "enabled": true,
  "description": "",
  "created_at": "2026-05-04",
  "updated_at": "2026-05-04"
}
```

**新增 API**：
| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/rfc/configs` | 获取所有 RFC 配置 |
| POST | `/api/rfc/configs` | 新建 RFC 配置 |
| PUT | `/api/rfc/configs/{id}` | 更新 RFC 配置 |
| DELETE | `/api/rfc/configs/{id}` | 删除 RFC 配置 |
| POST | `/api/rfc/configs/{id}/execute` | 执行已保存的配置 |

---

### 后续扩展

1. **手动参数输入**：`RFC_GET_FUNCTION_INTERFACE` 权限受限时，允许用户手动填写接口定义
2. **多表选择上传**：RFC 返回多个表时，允许用户选择要上传的表
3. **EXPORT 参数展示**：将 RFC 的 EXPORT 参数（返回值）也展示给用户

---

## 2026-05-05 重要修复与经验总结

### 修复 1：SQL Server 字符串截断（Error 8152/3621）— RFC 上传

**症状**：`('22001', '[Microsoft][ODBC SQL Server Driver][SQL Server]将截断字符串或二进制数据。 (8152)')` — 自动创建的表列宽不足，INSERT 时数据被截断

**根因**：
- 自动建表时字段宽度从**第一行采样数据**推断（`all_rows[0]`），而非全表扫描
- 预览数据被 cap at 200 行，第一行某些字段可能很短（如空字符串），导致 NVARCHAR 宽度推断过小（如 MAKTX 推断为 nvarchar(15) 而非正确的 40）
- `_run_upload_task`（表配置管理）使用 `get_sap_table_fields()` 从 SAP 元数据获取真实字段长度，不存在此问题
- `_run_rfc_upload_task`（通用 RFC）只能从 RFC 返回的**实际数据值**推断类型，无 SAP 元数据接口

**解决方案** (`main.py` `_run_rfc_upload_task`)：

1. **全表扫描计算最大长度**：在回退到采样推断之前，扫描**全部 718 行**计算每个字段的实际最大长度
2. **去掉 255 上限**：旧代码 `min(len(s), 255)` 导致所有字符串被强制 cap at 255；新代码使用 `min(max(actual_len, 1), 4000)`
3. **优先使用 RFC 接口元数据**：通过 `discover_rfc_interface()` 获取 SAP TABLES 参数的 TYPE/INTLENGTH（`ZMMR045_RFC` 的 `SHOWLIST2` 接口返回 TYPE=U 无子字段，该路径不适用）
4. **备选 get_sap_table_fields()**：对 RFC 函数本身调用 NO_DATA 模式获取字段元数据（`ZMMR045_RFC` 返回 TABLE_NOT_AVAILABLE，路径不适用）

```python
# 扫描全部行计算最大长度
max_lens = {f: 0 for f in all_fields}
for row in all_rows:
    for f in all_fields:
        v = row.get(f)
        if isinstance(v, str):
            max_lens[f] = max(max_lens[f], len(v))

# 用 max(sample_len, computed_max_len) 确定列宽
slen = str(min(max(max(len(s), max_lens.get(fname, 0)), 1), 4000))
```

**验证结果**：扫描 718 行全量数据后，MAKTX=nvarchar(40)、SHUL=nvarchar(9)、PSP=nvarchar(15) 等，INSERT 成功。

### 修复 2：前端状态混乱导致字段/表格不匹配

**症状**：`No fields available to create table` — 上传时 `all_fields` 为空，但 RFC 明明返回了 718 行数据

**根因**：前端 `_rfcResult` 缓存了上一次 execute 返回的数据，包含**上一次执行时选中的表格的字段**。用户切换下拉框选择不同表格（IT_DATA → SHOWLIST2）时，`selected_table` 在后端被更新，但：

1. `execute_rfc_config` API 接收 `result_table` 参数，但后端收到的是**空值**（前端 execute 调用时未传 `result_table`，导致后端默认选 `available_tables[0]`，即 IT_DATA）
2. 后续 `switchRfcResultTable()` 只更新了 UI 和 `window._rfcResult.selected_table`，但 `_rfcResult.tables` 里 IT_DATA 和 SHOWLIST2 的字段数据都存在
3. `startRfcUpload()` 从 `_rfcResult.tables[selectedTable]` 取字段，`selectedTable` 由下拉框 DOM 决定，与 `_rfcResult` 缓存状态可能不同步

**根本问题**：两处状态管理：
- `window._rfcResult` — 缓存 execute 返回的所有表格数据
- `window._rfcUploadState` — 重写后新增的统一状态对象（`selectedTable` + `tableData`）

前端流程：
```
executeRfcConfig() → POST /api/rfc/configs/{id}/execute?result_table=当前下拉框
  ↓
后端返回：tables={IT_DATA, RETURN, SHOWLIST1, SHOWLIST2}, selected_table=用户选择的表
  ↓
window._rfcUploadState = { tables, selectedTable, tableData, ... }
  ↓
switchRfcResultTable() → 更新 _rfcUploadState.selectedTable + tableData（仅状态变更，不重新请求）
  ↓
startRfcUpload() → 从 _rfcUploadState.selectedTable + tableData 取字段，selected_fields=[]（后端取全部字段）
```

### 修复 3：Python `__pycache__` 缓存导致代码更新不生效

**症状**：修改了 `main.py`，但服务器运行的仍是旧代码（端口被占用，新进程启动失败）

**根因**：Windows 上 `taskkill` 后端口可能处于 TIME_WAIT 状态（几秒后才释放）。`taskkill` 杀掉的可能是另一个进程，而非实际的 FastAPI 服务器。导致开发者以为服务器已重启，实际上旧服务器仍在运行。

**排查方法**：
```powershell
# 查看端口 8001 被哪个 PID 占用
netstat -ano | findstr :8001 | findstr LISTENING

# 查看该 PID 对应的命令行
wmic process where processid=<PID> get commandline
```

**教训**：每次重启服务器必须确认 PID 变化，且清除 `__pycache__` 目录。保险做法是写一个启动脚本，同时完成杀进程、清除缓存、启动服务三个步骤。

### 当前已知限制

1. **`discover_rfc_interface` 对 ZMMR045_RFC 不返回子字段**：`RFC_GET_FUNCTION_INTERFACE` 返回 `SHOWLIST2` 的 TYPE=U，但 `fields=[]`（无子字段定义）。这可能是因为该 RFC 的接口定义使用了自定义结构，而非标准 TABLE 参数。**建议**：如果 `discover_rfc_interface` 返回空 `fields`，直接回退到数据扫描推断。

2. **`get_sap_table_fields` 对 RFC 函数名不适用**：`get_sap_table_fields(conn, rfc_name)` 调用 `RFC_READ_TABLE` 查询 `rfc_name` 作为表名，会报 `TABLE_NOT_AVAILABLE`。只能用它来查**实际 SAP 数据库表**的字段元数据，不能查 RFC 函数返回的内部表。

3. **预览 200 行 vs 全量数据**：execute API 返回预览数据（cap at 200 rows），但 upload 时 `_run_rfc_upload_task` 会用**同样参数**再次调用 RFC 获取全量数据（通过 `call_rfc_generic`），两次调用结果行数可能不同（41868 vs 718）。

### 重启服务器的标准流程

```powershell
# 1. 杀掉所有 main.py 进程
taskkill /F /FI "IMAGENAME eq python.exe"

# 2. 等待端口释放
Start-Sleep -Seconds 5

# 3. 清除 Python 缓存
Remove-Item "C:\Users\sweri\.openclaw\workspace\SAPTableSync\__pycache__" -Recurse -Force

# 4. 启动服务器（用完整绝对路径）
C:\Users\sweri\AppData\Local\Programs\Python\Python311\python.exe C:\Users\sweri\.openclaw\workspace\SAPTableSync\main.py
```

### 调试技巧

1. **写调试日志到临时文件**（当日志无法实时查看时）：
```python
import pathlib
debug_file = pathlib.Path(r'C:\Users\sweri\AppData\Local\Temp\rfc_upload_req.txt')
debug_file.write_text(f"result_table={result_table}\nselected_fields={selected_fields}\n", encoding='utf-8')
```

2. **直接用 Python 测试完整上传流程**（绕过前端状态问题）：
```python
# 测试 upload API
import requests
resp = requests.post('http://localhost:8001/api/rfc/upload', json={
    'rfc_name': 'ZMMR045_RFC',
    'client_id': '<client_id>',
    'import_params': {'P_MARK': '2', 'P_RIQI': '20260430', 'P_WERKS': '4000'},
    'tables_params': {},
    'target_table': 'SAP_TEST_FRESH',
    'selected_fields': [],
    'result_table': 'SHOWLIST2',
    'key_fields': [],
    'sync_mode': 'replace'
})
print(resp.json())
```

---

*文档更新：2026-05-05 — RFC 上传 SQL Server 截断修复（扫描全部行计算字段宽度）、前端状态管理重构（_rfcUploadState 统一状态）、Python 缓存与进程管理经验*

---

## 2026-05-07 修复与遗留问题

### 修复 1：通用RFC页面不显示（白屏）

**症状**：点击侧边栏「通用RFC」导航链接，页面区域空白

**根因**：
- `<div id="page-rfc" class="page">` 的 HTML 块被嵌套在 `<div id="page-monitor" class="page">` 内部
- 当 `page-monitor` 隐藏（`display: none`）时，其子元素 `page-rfc` 即使被 `showPage()` 添加了 `active` 类也无法显示
- 这是之前的子 agent 在合并代码时把 rfc 的 HTML 块放在了 monitor 页面内部

**解决方案**：将 `page-rfc` 的完整 HTML 块从 `page-monitor` 内部移出，放到 `page-monitor` 之后，成为所有 `page-*` 容器的同级元素

**修改文件**：`static/index.html`

**验证**：经用户确认，页面有加载了

### 修复 2：通用RFC页面样式混乱

**症状**：页面加载后标签显示错乱，按钮消失不见

**根因**：旧版 `page-rfc` 使用大量内联样式（`style="..."`），与其他页面的 `.card` + `.form-row` 标准 CSS 样式不统一

**解决方案**：全面重写 page-rfc 的 HTML 结构，参照 `page-query`（数据查询页）的标准布局规范，改为 3 个 `.card` 区块：
1. **RFC 配置** — 搜索框 + 新建按钮 + 配置列表表格
2. **执行 RFC** — 选择配置后展开参数输入和"执行"按钮
3. **RFC 结果** — 执行后显示，含上传到 SAP 的表单

- 所有按钮类名改为标准类（`btn-primary`、`btn-success`）
- 输入控件统一使用 `.form-row` 布局
- 保留所有与 `app.js` 交互用的 DOM id

**修改文件**：`static/index.html`

**验证**：经用户确认样式正常

### 遗留问题 1：RFC 上传行数不一致（待明天排查）

**症状**：
- 执行 RFC 时确认对话框显示："确认上传到 [SAP_MB52]？约 **4382** 条"
- 上传进度完成后显示："上传完成，**682** 行"
- 预期上传 4382 行，实际只上传了 682 行

**初步分析**：

后端 `_run_rfc_upload_task` 在 upload 阶段**重新调用了一次 RFC**（并非复用预览数据）：

```python
r = call_rfc_generic(conn, rfc_name, import_params, tables_params)
```

两端计数来自不同调用：
- **4382** ← 来自 `execute_rfc_config` 的 `table.total = len(t.get("rows", []))`（第一次 RFC 调用）
- **682** ← 来自 `_run_rfc_upload_task` 中 `write_result.get("inserted", 0)`（第二次 RFC 调用 + 数据库写入）

**可能原因（待验证）**：
1. **RFC 有状态性**（最可能）：`ZMMR045_RFC`（或同类 RFC）具备内部状态，第二次调用时参数相同但只返回部分数据。可能测试数据源（Client 218/220）中存在其他条件导致行数不同
2. **数据库写入部分失败**：`merge_upsert()` 的 `total_inserted += len(batch)` 只在批次成功时累加，如果部分批次失败但只返回了已成功计数，可能被忽略
3. **SAP 会话限制**：同一个连接两次调用 RFC 可能导致结果不一致

**明天排查计划**：
1. 查看终端中 `main.py` 的日志输出，确认第二次 call_rfc_generic 返回的行数到底是 4382 还是 682
2. 如果第二次也是 4382 但只写了 682 → 检查 `merge_upsert` 或 `delete_and_insert` 的批次处理
3. 如果第二次就是 682 → 确认 RFC 是否每次调用结果不同（SAP 侧问题），考虑是否缓存第一次调用数据直接上传而非重新请求

**关键代码块**：
- `main.py` `_run_rfc_upload_task()`（第1562行起）
- 前端 `startRfcUpload()` 中 `selected_fields: []` 传空数组
- `db_client.py` `merge_upsert()`（第123行起）



---

*文档更新：2026-05-07 — 通用RFC页面白屏修复（page-rfc HTML 移出 page-monitor）、页面样式统一重构、RFC 上传行数不一致遗留问题*

---

## 2026-05-10 重要修复与经验总结

### 修复 1：RFC 上传行数不一致（最终修复）

**症状**：
- 执行 RFC 时确认对话框显示：约 **4382** 条（例如 P_WERKS=6000, SHOWLIST2 表）
- 上传进度完成后显示：只有 **685** 行（和 P_WERKS=4000 时一样）
- 每次上传都是第一次执行的数据量，换参数执行后上传仍用旧数据

**根因**：

前后端经历了三轮修复才能解决此问题：

**第一轮（内存缓存，失败）**：在 `execute_rfc_config` 中保存完整 RFC 结果到内存缓存 `_rfc_execute_cache`，上传时复用。问题是缓存 key 使用 `execute_task_id`，前端可能在切换表格后丢失此 ID，导致缓存命中失败。

**第二轮（config_id 作 key，失败）**：改用 `config_id` 作为缓存 key，每次执行覆盖。问题是上传时无法精确匹配——`rfc_name + client_id` 相同但 `import_params` 不同时（如 P_WERKS=4000 vs 6000），缓存命中旧数据。

**第三轮（文件存储 + UUID token，成功）**：
- Execute 时将完整 RFC 返回数据写入文件 `rfc_execute_cache/{uuid}.json`
- 返回唯一的 `data_token` 给前端
- 上传时前端传回 `data_token`，后端直接读文件，无需任何匹配逻辑
- 上传完成后自动清理缓存文件
- **关键设计原则**：缓存匹配不应依赖隐式字段（config_id、rfc_name），而应使用显式的唯一 token

**修改文件**：
- `main.py`: 用 `_rfc_execute_data_dir` 文件目录替换 `_rfc_execute_cache` 内存字典；`execute_rfc_config` 返回 `data_token`；`rfc_upload` 用 `data_token` 读取文件
- `app.js`: 在 `_rfcUploadState` 中保存 `data_token`，上传时传递

**教训**：
1. 缓存匹配不应该依赖业务字段（rfc_name + client_id），应该用唯一 token
2. 文件存储比内存缓存在诊断时更友好——可以直接检查 JSON 内容
3. 同一个 SAP RFC 函数在不同参数下返回不同数据量是正常的，不应该假设两次调用结果相同

### 修复 2：SQL Server 字符串截断（Error 8152/3621）— 表已存在场景

**症状**：`('22001', '[Microsoft][ODBC SQL Server Driver][SQL Server]将截断字符串或二进制数据。 (8152)')`

**根因**：
- 2026-05-05 的修复（PROJECT.md 1392行）只解决了**新建表时**全表扫描确定列宽
- 没有处理**表已存在但列宽不足**的场景——例如上次上传建表时只扫描到 50 字符，本次数据有 80 字符

**解决方案** (`db_client.py`)：
新增 `ensure_column_widths()` 方法，在写入数据前自动检查并扩展列宽：

```python
def ensure_column_widths(self, table_name, required_fields, all_rows):
    # 1. 获取现有列的定义（INFORMATION_SCHEMA.COLUMNS）
    # 2. 扫描全部行计算每列所需的最大长度
    # 3. 如果 NVARCHAR 列宽不足，执行 ALTER TABLE ALTER COLUMN
```

在 `main.py` 的 `_run_rfc_upload_task` 中，表已存在分支调用此方法。

**修改文件**：
- `db_client.py`: 新增 `ensure_column_widths()` 方法
- `main.py`: 在 `_run_rfc_upload_task` 两个路径（缓存/直接调用）的表已存在分支调用

### 修复 3：前端按钮报错 "Cannot set properties of null"

**症状**：点击「执行RFC」时报错 `Cannot set properties of null (setting 'disabled')`

**根因**：`app.js` 中引用了 `btn-rfc-upload` 按钮，但新版 `index.html` 中上传按钮的 ID 已改为 `btn-rfc-start-upload`

**修改**：
- `app.js`: 将 `document.getElementById('btn-rfc-upload').disabled = false` 改为 `document.getElementById('btn-rfc-start-upload').disabled`
- 移除对旧 `btn-rfc-upload` 按钮的事件绑定

---

*文档更新：2026-05-10 — RFC 上传行数不一致最终修复（文件存储 + UUID token）、SQL Server 截断修复（表已存在场景自动 ALTER）、前端按钮 null 引用修复*
*文档更新：2026-05-18 — RFC 任务弹窗按钮定位修复、Excel 导出自定义目录、临时任务日期时间控件替换、编辑 RFC 配置表格参数 DOM API 重写*

---

## 2026-05-18 重要修复与功能增强

### 功能 1：RFC 任务弹窗按钮跑到窗体外面

**症状**：新建定时/临时任务弹窗中，「保存」和「取消」按钮出现在白色弹窗的右侧外面（用户截图确认按钮 x 坐标 663 超出弹窗边界 631）

**根因**：
- 任务编辑弹窗使用 CSS Grid 布局 `<div style="display:grid;grid-template-columns:100px 1fr;gap:6px;">`
- 每行参数用一个 wrapper div 包裹 label + input，隐藏行的 wrapper div 虽然 `display:none` 但其 Grid 占位仍然存在
- Grid 子元素的 `min-width` 默认值导致横向溢出

**解决方案**：
- **彻底放弃 CSS Grid**，改用 `<table>` 布局
- 每个参数行改为 `<tr>`，通过行 ID 控制 `display:none/''` 的切换
- 删除所有 wrapper div，消除 Grid 溢出来源
- 同时加 CSS 防护：`.modal-box { max-height: 85vh; overflow: auto; box-sizing: border-box; }` 和 `.modal-box > div { min-width: 0; }`

**教训**：弹窗内容优先用 `<table>` 或 block 布局，避免 CSS Grid 的 `min-width` 溢出问题。隐藏元素用 `display:none` 彻底移除布局占位。

**修改文件**：`static/index.html`、`static/styles.css`

---

### 功能 2：Excel 导出自定义目录

**需求**：RFC 定时/临时任务选择「导出Excel文件」时，增加文本框让用户自定义 Excel 文件的存放目录（留空使用默认 `rfc_exports/` 目录）

**改动范围**：

| 层 | 文件 | 改动 |
|----|------|------|
| 前端 HTML | `index.html` | 新增 `<tr id="rfc-task-export-dir-row">` 含 `<input id="rfc-task-export-dir">`，默认隐藏 |
| 前端 JS | `app.js` | `toggleRfcTaskFields()` 在 mode==='export' 时显示该行；`saveRfcTask()` 将 export_dir 纳入 API 负载 |
| 后端模型 | `main.py` | `RfcScheduledTaskCreate/Update`、`RfcOneTimeTaskCreate` 新增 `export_dir: Optional[str] = None` |
| 后端存储 | `main.py` | 创建任务时持久化 `export_dir`；定时任务从 task dict 读取传递；一次性任务通过 args 传递 |
| 后端执行 | `main.py` | `_execute_rfc_task()` 新增 `export_dir` 参数，若提供则 `Path(export_dir).mkdir(parents=True, exist_ok=True)` 并保存到该目录 |

**设计原则**：前端选择导出模式时才显示目录字段，避免与上传模式的「目标表」字段混淆。

---

### 功能 3：临时任务执行时间改为日期+时间控件

**需求**：新建临时任务时，执行时间从手动输入文本改为原生日期/时间选择器，避免格式错误（`YYYY-MM-DD HH:MM:SS` 容易打错）

**改动**：
- **HTML**：`<input type="text" id="rfc-task-datetime">` → `<input type="date" id="rfc-task-once-date">` + `<input type="time" id="rfc-task-once-time" value="02:00">`
- **JS**：`openRfcTaskModal()` 自动填入当天日期；`saveRfcTask()` 拼接 `date + ' ' + time + ':00'` 为后端所需格式
- **后端无需修改**：接收格式仍为 `"YYYY-MM-DD HH:MM:SS"`

---

### 修复 4：编辑 RFC 配置时表格参数输入框不出现（重大 Bug）

**症状**：
1. 编辑已有 RFC 配置时，导入参数和表格参数区域是空的
2. 即使手动点击「发现接口」，表格参数点「+ 添加」后没有输入框出现
3. 之前保存的表格参数值完全丢失（无法恢复）

**根因分析（三层问题）**：

**第一层：编辑时不自动发现接口**
- `openRfcConfigModal(id)` 只填充了基本字段（名称、RFC函数名等），但**清空了**导入/表格参数区域
- 没有自动调用「发现接口」来渲染参数输入控件
- 用户需要手动点击「发现接口」（但不知道需要这样做）

**第二层：已保存值丢失**
- 即使手动点「发现接口」成功，`renderRfcConfigParams()` 只渲染**空白**输入框（使用元数据的默认值）
- 之前保存的 `import_params` 和 `tables_params` 值没有恢复到输入框中

**第三层：`innerHTML +=` 模式导致 DOM 引用失效**
- `renderRfcConfigParams()` 在 forEach 循环中使用 `tablesDiv.innerHTML += ...` 追加 HTML
- 每次 `+=` 操作：读取当前 DOM → 序列化为 HTML 字符串 → **销毁所有子元素** → 重新解析 → 创建新元素
- 如果有 3 个表格参数，前面 2 个会被后面的 `+=` 反复销毁重建
- 最后 `querySelectorAll` 绑定的 onclick 处理器可能引用**已失效的 DOM 节点**

**解决方案（彻底重写）**：

**A. 编辑时自动发现 + 值还原**：
```javascript
// openRfcConfigModal：编辑时
window._rfcEditingConfig = c;  // 暂存原配置
autoDiscoverForEdit();          // 自动发现接口

// autoDiscoverForEdit：发现成功后
renderRfcConfigParams(res);    // 渲染输入控件
// 恢复导入参数值
savedImport → document.querySelectorAll('[data-param]').forEach(inp => inp.value = savedImport[k])
// 恢复表格参数行
restoreTableParamRows(savedTables);
```

**B. 放弃 innerHTML，改用纯 DOM API**：

旧方式（有 Bug）：
```javascript
tablesDiv.innerHTML = '<div>标题</div>';
meta.tables.forEach(t => {
    tablesDiv.innerHTML += '<div>...<button data-add-tr="...">+ 添加</button>...</div>';
});
// 问题：每次 += 都销毁重建所有子元素
tablesDiv.querySelectorAll('[data-add-tr]').forEach(b => b.onclick = ...);
```

新方式（纯 DOM API）：
```javascript
tablesDiv.innerHTML = '';
tablesDiv.appendChild(titleDiv);
meta.tables.forEach(t => {
    var outerDiv = document.createElement('div');
    var addBtn = document.createElement('button');
    addBtn.textContent = '+ 添加';
    // 闭包直接捕获 tableMeta，无需 dataset + find 查找
    (function(tableMeta) {
        addBtn.onclick = function() {
            // 直接使用 tableMeta.fields 创建输入框
            (tableMeta.fields || []).forEach(f => {
                var inp = document.createElement('input');
                inp.dataset.field = f.name;
                rowDiv.appendChild(inp);
            });
            container.appendChild(rowDiv);
        };
    })(t);
    outerDiv.appendChild(addBtn);
    tablesDiv.appendChild(outerDiv);
});
```

**关键改进**：
| 方面 | 旧方式 | 新方式 |
|------|--------|--------|
| DOM 构建 | `innerHTML +=`（反复销毁重建） | `createElement` + `appendChild`（一次挂载） |
| onclick 参数传递 | `dataset` → `metaTables.find(name)`（可能匹配失败） | 闭包直接捕获 `tableMeta`（零查找） |
| 容器 ID | `'rfc-tr-' + esc(t.name)`（HTML 实体可能不匹配） | `'rfc-tr-' + t.name`（原始名称，无转义） |
| 可调试性 | HTML 字符串拼接，难以断点 | 逐行 DOM 操作，易于调试 |

**教训**：
1. **永远不要对实时 DOM 使用 `innerHTML +=`**：它在每次赋值时销毁并重建所有子元素，导致事件处理器和 JavaScript 引用丢失。正确做法是先拼接 HTML 字符串（`html += ...`），最后一次性 `innerHTML = html`——或者直接用 DOM API。
2. **闭包传递数据比 attribute 查找更可靠**：`onclick` 闭包直接捕获 `tableMeta`，完全消除 `dataset` → `Array.find()` 的匹配风险。
3. **编辑时自动恢复状态**：用户打开编辑弹窗时，应该看到和当初保存时完全一致的状态，包括所有输入值和表格行。

**修改文件**：
- `static/app.js`：新增 `autoDiscoverForEdit()`、`restoreTableParamRows()`，重写 `renderRfcConfigParams()`（表格参数部分）、更新 `openRfcConfigModal()`、`discoverRfcForConfig()`
- `static/index.html`：JS 版本号 `?v=5` → `?v=10`

---

### 2026-05-19 补充：表格参数编辑器最终修复

**背景**：05-18 的 DOM API 重写解决了「接口发现成功且 TABLES 参数有字段定义」时的输入框渲染问题，但实际 SAP RFC 场景里仍有一类常见情况：
- `RFC_GET_FUNCTION_INTERFACE` 能返回 TABLE 参数名，但 `fields=[]`，没有子字段定义
- `rfc_configs.json` 中旧配置的 `tables_params` 为空，编辑时没有任何已保存行可恢复
- 用户点「+ 添加」时，因为字段列表为空，仍然看不到可填写的字段输入框

**最终方案**：将表格参数编辑器从「依赖 SAP 元数据字段」改为「元数据字段 + 手动字段」双模式。

**关键交互**：
1. 表格参数区域始终提供 `+ 手动添加表格参数`
2. 添加 TABLE 参数时可输入 TABLE 名和字段名列表，字段名可留空
3. 每个 TABLE 参数区块默认至少生成一行
4. 当字段列表为空时，每行自动生成一组「字段名 / 值」动态输入框
5. 每行提供 `+ 字段`，允许继续添加任意字段名和值
6. 保存时同时采集静态字段输入框（`data-field`）和动态字段输入框（`.rfc-dyn-field-name/.rfc-dyn-field-value`）

**新增/重构函数（`static/app.js`）**：
| 函数 | 作用 |
|------|------|
| `addDynamicRfcFieldPair(rowDiv, fieldName, value)` | 在一行中添加「字段名 / 值」输入对，支持删除 |
| `getRfcTableFieldNamesFromBlock(block)` | 从 TABLE 区块的字段列表输入框读取字段名 |
| `createRfcTableParamBlock(tableName, fields, rows)` | 统一创建 TABLE 参数区块，默认至少一行 |
| `appendManualRfcTableParamButton(tablesDiv)` | 添加「手动添加表格参数」入口 |
| `appendRfcTableParamRow(container, tableName, fields, values)` | 支持静态字段模式和动态字段模式 |

**保存逻辑**：
```javascript
// collectRfcConfigFormData()
// tables_params 结构保持不变：
{
  "SHOWLIST2": [
    {"MATNR": "100001", "WERKS": "6000"}
  ]
}
```

采集规则：
- TABLE 名来自 `[data-rfc-table-name]`
- 静态字段来自 `input[data-field]`
- 动态字段来自 `.rfc-dyn-field-name` + `.rfc-dyn-field-value`
- 空行不保存，避免向 RFC 传入无意义空记录

**验证结果**：
- `node --check static/app.js` 通过
- `GET http://localhost:8001/static/app.js?v=16` 返回 200
- 用户浏览器实测通过：编辑 RFC 配置时可添加表格参数并保存

**经验沉淀**：
1. SAP RFC 的 TABLE 参数不能假设一定有字段元数据。`fields=[]` 时，前端必须允许手动输入字段结构。
2. 旧配置的 `tables_params={}` 不是异常状态，编辑器仍应给用户一个可操作的空行。
3. 动态表单应优先围绕最终保存的数据结构设计，本次保持 `tables_params: {TABLE: [rowDict]}` 不变，只重构 UI 层。
4. 修改前端静态文件后必须同步提升 `app.js?v=`，否则浏览器缓存会让修复看起来没有生效。

**修改文件**：
- `static/app.js`：表格参数编辑器重构，支持手动 TABLE 参数和动态字段输入
- `static/index.html`：JS 版本号 `?v=10` → `?v=16`

---

### 新增 API 汇总

| 方法 | 路径 | 说明 | 版本 |
|------|------|------|------|
| POST | `/api/rfc/export` | 缓存数据直接导出 Excel（不上传数据库） | 0518 |
| POST/GET | `/api/rfc/scheduled-tasks` | RFC 定时任务 CRUD | 0518 |
| PUT/DELETE | `/api/rfc/scheduled-tasks/{id}` | 更新/删除 RFC 定时任务 | 0518 |
| POST | `/api/rfc/scheduled-tasks/{id}/run` | 手动立即执行 RFC 定时任务 | 0518 |
| POST/GET | `/api/rfc/tasks/once` | RFC 临时一次性任务 | 0518 |
| DELETE | `/api/rfc/tasks/once/{id}` | 取消 RFC 临时任务 | 0518 |

### 新增数据文件

| 文件 | 说明 |
|------|------|
| `rfc_scheduled_tasks.json` | RFC 定时任务配置存储 |
| `rfc_scheduled_task_logs/` | RFC 定时任务执行日志目录 |
| `rfc_execute_cache/` | RFC 执行结果文件缓存目录 |
| `rfc_configs.json` | RFC 配置存储 |

### 当前 HTML/JS/CSS 版本

| 文件 | 版本参数 | 说明 |
|------|---------|------|
| `app.js` | `?v=16` | 最新：表格参数编辑器支持手动 TABLE 参数 + 动态字段输入 |
| `styles.css` | `?v=3` | 弹窗 overflow 修复 + min-width:0 |

### 前端状态管理速查

| 全局变量 | 用途 |
|----------|------|
| `window._rfcConfigs` | 缓存的 RFC 配置列表 |
| `window._rfcConfigMeta` | 当前发现的 RFC 接口元数据 |
| `window._rfcEditingConfig` | 编辑中的 RFC 配置（值还原用） |
| `window._rfcUploadState` | 统一上传状态：`{tables, selectedTable, tableData, data_token, ...}` |
| `window._rfcTasks` | 缓存的 RFC 定时/临时任务列表 |
| `window._rfcUploadTaskId` | 当前上传任务 ID（进度轮询用） |
| `window._rfcPollTimer` | 上传进度轮询定时器 |

### 已知遗留问题

1. **`innerHTML +=` 模式可能存在其他页面**：本次只修复了 `renderRfcConfigParams` 中的 `innerHTML +=` 问题。如果其他函数（如 `renderRfcResultTable`、`loadRfcConfigs` 等）使用了类似模式，可能也有潜在的 DOM 引用问题，但目前症状不明显。

2. **RFC 配置编辑时离线体验有限**：`autoDiscoverForEdit()` 仍依赖 SAP 连接来获取完整接口元数据；如果发现失败，前端会回退渲染已保存的 `import_params/tables_params`，表格参数也可手动添加。但未保存过的 IMPORT 参数结构仍无法自动生成。未来可选方案：将接口元数据缓存到配置中，离线编辑不需要 SAP 连接。

*文档更新：2026-05-19 — RFC 配置表格参数编辑器最终修复：支持手动添加 TABLE 参数、动态字段名/值输入、无接口字段时仍可新增参数，前端缓存版本提升至 app.js?v=16*

---

## 2026-06-05 安全与数据完整性修复 + RFC Excel 导出

本轮包含 **3 个修复分支**，合在一起涵盖了：凭证安全（C1）、数据持久化与 SQL 写入（C2 + C5）、RFC 导出功能。

| 分支 | 提交 | 范围 |
|------|------|------|
| `fix/c1-credentials` | `559f422` | 凭证硬编码 |
| `fix/c2-c5-data-integrity` | `0aac677` | 原子 JSON 写入 + ALTER 失败传播 |
| `fix/rfc-excel-export-descriptions` | `2f2e694` | RFC Excel 导出带中文描述 |

---

### 修复 1（C1）：`config.py` 中硬编码默认凭证已清除

**严重程度**：Critical（**敏感信息泄露**）

**症状**：
- `config.py` 中 `SAP_DEFAULTS["passwd"]` 默认值硬编码为 `"HD123456"`，`DB_DEFAULTS["pwd"]` 默认值为 `"huadian123"`
- 即使不配置任何环境变量，进程也会以这两个明文凭证去连 SAP/SQL Server
- 任何能 `git clone` 仓库或读到 `config.py` 的人都能拿到生产账号

**根因**：
历史遗留 —— 最初为了让程序"开箱即用"，把测试环境的真凭证写死在源码里，后来忘了移除。

**解决方案**（`fix/c1-credentials` @ `559f422`）：

1. **`config.py`** —— 移除硬编码默认值
   ```python
   SAP_DEFAULTS = {
       "ashost":   os.getenv("SAP_APP_SERVER", ""),
       "sysnr":    os.getenv("SAP_SYSTEM_NUMBER", ""),
       "client":   os.getenv("SAP_CLIENT", ""),
       "user":     os.getenv("SAP_USER", ""),
       "passwd":   os.getenv("SAP_PASSWORD", ""),       # 空字符串，强制走环境变量
       "lang":     os.getenv("SAP_LANGUAGE", "ZH"),
       "codepage": "8400",
   }
   DB_DEFAULTS = {
       "driver":   os.getenv("DB_DRIVER", "SQL Server"),
       "server":   os.getenv("DB_SERVER", ""),
       "database": os.getenv("DB_NAME", ""),
       "uid":      os.getenv("DB_USER", ""),
       "pwd":      os.getenv("DB_PASSWORD", ""),         # 空字符串，强制走环境变量
   }
   ```

2. **`config.py`** —— 新增导入期警告，提示用户在 UI 配凭证前先建 `.env`
   ```python
   _REQUIRED_SECRETS = {"SAP_PASSWORD": "SAP user password", "DB_PASSWORD": "SQL Server password"}

   def warn_if_secrets_missing() -> None:
       missing = [name for name in _REQUIRED_SECRETS if not os.getenv(name)]
       if missing:
           logger.warning("Missing required environment variables: %s. ...", ", ".join(missing))

   warn_if_secrets_missing()
   ```
   - 故意**不抛异常**：服务仍能起，用户能从 UI 进设置页配凭证；但 SAP/DB 实际操作会失败直到 `.env` 准备好。

3. **新增 `.env.example`** —— 凭证模板（提交进仓库的是占位符，**不含真凭证**）：
   ```ini
   SAP_APP_SERVER=192.168.10.9
   SAP_SYSTEM_NUMBER=02
   SAP_CLIENT=200
   SAP_USER=HT035
   SAP_PASSWORD=replace_with_real_sap_password
   SAP_LANGUAGE=ZH
   DB_DRIVER=SQL Server
   DB_SERVER=192.168.101.18
   DB_NAME=Toubiao
   DB_USER=huatech
   DB_PASSWORD=replace_with_real_db_password
   ```

4. **`.gitignore`** —— 把 `.env`、`.env.local`、`.env.*.local` 全部加入，禁止误提交：
   ```gitignore
   # Environment secrets — must NEVER be committed
   .env
   .env.local
   .env.*.local
   ```

**验证**：
```bash
grep -r "HD123456\|huadian123" --include="*.py" .       # 必须无输出
python -c "import config"                              # 应输出 warning，但不抛异常
ls .env                                                # 实际凭证文件（已 gitignore）
```

**用户操作**：把 `.env.example` 复制为 `.env`，填入真凭证：
```bash
cp .env.example .env       # Linux/macOS/Git Bash
copy .env.example .env     # Windows cmd
```

---

### 修复 2（C2）：`save_json` 改为原子写入

**严重程度**：Critical（**配置 / 任务数据损坏**）

**症状**：
- 进程在 JSON 写入中途被 kill（断电、OOM、Ctrl+C、restart）后，对应 JSON 文件是**半写状态**
- 重新启动后，`load_json()` 解析失败 → 用户的表配置 / 客户端配置 / 定时任务**全部回退到默认空状态**
- 实测场景：开发期按 Ctrl+C 重启服务后，`clients.json` 损坏，所有客户端丢失

**根因**：
旧实现直接覆盖写：
```python
def save_json(path: Path, data: Any) -> None:
    with open(path, "w", encoding="utf-8-sig") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
```
`open(path, "w")` 会**先截断到 0 字节**再写。如果在截断后、写完前被 kill，文件就是空的或残缺的。

**解决方案**（`fix/c2-c5-data-integrity` @ `0aac677`，`main.py`）：

```python
def save_json(path: Path, data: Any) -> None:
    """
    Atomically write JSON to `path` via tmp-file + os.replace.
    Crash-safe: a reader will always see either the old contents or the
    new contents, never a half-written file. On Windows, os.replace is
    atomic for files on the same volume (rename(2) replacement).
    """
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8-sig") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        # Best-effort cleanup of orphan tmp file
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        raise
```

**关键步骤**：
| 步骤 | 作用 |
|------|------|
| 写到 `path.tmp` | 写期间原 `path` 仍可读，仍是旧内容 |
| `f.flush()` + `os.fsync(f.fileno())` | 把数据强制刷到磁盘（不留在 OS 缓存） |
| `os.replace(tmp, path)` | 原子改名（POSIX rename 语义，Windows 上是 MoveFileEx + REPLACE_EXISTING） |
| 异常时 `unlink(tmp)` | 不留孤儿 .tmp |

**验证**（单元测试）：
- roundtrip：写入 → 读回一致
- 写入失败（不可序列化对象）→ 原文件不变、无 `.tmp` 残留、异常上抛
- 源码含 `f.flush() + os.fsync() + os.replace()` 三件套

---

### 修复 3（C5）：`ensure_column_widths` 失败要大声传播，别再静默吞

**严重程度**：Critical（**数据丢失/上传到错误结构**）

**症状**：
通用 RFC 上传到一张**已存在**的目标表时：
- 如果某 NVARCHAR 列宽不够（比如上次只扫到 50 字符，本次数据 80 字符）
- `ensure_column_widths()` 试图 `ALTER TABLE ALTER COLUMN` 扩列
- ALTER 失败（被索引引用、锁等待、磁盘满等）
- **旧代码只 `logger.warning(...)` 然后继续**——返回 `{"success": True, "altered": []}`
- 上传流程接着把 80 字符的数据写进 50 字符的列 → **SQL Server Error 8152 字符串截断**或更糟的静默截断

**根因**（`db_client.py:459-517` 旧实现）：
```python
except Exception as e:
    logger.warning(f"Failed to alter column [{table_name}].[{fname}]: {e}")
    # 死代码：
    try:
        self.cursor.execute("SELECT @@ERROR")
    except:
        pass
# 循环结束后：
return {"success": True, "altered": altered}   # ← 撒谎
```

而且 `main.py` 的 3 个调用方**明明检查了 success，看到 False 也只是 log warning 然后继续上传**：
```python
if not alter_result.get("success"):
    logger.warning(f"Column width check failed: {alter_result.get('message')}, continuing...")
elif alter_result.get("altered"):
    logger.info(...)
```

**解决方案**（`fix/c2-c5-data-integrity` @ `0aac677`）：

1. **`db_client.py` `ensure_column_widths`** —— 收集失败列表、按需返回
   ```python
   altered: List[str] = []
   failures: List[Dict[str, Any]] = []
   for fname in required_fields:
       ...
       try:
           self.cursor.execute(alter_sql)
           self.conn.commit()
           altered.append(fname)
       except Exception as e:
           logger.error(...)
           failures.append({"column": fname, "from": current_len, "to": new_len,
                             "required": required_len, "error": str(e)})
           try:
               self.conn.rollback()      # 让连接对后续 ALTER 仍可用
           except Exception:
               pass

   if failures:
       return {"success": False, "altered": altered, "failures": failures,
               "message": f"ALTER failed for {len(failures)} column(s) on [{table_name}]: " +
                          ", ".join(f["column"] for f in failures)}
   return {"success": True, "altered": altered}
   ```

2. **`main.py` 3 个调用方** —— 失败时**中止上传**，不再 warn-and-continue：

   调用点 1：`_run_rfc_upload_task`（缓存路径，`main.py:~1830`）
   ```python
   if not alter_result.get("success"):
       err_msg = alter_result.get("message", "Unknown alter failure")
       _update(0, "Column alter failed", status="error", error=err_msg)
       db.close()
       return
   if alter_result.get("altered"):
       logger.info(f"Altered columns: {alter_result['altered']}")
   ```

   调用点 2：`_run_rfc_upload_task`（直调路径，`main.py:~2082`）—— 同上

   调用点 3：`_execute_rfc_task`（RFC 任务路径，`main.py:~2565`）
   ```python
   alter_result = db.ensure_column_widths(target_table, all_fields, all_rows)
   if not alter_result.get("success"):
       db.close()
       return {"success": False, "message": f"列宽调整失败: {alter_result.get('message', '')}"}
   ```

**验证**（单元测试，4/4 通过）：
- 成功路径：`{"success": True, "altered": [...]}`
- 全失败路径：`{"success": False, "failures": [...], "altered": []}`，并确认 `conn.rollback()` 被调用
- 部分失败路径：`{"success": False, "altered": ["A"], "failures": [{"column": "B", ...}]}`
- 源码扫描：3 个调用方全部去掉了 `continuing...` 字样

---

### 修复 4：RFC 通用页面 → Excel 导出丢失中文描述

**严重程度**：Important（**功能 bug**）

**症状**：
- 在"通用RFC"页面执行一条带 `field_descriptions` 的 RFC（如 `ZYSGL_GET_DN_LIST`，配了 13 个字段的中文描述）
- 前端表格**正确显示**了 `VKORG 销售组织`、`LFBNR 销售订单号` 等
- 点"导出 Excel" → 下载的文件**只有英文字段名**，中文描述全没了
- 用户在 RFC 配置表单里手填的中文描述也不出现在导出文件里

**根因**：
两条 Excel 导出路径都没读 `field_descriptions`：

1. **`/api/rfc/export`**（UI 导出按钮走的接口，`main.py:2201`）—— 只在导出时反向去 SAP 查 `DDIF_FIELDINFO_GET`，而且只查 7 张硬编码常见表（T001/VBAK/VBRK/LFA1/KNA1/MARA/BSEG）。**通用 RFC 的字段（自定义 Z* 表、Z* 字段）根本不在那 7 张表里** → 查不到 → 表头就只剩英文字段名。**完全没读用户在 RFC 配置表单里手填的 `field_descriptions`**。

2. **`_execute_rfc_task`**（定时/一次性任务的导出，`main.py:2495`）—— 直接 `ws.cell(value=col_name)` 写英文字段名，**连查都没查**。

而 UI 查询页 (`app.js:2160`) 一直在用 `field_descriptions` 显示中文描述，所以出现了"查询时有描述、导出时没描述"的不一致。

**解决方案**（`fix/rfc-excel-export-descriptions` @ `2f2e694`）：

1. **`/api/rfc/export`** —— 优先级重排
   ```python
   # 优先级：用户在 RFC 配置中手动填写的描述 > SAP 端回查
   field_descriptions = dict(cached.get("field_descriptions", {}) or {})

   missing_fields = [f for f in fields if f and f not in field_descriptions]
   if missing_fields and client_id and fields:
       # ... 只有缺失字段才回退到 SAP 查
   ```
   - 先从 cache 文件读 `field_descriptions`（`execute_rfc_config` 早已写入）
   - 只对没填的字段才回退到 `get_sap_table_fields` / `_get_field_descriptions_by_name`

2. **`_execute_rfc_task`** —— 直接读 `config`
   ```python
   field_descriptions = config.get("field_descriptions", {}) or {}
   for col_idx, col_name in enumerate(all_fields, 1):
       desc = field_descriptions.get(col_name, "")
       header = f"{col_name} {desc}" if desc else col_name
       cell = ws.cell(row=1, column=col_idx, value=header)
   ```

3. 表头 `Alignment` 升级：加 `wrap_text=True`，长表头（"FIELD 中文描述"）自动换行。

**验证**（单元测试，4/4 通过）：
- 缓存里有 13 条描述 → Excel 13 个表头全部带中文
- 缓存里缺 1 条 → SAP 兜底补齐，且**不覆盖**用户填的
- 定时任务路径 → 用 config 里的描述
- 没配描述 → 退化为纯字段名（不报错）

**配套的 cache 文件升级**：`execute_rfc_config` 已经在 cache 文件里保存了 `field_descriptions: config.get("field_descriptions", {})`（早就有了，但导出端没读）。

**部署注意**：导出之前必须先重新执行一次 RFC（让 execute 端点用新代码生成 cache）。旧的 cache 文件里没有 `field_descriptions`。

---

### 配套改动

| 文件 | 改动 | 原因 |
|------|------|------|
| `config.py` | 移除硬编码密码 + 警告函数 | C1 |
| `.env.example` | 新增 | C1 凭证模板 |
| `.gitignore` | 加 `.env` | C1 防误提交 |
| `main.py` `save_json` | tmp + fsync + os.replace | C2 |
| `db_client.py` `ensure_column_widths` | 收集 failures + rollback | C5 |
| `main.py` 3 处 `ensure_column_widths` 调用方 | 失败时 abort | C5 |
| `main.py` `/api/rfc/export` + `_execute_rfc_task` | 读 `field_descriptions` | RFC Excel |

### 风险与回滚

- **C1**：如果用户没建 `.env`，启动时会有 warning，但服务**不挂**；UI 可进设置页配凭证。回滚：把硬编码默认值加回 `config.py`。
- **C2**：原子写是兼容性增强，行为完全等价（无 `.env` 警告），但增加了 `.tmp` 临时文件写入开销（< 1ms）。
- **C5**：行为变更 —— 之前 `success=True` 的"撒谎"返回没了，会让"日志里没改列但上传仍然成功"的旧依赖场景失败。**这是正确的**。
- **RFC Excel**：向后兼容 —— 没配 `field_descriptions` 的 RFC 行为完全不变。

### 启动方式（重要）

**必须用系统 Python 启动**（装了 `pyrfc`），不能用 hermes-agent venv 里的 Python：
```powershell
"C:\Users\sweri\AppData\Local\Programs\Python\Python311\python.exe" "C:\Users\sweri\.openclaw\workspace\SAPTableSync\main.py"
```
PATH 上的 `python` 指向 `hermes-agent\venv\Scripts\python.exe`，那个 venv 设了 `include-system-site-packages = false`，找不到 `pyrfc`，启动时不会报错但 RFC 调用时会报 "pyrfc 未安装"。

### 分支结构

```
main                                    (7507624 - 初始提交，未合入修复)
├── fix/c1-credentials                  559f422  C1 凭证
├── fix/c2-c5-data-integrity            0aac677  C2 + C5
└── fix/rfc-excel-export-descriptions   2f2e694  RFC Excel
```
**main 分支未动** —— 3 个 fix 分支待测试稳定后由用户合入。

### 已知未处理项

来自 `obra/superpowers` 评审的 Critical / Important 级别问题，**截至 2026-06-05 仍未处理**：
- 工作树里有大量 untracked 临时文件（`_debug.js` / `_patch.py` / `_extract_ids.py` / `server.log` / `static/__app_check.js` / `static/__vfy.html` 等），应清理或加 `.gitignore`

> C3（API 鉴权）已于 2026-06-07 在 [全站 API 鉴权（C3）](#2026-06-07-全站-api-鉴权c3) 处理。
> C4（SQL 注入）已于 2026-06-07 在 [DELETE WHERE 参数化（C4）](#2026-06-07-delete-where-参数化c4) 处理。
> C6（计数器语义）已于 2026-06-07 在 [进度计数器语义修复（C6）](#2026-06-07-进度计数器语义修复c6) 处理。
> I1（测试套件）已于 2026-06-07 在 [测试套件 + 工作树清理（I1）](#2026-06-07-测试套件--工作树清理i1) 处理。

---

## 2026-06-07 全站 API 鉴权（C3）

解决之前 Critical 列表里 "所有 `/api/*` 端点无身份认证" 这条 —— 之前任何能访问 8001 端口的人都能调 `GET /api/clients`（读 SAP 凭证）、`POST /api/sync/upload`（写 SQL Server）、`GET /api/rfc/configs/{id}/execute`（拉 SAP 数据）等。

| 分支 | 范围 |
|------|------|
| `fix/c3-api-auth` | 全站 API 鉴权（Cookie Session + 登录页） |

---

### 修复（C3）：Cookie Session + 登录页

**严重程度**：Critical（**未授权访问**）

**症状**：
- `main.py` 中 ~50 个 `@app.get/post/put/delete` 路由全部裸奔，无任何鉴权
- `uvicorn` 绑定 `0.0.0.0:8001`，LAN 任何主机都能直接调
- 风险面：
  - `GET /api/clients` → 直接拿到所有 SAP 账号密码
  - `POST /api/sync/upload` → 往 SQL Server 写脏数据
  - `POST /api/rfc/configs/{id}/execute` → 任意读 SAP 表
  - `GET /api/query/export` → 导出 Excel 含业务数据
  - 静态前端 `static/app.js` 也没有登录拦截

**根因**：
开发阶段定位为"内部工具 + 局域网部署"就省了认证，README 写了句"生产部署建议加 Nginx 基础认证或 JWT"但一直没落地。

**解决方案**（`fix/c3-api-auth`）：

选型 **方案 A**（Cookie Session + 登录页），理由：浏览器为主要入口、需要"开箱即用"、要支持多用户可扩展。详见对话记录。

#### 1. 新增 `auth.py` 模块

`auth.py` 提供：
- `SessionMiddleware` 安装（cookie 名 `sap_session`，httponly + samesite=lax）
- 凭证校验：`ADMIN_USERNAME` + `ADMIN_PASSWORD`（从 `.env` 读），启动时 bcrypt 哈希一次存内存
- 三个端点：`POST /api/auth/login`、`POST /api/auth/logout`、`GET /api/auth/me`
- 一个 middleware `auth_gate_middleware`：拦所有 `/api/*`（除 `/api/auth/*`），并对 POST/PUT/DELETE/PATCH 做 Origin 同源校验防 CSRF

```python
# 关键片段
def verify_credentials(username: str, password: str) -> bool:
    if not is_configured():
        return False
    if not secrets.compare_digest(username.encode(), ADMIN_USERNAME.encode()):
        bcrypt.checkpw(b"dummy", _ensure_hash())  # 维持时序恒定
        return False
    return bcrypt.checkpw(password.encode(), _ensure_hash())

async def auth_gate_middleware(request, call_next):
    path = request.url.path
    if _is_public(path):
        return await call_next(request)
    # Origin/Referer 同源校验（防 CSRF，samesite=lax 之外加一层）
    if request.method in ("POST","PUT","DELETE","PATCH") and path.startswith("/api/"):
        origin = request.headers.get("origin") or request.headers.get("referer") or ""
        host = request.headers.get("host", "")
        if host and origin:
            allowed = (origin.startswith(f"http://{host}") or
                       origin.startswith(f"https://{host}"))
            if not allowed:
                return JSONResponse(status_code=403, content={"detail": "Cross-origin request rejected"})
    if not request.session.get("user"):
        return JSONResponse(status_code=401, content={"detail": "Not authenticated"})
    return await call_next(request)
```

#### 2. 接入 `main.py`

```python
import auth
# ...
app.middleware("http")(auth.auth_gate_middleware)        # 先 add（内层）
auth.install_session_middleware(app)                     # 后 add（外层，先读 cookie）
app.include_router(auth.router)

@app.on_event("startup")
def on_startup():
    auth.validate_on_startup()  # 缺 SESSION_SECRET/ADMIN_* 直接 RuntimeError
    ...
```

**中间件顺序坑**：Starlette 是"后 add = 外层"。`auth_gate` 必须内层（先 add），`SessionMiddleware` 必须外层（后 add），否则 `request.session` 还没填，gate 读不到东西，要么 500 要么全放行。

#### 3. 前端 `static/login.html`

- 跟主站同一套样式（`#001529 → #1890ff` 渐变背景，#fff 卡片，蓝色主按钮）
- 表单 POST `/api/auth/login`（JSON）
- 成功 → `window.location.replace('/')`
- 失败 → 显示红框错误
- 页面加载时如果 `GET /api/auth/me` 已 200，自动跳到主页（避免重复登录）

#### 4. 前端 `static/app.js` 鉴权拦截

- IIFE 顶部加**同步 XHR** 调用 `/api/auth/me`：401 立即 `window.location.replace('/login.html')`，保证未登录用户看不到任何主页面内容（无白屏闪烁）
- 公共 `api()` 函数增强：收到 401 自动跳登录页（处理 cookie 过期场景）

#### 5. `.env.example` 增补

```
# ─── Web auth (C3 — required) ────────────────────────────────
SESSION_SECRET=replace_with_at_least_32_random_characters_use_python_secrets_token_urlsafe
ADMIN_USERNAME=admin
ADMIN_PASSWORD=replace_with_your_login_password
COOKIE_SECURE=false
SESSION_MAX_AGE=86400
```

`SESSION_SECRET` 必须 ≥32 字符，启动时校验；生成命令：
```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

#### 6. 依赖

- `bcrypt==4.1.2` — 密码哈希
- `itsdangerous==2.2.0` — SessionMiddleware 签名

---

### 启动方式

```bash
# 1. 准备 .env（已有则跳过；注意加新的 auth 段）
cp .env.example .env
# 用 secrets 生成 SESSION_SECRET 并写入 .env：
python -c "import secrets; print('SESSION_SECRET=' + secrets.token_urlsafe(48))" >> .env
# 编辑 .env 填入 ADMIN_USERNAME / ADMIN_PASSWORD

# 2. 启动
C:/Users/sweri/AppData/Local/Programs/Python/Python311/python.exe main.py
```

启动日志中会有一行：
```
[C3 auth] Login as 'admin' (cookie secure=False, max_age=86400s)
```

**缺 SESSION_SECRET / ADMIN_USERNAME / ADMIN_PASSWORD 中任一个** → 启动直接 `RuntimeError` 退出，不会"软启动"。

---

### 验证清单（curl）

| 场景 | 预期 |
|------|------|
| `GET /` | 307 → `/static/index.html`（公开） |
| `GET /login.html` | 307 → `/static/login.html`（公开） |
| `GET /static/login.html` | 200，HTML 正常 |
| `GET /api/auth/me`（无 cookie） | 401 |
| `GET /api/clients`（无 cookie） | 401 |
| `POST /api/auth/login` 错密码 | 401 + `{"detail":"用户名或密码错误"}` |
| `POST /api/auth/login` 正确 | 200 + Set-Cookie `sap_session=...` |
| `GET /api/auth/me`（带 cookie） | 200 + `{"user":"admin",...}` |
| `GET /api/clients`（带 cookie） | 200（业务正常返回） |
| `POST /api/auth/logout`（带 cookie） | 200，cookie 清除 |
| `POST /api/*` 带 `Origin: http://evil.com` | 403（CSRF 防护） |
| `POST /api/*` 带 `Origin: http://localhost:8001` | 通过（不阻断同源） |

---

### 风险与回滚

- **多用户**：当前只支持单 admin（环境变量）。后续若需多用户，应改读 `users.json`（bcrypt 哈希），不要把多用户密码塞 `.env`。
- **Cookie 安全性**：
  - 默认 `samesite="lax"` + `httponly=True`，已可挡掉绝大多数 CSRF / XSS 偷 cookie 场景
  - 部署到 HTTPS 时务必把 `COOKIE_SECURE=true`，否则 cookie 仍走 HTTP 明文
- **SessionMiddleware 与 `request.session` 的 cookie 体积**：cookie 默认 4KB 限制。本应用只存 `user` 名 + `login_at` 时间戳，< 200B，无压力。
- **回滚**：`git revert` 即可，关掉 `fix/c3-api-auth` 分支合并即可。

---

### 已知未处理项（更新）

原列表的 **C3 已处理**。剩余：
- C6：进度计数器语义不清
- I1：无单元测试套件（建议把本次的 5 个 curl 验证步骤沉淀为 `tests/test_auth.py`）
- 工作树 untracked 临时文件清理

---

## 2026-06-07 DELETE WHERE 参数化（C4）

解决之前 Critical 列表里 "REPLACE 模式下 `delete_where` 拼接有 SQL 注入风险" 这条 —— 之前 SAP 字段值里只要带单引号就会破 SQL 拼接，更糟的是 SAP 数据被污染时可以直接注入任意 DDL/DML。

| 分支 | 范围 |
|------|------|
| `fix/c4-delete-where-injection` | `delete_and_insert` 改为结构化条件 + `?` 参数化 |

---

### 修复（C4）：REPLACE 模式 DELETE 用结构化条件 + 参数化执行

**严重程度**：Critical（**SQL 注入**）

**症状**：
- `main.py` 旧代码从 SAP WHERE 模板里正则抽字段名（这一步安全），但**用 f-string 把数据值直接拼进 SQL**：
  ```python
  quoted = ", ".join(f"'{v}'" for v in distinct_vals)
  delete_parts.append(f"[{wf}] IN ({quoted})")
  ```
- `db_client.py` 旧代码再 f-string 一次：
  ```python
  del_sql = f"DELETE FROM [{table_name}] WHERE {delete_where}"
  self.cursor.execute(del_sql)   # 注意：没有 params
  ```
- 任何含 `'` 的值都破；被污染的 SAP 端可以直接注入 `DROP TABLE`、`UPDATE ... SET ...` 等
- 此外，旧代码 DELETE 失败时**只 `logger.warning`，继续走 INSERT** —— 表会处于"旧数据 + 新数据"乱状态

**根因**：
历史演进过程中，DELETE 范围判定从"按 SAP WHERE 模板"逐步简化成"按 SAP 实际数据值"，但一直走字符串拼接，没切到参数化。

**解决方案**（`fix/c4-delete-where-injection`）：

把"传字符串"改成"传结构化条件"，由 `db_client` 负责构造参数化 SQL + 校验标识符。

#### 1. `db_client.py` 新增模块级校验/构造器

```python
import re
_SQL_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_ALLOWED_OPS = frozenset({"=", "<>", "!=", "<", "<=", ">", ">=", "IN", "NOT IN"})

def _validate_identifier(name, kind="identifier"):
    if not isinstance(name, str) or not _SQL_IDENT_RE.match(name):
        raise ValueError(f"Invalid {kind}: {name!r} (must match {_SQL_IDENT_RE.pattern})")
    return name

def _build_where_clause(conditions: List[Dict]) -> Tuple[str, List[Any]]:
    """[{field, op, values}] → (sql_fragment, params_list). Values 永远不进 SQL 字符串。"""
    if not conditions:
        return "1=1", []
    parts, params = [], []
    for idx, cond in enumerate(conditions):
        field = _validate_identifier(cond["field"], f"condition #{idx} field")
        op = str(cond["op"]).strip().upper()
        if op not in _ALLOWED_OPS:
            raise ValueError(f"op {cond['op']!r} not allowed")
        values = cond.get("values", [])
        if not isinstance(values, (list, tuple)):
            values = [values]
        if op in ("IN", "NOT IN"):
            if not values: raise ValueError("IN requires non-empty values")
            parts.append(f"[{field}] {op} (" + ", ".join("?" for _ in values) + ")")
            params.extend(values)
        else:
            if len(values) != 1: raise ValueError(f"{op} requires exactly one value")
            parts.append(f"[{field}] {op} ?")
            params.append(values[0])
    return " AND ".join(parts), params
```

#### 2. `delete_and_insert` 签名/实现改造

```python
# 旧
def delete_and_insert(self, table_name, all_fields, data,
                     delete_where: str = "", ...):                # ❌ 字符串拼

# 新
def delete_and_insert(self, table_name, all_fields, data,
                     delete_conditions: Optional[List[Dict]] = None, ...):
    _validate_identifier(table_name, "table_name")
    for f in all_fields:
        _validate_identifier(f, "field name")

    if delete_conditions:
        try:
            where_sql, where_params = _build_where_clause(delete_conditions)
        except ValueError as ve:
            return {"success": False, "message": f"Invalid delete conditions: {ve}", ...}
        try:
            del_sql = f"DELETE FROM [{table_name}] WHERE {where_sql}"
            self.cursor.execute(del_sql, where_params)            # ✓ 参数化
            ...
        except Exception as e:
            self.conn.rollback()
            return {"success": False, "message": f"DELETE failed: {e}", ...}   # ✓ 不再静默吞
```

**关键行为变化**：
- 旧：DELETE 失败 → 警告 → 继续 INSERT（表污染）
- 新：DELETE 失败 → 回滚 → `success: False` 上抛（同步任务 fail-fast）
- 旧：空 `delete_where=""` → 跳过 DELETE（保留旧数据 + 加新数据 = 重复）
- 新：空 `delete_conditions=None` → SQL 是 `WHERE 1=1`（清空表再 INSERT）—— 与旧"显式传 `1=1`"行为一致

#### 3. `main.py` 同步改造

```python
# 旧
delete_parts = []
for wf in where_field_names:
    distinct_vals = [...]
    if len(distinct_vals) <= 10:
        delete_parts.append(f"[{wf}] IN ({', '.join(f'{v!r}' for v in distinct_vals)})")   # ❌
    else:
        delete_parts.append(f"[{wf}] >= '{min(distinct_vals)}' AND [{wf}] <= '{max(distinct_vals)}'")  # ❌
delete_where = " AND ".join(delete_parts) if delete_parts else "1=1"

# 新
delete_conditions: List[Dict[str, Any]] = []
for wf in where_field_names:
    distinct_vals = [...]
    if not distinct_vals:
        continue
    if len(distinct_vals) <= 10:
        delete_conditions.append({"field": wf, "op": "IN", "values": distinct_vals})
    else:
        delete_conditions.append({"field": wf, "op": ">=", "values": [min(distinct_vals)]})
        delete_conditions.append({"field": wf, "op": "<=", "values": [max(distinct_vals)]})
# 调用方：
db.delete_and_insert(..., delete_conditions=delete_conditions, ...)
```

#### 4. `_diag_c4.py` 一次性验证脚本

mock cursor 跑 17 项断言，全部通过：
- 正常 IN / 范围 → SQL 用 `?` 占位
- 注入值 `"1' OR '1'='1'; DROP TABLE x; --"` → 整串作为**参数**传入，SQL 字符串里找不到 `DROP TABLE`
- 注入字段名 `"BUKRS]; DROP TABLE x; --"` → 校验阶段直接 `ValueError`，cursor 完全没收到这条 SQL
- 操作符白名单外（如 `UNION`）→ 拒绝
- 非法 conditions → 整个 `delete_and_insert` 返回 `success: False`，不再静默吞

---

### 行为兼容性

| 场景 | 旧行为 | 新行为 |
|------|--------|--------|
| 正常 REPLACE 同步（≤10 个不同值） | `[BUKRS] IN ('1000','2000')` | `[BUKRS] IN (?, ?)` + params ✓ |
| 正常 REPLACE 同步（>10 个值） | `[BUKRS] >= 'a' AND [BUKRS] <= 'z'` | `[BUKRS] >= ? AND [BUKRS] <= ?` + params ✓ |
| 没有可抽字段名（options 为空） | `delete_where = "1=1"` | `delete_conditions = []` → `WHERE 1=1` ✓ |
| DELETE 执行失败（旧"删了 0 行"） | warning + 继续 INSERT | rollback + `success=False` ⚠️ **变严格了** |
| 调用方传了含 `'` 的值 | 抛 SQL 异常 | 正常删除/插入 ✓ |
| 调用方传了含 `'; DROP TABLE` 的值 | 注入成功 ❌ | 注入失败 → 整串作为参数 ✓ |
| 调用方传了非法字段名 | 拼成 `[BAD]]] ...]` 直接报语法错 | 启动/调用即 `ValueError` ✓ |

**唯一变严格的地方**：DELETE 失败时不再静默继续，而是 fail-fast。这正是 C5 已经奠定的"破坏性操作失败 → 上抛"原则。

---

### 风险与回滚

- **影响面**：只有 `db_client.delete_and_insert()` 这一个 API + `main.py` 唯一调用方，没有外部依赖
- **类型/字段不变**：表结构、column 数量都没动
- **回滚**：`git revert` 即可。但旧代码是有注入的，回滚意味着重新承担风险
- **遗留观察**：`merge_upsert` 里 `MERGE INTO [{table}] ... ON target.[{key}] = source.[{key}]` 同样把列名嵌进 SQL。列名来源是 `table_configs.json`（C3 鉴权保护），风险面比 `delete_where` 小（数据值已经用 `?` 绑定），但仍建议下一轮把 `_validate_identifier` 也覆盖到那条路径

---

### 已知未处理项（更新）

C4 + C4-regression-fixup 已处理。剩余：
- I1：无单元测试套件（`_diag_c4.py` 已是 17 项断言，建议直接搬进 `tests/test_db_client.py`）
- 工作树 untracked 临时文件清理

---

## 2026-06-07 进度计数器语义修复（C6）

解决之前 Critical 列表里 "进度计数器语义不清" 这条 —— 之前 merge 模式下 `total_inserted` 字段名是**误导**：SQL Server 的 `MERGE INTO` 一条语句同时处理 INSERT 和 UPDATE，`@@ROWCOUNT` 不区分两条分支，pyodbc 也读不到。于是旧代码老实点不出来就硬把 `len(batch)` 赋给 `total_inserted`，前端以为"全插入了"，对账时 SAP 行数和 SQL 行数对不上却找不到原因。

| 分支 | 范围 |
|------|------|
| `fix/c6-counter-semantics` | 重构计数器 schema + 修复 C4 regression |

---

### 症状（修复前）

观察下面 3 个场景里 `total_inserted` 的"撒谎"程度：

1. **merge 模式**：传 100 行全是更新（旧 key 已存在），前端进度条跳到 100，显示"已插入 100 条"。**实际 0 条 INSERT，100 条 UPDATE**。
2. **merge 模式混合**：50 行全新 + 50 行全是更新，前端"已插入 100 条"。**实际 50 条 INSERT + 50 条 UPDATE**。
3. **replace 模式**：传 80 行新数据 + DELETE 掉 120 条，前端"已插入 80 条"。**这条没问题**，但前端无法区分"我是 merge 还是 replace"。

---

### 根因

- SQL Server `MERGE INTO` 的 `rowcount` 返回 INSERT + UPDATE 之和，且没有简单方式在 `pyodbc` 里区分（需要 `OUTPUT $action INTO @tmp` + 临时表 + 多一轮 round trip）。
- 旧 `db_client.merge_upsert` 直接 `total_inserted = len(batch)`，字段名谎话但数字凑巧对得上 batch 大小。
- 旧 `db_client.delete_and_insert` 字段名准确但**没** `mode` 字段，调用方和前端分不清场景。
- 旧 `upload_tasks` 状态字典没有 `mode`，前端只能靠 URL 路径（`/sync/upload` vs `/rfc/upload`）猜模式。

---

### 方案

定义**诚实的计数器 schema**（不引入 `OUTPUT $action` 的性能成本）：

| 字段 | merge 模式 | replace 模式 | 含义 |
|------|-----------|------------|------|
| `mode` | `"merge"` | `"replace"` | 决定一切显示策略 |
| `processed` | N（== batch 之和） | N（== inserted） | "本次写入操作处理的行数"（canonical） |
| `inserted` | 0 | N | 真实 INSERT 行数（replace 模式可准确给出） |
| `deleted` | 0 | M | 真实 DELETE 行数 |
| ~~`updated`~~ | **已删除** | **已删除** | 旧字段总是撒谎，不再返回 |

**前端显示策略**：
- merge 模式进度条数字 = `total_processed`，完成提示 = "merge 完成：处理 N 条（插入+更新合计）"
- replace 模式进度条数字 = `total_processed`，完成提示 = "替换完成：删除 M 条，插入 N 条"

**额外修复（C4-regression）**：C4 把 `delete_and_insert` 的 `delete_where: str` 改成 `delete_conditions: Optional[List[Dict]]` 时，**两个 RFC 上传调用方**还按位置参数传了 `""`（falsy 字符串）。`if delete_conditions:` 把它当 None 处理 → DELETE 被静默跳过 → 旧"INSERT-only"行为悄悄复活。本次 C6 顺路把 `""` 改为显式 `delete_conditions=None`，并加注释说明意图。

---

### 改动文件

| 文件 | 改动 |
|------|------|
| `db_client.py` `merge_upsert` | 返回新增 `mode="merge"` / `processed`；删除 `updated` 字段 |
| `db_client.py` `delete_and_insert` | 返回新增 `mode="replace"` / `processed`；空数据 / 失败路径统一加 `mode` |
| `main.py` `upload_tasks` 初始化 | 加 `mode` / `total_processed` / `total_inserted` / `total_deleted`（4 字段 0） |
| `main.py` 主上传完成回调 | 用新字段 + 模式感知消息（merge vs replace 两套模板） |
| `main.py` 2 处 RFC 上传完成回调 | 同上 |
| `main.py` `/api/rfc/upload` 响应 | 补 `mode` / `total_processed` / `total_inserted` / `total_deleted` |
| `main.py` 定时任务 records 字段 | 改读 `total_processed`，fallback `total_inserted` |
| `main.py` × 2 `delete_and_insert` 调用 | `""` → `delete_conditions=None`（C4-regression fixup） |
| `static/app.js` `pollProgress` / `showDone` | 显示 `t.total_processed`，按 `t.mode` 切换完成文案 |
| `static/app.js` `pollRfcProgress` | 同上（之前硬编码 `'0'`） |

---

### 行为兼容性

- **API 响应**：新增字段是**加法**，删除 `updated` 字段是**减法**。如果有外部脚本读 `updated`，会拿不到字段（不会报错，因为 `t.updated` 在 JS 里就是 undefined）。
- **前端进度条**：显示数字没变（`total_processed` 等价于旧 `total_inserted` 在 batch 视角下的值），只是完成提示文案变了。
- **C4 行为**：原本的 `delete_conditions=None`（语义：删除全部）保留；只是修了 C4 漏掉的 `""` 漏洞。

---

### 风险与回滚

- **风险 1（文案）**：旧前端读 `t.result.message` 会拿到"merge 处理 N 条..." 而不是 "处理 N 条"，文案不一致但语义更准。
- **风险 2（`updated` 字段）**：如果有人写了 `result['updated']` 读法，会拿不到。需要 grep 全仓确认。**本次 C6 工作里已 grep `total_updated` 在 db_client / main / app.js 中只剩** init dict 里的 `"total_updated": 0,  # DEPRECATED` 占位，不影响功能。
- **回滚**：`git revert` 即可，删除 C6 分支即可。

---

### 验证

`_diag_c6.py` 共 60 项断言全部通过：
- `merge_upsert` 3 路径（happy / empty / 失败）返回的 `mode`、`processed`、`inserted: 0`、`deleted: 0`、**没有 `updated` 字段** ✓
- `delete_and_insert` 4 路径（happy / empty / 失败 / **C4-regression `delete_conditions=None`**）返回的字段 ✓
- `main.py` `upload_tasks` 初始化字典包含全部 4 个新字段 ✓
- `main.py` 3 个完成回调都传了 4 个新字段 ✓
- `app.js` 含 mode-aware 文案（"替换完成" + "merge 模式"）✓

`_diag_c4.py` 17 项断言重跑仍全过 → C4 没破坏。

---

### 已知未处理项（更新）

C6 已处理。剩余：
- I1：无单元测试套件（`_diag_c6.py` 已是 60 项断言 + `_diag_c4.py` 17 项，建议沉淀为 `tests/test_db_client.py`）
- 工作树 untracked 临时文件清理

---

## 2026-06-07 测试套件 + 工作树清理（I1）

解决之前 Important 列表里两条：把每轮写的 `_diag_*.py` 一次性脚本沉淀成正经的 pytest 套件，并把工作树里的临时产物清掉（或进 `.gitignore`）。

| 分支 | 范围 |
|------|------|
| `chore/i1-tests-and-cleanup` | pytest 套件 + 临时文件清理 + `.gitignore` 扩面 |

---

### 改动总览

#### A. 工作树清理
- **删除**一次性临时 / debug 文件（无保留价值）：
  - `slides/`（12 张 slide + compile.js，740K 的 PPTX 生成脚本）
  - `RFC_CONFIG_DESIGN.md`（功能已实现，文档已被代码取代）
  - `_debug.js` / `_patch.py` / `_extract_ids.py`
  - `static/__app_check.js` / `static/__vfy.html`
  - `_diag_export.py` + `_diag_export.xlsx`（一次性 Excel 导出验证）
- **`.gitignore` 扩面**：把运行时 / 状态文件加进去，今后 `git status` 不会再列它们：
  - `.claude/`（Claude session state，绝对不能入库）
  - `rfc_configs.json` / `rfc_history.json` / `rfc_scheduled_tasks.json`
  - `rfc_execute_cache/`（166M 缓存）
  - `rfc_exports/`（用户导出目录）
  - `rfc_scheduled_task_logs/`
  - `server.log`（`dev_rfc.log` 早就在 ignore 里）
  - `.pytest_cache/`

#### B. pytest 套件
| 文件 | 测试数 | 范围 |
|------|------|------|
| `tests/conftest.py` | — | 环境变量预设 + `mock_db` fixture |
| `tests/test_c3_auth_smoke.py` | 15 | 全站鉴权门（FastAPI TestClient，无 DB / SAP） |
| `tests/test_c4_sql_injection.py` | 44 | `_build_where_clause` + `_validate_identifier` + `delete_and_insert` 输入校验 |
| `tests/test_c6_counter_semantics.py` | 17 | merge/replace 计数 schema + state shape + C4-regression fix |
| `tests/README.md` | — | 用法、布局、mocking 策略 |
| `tests/__init__.py` | — | 让 pytest 把 `tests/` 当包 |

**合计 76 个测试，无 DB / 无 SAP / 无网络，~6 秒跑完。**

迁移方式：
- `_diag_c4.py`（17 项）→ `test_c4_sql_injection.py`（44 项；用 `pytest.mark.parametrize` 展开参数化测试覆盖更多边界）
- `_diag_c6.py`（60 项）→ `test_c6_counter_semantics.py`（17 项；按行为分组而非按字段逐个断言，更易读 + 跑得更快）
- 新增 `test_c3_auth_smoke.py`（15 项；用 TestClient 把 C3 当年的 5 步 curl 验证沉淀成自动化回归）
- 删掉原 `_diag_c4.py` / `_diag_c6.py`（已迁到 `tests/`）

#### C. requirements.txt
新增 `pytest==8.1.1`（项目 Python 已通过 `pip install -r` 装过，下次 `pip install -r requirements.txt` 会自动装上）。

---

### 设计要点

- **C4/C6 测试完全 mock**：用 `DatabaseClient.__new__` + `MagicMock` 构造一个无连接的实例，验证 `cursor.execute` 收到的 SQL 和参数。这避免依赖真实 SQL Server，跑得也快。
- **C3 测试用 TestClient 走真实 HTTP**：让 cookie + middleware + handler 全跑一遍，验的是整条链路是否工作（不是只验函数返回值）。
- **TestClient 是 function-scoped**：cookie 不能跨测试泄漏。
- **conftest.py 设 env vars 在最顶部**：必须在 `import db_client` / `import auth` / `import main` 之前，否则 `auth.py` 拿不到 SESSION_SECRET 会报"UNSAFE"警告，main.py 的 startup 校验会 raise。

---

### 验证

```
$ pytest
======================= 76 passed, 2 warnings in 6.00s ========================
```

warning 是 `app.on_event("startup")` 在新版 FastAPI 里被标 deprecate，不影响功能（`@app.on_event` 仍然能用，FastAPI 团队只是建议迁到 `lifespan` 上下文管理器）。

---

### 已知未处理项（更新）

I1 + 工作树清理 已处理。**Critical / Important 列表清空。** 剩余：
- （空）—— 后续如发现新问题再补充。

---

*文档更新：2026-06-07 — 新增 I1 测试套件（pytest 76 项覆盖 C3/C4/C6 三个修复）+ 工作树清理（删 6 类临时文件 + 扩 .gitignore）。共 1 个新分支 `chore/i1-tests-and-cleanup`*

---

