# SAPTableSync

> 基于 SAP 标准 RFC 函数 `RFC_READ_TABLE` 的通用数据同步工具，无需 ABAP 开发，即可读取任意 SAP 数据库表并同步到 SQL Server。

[English](README.md) | 简体中文

---

## 🎯 解决什么问题

企业 SAP 运维中，数据同步是个老大难：

- ❌ 临时要个数，得走 IT 排期，等半天
- ❌ 每次月结，导数据的人比做账的人还忙
- ❌ 换了 SAP 系统，旧的同步工具全得重写

SAPTableSync 的思路很简单：**用 SAP 标准 RFC 函数 `RFC_READ_TABLE` 读取任意表，你只管点「确认」，数据自己跑。**

---

## ✨ 核心功能

| 功能 | 说明 |
|------|------|
| 📋 **表配置管理** | 预定义要同步的 SAP 表（表名 + 字段 + WHERE 条件模板） |
| 👁️ **数据预览** | 先拉 200 行给你看，确认无误再上传 |
| 📥 **数据同步** | SAP → SQL Server，支持分批写入 + 进度跟踪 |
| 🔍 **数据查询** | 从数据库查询历史数据，支持 Excel 导出 |
| 🔄 **定时任务** | 每天/每周/每月自动跑，月结不用熬夜守 |
| 👥 **多客户端管理** | 同时管理多个 SAP 系统连接配置 |

---

## 🔧 技术栈

- **后端**：Python 3.11 + FastAPI + Uvicorn
- **调度器**：APScheduler
- **SAP 连接**：pyrfc（需 SAP NW RFC SDK）
- **数据库**：pyodbc → SQL Server
- **Excel 导出**：openpyxl
- **前端**：纯 HTML/CSS/JS（零依赖）

---

## 🚀 快速部署

### 环境要求

- Python 3.11+
- SAP NW RFC SDK（Linux / Windows）
- SQL Server
- SAP 系统（支持 RFC 连接）

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

### 2. 配置 SAP 连接

启动后在前端界面添加 SAP 客户端配置（主机、实例号、用户名、密码）。

### 3. 运行

```bash
python main.py
```

访问 `http://localhost:8001`

---

## ⚙️ 配置示例

### 表配置

```json
{
  "name": "会计凭证行项目",
  "sap_table": "BSEG",
  "fields": ["BUKRS", "BELNR", "GJAHR", "BUZEI", "HKONT", "DMBTR"],
  "where_template": "BUKRS = '{bukrs}' AND BLDAT >= '{date_from}' AND BLDAT <= '{date_to}'",
  "target_table": "SAP_BSEG",
  "key_fields": ["BUKRS", "BELNR", "GJAHR", "BUZEI"],
  "sync_mode": "merge"
}
```

### 同步模式

- **merge**：UPSERT 模式，存在则更新，不丢历史数据
- **replace**：先删后插，简单但可能丢数据

---

## 🔒 安全注意

- `clients.json` 包含 SAP 凭证，**不要提交到 Git**（已加入 `.gitignore`）
- 生产环境建议将密码移至环境变量或密钥管理服务
- 前端暂无认证，生产部署建议加 Nginx 基础认证或 JWT

---

## 📝 项目结构

```
SAPTableSync/
├── main.py              # FastAPI 主程序
├── sap_client.py        # RFC_READ_TABLE 封装
├── db_client.py         # SQL Server 客户端
├── config.py            # 配置常量
├── requirements.txt     # Python 依赖
├── static/              # 前端静态文件
│   ├── index.html
│   ├── app.js
│   └── styles.css
└── scheduled_task_logs/  # 定时任务日志
```

---

## 📄 开源协议

MIT License

---

## 🤝 贡献

Issue 和 PR 欢迎！如果是重大变更，请先开 Issue 讨论。
