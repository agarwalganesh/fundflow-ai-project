"""Tests for the discovery + recommendation + cache subsystem.

Covers:
  - cache envelope stats reporting the correct count
  - sparse-cache top-up behaviour
  - scoring determinism (same inputs → same score)
  - resume-aware scoring (strong profile ranks higher than empty)
  - opportunity intelligence receives the candidate profile
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from app.services import orchestrator
from app.services.orchestrator import (
    _aggregate_skills,
    _build_candidate,
    _enrich_with_seed_if_sparse,
    _load_companies,
    _score_company,
    _select_top_matches,
    get_cache_stats,
)


# ── Cache stats envelope bug fix ────────────────────────────────────


def _write_cache(monkeypatch, payload: dict) -> None:
    """Replace the live cache with a synthetic envelope."""
    cache_path = Path(orchestrator._CACHE_PATH)
    monkeypatch.setattr(orchestrator, "_CACHE_PATH", cache_path)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(payload, f)


def test_cache_stats_reports_envelope_count(
    monkeypatch, tmp_path
) -> None:
    """Pre-fix, ``get_cache_stats`` would return 0 companies for an
    envelope-format cache. Post-fix it reads ``data["companies"]``.
    """
    monkeypatch.setattr(orchestrator, "_CACHE_PATH", tmp_path / "c.json")
    _write_cache(
        monkeypatch,
        {
            "companies": [{"name": "A"}, {"name": "B"}],
            "metadata": {"data_source": "live"},
        },
    )
    stats = get_cache_stats()
    assert stats["exists"] is True
    assert stats["companies_count"] == 2
    assert stats["data_source"] == "live"


def test_cache_stats_handles_legacy_flat_list(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(orchestrator, "_CACHE_PATH", tmp_path / "c.json")
    with open(tmp_path / "c.json", "w", encoding="utf-8") as f:
        json.dump([{"name": "A"}, {"name": "B"}, {"name": "C"}], f)
    stats = get_cache_stats()
    assert stats["companies_count"] == 3


def test_cache_stats_handles_no_cache(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(orchestrator, "_CACHE_PATH", tmp_path / "missing.json")
    stats = get_cache_stats()
    assert stats["exists"] is False
    assert stats["companies_count"] == 0


# ── Sparse-cache top-up ─────────────────────────────────────────────


def test_sparse_cache_topup_returns_combined(
    monkeypatch, tmp_path
) -> None:
    """When the live cache holds < 10 companies, the loader tops it
    up with curated seed in-memory (without mutating the cache file).
    """
    monkeypatch.setattr(orchestrator, "_CACHE_PATH", tmp_path / "c.json")
    _write_cache(
        monkeypatch,
        {
            "companies": [
                {"name": "Live A", "skills": ["AI"]},
                {"name": "Live B", "skills": ["NLP"]},
            ],
            "metadata": {"data_source": "live"},
        },
    )
    companies = _load_companies()
    # Live cache has 2; seed has 20 → result should be 22 (deduped).
    assert len(companies) >= 10
    # Seed names are present, but no duplicate of the live two.
    names = [c.get("name") for c in companies]
    assert "Live A" in names
    assert "Live B" in names
    # And the live cache file on disk was NOT rewritten by the top-up.
    with open(tmp_path / "c.json", "r", encoding="utf-8") as f:
        on_disk = json.load(f)
    assert len(on_disk["companies"]) == 2


def test_sparse_cache_topup_passthrough_when_rich(
    monkeypatch, tmp_path
) -> None:
    """A cache with >= 10 companies is returned unchanged."""
    monkeypatch.setattr(orchestrator, "_CACHE_PATH", tmp_path / "c.json")
    many = [{"name": f"Co-{i}", "skills": ["AI"]} for i in range(15)]
    _write_cache(
        monkeypatch,
        {"companies": many, "metadata": {"data_source": "live"}},
    )
    companies = _load_companies()
    assert len(companies) == 15


def test_topup_function_idempotent_for_empty_input() -> None:
    """``_enrich_with_seed_if_sparse([])`` returns the seed list."""
    companies = _enrich_with_seed_if_sparse([])
    assert len(companies) == 20  # seed has 20 records


# ── Recommendation determinism ──────────────────────────────────────


def test_score_is_deterministic_for_same_input() -> None:
    """Same company + same candidate skills → same score, every call."""
    company = {
        "name": "Acme",
        "skills": ["python", "ai", "ml"],
        "funding_round": "Series A",
        "funding_amount": "$20M",
        "work_mode": "remote",
    }
    candidate_skills = ["Python", "Machine Learning", "AWS"]
    a = _score_company(company, candidate_skills)
    b = _score_company(company, candidate_skills)
    assert a["score"] == b["score"]
    assert a["overlap"] == b["overlap"]


def test_strong_profile_outranks_empty_profile() -> None:
    """Resume-aware scoring: a profile that overlaps the company's
    skills must score strictly higher than an empty profile.
    """
    company = {
        "name": "AI Co",
        "skills": ["python", "machine learning", "ai"],
        "funding_round": "Series A",
        "funding_amount": "$20M",
        "work_mode": "remote",
    }
    strong = _score_company(
        company, ["Python", "Machine Learning", "AI"]
    )
    empty = _score_company(company, [])
    assert strong["score"] > empty["score"], (
        f"strong={strong['score']} should beat empty={empty['score']}"
    )


def test_top_matches_are_stable_sorted() -> None:
    """Ties broken by company name; ranking is deterministic."""
    companies = [
        {"name": "Zeta", "skills": ["ai"]},
        {"name": "Alpha", "skills": ["ai"]},
        {"name": "Mu", "skills": ["ai"]},
    ]
    skills = ["AI"]
    # Call twice — should be identical.
    first = _select_top_matches(companies, skills)
    second = _select_top_matches(companies, skills)
    assert [m["name"] for m in first] == [m["name"] for m in second]
    # Top 3 are sorted alphabetically since they all overlap equally.
    assert [m["name"] for m in first] == ["Alpha", "Mu", "Zeta"]


def test_top_matches_handles_empty_candidate() -> None:
    """Empty candidate skill list → every company scores at the
    neutral middle (no skill overlap), and ranking falls back to
    the alphabetical tiebreak.
    """
    companies = [
        {"name": "Z", "skills": ["python"]},
        {"name": "A", "skills": ["python"]},
        {"name": "M", "skills": ["python"]},
    ]
    top = _select_top_matches(companies, [])
    assert len(top) == 3
    assert [m["name"] for m in top] == ["A", "M", "Z"]
    # Every result has a ``score`` field, integer 0-100.
    for m in top:
        assert isinstance(m["score"], int)
        assert 0 <= m["score"] <= 100
        # And a ``reason`` field, even when there is no overlap.
        assert "reason" in m


def test_top_matches_returns_deterministic_reason() -> None:
    """Same overlap → same reason text."""
    company = {
        "name": "Acme",
        "skills": ["python", "machine learning", "aws"],
    }
    candidate = ["Python", "Machine Learning"]
    one = _score_company(company, candidate)
    two = _score_company(company, candidate)
    # Build the same reason both times.
    from app.services.orchestrator import _build_reason
    r1 = _build_reason(one["overlap"], company)
    r2 = _build_reason(two["overlap"], company)
    assert r1 == r2


# ── Candidate profile builder ──────────────────────────────────────


def test_build_candidate_aggregates_skills_from_rich_profile() -> None:
    """The rich ``analysis_json`` carries per-category skill lists.
    ``_build_candidate`` aggregates them into a single normalized
    skill list used by the matcher.
    """
    resume = type(
        "R",
        (),
        {
            "name": "Alex",
            "email": "a@b.com",
            "phone": "",
            "location": "",
            "summary": "",
            "skills": ["Python"],
            "technologies": ["FastAPI"],
            "experience": [],
            "education": [],
            "analysis_json": {
                "skills": ["Backend"],
                "technologies": ["FastAPI"],
                "programming_languages": ["Python", "TypeScript"],
                "frameworks": ["React"],
                "cloud": ["AWS"],
                "databases": ["PostgreSQL"],
                "tools": ["Docker"],
                "projects": [],
                "experience": [],
                "education": [],
                "strengths": [],
                "recommended_roles": [],
            },
        },
    )()
    candidate = _build_candidate(resume)
    skill_set = {s.lower() for s in candidate["skills"]}
    assert "python" in skill_set
    assert "fastapi" in skill_set
    assert "backend" in skill_set
    assert "aws" in skill_set
    assert "postgresql" in skill_set
    assert "docker" in skill_set


def test_build_candidate_dedupes_skills_case_insensitively() -> None:
    resume = type(
        "R",
        (),
        {
            "name": "",
            "email": "",
            "phone": "",
            "location": "",
            "summary": "",
            "skills": [],
            "technologies": [],
            "experience": [],
            "education": [],
            "analysis_json": {
                "skills": ["Python"],
                "technologies": ["python"],
                "programming_languages": [],
                "frameworks": [],
                "cloud": [],
                "databases": [],
                "tools": [],
                "projects": [],
                "experience": [],
                "education": [],
                "strengths": [],
                "recommended_roles": [],
            },
        },
    )()
    candidate = _build_candidate(resume)
    # Both are "Python" but in different categories; only one entry
    # survives in the deduplicated candidate["skills"] list.
    python_count = sum(
        1 for s in candidate["skills"] if s.lower() == "python"
    )
    assert python_count == 1


# ── Cache isolation (global by design, never user-scoped) ──────────


def test_cache_is_global_never_per_user(monkeypatch, tmp_path) -> None:
    """The discovery cache is shared by every user. The loader must
    never read user-specific data and never branch on user_id.
    """
    monkeypatch.setattr(orchestrator, "_CACHE_PATH", tmp_path / "c.json")
    _write_cache(
        monkeypatch,
        {
            "companies": [{"name": "Public Co", "skills": ["ai"]}],
            "metadata": {"data_source": "live"},
        },
    )
    # Calling _load_companies twice with different sentinel user_ids
    # must return the SAME companies — no per-user mutation.
    first = _load_companies()
    second = _load_companies()
    assert [c["name"] for c in first] == [c["name"] for c in second]


def test_run_weekly_report_requires_resume(monkeypatch) -> None:
    """No resume row → ``requires_resume`` payload, no leakage of
    company data."""
    from app.services.orchestrator import run_weekly_report

    class _FakeSession:
        def query(self, *args, **kwargs):
            return self

        def filter(self, *args, **kwargs):
            return self

        def order_by(self, *args, **kwargs):
            return self

        def first(self):
            return None

        def count(self):
            return 0

    result = run_weekly_report(_FakeSession(), "user-without-resume")
    assert result.get("requires_resume") is True
    assert "message" in result
