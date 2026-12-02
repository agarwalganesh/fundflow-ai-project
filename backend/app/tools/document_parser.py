"""Document parser tool for PDF text extraction.

Strategy:
  1. PyMuPDF (``fitz``) — fast, robust to most modern PDFs.
  2. pdfplumber — fallback for PDFs PyMuPDF chokes on (some
     older / non-standard ones, certain form-heavy layouts).

Distinguishes three failure modes that all need to be reported to
the user:
  - **corrupt**: the file isn't a readable PDF at all.
  - **empty**:   the file is a valid PDF but contains zero
                  extractable text (likely a scanned / image-only
                  document — OCR is not part of FundFlow AI today).
  - **missing**: the file path doesn't exist on disk.

The caller (the resume service) raises ``ValueError`` for empty
extractions; the upload route translates that into a 400 with a
clear, user-facing message.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import fitz  # PyMuPDF
import pdfplumber

logger = logging.getLogger("fundflow")


class PDFParser:
    """PDF parser with PyMuPDF primary and pdfplumber fallback."""

    @staticmethod
    def extract_text_pymupdf(file_path: str) -> Optional[str]:
        """Extract text from PDF using PyMuPDF (fitz).

        Returns the joined text of every page, ``None`` if the file
        is unreadable, and an empty string when the file is a
        readable PDF that contains no extractable text (caller
        decides how to treat that).
        """
        try:
            doc = fitz.open(file_path)
        except Exception as exc:
            logger.error("PyMuPDF could not open PDF: %s", exc)
            return None
        try:
            parts: list[str] = []
            for page in doc:
                parts.append(page.get_text())
            return "".join(parts)
        except Exception as exc:
            logger.error("PyMuPDF extraction failed: %s", exc)
            return None
        finally:
            doc.close()

    @staticmethod
    def extract_text_pdfplumber(file_path: str) -> Optional[str]:
        """Extract text from PDF using pdfplumber (fallback).

        Returns the joined text of every page, ``None`` if pdfplumber
        itself cannot open the file (e.g. ``MediaBox`` missing), and
        an empty string when the file is a valid PDF with no
        extractable text.
        """
        try:
            with pdfplumber.open(file_path) as pdf:
                parts: list[str] = []
                for page in pdf.pages:
                    parts.append(page.extract_text() or "")
                return "".join(parts)
        except Exception as exc:
            logger.error("pdfplumber extraction failed: %s", exc)
            return None

    @staticmethod
    def extract_text(file_path: str) -> str:
        """Extract text from PDF with automatic fallback.

        Args:
            file_path: Path to PDF file.

        Returns:
            Extracted text. May be an empty string if the file is a
            valid PDF that contains no extractable text — callers
            should treat empty extraction as a real failure.

        Raises:
            ValueError: when the file does not exist, is unreadable
                by every available extractor, or contains no
                extractable text.
        """
        path = Path(file_path)
        if not path.exists():
            raise ValueError(f"File not found: {file_path}")

        # PyMuPDF first — fast, robust, primary.
        text = PDFParser.extract_text_pymupdf(file_path)
        if text:
            logger.info(
                "Successfully extracted %d chars using PyMuPDF",
                len(text),
            )
            return text

        # pdfplumber fallback for files PyMuPDF couldn't parse at all.
        text = PDFParser.extract_text_pdfplumber(file_path)
        if text:
            logger.info(
                "Successfully extracted %d chars using pdfplumber fallback",
                len(text),
            )
            return text

        # Both extractors failed. PyMuPDF returning None means the
        # file isn't a readable PDF; pdfplumber returning None means
        # the same. An empty string from either means a valid but
        # text-less PDF (e.g. scanned image). Surface that as a
        # distinct user-facing error so the upload route can return
        # an actionable 400 instead of a misleading 500.
        if PDFParser.validate_pdf(file_path):
            raise ValueError(
                "The PDF appears to be a scanned or image-only "
                "document with no extractable text. OCR is not "
                "currently supported — please upload a text-based PDF."
            )
        raise ValueError(
            "Failed to read the PDF — the file appears to be "
            "corrupted or is not a valid PDF."
        )

    @staticmethod
    def validate_pdf(file_path: str) -> bool:
        """True if the file is a readable PDF (regardless of content)."""
        try:
            doc = fitz.open(file_path)
        except Exception:
            return False
        try:
            return True
        finally:
            doc.close()
