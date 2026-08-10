<p align="center">
  <img src="nas_ai_service/static/brand/logo/atlas-logo-wordmark.jpg" alt="Atlas" width="560">
</p>

# Atlas · NAS AI

Atlas 是 NAS AI 管理台的产品品牌，定位为“你的私人知识地图”。NAS AI 是一个面向自托管 NAS 资料的轻量知识服务。它可同时连接多个本地目录或 SMB、WebDAV、SFTP 远程 NAS，按 1–60 分钟周期增量读取变更，建立 SQLite FTS5 全文索引，可选地用大模型整理为 Markdown Wiki，并通过目录级 API 将知识安全提供给 Agent。

## 已实现功能

- 用户名和密码登录的中文 Web 管理台。
- 管理多个数据源，支持本地目录、SMB、WebDAV 和 SFTP。
- 远程数据源可关联服务器已有的只读挂载并按需读取，不保存完整副本；仍可显式选择 rclone 本地镜像兼容模式，默认每 5 分钟增量检查。
- 配置 OpenAI-compatible Chat Completions 或 Anthropic-compatible Messages 模型。
- 模型支持 API Key、Bearer Token 和无认证的本地/内网端点；凭据使用 AES-GCM 加密保存。
- 按 NAS 子目录创建独立知识库，选择 Wiki/原文检索策略和模型。
- 后台索引与 Wiki 编译任务，支持查看进度、结果和错误。
- 知识查看页：统计、文档清单和目录内检索预览。
- 控制台知识关系图：按知识库查看已发布 Wiki 的文档—主题关系。
- 为不同 Agent 发放独立 API Key，配置知识库范围、操作权限、过期时间和限速。
- Agent API 支持检索、上下文查询、文档清单、状态和关系图谱。
- 操作审计：记录登录、配置、同步和 Agent 调用元数据，不保存密码、密钥或查询正文。
- 保留原有 `/search`、`/query`、`/wiki/*`、`/admin/*` 和 Hermes MCP 兼容入口。

NAS AI 当前是早期自托管项目，不是已完成实体本体建模的知识图谱平台，也没有内置向量数据库。`query` 端点返回可供 Agent 使用的可引用上下文，最终答案由 Agent 生成。

## 架构

```mermaid
flowchart LR
  NAS["本地 / SMB / WebDAV / SFTP"] -->|"只读连接 + 增量检查"| Source["多 NAS 数据源"]
  Source -->|"推荐：已有只读挂载"| Mount["按需读取\n不保存完整副本"]
  Source -->|"可选：兼容模式"| Cache["每数据源本地镜像"]
  Mount --> Index["SQLite FTS5 原文索引"]
  Cache --> Index
  Index --> KB["目录知识库"]
  LLM["可选大模型"] --> Wiki["Markdown Wiki"]
  Index --> Wiki
  KB --> API["范围化 Agent API"]
  Wiki --> API
  Admin["Web 管理台"] --> Source
  Admin --> KB
  Admin --> LLM
  API --> Agent["Hermes / 其他 Agent"]
```

配置和权限保存在独立的 `control.sqlite`，原文索引和 Wiki FTS 保存在 `index.sqlite`。不同数据源在索引中使用隔离命名空间，同名目录不会互相覆盖。远程连接始终只读，不会上传、修改或删除 NAS 原始文件。推荐的挂载模式直接读取运维侧已经建立的只读挂载；镜像模式才会在服务器保存完整副本。

## 环境要求

- Python 3.11–3.13；当前固定的 Pydantic 组合不支持 Python 3.14。
- SQLite 需支持 FTS5。
- 可读的 NAS 服务器挂载目录。
- 如需 SMB、WebDAV 或 SFTP，服务器需安装现代版本的 `rclone` 并确保 Uvicorn 运行账号可执行。选择“已有只读挂载”时，应先由运维侧建立只读 WebDAV/SMB/SFTP 挂载，并确保服务账号可读、不可写；NAS AI 不会自行获取额外挂载权限。已验证 rclone 版本为 1.67.0，可通过 `NAS_AI_RCLONE_BINARY` 固定可执行文件，避免误用发行版自带旧版本。
- 可选大模型 HTTP API。不配置时使用本地启发式规则。

## 本地启动

```bash
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

在仓库外准备测试资料目录，然后设置环境变量。以下值都是示例，请为自己的环境生成独立密钥：

```bash
export NAS_AI_SOURCE_ROOT=/tmp/nas-ai-dev/source
export NAS_AI_OUTPUT_ROOT=/tmp/nas-ai-dev/output
export NAS_AI_WIKI_ROOT=/tmp/nas-ai-dev/wiki
export NAS_AI_SCHEMA_ROOT=/tmp/nas-ai-dev/schema
export NAS_AI_INDEX_DB=/tmp/nas-ai-dev/index.sqlite
export NAS_AI_CONTROL_DB=/tmp/nas-ai-dev/control.sqlite
export NAS_AI_SOURCE_CACHE_ROOT=/tmp/nas-ai-dev/sources
export NAS_AI_RCLONE_BINARY=/usr/local/bin/rclone
export NAS_AI_MASTER_KEY='replace-with-a-base64-encoded-32-byte-key'
export NAS_AI_SETUP_TOKEN='replace-with-a-one-time-setup-token'
export NAS_AI_API_TOKEN='replace-with-a-legacy-api-token'
export NAS_AI_COOKIE_SECURE=false
export NAS_AI_AUTO_SYNC_ENABLED=false
python -m uvicorn nas_ai_service.main:app --host 127.0.0.1 --port 8088
```

生成服务主密钥和首次设置令牌：

```bash
python3 -c 'import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())'
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

访问 `http://127.0.0.1:8088/login`，用 `NAS_AI_SETUP_TOKEN` 创建首个管理员。首次成功后，该令牌不再能创建第二个首管理员；仍建议从生产环境移除它并重启服务。

生产必须通过 HTTPS 访问，并保持 `NAS_AI_COOKIE_SECURE=true`。

生产默认关闭匿名 `/docs`、`/openapi.json`、`/legacy` 和兼容 `/graph` 页面。仅在受控迁移或开发环境中临时设置 `NAS_AI_DOCS_ENABLED=true` 或 `NAS_AI_LEGACY_UI_ENABLED=true`，并通过反向代理继续限制访问。

增量索引默认设置 `NAS_AI_HASH_ON_UNCHANGED=true`，即使文件大小和修改时间没有变化，也会用内容摘要确认是否需要更新，优先保证知识正确性。对超大只读归档确需降低扫描开销时可以关闭，但会重新引入“同大小且保留修改时间的内容变化无法发现”的风险。

## 管理台配置顺序

1. 在“NAS 数据源”创建本地目录或 SMB、WebDAV、SFTP 连接。远程连接推荐选择“已有只读挂载”，并填写与远程目录对应的服务器挂载路径；只有明确需要离线副本时才选择“本地镜像”。设置 60–3600 秒的检查间隔并测试连接。
2. 在“大模型”添加模型，选择 API Key、Bearer Token 或无认证；如果只需基础索引，可跳过。
3. 在“知识库”选择数据源和子目录，启用自动增量同步后执行首次同步。
4. 在“知识查看”确认文档和检索结果，在“知识关系图”查看主题关联。
5. 在“Agent API”选择可访问的知识库和操作，生成密钥。当前密钥会使用服务主密钥加密保留，仅管理员可在后台再次查看；停用或过期不会删除密钥。

升级前已创建的历史密钥只保存了不可逆摘要，仍可继续使用，但无法恢复原值；管理员轮换后，新密钥会进入加密保留。轮换会让旧密钥立即失效，并以新密钥替换当前保留值。

WebDAV 支持匿名只读地址；SMB 和 SFTP 必须填写用户名。目录超过 200 项时，选择器可继续点击“加载更多目录”分页浏览。

管理台首页的文档和检索片段数量按当前启用知识库的目录范围去重统计；父目录知识库已经覆盖的子目录不会重复计算。服务启动、知识库配置变更和目录同步后，会删除已不属于任何启用知识库的旧索引记录及对应生成 Wiki，但不会删除或修改 NAS 原始文件。首次部署这一行为到已有环境前，应先备份 `index.sqlite` 和 Wiki 目录。

## Agent API

下面的 `team-docs` 是管理台中设置的知识库 slug，`AGENT_KEY` 是分配给该 Agent 的范围化密钥。

```bash
BASE='https://nas-ai.example.com'
AGENT_KEY='replace-with-agent-key'

curl "$BASE/api/v1/knowledge-bases" \
  -H "Authorization: Bearer $AGENT_KEY"

curl -X POST "$BASE/api/v1/team-docs/search" \
  -H "Authorization: Bearer $AGENT_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"query":"故障处理","limit":5}'

curl -X POST "$BASE/api/v1/team-docs/query" \
  -H "Authorization: Bearer $AGENT_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"query":"VPN 无法连接","question":"应该如何排查？","limit":3,"response_mode":"compact","max_context_chars":6000}'
```

| 端点 | 所需权限 | 用途 |
| --- | --- | --- |
| `GET /api/v1/knowledge-bases` | 有效密钥 | 列出当前 Agent 被授权的知识库 |
| `POST /api/v1/{slug}/search` | `search` | 返回范围内 Wiki/原文结果 |
| `POST /api/v1/{slug}/query` | `query` | 返回结果、引用和可供 Agent 使用的 context |
| `GET /api/v1/{slug}/documents` | `status` | 分页查看范围内文档元数据 |
| `GET /api/v1/{slug}/status` | `status` | 查看索引/Wiki 统计 |
| `GET /api/v1/{slug}/graph` | `graph` | 返回范围内关系节点和边 |

### Agent Skill 获取

管理台“使用指南”提供 `nas-ai-knowledge` Skill 的下载入口。Agent 也可以直接读取以下公开接口；Skill 包只包含说明、参考文件和紧凑查询脚本，不包含任何 API Key 或模型密钥：

| 接口 | 用途 |
| --- | --- |
| `GET /api/v1/skills/nas-ai-knowledge` | 获取 Skill 清单、文件列表、SHA-256 和下载地址 |
| `GET /api/v1/skills/nas-ai-knowledge/SKILL.md` | 直接读取 Agent 指令 |
| `GET /api/v1/skills/nas-ai-knowledge/download` | 下载完整 `nas-ai-knowledge.zip` |

下载 Skill 不需要登录；查询知识库仍必须使用管理台单独创建的范围化 Agent API Key。

Agent 建议把 `query` 的 `limit` 设为 3 并使用 `response_mode=compact`：正文只在 `context` 中出现一次，`results` 仅保留来源元数据；`max_context_chars` 可在 500–30000 之间限制上下文长度。省略 `response_mode` 时仍返回兼容旧客户端的完整结构和原有默认数量。

API Key 不能跨越其授权的目录；尝试访问其他知识库或未授权操作会返回 `403`。当前限速计数保存在单个服务进程内；多 worker/多实例部署前需换成共享限速存储。

## 兼容 API

原有路由保留，使用 `NAS_AI_API_TOKEN` 作为 Bearer Token：

- `GET /health`
- `POST /search`
- `POST /query`
- `POST /wiki/search`
- `POST /wiki/query`
- `GET /wiki/graph`
- `POST /admin/reindex`
- `POST /admin/compile`
- `POST /admin/wiki/publish`
- `GET /admin/coverage`
- `GET /admin/auto/status`
- `POST /admin/auto/run`

`NAS_AI_API_TOKEN` 为空时，除公开健康检查外的兼容 API 会返回 `503`，不会默认放行。新 Agent 建议使用范围化 `/api/v1` 密钥，不要共享全局兼容 Token。

## Hermes 范围化接入

Hermes MCP 会优先使用管理台创建的 Agent API Key。在 `~/.hermes/.env` 配置：

```bash
NAS_AI_BASE_URL=https://nas-ai.example.com
NAS_AI_AGENT_API_KEY=replace-with-the-agent-api-key
NAS_AI_KNOWLEDGE_BASE=team-docs
```

`NAS_AI_AGENT_API_KEY` 和 `NAS_AI_KNOWLEDGE_BASE` 必须成对配置。此模式下，健康检查、检索和查询都只能访问该密钥获授权的知识库。`nas_ai_reindex`、`nas_ai_compile_wiki` 和 `nas_ai_publish_wiki_run` 属于管理操作，仍需额外配置 `NAS_AI_API_TOKEN`。未配置范围密钥时，保持原有兼容行为。

## 测试

```bash
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m compileall -x '(^|/)\._' nas_ai_service hermes_mcp tests
node --check nas_ai_service/static/login.js
node --check nas_ai_service/static/admin.js
git diff --check
```

测试使用临时目录、临时 SQLite 和模拟文档，不访问真实 NAS 或模型 API。

## 生产安全要求

- 只通过 HTTPS 暴露管理台和 API，并限制管理端口的网络访问。
- NAS 数据源使用只读挂载和最小权限系统账号。
- `NAS_AI_MASTER_KEY`、`NAS_AI_SETUP_TOKEN`、`NAS_AI_API_TOKEN` 和 Agent/LLM 密钥必须由 Secret 管理系统提供，不写入代码、Git、systemd unit 或日志。
- 备份 `control.sqlite` 时也必须安全备份对应的主密钥；丢失主密钥将无法解密已保存的模型凭据。
- 轮换主密钥前需实现可审计的重加密迁移；不要直接替换环境变量。
- 管理员密码至少 12 位，并包含至少三类字符。
- 已提供 Python 3.11–3.13 CI、Dependabot、`SECURITY.md` 和 `CONTRIBUTING.md`。正式开源前仍需由仓库所有者选择并确认 `LICENSE`，完成许可证审计和真实部署中的反向代理安全配置。

## 目录

- `nas_ai_service/main.py`：FastAPI 应用、兼容 API 和页面入口。
- `nas_ai_service/auth*.py`：首次初始化、登录、Session 和 CSRF。
- `nas_ai_service/control_db.py`：管理库 schema 和审计事件。
- `nas_ai_service/management.py`：NAS、模型和知识库配置。
- `nas_ai_service/remote_sources.py`：远程数据源、rclone 安全临时配置和本地缓存刷新。
- `nas_ai_service/api_clients.py` / `agent_api.py`：Agent 密钥、范围授权和 `/api/v1`。
- `nas_ai_service/indexer.py` / `wiki.py`：文档索引、Wiki 编译、检索和图谱。
- `nas_ai_service/sync_jobs.py`：后台知识库同步任务。
- `nas_ai_service/static/`：登录和管理台的原生 HTML/CSS/JavaScript。
- `hermes_mcp/nas_ai_mcp.py`：保留的 Hermes 兼容客户端。
- `docs/OPERATIONS.md`：部署、备份、更新和排障。
