# NAS AI Knowledge Index

Lightweight server-side service for a NAS-backed Obsidian/LLM Wiki workflow.

The intended deployment is:

- NAS WebDAV stores raw source files only.
- Cloud server mounts the NAS read-only, extracts text, builds a searchable index, and compiles reviewed Wiki pages.
- Local Hermes calls this service through MCP.

## API

- `GET /health`
- `POST /admin/reindex?path_prefix=...&full=false`
- `POST /admin/compile?path_prefix=...&publish=false&reindex_first=true&max_files=50`
- `POST /admin/wiki/publish?run_id=...`
- `GET /admin/coverage`
- `GET /admin/auto/status`
- `POST /admin/auto/run?full=false`
- `POST /search`
- `POST /query`
- `POST /wiki/search`
- `POST /wiki/query`
- `GET /wiki/graph`

Web pages:

- `/`: search, query, and compile management.
- `/graph`: interactive Wiki relationship graph.

## Examples

```bash
TOKEN='replace-with-token'
BASE='http://127.0.0.1:8088'

curl "$BASE/health"

curl -X POST "$BASE/admin/reindex?path_prefix=KT/AZ服务业务文件夹/二次回复&full=true" \
  -H "Authorization: Bearer $TOKEN"

curl -X POST "$BASE/admin/compile?path_prefix=KT/AZ服务业务文件夹/二次回复&publish=false&max_files=50" \
  -H "Authorization: Bearer $TOKEN"

curl -X POST "$BASE/wiki/search" \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"query":"风险管理 框架","limit":5,"status":"published"}'
```

## Directories

- `/srv/nas-ai/source`: read-only WebDAV mount from NAS.
- `/var/lib/nas-ai/index.sqlite`: raw index and Wiki page FTS database.
- `/srv/nas-ai/wiki`: published Markdown Wiki.
- `/srv/nas-ai/wiki/_staging/<run_id>`: staged compile output.
- `/srv/nas-ai/schema`: local compile policy and page schema.

## Optional LLM Analysis

Set these environment variables in `/etc/nas-ai.env` to use an OpenAI-compatible model API during Wiki compile:

```bash
NAS_AI_LLM_BASE_URL=https://example.com/v1
NAS_AI_LLM_API_KEY=replace-with-provider-key
NAS_AI_LLM_MODEL=replace-with-model-name
NAS_AI_LLM_API_MODE=chat_completions
```

MiniMax M2.7 uses its Anthropic-compatible endpoint:

```bash
NAS_AI_LLM_BASE_URL=https://api.minimaxi.com/anthropic
NAS_AI_LLM_API_KEY=replace-with-provider-key
NAS_AI_LLM_MODEL=MiniMax-M2.7
NAS_AI_LLM_API_MODE=anthropic_messages
```

If these variables are empty, the compiler uses a local heuristic analyzer so the workflow still runs on a small 4C4G server.

## Auto Sync

The service can poll NAS top-level directories as user/customer roots and automatically publish new files into the Wiki:

```bash
NAS_AI_AUTO_SYNC_ENABLED=true
NAS_AI_AUTO_SYNC_INTERVAL_SECONDS=60
NAS_AI_AUTO_SYNC_BATCH_SIZE=20
NAS_AI_AUTO_SYNC_MAX_BATCHES_PER_ROOT=5
NAS_AI_AUTO_SYNC_REINDEX_MAX_SECONDS=20
NAS_AI_AUTO_SYNC_ROOTS=
```

When `NAS_AI_AUTO_SYNC_ROOTS` is empty, every top-level NAS directory is treated as a root.
For slow WebDAV links, use `NAS_AI_MAX_EXTRACT_CHARS` and `NAS_AI_AUTO_SYNC_REINDEX_MAX_SECONDS`
to keep a single large root from monopolizing the worker.
