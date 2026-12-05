"""CS-021h — trusted runtime protected-leave producer + guarded self-cover boundary (unit).

These pin the producer contract that F19.ac7 defers to a "trusted runtime producer [that]
supplies the fact without request spoofing": the classification is resolved from a tenant-scoped
canonical authority (not request input), the engine's cause-free `protected_leave` /
`requires_employee_to_find_cover` facts are assembled before the guarded action, and mandatory
employee self-cover fails closed for protected AND unknown leave while ordinary and optional /
manager-led coverage are preserved. Privacy: the refusal is a stable minimal response that never
carries the leave cause or the protected classification.

The real-PostgreSQL canonical reader, RLS trust boundary and privacy-in-logs regression live in
test_cs021h_protected_leave_db.py (gated on a disposable DATABASE_URL).

Run: python3 -m pytest test/test_cs021h_protected_leave_producer.py -q
"""

import sys
import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from api.leave_cover import (  # noqa: E402
    ESSTA_RULE_ID,
    LeaveClassification,
    LeaveFactsUnavailable,
    SelfCoverForbidden,
    _resolve,
    guard_self_cover,
)
from compliance.engine import Employee, Rule, Snapshot  # noqa: E402

NY = ZoneInfo("America/New_York")
TENANT = "00000000-0000-0000-0000-000000000001"
SHIFT_START = datetime(2027, 6, 7, 9, 0, tzinfo=NY)
SHIFT_END = SHIFT_START + timedelta(hours=6)


def _essta_rule(verification_status="VERIFY"):
    # The canonical NYC-ESSTA-NO-REPLACE process rule (stays VERIFY until the source is approved).
    return Rule(
        rule_id=ESSTA_RULE_ID, jurisdiction="NYC", enforcement="PROCESS",
        applies_age_min=None, applies_age_max=None, applies_school_status="ANY",
        applies_day_type="ANY", applies_season=None, requires_employer_flag=None,
        metric="process", operator=None, value_num=None,
        value_text="Cannot require employee to find replacement", unit="PROCESS",
        consequence="Agent owns coverage search", waivable_by_consent=False,
        waiver_doc_required=False, priority=80, effective_from=date(2020, 1, 1),
        effective_to=None, verification_status=verification_status,
    )


def _snapshot_loader(rules=(_essta_rule(),)):
    def load(_conn, proposal):
        return Snapshot(
            tenant_id=str(proposal.tenant_id), timezone="America/New_York",
            jurisdictions=("NY-STATE", "NYC"), employer_flags={},
            employee=Employee(proposal.employee_id, date(1990, 1, 1), Decimal("20"), False, None, False),
            rules=tuple(rules), waivers=(), days={}, labor_days={}, wage_floor=None,
        )
    return load


def _classifier(status, **lineage):
    calls = []

    def classify(_conn, employee_id, start, end):
        calls.append((employee_id, start, end))
        return LeaveClassification(
            status=status,
            effective_start=lineage.get("effective_start"),
            effective_end=lineage.get("effective_end"),
            source=lineage.get("source"),
            source_version=lineage.get("source_version"),
        )

    classify.calls = calls
    return classify


def _guard(classifier, requires_self_cover=True, snapshot_rules=(_essta_rule(),)):
    return guard_self_cover(
        None, tenant_id=TENANT, location_id=5, employee_id=1003, role="Barista",
        shift_start=SHIFT_START, shift_end=SHIFT_END, requires_self_cover=requires_self_cover,
        classifier=classifier, snapshot_loader=_snapshot_loader(snapshot_rules),
    )


class ResolveClassification(unittest.TestCase):
    """spec: F19.ac7 — the canonical reader resolves protected / ordinary / unknown from facts."""

    def _row(self, classification, start, end, source="nyc-essta-attestation", version="v1"):
        return (classification, start, end, source, version)

    # spec: F19.ac7 — a protected fact overlapping the interval classifies the leave protected.
    def test_protected_overlap_is_protected(self):
        rows = [self._row("protected", SHIFT_START - timedelta(days=1), SHIFT_END + timedelta(days=1))]
        self.assertEqual(_resolve(rows, SHIFT_START, SHIFT_END).status, "protected")

    # spec: F19.ac7 — an ordinary fact fully covering the interval classifies it ordinary.
    def test_ordinary_full_cover_is_ordinary(self):
        rows = [self._row("ordinary", SHIFT_START - timedelta(hours=1), SHIFT_END + timedelta(hours=1))]
        self.assertEqual(_resolve(rows, SHIFT_START, SHIFT_END).status, "ordinary")

    # spec: F19.ac7 — half-open exact boundary: a protected fact ending AT the shift start does not overlap.
    def test_half_open_boundary_touch_is_not_overlap(self):
        rows = [self._row("protected", SHIFT_START - timedelta(hours=2), SHIFT_START)]
        self.assertEqual(_resolve(rows, SHIFT_START, SHIFT_END).status, "unknown")
        rows = [self._row("protected", SHIFT_START - timedelta(hours=2), SHIFT_START + timedelta(microseconds=1))]
        self.assertEqual(_resolve(rows, SHIFT_START, SHIFT_END).status, "protected")

    # spec: F19.ac7 — partial ordinary coverage (a gap remains) fails closed to unknown.
    def test_partial_ordinary_coverage_is_unknown(self):
        rows = [self._row("ordinary", SHIFT_START, SHIFT_START + timedelta(hours=2))]
        self.assertEqual(_resolve(rows, SHIFT_START, SHIFT_END).status, "unknown")

    # spec: F19.ac7 — conflicting classifications over the same interval fail closed to unknown.
    def test_conflicting_facts_are_unknown(self):
        rows = [
            self._row("protected", SHIFT_START, SHIFT_END),
            self._row("ordinary", SHIFT_START, SHIFT_END),
        ]
        self.assertEqual(_resolve(rows, SHIFT_START, SHIFT_END).status, "unknown")

    # spec: F19.ac7 — no authoritative fact at all is unknown (never a silent "ordinary" default).
    def test_no_facts_is_unknown(self):
        self.assertEqual(_resolve([], SHIFT_START, SHIFT_END).status, "unknown")

    # spec: F19.ac7 — an explicit "unknown" fact overlapping an ordinary fact never becomes ordinary.
    def test_explicit_unknown_over_ordinary_is_unknown(self):
        rows = [
            self._row("ordinary", SHIFT_START - timedelta(hours=1), SHIFT_END + timedelta(hours=1)),
            self._row("unknown", SHIFT_START + timedelta(hours=1), SHIFT_START + timedelta(hours=2)),
        ]
        self.assertEqual(_resolve(rows, SHIFT_START, SHIFT_END).status, "unknown")

    # spec: F19.ac7 — an explicit "unknown" fact on its own is unknown (not a silent pass).
    def test_explicit_unknown_alone_is_unknown(self):
        rows = [self._row("unknown", SHIFT_START - timedelta(hours=1), SHIFT_END + timedelta(hours=1))]
        self.assertEqual(_resolve(rows, SHIFT_START, SHIFT_END).status, "unknown")

    # spec: F19.ac7 — a fall-back DST span (01:45 fold=0 -> 01:15 fold=1, a real +30 min) is ordered
    # by absolute time, so a protected fact covering it resolves protected (not "reversed"/unknown).
    def test_dst_fall_back_fold_interval_is_ordered_by_absolute_time(self):
        start = datetime(2027, 11, 7, 1, 45, tzinfo=NY, fold=0)
        end = datetime(2027, 11, 7, 1, 15, tzinfo=NY, fold=1)
        rows = [self._row("protected", start - timedelta(hours=1), end + timedelta(hours=1))]
        self.assertEqual(_resolve(rows, start, end).status, "protected")


class GuardSelfCover(unittest.TestCase):
    """spec: F19.ac7 — the guarded boundary enforces the engine's no-replacement verdict."""

    # spec: F19.ac7 — ordinary canonical leave with required self-cover is allowed end to end.
    def test_ordinary_required_cover_is_allowed(self):
        result = _guard(_classifier("ordinary"))
        self.assertTrue(result["allowed"])

    # spec: F19.ac7 — protected canonical leave denies mandatory self-cover (fails closed).
    def test_protected_required_cover_is_forbidden(self):
        with self.assertRaises(SelfCoverForbidden):
            _guard(_classifier("protected"))

    # spec: F19.ac7 — unknown canonical facts with required self-cover fail closed.
    def test_unknown_required_cover_is_forbidden(self):
        with self.assertRaises(SelfCoverForbidden):
            _guard(_classifier("unknown"))

    # spec: F19.ac7 — a dependency failure in the canonical source fails closed, never opens.
    def test_source_unavailable_fails_closed(self):
        def classify(_conn, *_a):
            raise LeaveFactsUnavailable("source inaccessible")
        with self.assertRaises(SelfCoverForbidden):
            _guard(classify)

    # spec: F19.ac7 — optional / manager-led coverage is preserved and never reads the sensitive source.
    def test_optional_cover_is_allowed_without_reading_classification(self):
        classifier = _classifier("protected")
        result = _guard(classifier, requires_self_cover=False)
        self.assertTrue(result["allowed"])
        self.assertEqual(classifier.calls, [])

    # spec: F19.ac7 — fail closed when the canonical no-replacement rule is not present/applicable.
    def test_missing_canonical_rule_fails_closed(self):
        with self.assertRaises(SelfCoverForbidden):
            _guard(_classifier("ordinary"), snapshot_rules=())

    # spec: F19.ac7 — a fall-back DST shift span is normalized to UTC, so the engine span validation
    # accepts it and the ordinary leave is allowed instead of being rejected as reversed.
    def test_dst_fall_back_shift_span_is_allowed(self):
        start = datetime(2027, 11, 7, 1, 45, tzinfo=NY, fold=0)
        end = datetime(2027, 11, 7, 1, 15, tzinfo=NY, fold=1)
        result = guard_self_cover(
            None, tenant_id=TENANT, location_id=5, employee_id=1003, role="Barista",
            shift_start=start, shift_end=end, requires_self_cover=True,
            classifier=_classifier("ordinary"), snapshot_loader=_snapshot_loader(),
        )
        self.assertTrue(result["allowed"])


class TrustBoundaryAndPrivacy(unittest.TestCase):
    """spec: F19.ac7 — no request spoofing of the protected fact; the refusal leaks no cause."""

    # spec: F19.ac7 — the boundary exposes no request-settable protected_leave fact (spoof rejected).
    def test_protected_fact_is_not_a_request_parameter(self):
        with self.assertRaises(TypeError):
            guard_self_cover(
                None, tenant_id=TENANT, location_id=5, employee_id=1003, role="Barista",
                shift_start=SHIFT_START, shift_end=SHIFT_END, requires_self_cover=True,
                protected_leave=False,  # a spoofed "this is ordinary" fact must not be accepted
            )

    # spec: F19.ac7 — the refusal is a stable minimal response: identical for protected and unknown,
    # and carries none of the leave cause, the protected classification, or the record source.
    def test_refusal_is_stable_and_leaks_no_cause(self):
        protected_err = self._forbidden(_classifier("protected", source="nyc-medical-attestation"))
        unknown_err = self._forbidden(_classifier("unknown"))
        self.assertEqual(protected_err.code, unknown_err.code)
        self.assertEqual(str(protected_err), str(unknown_err))
        blob = f"{protected_err} {protected_err.code} {protected_err.alternatives}".lower()
        for leak in ("protected", "sick", "safe", "prenatal", "medical", "ordinary", "attestation", "reason"):
            self.assertNotIn(leak, blob)

    # spec: F19.ac7 — the allow path offers no protected/medical classification either.
    def test_allow_response_leaks_no_classification(self):
        result = _guard(_classifier("ordinary", source="nyc-medical-attestation"))
        blob = str(result).lower()
        for leak in ("protected", "sick", "safe", "prenatal", "medical", "attestation", "reason"):
            self.assertNotIn(leak, blob)

    def _forbidden(self, classifier):
        try:
            _guard(classifier)
        except SelfCoverForbidden as err:
            return err
        self.fail("expected SelfCoverForbidden")


if __name__ == "__main__":
    unittest.main()
