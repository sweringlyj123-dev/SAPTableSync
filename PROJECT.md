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
