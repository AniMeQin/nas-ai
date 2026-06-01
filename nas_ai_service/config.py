from __future__ import annotations

import os
from pathlib import Path


def _default_auto_sync_state_file() -> Path:
    index_db = Path(os.getenv("NAS_AI_INDEX_DB", "/var/lib/nas-ai/index.sqlite"))
    return index_db.with_name("auto_sync_state.json")


class Settings:
    source_root: Path = Path(os.getenv("NAS_AI_SOURCE_ROOT", "/srv/nas-ai/source"))
    output_root: Path = Path(os.getenv("NAS_AI_OUTPUT_ROOT", "/srv/nas-ai/output"))
    wiki_root: Path = Path(os.getenv("NAS_AI_WIKI_ROOT", "/srv/nas-ai/wiki"))
    schema_root: Path = Path(os.getenv("NAS_AI_SCHEMA_ROOT", "/srv/nas-ai/schema"))
    index_db: Path = Path(os.getenv("NAS_AI_INDEX_DB", "/var/lib/nas-ai/index.sqlite"))
    api_token: str = os.getenv("NAS_AI_API_TOKEN", "")
    max_file_mb: int = int(os.getenv("NAS_AI_MAX_FILE_MB", "80"))
    max_extract_chars: int = int(os.getenv("NAS_AI_MAX_EXTRACT_CHARS", "120000"))
    chunk_chars: int = int(os.getenv("NAS_AI_CHUNK_CHARS", "1400"))
    chunk_overlap: int = int(os.getenv("NAS_AI_CHUNK_OVERLAP", "180"))
    compile_max_files: int = int(os.getenv("NAS_AI_COMPILE_MAX_FILES", "50"))
    compile_max_chars: int = int(os.getenv("NAS_AI_COMPILE_MAX_CHARS", "9000"))
    auto_sync_enabled: bool = os.getenv("NAS_AI_AUTO_SYNC_ENABLED", "false").lower() in {"1", "true", "yes", "on"}
    auto_sync_interval_seconds: int = int(os.getenv("NAS_AI_AUTO_SYNC_INTERVAL_SECONDS", "60"))
    auto_sync_batch_size: int = int(os.getenv("NAS_AI_AUTO_SYNC_BATCH_SIZE", "20"))
    auto_sync_max_batches_per_root: int = int(os.getenv("NAS_AI_AUTO_SYNC_MAX_BATCHES_PER_ROOT", "5"))
    auto_sync_reindex_max_seconds: int = int(os.getenv("NAS_AI_AUTO_SYNC_REINDEX_MAX_SECONDS", "20"))
    auto_sync_state_file: Path = Path(os.getenv("NAS_AI_AUTO_SYNC_STATE_FILE", str(_default_auto_sync_state_file())))
    auto_sync_roots: tuple[str, ...] = tuple(
        item.strip().strip("/")
        for item in os.getenv("NAS_AI_AUTO_SYNC_ROOTS", "").split(",")
        if item.strip().strip("/")
    )
    llm_base_url: str = os.getenv("NAS_AI_LLM_BASE_URL", "").rstrip("/")
    llm_api_key: str = os.getenv("NAS_AI_LLM_API_KEY", "")
    llm_model: str = os.getenv("NAS_AI_LLM_MODEL", "")
    llm_api_mode: str = os.getenv("NAS_AI_LLM_API_MODE", "chat_completions")
    llm_timeout: int = int(os.getenv("NAS_AI_LLM_TIMEOUT", "60"))
    exclude_dirs: set[str] = {
        item.strip()
        for item in os.getenv("NAS_AI_EXCLUDE_DIRS", "#recycle,@eaDir,lost+found").split(",")
        if item.strip()
    }
    exclude_keywords: tuple[str, ...] = tuple(
        item.strip().lower()
        for item in os.getenv("NAS_AI_EXCLUDE_KEYWORDS", "账号密码,密码台账,password,secret").split(",")
        if item.strip()
    )


settings = Settings()
