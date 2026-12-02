"""Generate a deterministic, valid PDF resume fixture for tests.

Used by ``tests/test_resume_service.py`` and the upload route smoke
tests. The fixture must be a real, readable PDF (not an empty stub)
so the project's PDF extraction path can actually exercise its
parsing logic.

Re-running this script overwrites ``backend/test_resume.pdf`` with
identical content (deterministic — no timestamps, no random IDs).

Usage (from backend/):
    venv/Scripts/python scripts/generate_test_resume.py
"""
from __future__ import annotations

from pathlib import Path

from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
)


# All content is synthetic — no real-world personal data.
# Each entry is a (kind, text) tuple so the renderer can apply the
# right style without re-emitting section headers as plain text.
RESUME_BLOCKS: list[tuple[str, str]] = [
    ("header", "Alex Morgan"),
    ("body",
     "alex.morgan@example.com  |  +1 (415) 555-0182  |  San Francisco, CA"),
    ("section", "PROFESSIONAL SUMMARY"),
    ("body", (
        "Senior software engineer with 6 years of experience building "
        "production backend systems, data pipelines, and AI-driven "
        "features. Comfortable owning a service end-to-end from API "
        "design to deployment."
    )),
    ("section", "EXPERIENCE"),
    ("body", "Acme Robotics - Senior Software Engineer"),
    ("body", "Jan 2021 - Present"),
    ("body", (
        "Designed and shipped a multi-tenant FastAPI platform serving "
        "4M requests per day. Led the migration from a monolith to "
        "event-driven services on AWS. Introduced observability "
        "tooling that cut MTTR by 35%."
    )),
    ("body", "Northwind Labs - Software Engineer"),
    ("body", "Aug 2018 - Dec 2020"),
    ("body", (
        "Built internal tooling in Python and TypeScript. Owned the "
        "PostgreSQL schema design for the analytics product. Mentored "
        "two junior engineers."
    )),
    ("section", "EDUCATION"),
    ("body", "University of California, Berkeley"),
    ("body", "B.S. Computer Science"),
    ("body", "2018"),
    ("section", "SKILLS"),
    ("body", (
        "Python, TypeScript, Go, FastAPI, React, PostgreSQL, Redis, AWS, "
        "Docker, Kubernetes, Terraform, Git"
    )),
    ("section", "PROJECTS"),
    ("body", (
        "OpenMatch: open-source matching engine for job postings. 1.2k"
        " GitHub stars. Built with Python, FastAPI, and Postgres."
    )),
    ("body", (
        "ResumeLens: side project that uses LLMs to score resume "
        "bullets. React + TypeScript frontend, serverless backend on "
        "AWS Lambda."
    )),
    ("section", "LINKS"),
    ("body", "github.com/alex-morgan  |  linkedin.com/in/alexmorgan-synth"),
]


def build_pdf(output_path: Path) -> None:
    """Render the resume lines into a single-page PDF at ``output_path``."""
    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=LETTER,
        leftMargin=0.75 * inch,
        rightMargin=0.75 * inch,
        topMargin=0.6 * inch,
        bottomMargin=0.6 * inch,
        title="Synthetic test resume",
    )
    styles = getSampleStyleSheet()
    body = ParagraphStyle(
        "Body",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=10.5,
        leading=13.5,
    )
    header = ParagraphStyle(
        "Header",
        parent=body,
        fontName="Helvetica-Bold",
        fontSize=14,
        leading=17,
        spaceAfter=2,
    )
    section = ParagraphStyle(
        "Section",
        parent=body,
        fontName="Helvetica-Bold",
        fontSize=11,
        leading=14,
        spaceBefore=6,
        spaceAfter=2,
    )

    flow = []
    for kind, text in RESUME_BLOCKS:
        if kind == "header":
            flow.append(Paragraph(text, header))
        elif kind == "section":
            flow.append(Paragraph(text, section))
        else:
            flow.append(Paragraph(text, body))
        flow.append(Spacer(1, 2))

    doc.build(flow)


def main() -> None:
    backend_dir = Path(__file__).resolve().parent.parent
    target = backend_dir / "test_resume.pdf"
    build_pdf(target)
    print(f"Wrote {target} ({target.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
