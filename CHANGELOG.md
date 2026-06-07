# Changelog

本项目的所有重要修改都会记录在此。格式参考 [Keep a Changelog](https://keepachangelog.com/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

---

## [Unreleased] — 2026-06-07

### Added

#### 7. 单元测试套件 + 工作树清理（I1）
- **分支**：`chore/i1-tests-and-cleanup`
- **问题**：每修一个 bug 写一份一次性 `_diag_*.py` 验证脚本就丢到工作树里，无沉淀；工作树里堆了 6 类临时文件（`slides/` / `RFC_CONFIG_DESIGN.md` / `_debug.js` / `_patch.py` / `_extract_ids.py` / `static/__app_check.js` / `static/__vfy.html` 等），同时运行时数据（`rfc_configs.json` / `rfc_history.json` / `rfc_scheduled_tasks.json` / `rfc_execute_cache/` 166M / `server.log` 等）出现在 `git status` 里又脏又扰人。
- **方案**：
  - 删掉所有一次性临时文件
  - `.gitignore` 扩面，让运行时数据不显示在 `git status`
  - 用 pytest 重写并扩 `_diag_c4.py` / `_diag_c6.py`，新增 `test_c3_auth_smoke.py` 端到端验鉴权门
  - 删掉根目录的 `_diag_*.py`（已迁到 `tests/`）
- **改动**：
  - **删文件**（无价值）：`slides/` (740K) / `RFC_CONFIG_DESIGN.md` (20K) / `_debug.js` / `_patch.py` / `_extract_ids.py` / `static/__app_check.js` (76K) / `static/__vfy.html` (28K) / `_diag_export.py` / `_diag_export.xlsx` (76K) / `_diag_c4.py` / `_diag_c6.py`
  - **`.gitignore` 新增条目**：`.claude/` / `rfc_configs.json` / `rfc_history.json` / `rfc_scheduled_tasks.json` / `rfc_execute_cache/` / `rfc_exports/` / `rfc_scheduled_task_logs/` / `server.log` / `.pytest_cache/`
  - **`tests/conftest.py`**：在 import 任何 app 模块之前设好 `SESSION_SECRET` / `ADMIN_USERNAME` / `ADMIN_PASSWORD` 等环境变量，并提供 `mock_db` fixture（`DatabaseClient` + MagicMock cursor/conn）
  - **`tests/test_c3_auth_smoke.py`**：15 项端到端，用 FastAPI `TestClient` 验 login/logout/me/受保护路由 401/跨源 POST 403/同源 POST 通过。`client` fixture 是 function-scoped，cookie 不跨测试泄漏
  - **`tests/test_c4_sql_injection.py`**：44 项，参数化覆盖 `_build_where_clause` happy path + 注入值（apostrophe / OR / DROP / UNION / SELECT） / `_validate_identifier` 合法 + 非法 / `_ALLOWED_OPS` 白名单 + 黑名单 / `delete_and_insert` 失败传播
  - **`tests/test_c6_counter_semantics.py`**：17 项，覆盖 `merge_upsert` / `delete_and_insert` 4 路径（happy / empty / 失败 / commit 失败），加上 main.py `upload_tasks` init dict + 完成回调的静态检查
  - **`tests/README.md`**：用法、布局、mocking 策略
  - **`tests/__init__.py`**：让 `tests/` 是包
  - **`requirements.txt`**：新增 `pytest==8.1.1`
- **验证**：`pytest` 76/76 通过，6 秒跑完，无 DB / 无 SAP / 无网络。
- **Critical/Important 列表清空**。

### Fixed

#### 6. 进度计数器语义不清（C6）
- **分支**：`fix/c6-counter-semantics`
- **问题**：`merge_upsert` 把 batch 长度直接当 `total_inserted` 返回 —— SQL Server `MERGE INTO` 一条语句同时处理 INSERT 和 UPDATE，`@@ROWCOUNT` 不会区分，pyodbc 也读不到。前端在 merge 模式下 100% 全是 UPDATE 时也显示"已插入 100 条"，对账完全对不上。
- **方案**：定义"诚实的计数器 schema"，不引入 `OUTPUT $action INTO` 的性能开销：
  - 返回值加 `mode`（`"merge"` / `"replace"`），明确操作类型
  - 返回值加 `processed`（canonical "本次写入处理的行数"）
  - 删掉撒谎的 `updated` 字段
  - `merge` 模式下 `inserted: 0` / `deleted: 0`（坦诚说不知道）
  - `replace` 模式下 `inserted` / `deleted` 真实准确
- **改动**：
  - `db_client.merge_upsert` / `delete_and_insert`：返回字段重构（空数据 / 失败 / happy path 三条路径全部统一加 `mode`）
  - `main.py` `upload_tasks` 初始化字典：加 `mode` / `total_processed` / `total_inserted` / `total_deleted`
  - `main.py` 3 个完成回调（主上传 + 2 个 RFC 上传）：用新字段 + 模式感知消息
  - `main.py` `/api/rfc/upload` 响应补齐 4 字段
  - `main.py` 定时任务 records 列：改读 `total_processed`，fallback `total_inserted`
  - **`main.py` 2 处 `delete_and_insert` 调用：`()""` → `delete_conditions=None`（C4-regression fixup，C4 把 str 改成 Optional[List[Dict]] 时这两处漏改了，"falsy str" 被当 None → DELETE 静默跳过）**
  - `static/app.js` `pollProgress` / `showDone` / `pollRfcProgress`：显示 `t.total_processed`，按 `t.mode` 切完成文案（"替换完成：删除 M 条，插入 N 条" vs "merge 处理 N 条（插入+更新合计）"）
- **验证**：`_diag_c6.py` 60 项断言全过（3 路径 merge_upsert + 4 路径 delete_and_insert + 5 静态检查）。`_diag_c4.py` 17 项重跑仍全过。
- **影响**：前端文案变化（更准确），API 响应字段加减（删 `updated`，加 `mode` / `processed`），如外部脚本读 `updated` 会拿不到（行为上等同 undefined）。

#### 4. 全站 API 鉴权（C3）
- **分支**：`fix/c3-api-auth`
- **问题**：`main.py` 中 ~50 个 `/api/*` 端点无任何身份认证，LAN 任何人都能直接 `GET /api/clients` 读 SAP 凭证、`POST /api/sync/upload` 写 SQL Server、`POST /api/rfc/configs/{id}/execute` 读 SAP 表。
- **方案**：选 **A — Cookie Session + 登录页**。
- **改动**：
  - 新增 `auth.py`：
    - `SessionMiddleware`（cookie 名 `sap_session`，httponly + samesite=lax）
    - `POST /api/auth/login` / `/logout` / `GET /api/auth/me`
    - `auth_gate_middleware` 拦所有 `/api/*`（除 `/api/auth/*`），对 POST/PUT/DELETE/PATCH 做 Origin 同源校验（CSRF 防护第二层）
    - `validate_on_startup()` 缺 `SESSION_SECRET` / `ADMIN_USERNAME` / `ADMIN_PASSWORD` 时直接 `RuntimeError` 退出（沿用 C1 模式）
  - 凭证：单 admin，`ADMIN_USERNAME` + `ADMIN_PASSWORD` 从 `.env` 读，bcrypt 哈希后存内存（不落盘）
  - 新增 `static/login.html`：跟主站同款风格（深蓝渐变背景 + 白卡 + 蓝色主按钮），表单登录
  - `static/app.js` 顶部加**同步 XHR** 调用 `/api/auth/me`：未登录立即 `window.location.replace('/login.html')`，避免白屏闪烁；`api()` 函数遇 401 也自动跳登录页
  - `main.py` 新增 `GET /login.html` 路由
  - `.env.example` 增补 `SESSION_SECRET` / `ADMIN_USERNAME` / `ADMIN_PASSWORD` / `COOKIE_SECURE` / `SESSION_MAX_AGE`
  - `requirements.txt` 新增 `bcrypt==4.1.2` 和 `itsdangerous==2.2.0`
- **关键坑**：Starlette 中间件是"后 add = 外层"，所以 `auth_gate` 必须先 add（内层），`SessionMiddleware` 后 add（外层）—— 否则 `request.session` 还没填就被 gate 看到。
- **验证**：5 条 curl 全部通过（公开路径 200/307、未鉴权 401、错密码 401、正确密码 200、跨源 POST 403、同源 POST 422、登出后 401）。
- **影响**：上线前必须先在 `.env` 配置 admin 凭证，否则服务直接拒绝启动。

#### 5. REPLACE 模式 DELETE WHERE SQL 注入（C4）
- **分支**：`fix/c4-delete-where-injection`
- **问题**：`db_client.delete_and_insert()` 接收 `delete_where: str`，由 `main.py` 把 SAP 数据值用 f-string 拼成 `WHERE [BUKRS] IN ('1000','2000')`，再 f-string 一次拼成完整 `DELETE FROM ...`。值里有 `'` 就破；SAP 端被污染时可直接注入 DDL/DML。另外 DELETE 失败只 `logger.warning` 然后继续走 INSERT，会让表处于"旧数据 + 新数据"的污染状态。
- **方案**：把 `delete_where: str` 改成结构化 `delete_conditions: List[{field, op, values}]`，由 `db_client._build_where_clause()` 校验标识符 + 算子白名单，构造 `?` 占位符 SQL。
- **改动**：
  - `db_client.py`：
    - 新增 `_SQL_IDENT_RE`（标准 SQL 标识符）和 `_ALLOWED_OPS = {=, <>, !=, <, <=, >, >=, IN, NOT IN}` 白名单
    - 新增 `_validate_identifier(name, kind)` 和 `_build_where_clause(conditions)` 模块级函数
    - `delete_and_insert` 签名：`delete_where: str` → `delete_conditions: Optional[List[Dict]]`
    - DELETE 失败时**改为回滚 + `success: False` 上抛**，不再静默吞
    - `table_name` 和 `all_fields` 同样过 `_validate_identifier`（深度防御）
  - `main.py`：把字符串拼接循环改为构造 `delete_conditions` 字典列表，传给 `db.delete_and_insert`
- **验证**：`_diag_c4.py` 17 项断言全过：
  - 正常 IN / 范围 → `?` 占位符 ✓
  - 注入值 `"1' OR '1'='1'; DROP TABLE x; --"` → 整串作为参数传入，SQL 字符串里找不到 `DROP TABLE` ✓
  - 注入字段名 `BUKRS]; DROP TABLE x; --` → 校验阶段 ValueError，cursor 完全没收到 ✓
  - 操作符白名单外（UNION） → 拒绝 ✓
  - 非法 conditions → `delete_and_insert` 返回 `success: False`，不再继续 INSERT ✓
- **兼容性**：唯一变严格的是 DELETE 失败时 fail-fast（与 C5 行为一致）
- **影响面**：仅 `delete_and_insert` + 唯一调用方 `main.py` REPLACE 模式分支

---

## [Unreleased] — 2026-06-05

今日集中修复了三类关键问题，每个修复独立成分支，互不影响 `main`。

### Fixed

#### 1. 凭证硬编码（C1，安全高危）
- **分支**：`fix/c1-credentials`
- **提交**：`559f422`
- **问题**：`config.py` 里写死了 SAP 默认用户名 `HT035` 和明文密码 `Huatech@2025`，任何人 clone 仓库都能拿到生产账号。
- **修复**：
  - `config.py` 改为只读环境变量；不再提供"回退默认值"。
  - 新增 `.env.example` 模板，README 引导用户复制为 `.env`。
  - `.env` 加入 `.gitignore`，杜绝误提交。
  - 启动时若关键环境变量缺失，直接 `RuntimeError` 退出，不允许"软启动"。
- **影响**：仓库即使意外泄露也不再含明文凭证。

#### 2. 原子保存 + ALTER 失败传播（C2 + C5，数据完整性）
- **分支**：`fix/c2-c5-data-integrity`
- **提交**：`0aac677`
- **问题**：
  - C2：`save_json` 直接 `open(path, "w")` 写，覆盖过程中崩溃会留下半截 JSON，下次启动读不出来。
  - C5：`db_client.ensure_column_widths` 在 `ALTER TABLE` 失败时只记日志，调用方继续走"成功"路径，导致 SAP 端字段被截断、对账丢数据。
- **修复**：
  - C2：`save_json` 改为 **tmp + fsync + os.replace** 模式，崩溃只会留 `.tmp` 文件，主文件始终完整。
  - C5：`ensure_column_widths` 收集每个失败列，`return {success: False, failures: [...], ...}`；三处调用方（C5-A/B/C）拿到 `success=False` 后立即终止本次同步、回滚事务、回退任务状态，避免"假成功"。
- **影响**：进程崩溃不再破坏配置；列宽变更失败时不会写脏数据到 SQL Server。

#### 3. RFC Excel 导出丢失中文描述
- **分支**：`fix/rfc-excel-export-descriptions`
- **提交**：`2f2e694`
- **问题**：通用 RFC 页面查询时表头带中文描述（如 `VKORG 销售组织`），但导出 Excel 时退回到裸字段名。
- **根因**：`/api/rfc/export` 和 `_execute_rfc_task` 在生成 Excel 表头时没读 `field_descriptions`，只用了字段名。
- **修复**：
  - `/api/rfc/export`：从 `rfc_execute_cache/{uuid}.json` 读 `field_descriptions` 拼表头。
  - `_execute_rfc_task`：从 `rfc_configs.json` 中对应配置读 `field_descriptions` 拼表头。
  - 兜底用 `field_descriptions` 缺失时只用字段名，保证不报错。
- **影响**：Excel 导出与前端查询展示一致，便于业务核对。

### Changed / 配套

| 文件 | 改动 |
|------|------|
| `PROJECT.md` | 新增 2026-06-05 章节，详细记录三个修复的症状 / 根因 / 方案 / 风险 / 回滚。 |
| `README.md` | 「安全注意」小节补充 `.env` 使用指引。 |
| `CHANGELOG.md` | 本文件，首次创建。 |
| `.gitignore` | 新增 `.env`、`.env.*.local`、临时 xlsx 等条目。 |

### Security

- 修复前：仓库含明文生产凭证，任何有读权限的人都能登录 SAP。
- 修复后：凭证仅存于本地 `.env`（已 gitignore），仓库本身零秘密。

### Risk & Rollback

- 三个修复均向后兼容。
- C2/C5 不需要回滚，除非线上发现 `save_json` 写性能瓶颈（fsync 会增加毫秒级开销）。
- C1 升级后首次启动必须先准备 `.env`，否则会拒绝启动——已在 README 强调。

---

## 历史版本

无（首个 CHANGELOG 版本）。
