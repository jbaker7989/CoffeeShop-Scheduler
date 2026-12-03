"""CS-079 signed premium-quote cutoff boundary.

Integer-second signing floors the authoritative claim cutoff (the database-time
shift start, or a pending reservation's expiry during reprice) downward. When the
cutoff shares the current second, or is crossed while eligibility is evaluated, no
valid integer deadline exists before it, so the preview must refuse rather than
hand back a born-expired signed offer that ``_verify_quote`` would reject at once.

These assertions are deterministic and need no database: they drive the signing and
verification helpers directly with crafted clock and cutoff instants.
"""

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

if __spec__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api import open_shift_claims
from api.schedule_publish import PublicationError

SYNTHETIC_SIGNING_KEY = "synthetic-test-key" * 4
PREMIUM = [("TEST-PREMIUM", "15.00")]


@pytest.fixture
def quote_inputs(monkeypatch):
    monkeypatch.setenv("OPEN_SHIFT_QUOTE_SECRET", SYNTHETIC_SIGNING_KEY)
    return {"id": uuid4(), "schedule_version": 1}, str(uuid4()), 11


def _at(second, micro=0):
    return datetime(2030, 1, 1, 10, 0, second, micro, tzinfo=UTC)


# spec: F75.ac3 — a cutoff inside the current second cannot produce a born-expired quote.
def test_quote_within_current_second_is_refused(quote_inputs):
    opening, actor, employee = quote_inputs
    now = _at(0, 300_000)          # 10:00:00.3
    cutoff = _at(0, 900_000)       # 10:00:00.9 — still ahead of now, same integer second
    with pytest.raises(PublicationError) as error:
        open_shift_claims._quote_preview(opening, actor, employee, PREMIUM, now, cutoff)
    assert error.value.status == 409
    assert error.value.detail["code"] == "new_quote_required"


# spec: F75.ac3 — a preview whose cutoff is crossed during eligibility is refused, not signed stale.
def test_quote_past_cutoff_is_refused(quote_inputs):
    opening, actor, employee = quote_inputs
    now = _at(1, 100_000)          # 10:00:01.1
    cutoff = _at(0, 900_000)       # 10:00:00.9 — already crossed
    with pytest.raises(PublicationError) as error:
        open_shift_claims._quote_preview(opening, actor, employee, PREMIUM, now, cutoff)
    assert error.value.detail["code"] == "new_quote_required"


# spec: F75.ac3 — a near-cutoff quote stays usable, never outlasts the floored cutoff, and expires exactly.
def test_quote_near_cutoff_is_usable_and_capped(quote_inputs):
    opening, actor, employee = quote_inputs
    now = _at(0, 200_000)          # 10:00:00.2
    cutoff = _at(1, 500_000)       # 10:00:01.5 — floors to 10:00:01
    result = open_shift_claims._quote_preview(opening, actor, employee, PREMIUM, now, cutoff)
    deadline = int(result["quote"].split(".")[0])
    assert result["expires_at"] == deadline == int(cutoff.timestamp())
    assert deadline > now.timestamp()
    fingerprint = open_shift_claims._price_fingerprint(opening, employee, PREMIUM)
    # Valid at issue and up to (but not including) the signed second — the exact boundary.
    assert open_shift_claims._verify_quote(opening, actor, employee, PREMIUM, result["quote"], now) == fingerprint
    just_before = datetime.fromtimestamp(deadline, UTC) - timedelta(microseconds=1)
    assert open_shift_claims._verify_quote(opening, actor, employee, PREMIUM, result["quote"], just_before) == fingerprint
    at_deadline = datetime.fromtimestamp(deadline, UTC)
    with pytest.raises(PublicationError) as error:
        open_shift_claims._verify_quote(opening, actor, employee, PREMIUM, result["quote"], at_deadline)
    assert error.value.detail["code"] == "new_quote_required"


# spec: F75.ac3 — a far-horizon cutoff keeps the standard signing window.
def test_quote_far_horizon_uses_full_window(quote_inputs):
    opening, actor, employee = quote_inputs
    now = _at(0)
    cutoff = now + timedelta(hours=2)
    result = open_shift_claims._quote_preview(opening, actor, employee, PREMIUM, now, cutoff)
    assert result["expires_at"] == int(now.timestamp()) + open_shift_claims.QUOTE_SECONDS


# spec: F75.ac3 — a zero-premium preview needs no quote even inside the final second.
def test_zero_premium_needs_no_quote_at_boundary(quote_inputs):
    opening, actor, employee = quote_inputs
    now = _at(0, 300_000)
    cutoff = _at(0, 900_000)
    result = open_shift_claims._quote_preview(opening, actor, employee, [], now, cutoff)
    assert result["quote"] is None and result["expires_at"] is None


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
