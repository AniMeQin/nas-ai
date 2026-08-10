from __future__ import annotations

import csv
import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Callable, Iterable
from xml.etree import ElementTree

from docx import Document
from openpyxl import load_workbook
from pypdf import PdfReader


TEXT_SUFFIXES = {".md", ".txt", ".csv", ".tsv", ".json", ".yaml", ".yml", ".log"}
SUPPORTED_SUFFIXES = TEXT_SUFFIXES | {".pdf", ".docx", ".xlsx"}


class _PasswordProtectedDocumentError(ValueError):
    """Keep actionable password errors out of generic parser fallbacks."""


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
    return _truncate("\n".join(rows), max_chars)


def _extract_pdf(path: Path, max_chars: int | None) -> str:
    with path.open("rb") as file_handle:
        if b"%PDF-" not in file_handle.read(1024):
            raise ValueError("file does not contain a valid PDF header")
    parser_error: Exception | None = None
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted and not reader.decrypt(""):
            raise _PasswordProtectedDocumentError(
                "PDF 文件已加密，需要提供密码并另存为未加密 PDF 后才能抽取。"
            )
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
        extracted = _truncate("\n\n".join(pages), max_chars)
        if extracted.strip():
            return extracted
    except _PasswordProtectedDocumentError:
        raise
    except Exception as exc:  # noqa: BLE001 - compatible command line tools may still read the PDF.
        parser_error = exc

    extracted = _extract_pdf_with_pdftotext(path, max_chars)
    if extracted.strip():
        return extracted
    extracted = _extract_pdf_with_ocr(path, max_chars)
    if extracted.strip():
        return extracted
    if parser_error is not None:
        raise ValueError(
            f"PDF 结构无法由当前解析器读取，兼容解析和 OCR 也未提取到文字：{parser_error}"
        ) from parser_error
    raise ValueError("PDF 仅包含图片或没有可提取文字，当前 OCR 未识别到有效内容。")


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
    with path.open("rb") as file_handle:
        if file_handle.read(8) == bytes.fromhex("d0cf11e0a1b11ae1"):
            raise ValueError(
                "Excel 文件是加密或密码保护的 Office 容器，请解密并另存为标准 .xlsx 后再同步。"
            )
    try:
        return _extract_xlsx_with_openpyxl(path, max_chars)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as parser_error:
        try:
            extracted = _extract_xlsx_with_ooxml(path, max_chars)
        except Exception as fallback_error:
            raise ValueError(
                f"Excel 工作表结构无法读取：{parser_error}"
            ) from fallback_error
        if extracted.strip():
            return extracted
        raise ValueError(f"Excel 工作表没有可提取内容：{parser_error}") from parser_error


def _extract_xlsx_with_openpyxl(path: Path, max_chars: int | None) -> str:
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


def _extract_xlsx_with_ooxml(path: Path, max_chars: int | None) -> str:
    """Read cell values directly when malformed coordinates break openpyxl."""
    main_ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    package_rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
    with zipfile.ZipFile(path) as archive:
        shared_strings = _xlsx_shared_strings(archive, main_ns)
        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        relationships = ElementTree.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        targets = {
            item.attrib["Id"]: item.attrib["Target"]
            for item in relationships.findall(f"{{{package_rel_ns}}}Relationship")
            if item.attrib.get("Id") and item.attrib.get("Target")
        }
        sheet_entries: list[tuple[str, str]] = []
        for sheet in workbook.findall(f".//{{{main_ns}}}sheet"):
            relationship_id = sheet.attrib.get(f"{{{rel_ns}}}id", "")
            target = targets.get(relationship_id, "")
            if not target:
                continue
            archive_path = (
                target.lstrip("/")
                if target.startswith("/xl/")
                else f"xl/{target.lstrip('/')}"
            )
            sheet_entries.append((sheet.attrib.get("name", "sheet"), archive_path))

        lines: list[str] = []
        total_chars = 0
        for title, archive_path in sheet_entries:
            heading = f"# sheet: {title}"
            lines.append(heading)
            total_chars += len(heading) + 1
            if _limit_reached(total_chars, max_chars):
                break
            sheet_root = ElementTree.fromstring(archive.read(archive_path))
            for row in sheet_root.findall(f".//{{{main_ns}}}row"):
                values = [
                    _xlsx_cell_value(cell, shared_strings, main_ns)
                    for cell in row.findall(f"{{{main_ns}}}c")
                ]
                if not any(value.strip() for value in values):
                    continue
                line = " | ".join(values)
                lines.append(line)
                total_chars += len(line) + 1
                if _limit_reached(total_chars, max_chars):
                    return _truncate("\n".join(lines), max_chars)
        return _truncate("\n".join(lines), max_chars)


def _xlsx_shared_strings(archive: zipfile.ZipFile, main_ns: str) -> list[str]:
    try:
        root = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
    except KeyError:
        return []
    return [
        "".join(node.itertext())
        for node in root.findall(f"{{{main_ns}}}si")
    ]


def _xlsx_cell_value(
    cell: ElementTree.Element,
    shared_strings: list[str],
    main_ns: str,
) -> str:
    cell_type = cell.attrib.get("t", "")
    if cell_type == "inlineStr":
        inline = cell.find(f"{{{main_ns}}}is")
        return "".join(inline.itertext()) if inline is not None else ""
    value_node = cell.find(f"{{{main_ns}}}v")
    value = value_node.text if value_node is not None and value_node.text is not None else ""
    if cell_type == "s":
        try:
            return shared_strings[int(value)]
        except (ValueError, IndexError):
            return value
    if cell_type == "b":
        return "TRUE" if value == "1" else "FALSE"
    return value


def _extract_pdf_with_pdftotext(path: Path, max_chars: int | None) -> str:
    executable = shutil.which("pdftotext")
    if not executable:
        return ""
    try:
        completed = subprocess.run(
            [executable, "-layout", str(path), "-"],
            capture_output=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if completed.returncode != 0:
        return ""
    return _truncate(completed.stdout.decode("utf-8", errors="replace"), max_chars)


def _extract_pdf_with_ocr(path: Path, max_chars: int | None) -> str:
    renderer = shutil.which("pdftoppm")
    tesseract = shutil.which("tesseract")
    if not renderer or not tesseract:
        return ""
    languages = _tesseract_languages(tesseract)
    if not languages:
        return ""
    preferred = "chi_sim+eng" if "chi_sim" in languages and "eng" in languages else (
        "chi_sim" if "chi_sim" in languages else "eng"
    )
    with tempfile.TemporaryDirectory(prefix="nas-ai-pdf-ocr-") as temp_root:
        output_prefix = Path(temp_root) / "page"
        try:
            rendered = subprocess.run(
                [
                    renderer,
                    "-png",
                    "-r",
                    "200",
                    "-f",
                    "1",
                    "-l",
                    "20",
                    str(path),
                    str(output_prefix),
                ],
                capture_output=True,
                check=False,
                timeout=120,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ""
        if rendered.returncode != 0:
            return ""
        parts: list[str] = []
        total_chars = 0
        for index, image_path in enumerate(sorted(Path(temp_root).glob("page-*.png")), start=1):
            try:
                completed = subprocess.run(
                    [tesseract, str(image_path), "stdout", "-l", preferred, "--psm", "6"],
                    capture_output=True,
                    check=False,
                    timeout=60,
                )
            except (OSError, subprocess.TimeoutExpired):
                continue
            if completed.returncode != 0:
                continue
            text = completed.stdout.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            block = f"[ocr page {index}]\n{text}"
            parts.append(block)
            total_chars += len(block) + 2
            if _limit_reached(total_chars, max_chars):
                break
        return _truncate("\n\n".join(parts), max_chars)


def _tesseract_languages(executable: str) -> set[str]:
    try:
        completed = subprocess.run(
            [executable, "--list-langs"],
            capture_output=True,
            check=False,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return set()
    if completed.returncode != 0:
        return set()
    return {
        line.strip()
        for line in completed.stdout.splitlines()
        if line.strip() and not line.lower().startswith("list of available")
    }


def iter_supported_files(
    root: Path,
    max_file_mb: int,
    exclude_dirs: set[str],
    exclude_keywords: tuple[str, ...],
    on_error: Callable[[OSError], None] | None = None,
    start_after: str = "",
) -> Iterable[Path]:
    max_bytes = max_file_mb * 1024 * 1024
    resolved_root = root.resolve()
    for current, dirnames, filenames in os.walk(resolved_root, onerror=on_error):
        dirnames[:] = [
            name for name in dirnames
            if name not in exclude_dirs
            and not name.startswith(".")
            and not _has_excluded_keyword(name, exclude_keywords)
        ]
        dirnames.sort(key=str.casefold)
        current_path = Path(current)
        for filename in sorted(filenames, key=str.casefold):
            if filename.startswith((".", "~$")):
                continue
            if _has_excluded_keyword(filename, exclude_keywords):
                continue
            path = current_path / filename
            if path.suffix.lower() not in SUPPORTED_SUFFIXES:
                continue
            try:
                resolved_path = path.resolve()
                if resolved_root not in resolved_path.parents:
                    continue
                relative_path = path.relative_to(resolved_root).as_posix()
                if start_after and relative_path.casefold() <= start_after.casefold():
                    continue
                if path.stat().st_size <= max_bytes:
                    yield path
            except OSError as exc:
                if on_error:
                    on_error(exc)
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
