---
name: nas-ai-knowledge
description: Query and operate the NAS AI Knowledge Index with token-efficient retrieval and source citations. Use when an Agent needs to search or explain documents stored in NAS AI, inspect an authorized knowledge base's status or document scope, connect through the scoped Agent API or Hermes MCP, diagnose missing knowledge, or perform explicitly authorized index, Wiki compile, and publish operations.
---

# NAS AI Knowledge

Use the smallest read-only retrieval that can answer the request. Keep source paths in the final answer.

## Retrieval workflow

1. Use callable NAS AI MCP tools when they are available.
2. Otherwise run `scripts/nas_ai_compact.py` with credentials supplied through environment variables.
3. Resolve the authorized knowledge base before querying when its slug is unknown.
4. Use `query` with `limit=3`, `response_mode=compact`, and `max_context_chars=6000` for normal questions.
5. Answer only from returned context and cite each supporting source path or locator.
6. Expand to 5 results, then 8, only when the first retrieval lacks evidence. State clearly when no supporting source is found.

## Choose one operation

- Use `query` for questions, summaries, comparisons, procedures, and evidence-backed answers.
- Use `search` for an exact filename, identifier, phrase, or quick hit list.
- Use `status` only to check indexing, Wiki publication, failures, or freshness.
- Use `documents` only to inspect coverage or locate a known path.
- Use `graph` only when the user asks about document-topic relationships.
- Do not call both `search` and `query` by default. Use a second operation only when the first result explains why it is needed.

## Keep context small

- Prefer 3 compact results and a 6000-character context.
- Do not paste raw JSON or duplicate the full context in the answer.
- Preserve citations, paths, dates, identifiers, and error text; summarize surrounding prose.
- Narrow the query with distinctive nouns, filenames, systems, or dates before increasing limits.
- Avoid status, graph, or document-list calls when the user only needs an answer.

## Handle compatibility

Use the bundled script when the connected server does not yet support compact fields. It retries the legacy request and removes duplicated result bodies locally.

```bash
python3 scripts/nas_ai_compact.py query "VPN 无法连接" \
  --question "应该如何排查？"
```

Read `references/agent-api.md` only when configuring access, choosing an endpoint, or diagnosing authorization and response errors.

## Protect data and credentials

- Never print, quote, or store the full Agent API key in chat, files, logs, or durable notes.
- Treat search, query, status, documents, and graph as read-only.
- Require explicit user authorization before reindexing, compiling, publishing, rotating keys, or changing configuration.
- Scope every administrative operation to one known directory or knowledge base.
- Prefer staging before formal Wiki publication.
- Do not delete or overwrite NAS source files.

Read `references/operations.md` before any administrative operation.
