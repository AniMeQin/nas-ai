from pathlib import Path

import pytest
from openpyxl import Workbook

from nas_ai_service import extractors
from nas_ai_service.extractors import extract_text, iter_supported_files


def test_pdf_with_non_pdf_content_is_rejected_before_parsing(tmp_path: Path) -> None:
    invalid_pdf = tmp_path / "invalid.pdf"
    invalid_pdf.write_bytes(b"not actually a PDF document")

    with pytest.raises(ValueError, match="valid PDF header"):
        extract_text(invalid_pdf)


def test_csv_single_long_cell_respects_character_limit(tmp_path: Path) -> None:
    csv_path = tmp_path / "large-cell.csv"
    csv_path.write_text(f"name,value\nmarker,{'x' * 5000}\n", encoding="utf-8")

    result = extract_text(csv_path, max_chars=100)

    assert len(result) == 100


def test_password_protected_pdf_reports_actionable_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    encrypted_pdf = tmp_path / "protected.pdf"
    encrypted_pdf.write_bytes(b"%PDF-1.7\n")

    class EncryptedReader:
        is_encrypted = True

        def decrypt(self, _password: str) -> int:
            return 0

    monkeypatch.setattr(extractors, "PdfReader", lambda _path: EncryptedReader())

    with pytest.raises(ValueError, match="PDF.*加密.*密码"):
        extract_text(encrypted_pdf)


def test_encrypted_office_container_reports_actionable_error(tmp_path: Path) -> None:
    encrypted_xlsx = tmp_path / "protected.xlsx"
    encrypted_xlsx.write_bytes(bytes.fromhex("d0cf11e0a1b11ae1") + b"\0" * 64)

    with pytest.raises(ValueError, match="Excel.*加密|密码保护"):
        extract_text(encrypted_xlsx)


def test_pdf_parser_failure_uses_command_line_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compatible_pdf = tmp_path / "fallback.pdf"
    compatible_pdf.write_bytes(b"%PDF-1.7\n")

    def fail_reader(_path: str):
        raise RuntimeError("simulated pypdf compatibility failure")

    monkeypatch.setattr(extractors, "PdfReader", fail_reader)
    monkeypatch.setattr(
        extractors,
        "_extract_pdf_with_pdftotext",
        lambda _path, _limit: "FALLBACK_TEXT_MARKER",
    )

    assert extract_text(compatible_pdf) == "FALLBACK_TEXT_MARKER"


def test_office_temporary_files_are_not_discovered(tmp_path: Path) -> None:
    (tmp_path / "~$editing.docx").write_bytes(b"temporary lock")
    (tmp_path / "real.docx").write_bytes(b"document")

    paths = list(iter_supported_files(tmp_path, 10, set(), ()))

    assert [path.name for path in paths] == ["real.docx"]


def test_xlsx_parser_failure_uses_ooxml_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workbook_path = tmp_path / "fallback.xlsx"
    workbook = Workbook()
    workbook.active.title = "数据"
    workbook.active.append(["姓名", "状态"])
    workbook.active.append(["测试用户", "已启用"])
    workbook.save(workbook_path)

    monkeypatch.setattr(
        extractors,
        "load_workbook",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("bad cell coordinate")),
    )

    result = extract_text(workbook_path)

    assert "# sheet: 数据" in result
    assert "姓名 | 状态" in result
    assert "测试用户 | 已启用" in result
