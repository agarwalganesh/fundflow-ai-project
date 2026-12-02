"""Tests for ``app.tools.document_parser.PDFParser``."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.tools.document_parser import PDFParser


def test_extract_text_returns_non_empty_for_test_fixture(
    test_resume_pdf: Path,
) -> None:
    """The committed test_resume.pdf must extract real text."""
    text = PDFParser.extract_text(str(test_resume_pdf))
    assert text.strip(), "test_resume.pdf extracted to empty string"
    # Sanity-check that the expected candidate name made it through.
    assert "Alex Morgan" in text
    # And that the skill line is preserved.
    assert "Python" in text


def test_extract_text_raises_for_missing_file(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist.pdf"
    with pytest.raises(ValueError, match="File not found"):
        PDFParser.extract_text(str(missing))


def test_extract_text_raises_for_garbage_file(tmp_path: Path) -> None:
    """Random bytes are not a valid PDF — the parser must say so."""
    bogus = tmp_path / "bogus.pdf"
    bogus.write_bytes(b"this is not a pdf" * 100)
    with pytest.raises(ValueError, match="corrupted"):
        PDFParser.extract_text(str(bogus))


def test_extract_text_distinguishes_empty_pdf(tmp_path: Path) -> None:
    """A valid-but-empty PDF (no text streams) should be flagged as
    scanned/image-only, not silently return an empty string.

    Uses PyMuPDF to author a minimal valid PDF that contains no
    text. We don't assert the exact error wording — just that a
    ValueError surfaces and references either 'scanned' or 'image'.
    """
    import fitz

    empty_pdf = tmp_path / "empty.pdf"
    doc = fitz.open()  # brand-new document
    doc.new_page()  # one blank page, no text drawn
    doc.save(str(empty_pdf))
    doc.close()

    with pytest.raises(ValueError, match=r"(?i)scanned|image"):
        PDFParser.extract_text(str(empty_pdf))


def test_validate_pdf_accepts_good_pdf(test_resume_pdf: Path) -> None:
    assert PDFParser.validate_pdf(str(test_resume_pdf)) is True


def test_validate_pdf_rejects_garbage(tmp_path: Path) -> None:
    bogus = tmp_path / "bogus.pdf"
    bogus.write_bytes(b"not a pdf")
    assert PDFParser.validate_pdf(str(bogus)) is False
