# NAS AI 操作文档

## 目标架构

```mermaid
flowchart LR
  NAS["NAS WebDAV\n原始资料只读存储"] --> Mount["云服务器 /srv/nas-ai/source\n只读挂载"]
  Mount --> Index["原文抽取与 SQLite FTS 索引\n/var/lib/nas-ai/index.sqlite"]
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
- `/etc/nas-ai.env`: 服务环境变量。

## 日常操作

Web 页面：

- `http://124.220.90.150:8088/`: 检索、Wiki 编译和发布。
- `http://124.220.90.150:8088/graph`: Wiki 知识图谱。
- `http://124.220.90.150:18088/graph`: 兼容端口的 Wiki 知识图谱。

全量自动同步模式：

- NAS 顶层目录会被识别为用户/客户根目录。
- 每轮自动扫描会对每个根目录做增量索引。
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
curl -X POST 'http://127.0.0.1:8088/admin/reindex?path_prefix=KT/AZ服务业务文件夹/二次回复&full=true' \
  -H "Authorization: Bearer $TOKEN"
```

编译到 staging：

```bash
curl -X POST 'http://127.0.0.1:8088/admin/compile?path_prefix=KT/AZ服务业务文件夹/二次回复&publish=false&max_files=50' \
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
curl -X POST 'http://127.0.0.1:8088/admin/compile?path_prefix=KT/AZ服务业务文件夹/二次回复&publish=true&max_files=50' \
  -H "Authorization: Bearer $TOKEN"
```

查看图谱数据：

```bash
curl 'http://127.0.0.1:8088/wiki/graph?status=published&path_prefix=KT/AZ服务业务文件夹/二次回复&max_pages=80&max_topics=80' \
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
- `NAS_AI_AUTO_SYNC_REINDEX_MAX_SECONDS`：限制单个根目录在一次自动同步中的扫描时间，避免 `homes` 这类大目录长期阻塞后面的根目录。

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
```

MiniMax M2.7 使用 Anthropic-compatible 接口：

```bash
NAS_AI_LLM_BASE_URL=https://api.minimaxi.com/anthropic
NAS_AI_LLM_API_KEY=替换为MiniMax Token
NAS_AI_LLM_MODEL=MiniMax-M2.7
NAS_AI_LLM_API_MODE=anthropic_messages
NAS_AI_LLM_TIMEOUT=60
```

然后重启：

```bash
sudo systemctl restart nas-ai.service nas-ai-18088.service
```

如果这些变量为空，系统会使用本地启发式摘要。4C4G 服务器不建议本地跑大模型。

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

- 原因通常是旧版本 `FTS5 MATCH` 直接吃到 `/备份/公司文件` 这类带 `/` 的路径查询。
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
