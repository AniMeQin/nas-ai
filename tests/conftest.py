from __future__ import annotations

import base64
import os
import tempfile
from pathlib import Path


TEST_ROOT = Path(tempfile.mkdtemp(prefix="nas-ai-tests-"))
SOURCE_ROOT = TEST_ROOT / "source"

os.environ["NAS_AI_SOURCE_ROOT"] = str(SOURCE_ROOT)
os.environ["NAS_AI_OUTPUT_ROOT"] = str(TEST_ROOT / "output")
os.environ["NAS_AI_WIKI_ROOT"] = str(TEST_ROOT / "wiki")
os.environ["NAS_AI_SCHEMA_ROOT"] = str(TEST_ROOT / "schema")
os.environ["NAS_AI_INDEX_DB"] = str(TEST_ROOT / "index.sqlite")
os.environ["NAS_AI_CONTROL_DB"] = str(TEST_ROOT / "control.sqlite")
os.environ["NAS_AI_MASTER_KEY"] = base64.urlsafe_b64encode(b"T" * 32).decode("ascii")
os.environ["NAS_AI_SETUP_TOKEN"] = "test-setup-token"
os.environ["NAS_AI_SESSION_COOKIE_NAME"] = "nas_ai_test_session"
os.environ["NAS_AI_COOKIE_SECURE"] = "false"
os.environ["NAS_AI_API_TOKEN"] = "legacy-test-token"
os.environ["NAS_AI_AUTO_SYNC_ENABLED"] = "false"
os.environ["NAS_AI_EXCLUDE_KEYWORDS"] = ""
