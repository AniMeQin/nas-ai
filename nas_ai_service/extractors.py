from __future__ import annotations

import csv
import os
from pathlib import Path
from typing import Iterable

from docx import Document
from openpyxl import load_workbook
from pypdf import PdfReader


TEXT_SUFFIXES = {".md", ".txt", ".csv", ".tsv", ".json", ".yaml", ".yml", ".log"}
SUPPORTED_SUFFIXES = TEXT_SUFFIXES | {".pdf", ".docx", ".xlsx"}


def extract_text(path: Path, max_chars: int | None = None) -> str:
    suffix = path.suffix.lower()
    if suffix in {".md", ".txt", ".json", ".yaml", ".yml", ".log"}:
        return _extract_plain_text(path, max_chars)
    if suffix in {".csv", ".tsv"}:
        return _extract_delimited(path, "\t" if suffix == ".tsv" else ",", max_chars)
    if suffix == ".pdf":
        return _extract_pdf(path, max_chars)
    if suffix == ".docx":
        return _extract_docx(path, max_chars)
    if suffix == ".xlsx":
        return _extract_xlsx(path, max_chars)
    raise ValueError(f"unsupported file type: {suffix}")


def _extract_plain_text(path: Path, max_chars: int | None) -> str:
    with path.open("r", encoding="utf-8", errors="ignore") as fh:
        if max_chars and max_chars > 0:
            return fh.read(max_chars)
        return fh.read()


def _extract_delimited(path: Path, delimiter: str, max_chars: int | None) -> str:
    rows: list[str] = []
    total_chars = 0
    with path.open("r", encoding="utf-8", errors="ignore", newline="") as fh:
        for row in csv.reader(fh, delimiter=delimiter):
            line = " | ".join(cell.strip() for cell in row if cell is not None)
            if not line:
                continue
            rows.append(line)
            total_chars += len(line) + 1
            if _limit_reached(total_chars, max_chars):
                break
    return "\n".join(rows)


def _extract_pdf(path: Path, max_chars: int | None) -> str:
    reader = PdfReader(str(path))
    pages: list[str] = []
    total_chars = 0
    for idx, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        if text.strip():
            block = f"[page {idx}]\n{text}"
            pages.append(block)
            total_chars += len(block) + 2
            if _limit_reached(total_chars, max_chars):
                break
    return _truncate("\n\n".join(pages), max_chars)


def _extract_docx(path: Path, max_chars: int | None) -> str:
    doc = Document(str(path))
    parts: list[str] = []
    total_chars = 0
    for paragraph in doc.paragraphs:
        text = paragraph.text.strip()
        if not text:
            continue
        parts.append(text)
        total_chars += len(text) + 1
        if _limit_reached(total_chars, max_chars):
            return _truncate("\n".join(parts), max_chars)
    for table in doc.tables:
        for row in table.rows:
            line = " | ".join(cell.text.strip() for cell in row.cells)
            if not line.strip():
                continue
            parts.append(line)
            total_chars += len(line) + 1
            if _limit_reached(total_chars, max_chars):
                return _truncate("\n".join(parts), max_chars)
    return _truncate("\n".join(parts), max_chars)


def _extract_xlsx(path: Path, max_chars: int | None) -> str:
    wb = load_workbook(str(path), read_only=True, data_only=True)
    try:
        lines: list[str] = []
        total_chars = 0
        for sheet in wb.worksheets:
            title = f"# sheet: {sheet.title}"
            lines.append(title)
            total_chars += len(title) + 1
            if _limit_reached(total_chars, max_chars):
                break
            for row in sheet.iter_rows(values_only=True):
                values = ["" if cell is None else str(cell) for cell in row]
                if any(value.strip() for value in values):
                    line = " | ".join(values)
                    lines.append(line)
                    total_chars += len(line) + 1
                    if _limit_reached(total_chars, max_chars):
                        return _truncate("\n".join(lines), max_chars)
        return _truncate("\n".join(lines), max_chars)
    finally:
        wb.close()


def iter_supported_files(
    root: Path,
    max_file_mb: int,
    exclude_dirs: set[str],
    exclude_keywords: tuple[str, ...],
    start_after: str | None = None,
) -> Iterable[Path]:
    max_bytes = max_file_mb * 1024 * 1024
    clean_start_after = (start_after or "").strip().strip("/")
    skipping = bool(clean_start_after)
    for current, dirnames, filenames in os.walk(root):
        dirnames.sort()
        dirnames[:] = [
            name for name in dirnames
            if name not in exclude_dirs
            and not name.startswith(".")
            and not _has_excluded_keyword(name, exclude_keywords)
        ]
        filenames.sort()
        current_path = Path(current)
        for filename in filenames:
            if filename.startswith("."):
                continue
            if _has_excluded_keyword(filename, exclude_keywords):
                continue
            path = current_path / filename
            rel_path = path.relative_to(root).as_posix()
            if skipping and rel_path <= clean_start_after:
                continue
            skipping = False
            if path.suffix.lower() not in SUPPORTED_SUFFIXES:
                continue
            try:
                if path.stat().st_size <= max_bytes:
                    yield path
            except OSError:
                continue


def _has_excluded_keyword(value: str, exclude_keywords: tuple[str, ...]) -> bool:
    lowered = value.lower()
    return any(keyword in lowered for keyword in exclude_keywords)


def _limit_reached(total_chars: int, max_chars: int | None) -> bool:
    return bool(max_chars and max_chars > 0 and total_chars >= max_chars)


def _truncate(text: str, max_chars: int | None) -> str:
    if not max_chars or max_chars <= 0 or len(text) <= max_chars:
        return text
    return text[:max_chars]
