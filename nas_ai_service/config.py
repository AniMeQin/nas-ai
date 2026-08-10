from __future__ import annotations

import os
from pathlib import Path


_TRUE_VALUES = {"1", "true", "yes", "on"}
_FALSE_VALUES = {"0", "false", "no", "off"}


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in _TRUE_VALUES:
        return True
    if value in _FALSE_VALUES:
        return False
    raise ValueError(f"{name} must be true or false")


def _env_int(
    name: str,
    default: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    raw = os.getenv(name)
    try:
        value = default if raw is None or not raw.strip() else int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{name} must be at most {maximum}")
    return value


class Settings:
    def __init__(self) -> None:
        self.source_root = Path(os.getenv("NAS_AI_SOURCE_ROOT", "/srv/nas-ai/source"))
        self.output_root = Path(os.getenv("NAS_AI_OUTPUT_ROOT", "/srv/nas-ai/output"))
        self.wiki_root = Path(os.getenv("NAS_AI_WIKI_ROOT", "/srv/nas-ai/wiki"))
        self.schema_root = Path(os.getenv("NAS_AI_SCHEMA_ROOT", "/srv/nas-ai/schema"))
        self.index_db = Path(os.getenv("NAS_AI_INDEX_DB", "/var/lib/nas-ai/index.sqlite"))
        self.control_db = Path(
            os.getenv("NAS_AI_CONTROL_DB", "/var/lib/nas-ai/control.sqlite")
        )
        self.source_cache_root = Path(
            os.getenv("NAS_AI_SOURCE_CACHE_ROOT", "/var/lib/nas-ai/sources")
        )
        self.rclone_binary = (
            os.getenv("NAS_AI_RCLONE_BINARY", "rclone").strip() or "rclone"
        )
        default_sync_state = self.index_db.parent / "auto-sync-state.json"
        self.auto_sync_state_path = Path(
            os.getenv("NAS_AI_AUTO_SYNC_STATE_PATH", str(default_sync_state))
        )

        self.managed_sync_poll_seconds = _env_int(
            "NAS_AI_MANAGED_SYNC_POLL_SECONDS", 15, minimum=1, maximum=3600
        )
        self.api_token = os.getenv("NAS_AI_API_TOKEN", "")
        self.master_key = os.getenv("NAS_AI_MASTER_KEY", "")
        self.setup_token = os.getenv("NAS_AI_SETUP_TOKEN", "")
        self.session_cookie_name = os.getenv(
            "NAS_AI_SESSION_COOKIE_NAME", "nas_ai_session"
        )
        self.session_ttl_hours = _env_int(
            "NAS_AI_SESSION_TTL_HOURS", 12, minimum=1, maximum=24 * 30
        )
        self.cookie_secure = _env_bool("NAS_AI_COOKIE_SECURE", True)
        self.login_max_attempts = _env_int(
            "NAS_AI_LOGIN_MAX_ATTEMPTS", 5, minimum=1, maximum=100
        )
        self.login_lock_seconds = _env_int(
            "NAS_AI_LOGIN_LOCK_SECONDS", 900, minimum=10, maximum=86400
        )
        self.api_rate_limit_per_minute = _env_int(
            "NAS_AI_API_RATE_LIMIT_PER_MINUTE", 60, minimum=1, maximum=100_000
        )
        self.docs_enabled = _env_bool("NAS_AI_DOCS_ENABLED", False)
        self.legacy_ui_enabled = _env_bool("NAS_AI_LEGACY_UI_ENABLED", False)

        self.max_file_mb = _env_int(
            "NAS_AI_MAX_FILE_MB", 80, minimum=1, maximum=2048
        )
        self.max_extract_chars = _env_int(
            "NAS_AI_MAX_EXTRACT_CHARS", 120000, minimum=1000, maximum=5_000_000
        )
        self.chunk_chars = _env_int(
            "NAS_AI_CHUNK_CHARS", 1400, minimum=100, maximum=100_000
        )
        self.chunk_overlap = _env_int(
            "NAS_AI_CHUNK_OVERLAP", 180, minimum=0, maximum=99_999
        )
        if self.chunk_overlap >= self.chunk_chars:
            raise ValueError("NAS_AI_CHUNK_OVERLAP must be smaller than NAS_AI_CHUNK_CHARS")
        self.hash_on_unchanged = _env_bool("NAS_AI_HASH_ON_UNCHANGED", True)

        self.compile_max_files = _env_int(
            "NAS_AI_COMPILE_MAX_FILES", 50, minimum=1, maximum=200
        )
        self.compile_max_chars = _env_int(
            "NAS_AI_COMPILE_MAX_CHARS", 9000, minimum=100, maximum=500_000
        )
        self.auto_sync_enabled = _env_bool("NAS_AI_AUTO_SYNC_ENABLED", False)
        self.auto_sync_interval_seconds = _env_int(
            "NAS_AI_AUTO_SYNC_INTERVAL_SECONDS", 60, minimum=10, maximum=86400
        )
        self.auto_sync_batch_size = _env_int(
            "NAS_AI_AUTO_SYNC_BATCH_SIZE", 20, minimum=1, maximum=200
        )
        self.auto_sync_max_batches_per_root = _env_int(
            "NAS_AI_AUTO_SYNC_MAX_BATCHES_PER_ROOT", 5, minimum=1, maximum=100
        )
        self.auto_sync_reindex_max_seconds = _env_int(
            "NAS_AI_AUTO_SYNC_REINDEX_MAX_SECONDS", 20, minimum=1, maximum=86400
        )
        self.auto_sync_roots = tuple(
            item.strip().strip("/")
            for item in os.getenv("NAS_AI_AUTO_SYNC_ROOTS", "").split(",")
            if item.strip().strip("/")
        )

        self.llm_base_url = os.getenv("NAS_AI_LLM_BASE_URL", "").rstrip("/")
        self.llm_api_key = os.getenv("NAS_AI_LLM_API_KEY", "")
        self.llm_model = os.getenv("NAS_AI_LLM_MODEL", "")
        self.llm_api_mode = os.getenv("NAS_AI_LLM_API_MODE", "chat_completions")
        self.llm_auth_mode = os.getenv("NAS_AI_LLM_AUTH_MODE", "api_key")
        self.llm_timeout = _env_int(
            "NAS_AI_LLM_TIMEOUT", 60, minimum=1, maximum=600
        )

        self.exclude_dirs = {
            item.strip()
            for item in os.getenv(
                "NAS_AI_EXCLUDE_DIRS", "#recycle,@eaDir,lost+found"
            ).split(",")
            if item.strip()
        }
        self.exclude_keywords = tuple(
            item.strip().lower()
            for item in os.getenv(
                "NAS_AI_EXCLUDE_KEYWORDS", "账号密码,密码台账,password,secret"
            ).split(",")
            if item.strip()
        )


settings = Settings()
