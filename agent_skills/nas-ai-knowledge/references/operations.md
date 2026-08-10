# NAS AI Administrative Operations

Read this file only for configuration changes, reindexing, Wiki compilation, publication, key rotation, or troubleshooting that may change runtime state.

## Authorization gate

Before changing anything:

1. Confirm the user explicitly requested the change.
2. Resolve one exact knowledge base and directory scope.
3. Inspect current configuration and runtime status.
4. Preserve source files, databases, credentials, Wiki output, and rollback material.
5. Separate a local file change from a running service change.

## Safe sequence

For reindex or Wiki work:

1. Check knowledge-base status and existing failures.
2. Reindex only the requested directory.
3. Compile to staging unless the user explicitly requested publication.
4. Inspect the run result, remaining pending files, and failure details.
5. Publish only the confirmed staging run.
6. Recheck status and perform a minimal query smoke test.

## Tool routing

- Prefer scoped Agent API for read-only retrieval.
- Use `nas_ai_reindex` only with a non-empty `path_prefix`.
- Use `nas_ai_compile_wiki` with `publish=false` by default and a bounded `max_files`.
- Use `nas_ai_publish_wiki_run` only for a known staging `run_id`.
- Do not use the global compatibility token for normal Agent questions.

## Failure evidence

Report the concrete path, error text, last attempt time, relevant job ID, and whether the failure belongs to the requested knowledge-base scope. Do not infer current-scope failure counts from global totals.

## Deployment boundary

Editing project files does not authorize restarting, deploying, or updating a server. When deployment is requested later, back up runtime data, keep a rollback path, validate an isolated candidate, switch atomically, and verify the live endpoint.
