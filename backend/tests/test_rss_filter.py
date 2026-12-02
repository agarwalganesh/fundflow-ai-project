"""Tests for the pre-cache validation gate.

Sprint 17 — PROMPT 3 relaxed the gate so RSS-derived records without
a parsed funding_round still survive. These tests pin the new
contract.
"""
from __future__ import annotations

import pytest

from app.services._deterministic_extractor import (
    _EXTRACTION_SCORE_THRESHOLD,
    filter_records,
    validate_company_record,
)


def _record(**overrides):
    base = {
        "name": "Acme AI",
        "tagline": "AI startup",
        "funding_amount": "$20M",
        "industry": "AI",
        "extraction_score": 80,
    }
    base.update(overrides)
    return base


def test_validate_accepts_record_without_funding_round() -> None:
    """Funding round is intentionally OPTIONAL now."""
    ok, reasons = validate_company_record(
        _record()  # no funding_round
    )
    assert ok, reasons
    assert "missing or empty funding_round" not in reasons


def test_validate_accepts_low_extraction_score_above_threshold() -> None:
    """Score just above the new threshold survives."""
    ok, reasons = validate_company_record(
        _record(extraction_score=_EXTRACTION_SCORE_THRESHOLD)
    )
    assert ok, reasons


def test_validate_rejects_extraction_score_below_threshold() -> None:
    ok, reasons = validate_company_record(
        _record(extraction_score=_EXTRACTION_SCORE_THRESHOLD - 1)
    )
    assert not ok
    assert any("extraction_score" in r for r in reasons)


def test_validate_still_requires_name() -> None:
    ok, reasons = validate_company_record(
        _record(name="")
    )
    assert not ok
    assert any("missing name" in r for r in reasons)


def test_validate_still_rejects_unknown_name() -> None:
    ok, reasons = validate_company_record(
        _record(name="UNKNOWN")
    )
    assert not ok


def test_validate_still_rejects_unparseable_funding_amount() -> None:
    ok, reasons = validate_company_record(
        _record(funding_amount="a lot")
    )
    assert not ok


def test_filter_records_keeps_records_missing_funding_round() -> None:
    """filter_records is the gate the cache writer uses. It must
    no longer drop a record just because funding_round is empty.
    """
    records = [
        _record(name="With Round", funding_round="Series A"),
        _record(name="Without Round"),  # the new case
    ]
    valid, rejected = filter_records(records)
    names = [r["name"] for r in valid]
    assert "With Round" in names
    assert "Without Round" in names
    assert rejected == []


def test_filter_records_still_drops_invalid_records() -> None:
    records = [
        _record(name=""),  # invalid
        _record(funding_amount="not money"),  # invalid
    ]
    valid, rejected = filter_records(records)
    assert valid == []
    assert len(rejected) == 2
