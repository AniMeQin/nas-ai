# NAS AI Agent API

## Environment

Use scoped Agent credentials:

```text
NAS_AI_BASE_URL=https://nas-ai.example.com
NAS_AI_AGENT_API_KEY=<agent-api-key>
NAS_AI_KNOWLEDGE_BASE=<knowledge-base-slug>
```

Keep the key in a Secret store or environment variable. Do not pass it as a command-line argument unless the execution environment protects process listings and logs.

## Scoped endpoints

| Operation | Endpoint | Permission | Use |
| --- | --- | --- | --- |
| List knowledge bases | `GET /api/v1/knowledge-bases` | valid key | Discover authorized slugs |
| Query context | `POST /api/v1/{slug}/query` | `query` | Default question-answer retrieval |
| Search | `POST /api/v1/{slug}/search` | `search` | Exact phrase, path, or hit list |
| Status | `GET /api/v1/{slug}/status` | `status` | Index, Wiki, failure, and freshness counts |
| Documents | `GET /api/v1/{slug}/documents` | `status` | Coverage and known-path inspection |
| Graph | `GET /api/v1/{slug}/graph` | `graph` | Document-topic relationships |

## Compact query

Send:

```json
{
  "query": "VPN 无法连接",
  "question": "应该如何排查？",
  "limit": 3,
  "response_mode": "compact",
  "max_context_chars": 6000
}
```

Compact responses contain full text once in `context`. `results` contains source metadata and locators without duplicated content. `context_truncated=true` means the character limit was reached; refine the query before increasing the limit.

## Common responses

- `401`: the key is invalid, expired, rotated, or missing.
- `403`: the key lacks the requested knowledge base or operation permission.
- `404`: the knowledge base slug or route is wrong.
- `422`: the request is invalid or the server predates compact mode. Use the bundled script for automatic legacy fallback.
- `429`: the Agent exceeded its per-minute limit. Wait or reduce repeated calls.
- Empty results: verify the authorized slug, query terms, indexing status, and published Wiki coverage.
