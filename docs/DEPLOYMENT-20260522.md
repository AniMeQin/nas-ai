# NAS AI 部署记录 2026-05-22

## 本次变更

- 服务版本升级到 `0.2.0`。
- 新增 Wiki compiler：从 NAS 子目录抽取的索引内容生成 Markdown Wiki。
- 新增 staging / publish 工作流：
  - staging: `/srv/nas-ai/wiki/_staging/<run_id>`
  - published: `/srv/nas-ai/wiki`
- 新增 Wiki 检索 API：
  - `POST /wiki/search`
  - `POST /wiki/query`
- 新增 Wiki 图谱 API 和页面：
  - `GET /wiki/graph`
  - `GET /graph`
- 新增全量自动同步：
  - `GET /admin/coverage`
  - `GET /admin/auto/status`
  - `POST /admin/auto/run`
  - NAS 顶层目录作为用户/客户根目录
  - 自动轮询发现新增或变更文件
  - 自动调用 MiniMax M2.7 编译并发布 Wiki
- 新增管理 API：
  - `POST /admin/compile`
  - `POST /admin/wiki/publish`
- Hermes MCP 工具从 4 个扩展到 8 个，`nas_ai_query` 会优先查正式 Wiki，再回退原始 NAS 分块。
- 新增可选 OpenAI-compatible 大模型 API 配置，当前未配置时使用本地启发式分析。

## 服务器动作

- 上线目录：`/opt/nas-ai`
- 上线前备份：`/opt/nas-ai.backup.20260522181550`
- 新增目录：
  - `/srv/nas-ai/wiki`
  - `/srv/nas-ai/schema`
- 重启服务：
  - `nas-ai.service`
  - `nas-ai-18088.service`

## 验收结果

健康检查：

- `GET http://124.220.90.150:8088/health` 返回 `ok: true`
- 原始索引：`files=9`, `chunks=16`, `failures=0`
- Wiki：`published=12`, `staged=12`

试编译目录：

- `KT/AZ服务业务文件夹/二次回复`
- 编译 run_id：`20260522T101632Z`
- 原始文件：`9`
- staging 页面：`12`
- published 页面：`12`
- LLM 页面：`0`
- 启发式页面：`9`

Hermes MCP：

- `hermes mcp test nas_ai` 通过。
- 发现工具数：`8`
- `hermes gateway restart` 已执行。
- gateway 日志显示 Feishu 已重新连接。

网络：

- `8088/tcp` 和 `18088/tcp` 正在监听。
- UFW 仍只允许当前白名单 IP 访问 `8088` / `18088`。

## 当前限制

- 已接入 MiniMax M2.7，环境变量在 `/etc/nas-ai.env` 中，token 不写入文档。
- 4C4G 服务器不建议直接跑本地大模型；当前方案是云服务器调用外部模型 API。
- 日志里曾出现过一次旧版本服务 OOM，后续编译默认限制 `max_files`，避免直接扫 NAS 根目录。

## MiniMax M2.7 接入记录

- 接口：`https://api.minimaxi.com/anthropic`
- API mode：`anthropic_messages`
- 模型：`MiniMax-M2.7`
- 已验证 endpoint：`/anthropic/v1/messages`
- 服务端解析策略：只取 Anthropic content 里的 `text`，忽略 `thinking` 内容。
- Anthropic-compatible 输出预算从 `4096` 调整到 `8192`，减少大文档 JSON 截断。
- Wiki 检索排序已调整为优先返回 `reference` 页面，再返回 `index/hot/log` 合成页。
- Wiki 图谱从 `Entities And Tags` 生成主题节点，并用共享主题建立文档间关系。
- 自动同步已开启，`NAS_AI_EXCLUDE_KEYWORDS` 已置空，当前不按关键词排除资料。
- `nas-ai.service` 已设置 `TimeoutStopSec=20`，避免长时间同步任务导致服务重启卡住。
- 为慢速 WebDAV 增加了两项保护：
  - `NAS_AI_MAX_EXTRACT_CHARS`：限制单文件抽取文本量，降低大 Office/PDF 的内存峰值。
  - `NAS_AI_AUTO_SYNC_REINDEX_MAX_SECONDS`：限制单个根目录一次扫描时长，避免 `homes` 长时间阻塞 `备份` 等后续根目录。

最新发布结果：

- run_id：`20260522T111731Z`
- 编译目录：`KT/AZ服务业务文件夹/二次回复`
- source_files：`9`
- pages_published：`12`
- llm_pages：`9`
- heuristic_pages：`0`

## 图谱验证

- 页面：`http://124.220.90.150:8088/graph`
- 当前测试目录图谱数据：
  - pages：`9`
  - topics：`80`
  - edges：`91`
- 浏览器自动化检查：
  - SVG circle：`89`
  - SVG line：`91`
  - 页面统计：`9 / 80 / 91`

## 全量同步状态

- 自动同步：已开启。
- 轮询间隔：`60` 秒。
- 每批编译：`20` 个文件。
- 每个根目录每轮最多：`5` 批。
- 单个根目录单轮扫描时长限制：`20` 秒。
- 已识别 NAS 顶层根目录：`KT`, `Tencent`, `home`, `homes`, `备份`。
- 2026-05-22 19:49 CST 后台已开始处理全量根目录，当前先处理 `KT`。
