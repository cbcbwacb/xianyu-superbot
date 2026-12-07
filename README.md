# 🐟 Xianyu SuperBot

[![GitHub Stars](https://img.shields.io/github/stars/cbcbwacb/xianyu-superbot?style=flat&logo=github)](https://github.com/cbcbwacb/xianyu-superbot/stargazers)
[![GitHub Issues](https://img.shields.io/github/issues/cbcbwacb/xianyu-superbot?logo=github)](https://github.com/cbcbwacb/xianyu-superbot/issues)
[![Docker Compose](https://img.shields.io/badge/Docker%20Compose-源码构建-blue?logo=docker)](#-快速开始)
[![Python](https://img.shields.io/badge/Python-3.11+-green?logo=python)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-AGPL--3.0-blue.svg)](LICENSE)

## 📋 项目概述

**Xianyu SuperBot** 是一款基于 **FastAPI + SQLite (WAL) + Playwright + Chrome 扩展协同** 的高性能闲鱼智能客服与自动化运营系统。

系统围绕**多账号长效保活、高并发异步消息处理、智能 AI 回复与自动发货闭环**深度重构，提供现代化的 Web 管理后台、实时 SSE 推送、Chrome 浏览器无感同步扩展与容器化一键部署方案。

> **⚠️ 重要提示：本项目采用 AGPL-3.0 开源协议，仅供学习与技术研究使用，请勿用于任何违法违规或违反平台规则的场景。使用前请阅读[许可与免责声明](#️-许可与免责声明)。**

---

## ✨ 核心特性

### 1. 统一认证与 Cookie 长效保活体系
- **版本化加密快照**：Cookie 与会话状态采用 Fernet 加密存储与乐观锁版本控制，防止旧请求覆盖新登录会话。
- **多链路自动续期**：支持常规 MTOP 保活、长期登录凭证续登、专用浏览器后台续登与人工验证无缝接管。
- **Chrome 同步扩展（`browser-extension/`）**：支持与日常浏览器配对，零侵扰自动检测登录态并在会话失效时自动刷新同步。

### 2. 智能客服与多模型 AI 回复
- **统一意图识别**：结合商品详情、历史对话上下文与议价轮数，一次调用完成意图判断与回复生成。
- **多厂商模型支持**：内置 OpenAI / OpenAI Responses / Gemini / Anthropic / Azure OpenAI / DashScope / Ollama 及任意 OpenAI-compatible 接口。
- **分层回复策略**：支持指定商品回复、文本/图片关键词回复、黑名单与消息过滤规则、默认兜底回复及防抖合并。

### 3. 全链路自动发货与运营协同
- **多形态自动发货**：支持文本、卡密/批量数据预占、API 回调、图片发货与多规格精准匹配，内置防重复发货与待确认补发机制。
- **商品与订单管理**：自动同步商品与订单详情、实时订单状态追踪、定时自动擦亮、自动评价与求小红花。
- **多渠道实时告警**：支持微信、QQ、钉钉、飞书、Telegram、Bark、邮件与自定义 Webhook 并行推送。

### 4. 高性能与高并发架构优化
- **SQLite 极致调优**：开启 `WAL`、`synchronous=NORMAL`、`temp_store=MEMORY`、`64MB` 页缓存与 `256MB` mmap，补齐 16+ 高频联合索引，热路径配置与加密快照内置内存缓存。
- **全链路异步去阻塞**：LLM 请求、SMTP 邮件与文件清理全异步化，连接池复用；SSE 订单/聊天推送采用纯异步 `asyncio.Queue`，高并发零线程池阻塞。
- **轻量日志与零泄漏**：日志读取采用 EOF 分块倒序读取，支持 10MB 轮转自动恢复；Playwright 驱动与内存缓存均带上限回收与清理机制。

---

## 🔐 部署前必读

- `docker-compose.yml` 中的默认管理员密码和 JWT 密钥仅用于本地体验，正式或联网部署前**必须修改**。
- 不要将 `5900`（VNC）和 `6080`（noVNC）直接暴露到公网；远程维护请通过防火墙、内网穿透或可信网络访问。
- 对外开放 Web 管理端时，请务必前置 HTTPS 反向代理并做好访问控制。
- `data/`、`logs/`、`backups/` 和 `global_config.yml` 包含运行数据与敏感凭据，切勿提交到 Git 或公开分享。

在仓库根目录创建 `.env`，至少覆盖以下配置：

```dotenv
ADMIN_PASSWORD=replace-with-a-strong-password
JWT_SECRET_KEY=replace-with-a-long-random-string
```

更多安全规范与漏洞反馈方式见 [Security Policy](SECURITY.md)。

---

## 🚀 快速开始

### 方式一：Docker Compose（推荐）

```bash
git clone https://github.com/cbcbwacb/xianyu-superbot.git
cd xianyu-superbot
docker compose up -d --build
```

默认访问地址：
- Web 管理后台：`http://localhost:9000`
- API 文档：`http://localhost:9000/docs`
- 健康检查：`http://localhost:9000/health`

首次初始化的默认管理员账号为 `admin` / `admin123`，首次登录后请立即修改密码。持久化目录为 `data/`、`logs/` 和 `backups/`。

### 方式二：本地 Python 运行

```bash
git clone https://github.com/cbcbwacb/xianyu-superbot.git
cd xianyu-superbot

python3 -m venv venv
source venv/bin/activate  # Windows 使用 venv\Scripts\activate

pip install --upgrade pip
pip install -r requirements.txt
playwright install chromium

python Start.py
```

默认访问地址：`http://localhost:8090`

> 更多部署选项（国内镜像源、Windows 脚本、多架构构建与环境变量说明）见 [部署与运行指南](docs/deployment.md)。

---

## 🧩 Chrome 浏览器同步扩展

项目内置轻量 Chrome 扩展，位于 `browser-extension/` 目录：

1. 在 Chrome 中打开 `chrome://extensions/`，开启右上角 **开发者模式**。
2. 点击 **加载已解压的扩展程序**，选择本仓库的 `browser-extension` 目录。
3. 在 Xianyu SuperBot 后台生成账号配对码，填入扩展即可开启一键同步与自动会话恢复。

详细说明见 [扩展使用指南](browser-extension/README.md) 和 [统一认证说明](docs/unified-auth.md)。

---

## 🤖 AI 回复配置

后台支持按账号独立配置 AI 回复参数（`model_name` / `api_key` / `base_url` / `api_type`），支持：
- OpenAI / OpenAI Responses API
- Google Gemini
- Anthropic Claude
- Azure OpenAI
- 阿里云 DashScope / Ollama / 任意 OpenAI-compatible 第三方中转

详细配置项见 [配置说明](docs/configuration.md)。

---

## 📖 文档导航

| 文档 | 内容 |
| --- | --- |
| [部署与运行指南](docs/deployment.md) | Docker、本地运行、环境要求与多架构构建 |
| [配置说明](docs/configuration.md) | 环境变量、`global_config.yml`、AI 回复与目录说明 |
| [使用指南](docs/usage.md) | 账号接入、关键词回复、AI 客服与自动发货 |
| [统一认证与保活说明](docs/unified-auth.md) | 版本化 Cookie 快照、自动续登与浏览器扩展机制 |
| [常见问题](docs/faq.md) | 端口、数据库、WebSocket、Playwright 与排障 |
| [安全政策](SECURITY.md) | 安全边界与漏洞报告方式 |

---

## 🏗️ 技术架构

```text
┌──────────────────────────────────────────────────────────┐
│           Web 管理后台 (FastAPI + Static + SSE)           │
│       账号管理 / 在线客服 / 订单追踪 / 实时日志 / 统计      │
└────────────────────────────┬─────────────────────────────┘
                             │
┌────────────────────────────▼─────────────────────────────┐
│             CookieManager & Unified Auth Store           │
│     多账号生命周期 / 加密 Cookie 快照 / 自动保活与续登       │
└────────────────────────────┬─────────────────────────────┘
                             │
┌────────────────────────────▼─────────────────────────────┐
│                 XianyuLive (多账号异步实例)                │
│         WebSocket 实时监听 / 防抖合并 / 自动发货引擎        │
└─────────────────┬──────────────────────┬─────────────────┘
                  │                      │
┌─────────────────▼──────────┐  ┌────────▼─────────────────┐
│       AIReplyEngine        │  │    FileLogCollector      │
│  连接池异步 LLM / 上下文记忆 │  │  异步日志轮转 / EOF 倒读   │
└─────────────────┬──────────┘  └────────┬─────────────────┘
                  │                      │
┌─────────────────▼──────────────────────▼─────────────────┐
│                 SQLite 3 (WAL + 高频索引)                 │
│        账号凭据 / 聊天记录 / 订单 / 商品 / 卡密规则         │
└──────────────────────────────────────────────────────────┘
```

---

## 🤝 贡献指南

欢迎通过 [Issues](https://github.com/cbcbwacb/xianyu-superbot/issues) 和 Pull Request 参与共建：

1. Fork 本仓库：`https://github.com/cbcbwacb/xianyu-superbot`
2. 创建特性分支：`git checkout -b feature/your-feature`
3. 编写代码并运行测试套件：`python -m unittest discover -s tests -p "test_*.py"`
4. 提交清晰的 Commit 并发起 Pull Request

提交前请确保不包含任何真实 Cookie、Token、密钥、数据库文件或敏感日志。

---

## ⚖️ 许可与免责声明

本项目采用 **GNU Affero General Public License v3.0（AGPL-3.0）** 开源协议，详见 [LICENSE](LICENSE)。

- 本项目为独立开源项目，与闲鱼、阿里巴巴及其关联公司无任何隶属、授权或合作关系。
- 本项目仅供个人学习、自动化技术研究与效率探索使用，请勿用于任何违法违规或损害他人合法权益的用途。
- 使用者需自行承担部署、配置与运行过程中产生的一切风险与责任，并遵守当地法律法规及平台服务条款。
