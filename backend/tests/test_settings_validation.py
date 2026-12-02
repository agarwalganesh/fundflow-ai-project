"""Tests for ``validate_settings``.

Covers:
  - production startup fails when JWT_SECRET is missing
  - production startup succeeds with a valid JWT_SECRET
  - development startup preserves the documented dev behavior
  - the regression that previously caused JWT_SECRET to be silently
    dropped during the second ``missing = [...]`` reassignment.

These tests monkeypatch the module-level ``settings`` so they do not
depend on the actual environment. They run in any pytest invocation
without needing live network or external services.
"""
from __future__ import annotations

import pytest

from app.core import config


@pytest.fixture
def isolated_settings(monkeypatch):
    """Return a fresh settings-like object with controllable flags.

    Patches the module-level ``settings`` so ``validate_settings``
    reads the values we want it to see, without touching the real
    environment or the process-wide Settings singleton.
    """
    class _Stub:
        pass

    stub = _Stub()
    stub.DATABASE_URL = "sqlite:///./test.db"
    # JWT_SECRET and REQUIRE_USER_SCOPE are intentionally unset on
    # the stub — each test sets what it needs.
    monkeypatch.setattr(config, "settings", stub)
    return stub


def test_case_a_production_without_jwt_secret_must_fail(
    isolated_settings, monkeypatch
) -> None:
    """CASE A: REQUIRE_USER_SCOPE=true, JWT_SECRET='' → MUST fail."""
    isolated_settings.REQUIRE_USER_SCOPE = True
    isolated_settings.JWT_SECRET = ""
    with pytest.raises(SystemExit) as exc:
        config.validate_settings()
    # Exit code 1 is the documented failure code.
    assert exc.value.code == 1


def test_case_a_production_with_none_jwt_secret_must_fail(
    isolated_settings
) -> None:
    """CASE A variant: JWT_SECRET explicitly None (e.g. unset env var)
    must also fail."""
    isolated_settings.REQUIRE_USER_SCOPE = True
    isolated_settings.JWT_SECRET = None
    with pytest.raises(SystemExit):
        config.validate_settings()


def test_case_b_production_with_valid_jwt_secret_must_pass(
    isolated_settings
) -> None:
    """CASE B: REQUIRE_USER_SCOPE=true, JWT_SECRET=valid → MUST pass."""
    isolated_settings.REQUIRE_USER_SCOPE = True
    isolated_settings.JWT_SECRET = "a-real-secret-with-enough-entropy"
    # Should return without raising.
    config.validate_settings()


def test_case_c_development_without_jwt_secret_must_pass(
    isolated_settings
) -> None:
    """CASE C: REQUIRE_USER_SCOPE=false, JWT_SECRET='' → preserved
    dev behavior (no SystemExit)."""
    isolated_settings.REQUIRE_USER_SCOPE = False
    isolated_settings.JWT_SECRET = ""
    # Should return without raising.
    config.validate_settings()


def test_database_url_still_required_in_production(
    isolated_settings
) -> None:
    """Regression: DATABASE_URL must still be required even when
    JWT_SECRET is set.
    """
    isolated_settings.REQUIRE_USER_SCOPE = True
    isolated_settings.JWT_SECRET = "a-real-secret"
    isolated_settings.DATABASE_URL = ""  # missing
    with pytest.raises(SystemExit) as exc:
        config.validate_settings()
    assert exc.value.code == 1


def test_jwt_secret_missing_message_is_clear(
    isolated_settings, capsys
) -> None:
    """The error block printed to stderr must mention JWT_SECRET
    so operators can act on it."""
    isolated_settings.REQUIRE_USER_SCOPE = True
    isolated_settings.JWT_SECRET = ""
    with pytest.raises(SystemExit):
        config.validate_settings()
    captured = capsys.readouterr()
    assert "JWT_SECRET" in captured.err


def test_regression_against_double_reassignment_bug(
    isolated_settings
) -> None:
    """Direct test against the pre-Prompt-5 bug.

    The pre-fix code looked like::

        missing = [name for name in _REQUIRED_VARS if ...]
        if settings.REQUIRE_USER_SCOPE and not settings.JWT_SECRET:
            missing.append("JWT_SECRET")
        if not missing:
            return
        # ← bug: this line clobbered the JWT_SECRET entry
        missing = [name for name in _REQUIRED_VARS if ...]
        if not missing:
            return

    If a future refactor reintroduces the second reassignment, this
    test must fail. It inspects ``validate_settings``'s source code
    to ensure the JWT_SECRET append happens AFTER the only missing=
    assignment and BEFORE any subsequent assignment or early-return
    that would clobber it.
    """
    import inspect

    source = inspect.getsource(config.validate_settings)
    lines = source.splitlines()
    # Strip whitespace and skip blanks/comments.
    meaningful = [line.strip() for line in lines if line.strip()]

    # Find every assignment to ``missing`` (with or without annotation).
    missing_assign_lines = [
        i for i, line in enumerate(meaningful)
        if line.startswith("missing")
        and "=" in line
        and "missing.append" not in line
    ]

    assert len(missing_assign_lines) == 1, (
        "validate_settings must assign `missing` exactly once. "
        f"Found {len(missing_assign_lines)} assignments at lines: "
        f"{missing_assign_lines}. Reassigning `missing` after "
        "appending JWT_SECRET silently drops the JWT_SECRET check — "
        "this is the bug PROMPT 5 fixed."
    )

    # Find the JWT_SECRET append and the next early-return or end.
    jwt_append_idx = None
    for i, line in enumerate(meaningful):
        if "missing.append" in line and "JWT_SECRET" in line:
            jwt_append_idx = i
            break
    assert jwt_append_idx is not None, (
        "validate_settings must append JWT_SECRET to missing when "
        "REQUIRE_USER_SCOPE is on."
    )

    # The next ``return`` after the append must be preceded by a
    # check that includes JWT_SECRET's effect (i.e. the JWT_SECRET
    # append must be evaluated before any unconditional return).
    after_append = meaningful[jwt_append_idx + 1:]
    next_return = None
    for i, line in enumerate(after_append):
        if line == "return" or line.startswith("return "):
            next_return = i
            break

    # If there's a return immediately after the append, the check
    # `if not missing: return` is fine because ``missing`` still
    # contains JWT_SECRET. If there is ANOTHER assignment to missing
    # between the append and the return, that is the bug.
    if next_return is not None:
        intervening = after_append[:next_return]
        for line in intervening:
            assert not (
                line.startswith("missing = ")
                or line.startswith("missing: List[str] = ")
            ), (
                "An assignment to `missing` between the JWT_SECRET "
                "append and the next return clobbers the JWT_SECRET "
                "check."
            )
