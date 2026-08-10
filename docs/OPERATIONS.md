# NAS AI 操作文档

## 目标架构

```mermaid
flowchart LR
  NAS["多个 NAS\n本地/SMB/WebDAV/SFTP"] --> Source["只读数据源\n1–60 分钟增量检查"]
  Source -->|"推荐"| Mount["已有只读挂载\n按需读取"]
  Source -->|"兼容选项"| Cache["远程源本地镜像\n/var/lib/nas-ai/sources"]
  Mount --> Index["原文抽取与 SQLite FTS 索引\n/var/lib/nas-ai/index.sqlite"]
  Cache --> Index
  Index --> Compile["Wiki Compiler\n摘要/标签/行动项/风险/引用来源"]
  Compile --> Staging["/srv/nas-ai/wiki/_staging/run_id\n待审核 Markdown"]
  Staging --> Publish["/srv/nas-ai/wiki\n正式 Wiki"]
  Publish --> API["NAS AI API\n8088 / 18088"]
  API --> Hermes["Mac Hermes MCP\nnas_ai"]
  API --> Web["Web 管理页面"]
  LLM["可选大模型 API\nOpenAI-compatible"] -.-> Compile
```

## 目录约定

- `/opt/nas-ai`: 服务代码目录。
- `/srv/nas-ai/source`: NAS WebDAV 只读挂载点。
- `/srv/nas-ai/wiki`: 正式 Wiki Markdown 输出。
- `/srv/nas-ai/wiki/_staging/<run_id>`: 编译预览区。
- `/srv/nas-ai/schema`: 编译规则和页面结构说明。
- `/var/lib/nas-ai/index.sqlite`: 原始索引与 Wiki 检索库。
- `/var/lib/nas-ai/control.sqlite`: 用户、Session、NAS/模型/知识库配置、Agent 密钥摘要和审计事件。
- `/var/lib/nas-ai/sources/<source_id>`: SMB/WebDAV/SFTP 镜像模式的本地工作目录，保存可丢弃的远程副本，不是 NAS 原始数据；已有只读挂载模式使用数据源单独配置的服务器挂载路径。
- `/usr/local/bin/rclone`: 推荐固定的现代 rclone 可执行文件；通过 `NAS_AI_RCLONE_BINARY` 指定，避免系统旧版本导致 WebDAV 认证兼容问题。
- `/etc/nas-ai.env`: 服务环境变量。

## 首次部署和登录

1. 安装 Python 3.11–3.13，在 `/opt/nas-ai/.venv` 安装 `requirements.txt`。如使用 SMB、WebDAV 或 SFTP，另行安装 rclone。选择“已有只读挂载”时，先用独立的 systemd mount/service 建立只读挂载，不要放宽 NAS AI Web 服务自身的系统安全隔离。
2. 按 `nas-ai.env.example` 配置 `/etc/nas-ai.env`。`NAS_AI_MASTER_KEY`、`NAS_AI_SETUP_TOKEN` 和兼容 `NAS_AI_API_TOKEN` 必须独立生成。
3. 确保 `/var/lib/nas-ai`、`/srv/nas-ai/wiki`、`/srv/nas-ai/schema` 和 `/srv/nas-ai/output` 可由 systemd 服务账号写入，且不对其他系统用户开放。
4. 启动服务，通过 HTTPS 访问 `/login`，填写首次设置令牌并创建管理员。
5. 初始化成功后，从生产环境移除 `NAS_AI_SETUP_TOKEN`并重启服务。

管理台的 Session Cookie 在生产应保持 `NAS_AI_COOKIE_SECURE=true`。如果绕过 HTTPS 用 HTTP 直接打开，浏览器不会发送 Secure Cookie，这是预期的安全行为。

### HTTPS 与证书

- 对外或使用正式域名的入口应由反向代理配置受浏览器信任的证书，并建立自动续期与到期监控；不要长期依赖浏览器手工放行自签名证书。
- 仅内网使用时，可由组织内部 CA 签发服务器证书，并通过设备管理把根证书安装到所有访问终端的受信任证书库。
- 证书的主机名必须覆盖管理员实际访问的域名，完整下发中间证书链；证书更新后应重新加载反向代理并从未预先放行的客户端验证。
- `verify_tls=false` 或 rclone 的跳过证书验证只适用于隔离环境中的临时排障，不能用于解决管理台地址栏“不安全”提示。
- 更换证书不需要修改 NAS AI 数据库或重新初始化管理台；操作前应备份反向代理配置和现有证书，并保留可回滚副本。

### 备份

- `index.sqlite` 可由 NAS 原文重建，但重建成本可能较高。
- `control.sqlite` 包含用户、配置、授权和加密密文，必须纳入受控备份。
- `NAS_AI_MASTER_KEY` 必须与数据库分开备份。丢失主密钥时，已保存的模型 API Key 无法恢复。
- 当前未实现主密钥重加密迁移；不得在原有密文存在时直接替换 `NAS_AI_MASTER_KEY`。

## 日常操作

Web 页面：

- `https://nas-ai.example.com/login`: 登录和首次初始化。
- `https://nas-ai.example.com/admin`: 多 NAS、模型、知识库、知识关系图和 Agent API 管理台。
- `/legacy` 和兼容 `/graph` 默认关闭；仅在迁移期显式设置 `NAS_AI_LEGACY_UI_ENABLED=true` 后使用。
- `/docs`、`/redoc` 和 `/openapi.json` 默认关闭；仅在受控开发环境显式设置 `NAS_AI_DOCS_ENABLED=true`。

管理台知识库自动同步：

- 每个数据源可设置 60–3600 秒增量检查周期，默认 300 秒。
- 管理台新建远程数据源时推荐“已有只读挂载”：WebDAV 配置继续用于测试连接和选择远程目录，索引直接读取管理员填写的服务器只读挂载路径，不执行 `rclone sync`。
- 从旧版本升级的既有远程数据源保持“本地镜像”兼容模式。切换前先确认远程目录与服务器挂载路径一一对应，并验证服务账号对该路径可读、不可写。
- 只读挂载仍会通过网络读取需要哈希或抽取的文件内容，但 NAS AI 不保存完整远程副本；挂载生命周期、目录缓存和故障恢复由独立的系统服务负责。
- 只有启用“自动增量同步”的知识库会被调度。
- 一个远程 NAS 失败不会把其他数据源标记为失败；查询仍使用上次成功索引。
- 首页统计只计算当前启用知识库覆盖的唯一文档和检索片段，重叠目录不会重复计数。
- 服务启动、知识库配置变更和知识库同步后会对账索引范围；不再属于任何启用知识库的原文索引、FTS 片段和生成 Wiki 会被删除，NAS 原始文件不会被修改。
- 首次升级到带范围对账的版本前必须备份 `index.sqlite` 和 Wiki 目录。没有任何知识库配置的兼容部署不会在启动时自动清空全局索引；创建第一个知识库后才按其目录范围收敛。
- WebDAV 返回 401 但同一凭据直接 `PROPFIND` 成功时，应检查服务实际使用的 `rclone version` 和 `NAS_AI_RCLONE_BINARY`；本项目已验证 rclone 1.67.0，不应回退到 Ubuntu 自带的 1.53.x。

保留的环境变量全量自动同步模式：

- NAS 顶层目录会被识别为用户/客户根目录。
- 每轮自动扫描会对每个根目录做增量索引。
- 超时续扫位置写入 `NAS_AI_AUTO_SYNC_STATE_PATH`，服务重启后会继续；状态损坏时从安全起点重新扫描，不会把未扫描文件误判为删除。
- 新增或变更文件会自动调用模型分析，并发布到正式 Wiki。
- Wiki 图谱默认展示所有已发布资料。
- 当前使用 WebDAV 挂载，变更发现采用轮询模式，不依赖 inotify。

查看服务状态：

```bash
sudo systemctl status nas-ai.service nas-ai-18088.service --no-pager
curl http://127.0.0.1:8088/health
```

重启服务：

```bash
sudo systemctl restart nas-ai.service nas-ai-18088.service
```

索引一个 NAS 子目录：

```bash
TOKEN='替换为 /etc/nas-ai.env 中的 NAS_AI_API_TOKEN'
curl -X POST 'http://127.0.0.1:8088/admin/reindex?path_prefix=team-docs/runbooks&full=true' \
  -H "Authorization: Bearer $TOKEN"
```

编译到 staging：

```bash
curl -X POST 'http://127.0.0.1:8088/admin/compile?path_prefix=team-docs/runbooks&publish=false&max_files=50' \
  -H "Authorization: Bearer $TOKEN"
```

审核 staging：

```bash
find /srv/nas-ai/wiki/_staging -maxdepth 3 -type f | sort | tail -50
```

发布指定 run：

```bash
curl -X POST 'http://127.0.0.1:8088/admin/wiki/publish?run_id=替换为run_id' \
  -H "Authorization: Bearer $TOKEN"
```

直接编译并发布：

```bash
curl -X POST 'http://127.0.0.1:8088/admin/compile?path_prefix=team-docs/runbooks&publish=true&max_files=50' \
  -H "Authorization: Bearer $TOKEN"
```

查看图谱数据：

```bash
curl 'http://127.0.0.1:8088/wiki/graph?status=published&path_prefix=team-docs/runbooks&max_pages=80&max_topics=80' \
  -H "Authorization: Bearer $TOKEN"
```

图谱关系来源：

- 文档节点来自已发布的 `reference` Wiki 页面。
- 主题节点来自每个 Wiki 页的 `Entities And Tags`。
- 文档到主题的边表示该文档提到了该主题。
- 文档到文档的边表示两个文档共享至少 2 个主题。

查看目录覆盖率：

```bash
curl 'http://127.0.0.1:8088/admin/coverage' \
  -H "Authorization: Bearer $TOKEN"
```

查看自动同步状态：

```bash
curl 'http://127.0.0.1:8088/admin/auto/status' \
  -H "Authorization: Bearer $TOKEN"
```

针对慢速 WebDAV，可重点关注两个参数：

- `NAS_AI_MAX_EXTRACT_CHARS`：限制单个文件进入索引前的最大抽取文本量，避免大表格/大 PDF 导致内存飙升。
- `NAS_AI_AUTO_SYNC_REINDEX_MAX_SECONDS`：限制单个根目录在一次自动同步中的扫描时间，避免大目录长期阻塞后续根目录。
- `NAS_AI_AUTO_SYNC_STATE_PATH`：保存根目录轮转和文件续扫位置，默认 `/var/lib/nas-ai/auto-sync-state.json`，应与运行目录一起备份并限制为服务账号可读写。
- `NAS_AI_HASH_ON_UNCHANGED=true`：大小和 mtime 相同仍校验 SHA-256，避免内容被替换但索引未更新。

Wiki 发布使用唯一批次号、跨进程锁、manifest 范围与校验值核对。发布文件更新失败或数据库事务失败时会回滚本次文件变更；`.manifest.json` 只保留在 staging，不会复制到正式 Wiki 根目录。

立即触发增量同步：

```bash
curl -X POST 'http://127.0.0.1:8088/admin/auto/run?full=false' \
  -H "Authorization: Bearer $TOKEN"
```

立即触发全量同步：

```bash
curl -X POST 'http://127.0.0.1:8088/admin/auto/run?full=true' \
  -H "Authorization: Bearer $TOKEN"
```

## Hermes 验证

推荐先在管理台创建只授权目标知识库的 Agent API Key，再在 `~/.hermes/.env` 配置：

```bash
NAS_AI_BASE_URL=https://nas-ai.example.com
NAS_AI_AGENT_API_KEY=replace-with-the-agent-api-key
NAS_AI_KNOWLEDGE_BASE=team-docs
```

只有需要 `nas_ai_reindex`、`nas_ai_compile_wiki` 或 `nas_ai_publish_wiki_run` 等管理工具时，才额外提供兼容 `NAS_AI_API_TOKEN`。两个范围变量必须成对配置。

本机验证 MCP 是否可发现：

```bash
hermes mcp list
hermes mcp test nas_ai
```

重启 Hermes gateway：

```bash
hermes gateway restart
```

Hermes 应优先使用：

- `nas_ai_wiki_search`: 查正式 Wiki。
- `nas_ai_wiki_query`: 生成可引用的 Wiki 上下文。
- `nas_ai_query`: 先查正式 Wiki，没有结果时回退原始 NAS 分块。
- `nas_ai_compile_wiki`: 让云服务器编译某个 NAS 子目录。

## 大模型 API 接入

当前服务支持 OpenAI-compatible Chat Completions。编辑 `/etc/nas-ai.env`：

```bash
NAS_AI_LLM_BASE_URL=https://example.com/v1
NAS_AI_LLM_API_KEY=替换为模型服务Token
NAS_AI_LLM_MODEL=替换为模型名称
NAS_AI_LLM_API_MODE=chat_completions
NAS_AI_LLM_AUTH_MODE=api_key
```

MiniMax M2.7 使用 Anthropic-compatible 接口：

```bash
NAS_AI_LLM_BASE_URL=https://api.minimaxi.com/anthropic
NAS_AI_LLM_API_KEY=替换为MiniMax Token
NAS_AI_LLM_MODEL=MiniMax-M2.7
NAS_AI_LLM_API_MODE=anthropic_messages
NAS_AI_LLM_AUTH_MODE=api_key
NAS_AI_LLM_TIMEOUT=60
```

然后重启：

```bash
sudo systemctl restart nas-ai.service nas-ai-18088.service
```

如果这些变量为空，系统会使用本地启发式摘要。4C4G 服务器不建议本地跑大模型。

对 Ollama、LM Studio 或受信内网模型，可设置 `NAS_AI_LLM_AUTH_MODE=none` 并留空 `NAS_AI_LLM_API_KEY`。不得将无认证模型端点暴露到不受信网络。

## 回滚

回滚服务代码：

```bash
cd /opt/nas-ai
sudo cp -a /opt/nas-ai.backup.YYYYMMDDHHMMSS/* /opt/nas-ai/
sudo systemctl restart nas-ai.service nas-ai-18088.service
```

回滚 Wiki 内容：

```bash
sudo tar -C /srv/nas-ai -czf /srv/nas-ai/wiki-backup-$(date +%Y%m%d%H%M%S).tar.gz wiki
sudo rm -rf /srv/nas-ai/wiki
sudo tar -C /srv/nas-ai -xzf /srv/nas-ai/wiki-backup-目标版本.tar.gz
sudo systemctl restart nas-ai.service nas-ai-18088.service
```

清空并重建索引：

```bash
sudo systemctl stop nas-ai.service nas-ai-18088.service
sudo cp /var/lib/nas-ai/index.sqlite /var/lib/nas-ai/index.sqlite.backup.$(date +%Y%m%d%H%M%S)
sudo rm -f /var/lib/nas-ai/index.sqlite /var/lib/nas-ai/index.sqlite-wal /var/lib/nas-ai/index.sqlite-shm
sudo systemctl start nas-ai.service nas-ai-18088.service
```

## 排障

API 返回 401：检查请求是否带 `Authorization: Bearer <token>`。

API 返回 400 `path_prefix is required`：编译和 MCP 管理工具禁止直接扫 NAS 根目录，必须指定子目录。

Wiki 查不到：先确认是否已经发布。`status=staged` 只能查 staging，Hermes 默认查 `published`。

路径查询报 500：

- 原因通常是旧版本 `FTS5 MATCH` 直接吃到 `/team-docs/runbooks` 这类带 `/` 的路径查询。
- 修复后可直接搜目录路径，服务会自动把路径拆成安全检索词，并在 `path/source_path` 上做回退匹配。

WebDAV 不可读：

```bash
mount | grep /srv/nas-ai/source
ls -la /srv/nas-ai/source
sudo journalctl -u nas-ai.service -n 100 --no-pager
```

若出现 `Transport endpoint is not connected`，先清理 davfs 残留 PID 再重新挂载：

```bash
sudo umount -l /srv/nas-ai/source || true
sudo rm -f /var/run/mount.davfs/srv-nas-ai-source.pid
sudo systemctl start 'srv-nas\x2dai-source.mount'
ls -la /srv/nas-ai/source
```

端口不可访问：

```bash
sudo ufw status numbered
sudo ss -ltnp | grep -E ':8088|:18088'
```
