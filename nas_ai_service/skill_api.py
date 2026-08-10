from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response


router = APIRouter(prefix="/api/v1/skills", tags=["agent-skills"])

SKILL_NAME = "nas-ai-knowledge"
SKILL_VERSION = "1.0.0"
SKILL_DESCRIPTION = (
    "Query and operate the NAS AI Knowledge Index with token-efficient retrieval "
    "and source citations."
)
SKILL_ROOT = Path(__file__).resolve().parent.parent / "agent_skills" / SKILL_NAME
SKILL_FILES = (
    "SKILL.md",
    "agents/openai.yaml",
    "references/agent-api.md",
    "references/operations.md",
    "scripts/nas_ai_compact.py",
)


def _skill_contents() -> dict[str, bytes]:
    contents: dict[str, bytes] = {}
    for relative_path in SKILL_FILES:
        path = SKILL_ROOT / relative_path
        if not path.is_file():
            raise HTTPException(status_code=503, detail="Agent Skill package is unavailable")
        contents[relative_path] = path.read_bytes()
    return contents


def _skill_package() -> tuple[bytes, str]:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for relative_path, content in _skill_contents().items():
            info = zipfile.ZipInfo(
                f"{SKILL_NAME}/{relative_path}",
                date_time=(1980, 1, 1, 0, 0, 0),
            )
            info.compress_type = zipfile.ZIP_DEFLATED
            mode = 0o755 if relative_path.startswith("scripts/") else 0o644
            info.external_attr = mode << 16
            archive.writestr(info, content)
    package = output.getvalue()
    return package, hashlib.sha256(package).hexdigest()


@router.get(f"/{SKILL_NAME}")
def skill_manifest() -> dict:
    _, package_sha256 = _skill_package()
    base_path = f"/api/v1/skills/{SKILL_NAME}"
    return {
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
        "format": "codex-skill",
        "description": SKILL_DESCRIPTION,
        "credentials_included": False,
        "sha256": package_sha256,
        "files": list(SKILL_FILES),
        "endpoints": {
            "manifest": base_path,
            "skill_markdown": f"{base_path}/SKILL.md",
            "download": f"{base_path}/download",
        },
        "install_directory": f"~/.codex/skills/{SKILL_NAME}",
        "required_environment": [
            "NAS_AI_BASE_URL",
            "NAS_AI_AGENT_API_KEY",
            "NAS_AI_KNOWLEDGE_BASE",
        ],
    }


@router.get(f"/{SKILL_NAME}/SKILL.md")
def skill_markdown() -> Response:
    package, package_sha256 = _skill_package()
    del package
    content = _skill_contents()["SKILL.md"]
    return Response(
        content=content,
        media_type="text/markdown",
        headers={
            "Content-Disposition": f'inline; filename="{SKILL_NAME}-SKILL.md"',
            "X-Skill-SHA256": package_sha256,
        },
    )


@router.get(f"/{SKILL_NAME}/download")
def download_skill() -> Response:
    package, package_sha256 = _skill_package()
    return Response(
        content=package,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{SKILL_NAME}.zip"',
            "X-Skill-SHA256": package_sha256,
        },
    )
