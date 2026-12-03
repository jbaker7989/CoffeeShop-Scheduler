"""Operator batch entrypoint for CS-079 reservation expiry.

These tests cover the scheduling/orchestration layer that an operator scheduler
(for example an n8n cron workflow) drives: explicit tenant allowlist resolution,
per-invocation bounds and safeguards, idempotency, catch-up over repeated runs,
and per-tenant isolation. The batch SQL itself (oldest-first ordering, SKIP
LOCKED, trigger-written audit and notices) is exercised end-to-end against
disposable PostgreSQL in test_cs079_open_shifts.py; here ``expire_batch`` is
stubbed so the orchestration is verified deterministically without a database.
"""

import sys
from pathlib import Path
from uuid import UUID

import psycopg
import pytest

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import expire_open_shift_reservations as job

T1 = UUID("00000000-0000-0000-0000-00000000aa01")
T2 = UUID("00000000-0000-0000-0000-00000000aa02")
T3 = UUID("00000000-0000-0000-0000-00000000aa03")


@pytest.fixture
def backlog(monkeypatch):
    """Replace expire_batch with a bounded, draining per-tenant backlog."""
    pending = {}
    calls = []

    def fake_expire_batch(dsn, tenant_id, limit):
        assert dsn == "stub-dsn"
        assert isinstance(tenant_id, UUID)
        assert 1 <= limit <= job.MAX_BATCH
        calls.append((tenant_id, limit))
        due = pending.get(tenant_id, 0)
        taken = min(limit, due)
        pending[tenant_id] = due - taken
        return taken

    monkeypatch.setattr(job, "expire_batch", fake_expire_batch)
    monkeypatch.setenv("DATABASE_URL", "stub-dsn")
    monkeypatch.delenv(job.ENV_ALLOWLIST, raising=False)
    return pending, calls


# spec: F75.ac3 — the allowlist is explicit; duplicates collapse and order is stable.
def test_allowlist_from_cli_is_deduplicated_and_ordered():
    assert job.resolve_allowlist([T2, T1, T2], None) == [T2, T1]


# spec: F75.ac3 — with no CLI tenants the environment allowlist is parsed (comma or space).
def test_allowlist_from_environment_and_cli_precedence():
    assert job.resolve_allowlist(None, f"{T1}, {T2}  {T1}") == [T1, T2]
    # CLI wins over the environment when both are present.
    assert job.resolve_allowlist([T3], f"{T1},{T2}") == [T3]


# spec: F75.ac3 — a malformed or empty allowlist is rejected, never silently widened.
def test_allowlist_rejects_invalid_and_empty():
    with pytest.raises(ValueError):
        job.resolve_allowlist(None, "not-a-uuid")
    with pytest.raises(ValueError):
        job.resolve_allowlist(None, "")
    with pytest.raises(ValueError):
        job.resolve_allowlist([], None)


# spec: F75.ac3 — a malformed allowlist entry is redacted so a mistyped secret cannot leak.
def test_malformed_allowlist_value_is_redacted(backlog, monkeypatch, capsys):
    _, calls = backlog
    mistyped_value = "synthetic-invalid-tenant"
    with pytest.raises(ValueError) as exc:
        job.resolve_allowlist(None, f"{T1},{mistyped_value}")
    assert mistyped_value not in str(exc.value)
    assert "position 2" in str(exc.value)
    # The same redaction holds when main() reports the configuration error on stderr.
    monkeypatch.setenv(job.ENV_ALLOWLIST, f"{T1},{mistyped_value}")
    assert job.main([]) == 2
    captured = capsys.readouterr()
    assert mistyped_value not in captured.err and mistyped_value not in captured.out
    assert calls == []


# spec: F75.ac3 — a malformed --tenant-id is redacted; argparse never echoes the raw value.
def test_malformed_cli_tenant_id_is_redacted(backlog, capsys):
    _, calls = backlog
    mistyped_value = "synthetic-invalid-cli-tenant"
    assert job.main(["--tenant-id", str(T1), "--tenant-id", mistyped_value]) == 2
    captured = capsys.readouterr()
    assert mistyped_value not in captured.err and mistyped_value not in captured.out
    assert "position 2" in captured.err
    assert calls == []


# spec: F75.ac3 — no allowlist exits as a configuration error without touching the database.
def test_main_without_allowlist_is_config_error(backlog, capsys):
    _, calls = backlog
    assert job.main([]) == 2
    assert calls == []
    assert "allowlist" in capsys.readouterr().err.lower()


# spec: F75.ac3 — limit and max-tenants are bounded; out-of-range values are refused.
@pytest.mark.parametrize("argv", [
    ["--tenant-id", str(T1), "--limit", "0"],
    ["--tenant-id", str(T1), "--limit", str(job.MAX_BATCH + 1)],
    ["--tenant-id", str(T1), "--max-tenants", "0"],
    ["--tenant-id", str(T1), "--max-tenants", str(job.MAX_TENANTS + 1)],
])
def test_main_rejects_out_of_range_bounds(backlog, argv):
    with pytest.raises(SystemExit) as exc:
        job.main(argv)
    assert exc.value.code == 2


# spec: F75.ac3 — an allowlist larger than the per-invocation cap is refused, not truncated.
def test_main_refuses_oversized_allowlist(backlog, capsys):
    _, calls = backlog
    argv = ["--max-tenants", "2", "--tenant-id", str(T1), "--tenant-id", str(T2), "--tenant-id", str(T3)]
    assert job.main(argv) == 2
    assert calls == []
    assert "max-tenants" in capsys.readouterr().err


# spec: F75.ac3 — a missing operations DSN is a configuration error before any work.
def test_main_requires_database_url(backlog, monkeypatch, capsys):
    _, calls = backlog
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert job.main(["--tenant-id", str(T1)]) == 2
    assert calls == []
    assert "DATABASE_URL" in capsys.readouterr().err


# spec: F75.ac3 — a single-tenant run keeps the original line format (backward compatible).
def test_single_tenant_output_is_backward_compatible(backlog, capsys):
    pending, _ = backlog
    pending[T1] = 3
    assert job.main(["--tenant-id", str(T1), "--limit", "100"]) == 0
    assert capsys.readouterr().out.strip() == "Expired reservations: 3"


# spec: F75.ac3 — each invocation does bounded work per tenant and repeated runs catch up.
def test_bounded_per_invocation_and_catches_up(backlog, capsys):
    pending, calls = backlog
    pending[T1] = 5
    pending[T2] = 1
    argv = ["--tenant-id", str(T1), "--tenant-id", str(T2), "--limit", "2"]

    assert job.main(argv) == 0
    first = capsys.readouterr().out
    assert f"Expired reservations [{T1}]: 2" in first
    assert f"Expired reservations [{T2}]: 1" in first
    # No tenant was asked for more than the configured per-run limit.
    assert all(limit == 2 for _, limit in calls)
    assert pending[T1] == 3  # backlog remains, bounded to 2 this run

    assert job.main(argv) == 0  # catch-up drains the remainder over ticks
    assert job.main(argv) == 0
    assert pending[T1] == 0
    # A tick with nothing due is idempotent and reports zero.
    capsys.readouterr()
    assert job.main(argv) == 0
    out = capsys.readouterr().out
    assert f"Expired reservations [{T1}]: 0" in out


# spec: F75.ac3 — one tenant's failure is isolated; other tenants still run and exit code flags it.
def test_per_tenant_failure_is_isolated(backlog, monkeypatch, capsys):
    pending, _ = backlog
    pending[T1] = 1
    pending[T2] = 1

    good = job.expire_batch

    def flaky(dsn, tenant_id, limit):
        if tenant_id == T1:
            raise psycopg.OperationalError("boom")
        return good(dsn, tenant_id, limit)

    monkeypatch.setattr(job, "expire_batch", flaky)
    assert job.main(["--tenant-id", str(T1), "--tenant-id", str(T2)]) == 1
    captured = capsys.readouterr()
    assert str(T1) in captured.err and "failed" in captured.err.lower()
    # The healthy tenant was still processed despite the earlier failure.
    assert f"Expired reservations [{T2}]: 1" in captured.out
    assert pending[T2] == 0


# spec: F75.ac3 — a nothing-due run over the allowlist is a clean, idempotent no-op.
def test_idempotent_when_nothing_due(backlog, capsys):
    assert job.main(["--tenant-id", str(T1), "--tenant-id", str(T2)]) == 0
    out = capsys.readouterr().out
    assert f"Expired reservations [{T1}]: 0" in out
    assert f"Expired reservations [{T2}]: 0" in out


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
