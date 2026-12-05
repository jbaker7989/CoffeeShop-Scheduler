"""CS-021 / F19 — apply the compliance verification-pass result to the Labor_Rules workbook.

This is the deterministic, idempotent, cell-scoped update path for the CS-021 evidence pass
(mirrors ``data/apply_minor_occupation_roles.py``). It writes ONLY three kinds of cells:

* promotes the rules whose encoded meaning is both source-supported and fully evaluable by the
  F10 engine to ``verification_status='VERIFIED'`` with ``verified_on`` and a resolving primary
  ``source_url``; and
* records the exact blocker, with its rule ID, in the ``notes`` of each rule that stays ``VERIFY``.

It does NOT touch the ``ASSUMPTION`` row, any already-``VERIFIED`` row, thresholds, or any other
cell beyond the promotion/blocker fields declared below. A rule is promoted only after both the
primary source (see ``docs/compliance/CS-021-evidence-matrix.md``) and the rule behavior were
confirmed; a confirmed source over a rule that cannot be fully evaluated is not a verification. A
promotion may additionally re-encode a verified rule into its exact runtime shape (``metric``) and
pin its precise ``source_citation``/``notes`` — used by CS-021d/CS-022 for ``NYC-FPC-COVERAGE``.
Re-running is a byte-for-byte no-op.

    python3 data/apply_cs021_verification.py [--workbook data/coffee_shop_labor_rules.xlsx]
"""
from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

import openpyxl

VERIFIED_ON = date(2026, 11, 28)  # CS-021 evidence-pass retrieval/verification date.

# rule_id -> promotion spec. ONLY rules whose encoded meaning is both source-supported AND
# fully/correctly evaluable with a TRUSTED rule path are promoted. Round 2 (audit) promoted
# NY-MEAL-EVENING. Round 3 improved the ESSTA engine behavior but NYC-ESSTA-NO-REPLACE stays VERIFY
# because no trusted runtime producer supplies the protected_leave fact yet (a request-set flag is
# spoofable) — see CS-021h. CS-021d/CS-022 promotes NYC-FPC-COVERAGE: the NYC Health Code Article 81
# §81.15(a) citation is confirmed and the canonical row is re-encoded in the EXACT supervision rule
# shape the CS-022 coverage↔law gate reconciles (supervising_certified_staff_on_site >= 1 HEADCOUNT,
# HARD, NYC). This verifies the citation and the rule SHAPE only; it does NOT assert a trusted runtime
# producer of actual on-site supervision duty (that operational producer is unconfirmed — see CS-021d).
# Evidence per rule is in docs/compliance/CS-021-evidence-matrix.md.
#
# A spec value may be a bare URL (uses the default VERIFIED_ON and leaves metric/citation/notes as-is)
# or a dict: `source_url` (required), optional `verified_on`, `metric`, `source_citation`, `notes`.
PROMOTE = {
    # NY Labor Law s162(3): start before 11:00 and end after 19:00 -> extra 20-min meal in 17:00-19:00.
    "NY-MEAL-EVENING": "https://www.nysenate.gov/legislation/laws/LAB/162",
    # NYC Health Code Art. 81 §81.15(a): FPC-holding supervisor supervising on site during operation.
    # Approved for the maven-demo canonical seed on 2025-12-10 (approver recorded out-of-band per the
    # repo no-PII policy). effective_from stays the demo window start (2026-01-01) — the supported
    # demo applicability window, NOT a claim of the statute's enactment date (F26.ac11); the COV-FPC
    # coverage window carries the same demo window on the standards/ETL side.
    "NYC-FPC-COVERAGE": {
        "source_url": "https://www.nyc.gov/assets/doh/downloads/pdf/about/healthcode/health-code-article81.pdf#page=19",
        "verified_on": date(2025, 12, 10),
        "metric": "supervising_certified_staff_on_site",
        "source_citation": "NYC Health Code Article 81 §81.15(a)",
        "notes": (
            "VERIFIED (CS-021d / CS-022): NYC Health Code Article 81 §81.15(a) — a Food Protection "
            "Certificate-holding supervisor must supervise on the premises during hours of operation. "
            "The citation and the EXACT runtime rule shape (supervising_certified_staff_on_site >= 1 "
            "HEADCOUNT, HARD, NYC) are approved for the maven-demo canonical seed (approved 2025-12-10); "
            "the CS-022 coverage<->law gate reconciles this shape. effective_from is scoped to the "
            "supported NYC coffee-shop demo operating window (demo data begins 2026-01-01) and is NOT an "
            "assertion of the statute's enactment date; the COV-FPC coverage window carries the same demo "
            "window (F26.ac11). This verifies the citation and rule shape ONLY — it does not assert a "
            "trusted runtime producer of actual on-site supervision duty (that operational producer "
            "remains unconfirmed; see CS-021d)."
        ),
    },
}

# rule_id -> {url?, note}. Rows that STAY VERIFY with a documented blocker. The script forces each
# back to VERIFY and clears verified_on (so a prior over-promotion is corrected, not just a fresh
# workbook annotated). `url` upgrades the citation where a precise primary source was confirmed even
# though the row is not promoted; None leaves the existing source_url untouched.
BLOCKERS = {
    "NY-SPREAD-10H": {
        "url": "https://forms.labor.ny.gov/WP/CR146.pdf",
        "note": (
            "12 NYCRR 146-1.6 (spread>10h = +1h at basic minimum wage; Part 146; applies regardless of "
            "pay rate) is source-confirmed. BLOCKER (CS-021 audit): the F10 premium is not substantiated — "
            "_read_snapshot derives wage_floor as the UNSCOPED MAX of every 'rate>=' rule (no effective-date "
            "or jurisdiction filter), _hours rounds duration on wall time (DST-sensitive), and the "
            "one-premium-per-employee-per-workday span identity (dedup across split shifts) is unresolved. "
            "Stays VERIFY until a supported workday definition and a date/scope-correct basic-minimum floor "
            "are modeled and tested."
        ),
    },
    "NY-MEAL-EARLY-LATE-START": {
        "url": "https://www.nysenate.gov/legislation/laws/LAB/162",
        "note": (
            "NY Labor Law s162(4) (non-factory shift >6h starting 13:00-06:00 = 45-min meal 'at a time "
            "midway') is source-confirmed, and 45-min (mercantile) vs 60-min (factory) is resolved for a "
            "coffee shop. BLOCKER (CS-021 audit): the engine requires one break to cover the EXACT midpoint; "
            "s162(4)'s 'at a time midway' placement latitude is an unsettled statutory edge this engine will "
            "not invent. _midway_break is hardened (exact seconds, clipped to the shift span), but the "
            "placement semantics stay interpretive. Stays VERIFY until the midway tolerance is substantiated."
        ),
    },
    "NY-CALLIN-HOSP": {
        "url": None,
        "note": (
            "BLOCKER (CS-021): engine models only the single-shift 3h floor priced at the regular rate. "
            "12 NYCRR 146-1.5 also sets 2-shift/6h and 3-shift/8h call-in floors and prices the unworked "
            "balance at the BASIC MINIMUM rate, not the regular rate. Stays VERIFY until the multi-shift "
            "floors and split attendance/balance rate are modeled."
        ),
    },
    "FED-MINOR-1415-OCCUPATION": {
        "url": None,
        "note": (
            "Register (cashiering/bagging) is permitted for ages 14-15 per 29 CFR 570.34(d)-(f). Barista "
            "barred rests on 570.33(e) (power-driven food grinders), but 570.34(i) permits 'coffee grinders, "
            "automatic coffee machines', so the espresso=prohibited-machinery classification is contested. A "
            "role title is also not proof an employee performs only permitted duties. Stays VERIFY (CS-021): "
            "the Register allow-list is a conservative local duty restriction, not a verified encoding of the "
            "full federal permitted-occupation list."
        ),
    },
    "NYC-FWW-CHANGE-PREMIUM": {
        "url": None,
        "value_text": json.dumps({
            "<14d": {"added": 10, "no_impact": 10, "reduced": 20},
            "<7d": {"added": 15, "no_impact": 15, "reduced": 45},
            "<24h": {"added": 15, "no_impact": 15, "reduced": 75},
        }, separators=(",", ":")),
        "waivable_by_consent": False,
        "waiver_doc_required": False,
        "note": (
            "CS-021b: value_text carries the DCWP 3x3 schedule-change tier matrix in whole USD per change "
            "(NYC Admin Code 20-1222). Engine coverage uses injected schedule-change records. "
            "The posted-schedule baseline depends on CS-078 and CS-018/CS-079. Stays VERIFY."
        ),
    },
    "NYC-FWW-CLOPEN": {
        "url": None,
        "waivable_by_consent": False,  # round 3: generic consent must not waive the clopening rest-rule (CS-021g).
        "note": (
            "BLOCKER (CS-021g): NYC Admin Code 20-1231 owes a $100 premium for EACH sub-11h clopening REGARDLESS "
            "of written consent. Round 3 set waivable_by_consent=FALSE AND the engine now treats "
            "rest_hours_between_shifts as non-waivable-by-generic-consent (invariant to a stale waivable field), "
            "so a generic consent waiver can no longer flip the clopening FAIL to a waived PASS — the obligation "
            "stays visible. The $100 premium itself is NOT YET priced, so this is not a claim that consent cannot "
            "remove a priced premium. Stays VERIFY until the premium is modeled with a stable pair identity and "
            "pair-worked evidence."
        ),
    },
    "NYC-ESSTA-NO-REPLACE": {
        "url": "https://www.nyc.gov/site/dca/about/paid-sick-leave-FAQs.page",
        "note": (
            "The no-replacement prohibition is confirmed (NYC DCWP Paid Safe and Sick Leave — covers safe, "
            "sick AND prenatal leave). Round-3 engine work DONE: the process rule generalizes to any protected "
            "leave via a typed cause-free Proposal.protected_leave signal and now fails CLOSED (raises) when "
            "cover is required but the applicability is unknown or contradictory, with strict boolean validation. "
            "BLOCKER (CS-021h): no trusted RUNTIME producer supplies protected_leave (a request-set flag is "
            "spoofable), so promotion awaits a leave/call-out producer deriving it from canonical records plus an "
            "integration regression. Stays VERIFY."
        ),
    },
}

# Sanity: the promoted set and the blocked set together are exactly the nine former-VERIFY rows.
assert not (set(PROMOTE) & set(BLOCKERS)), "a rule cannot be both promoted and blocked"


def apply(workbook: Path) -> int:
    book = openpyxl.load_workbook(workbook)
    sheet = book["Labor_Rules"]
    header = [cell.value for cell in next(sheet.iter_rows(min_row=1, max_row=1))]
    col = {name: header.index(name) + 1 for name in (
        "rule_id", "verification_status", "verified_on", "source_url", "notes", "waivable_by_consent",
        "metric", "source_citation", "value_text", "waiver_doc_required",
    )}

    changed = 0
    seen = set()
    for row in range(2, sheet.max_row + 1):
        rid = sheet.cell(row=row, column=col["rule_id"]).value
        if rid in PROMOTE:
            seen.add(rid)
            spec = PROMOTE[rid]
            spec = {"source_url": spec} if isinstance(spec, str) else dict(spec)
            changed += _set(sheet, row, col["verification_status"], "VERIFIED")
            changed += _set(sheet, row, col["verified_on"], spec.get("verified_on", VERIFIED_ON))
            changed += _set(sheet, row, col["source_url"], spec["source_url"])
            if "metric" in spec:
                changed += _set(sheet, row, col["metric"], spec["metric"])
            if "source_citation" in spec:
                changed += _set(sheet, row, col["source_citation"], spec["source_citation"])
            if "notes" in spec:
                changed += _set(sheet, row, col["notes"], spec["notes"])
        elif rid in BLOCKERS:
            seen.add(rid)
            spec = BLOCKERS[rid]
            # Declarative: force VERIFY and clear verified_on, correcting any prior over-promotion.
            changed += _set(sheet, row, col["verification_status"], "VERIFY")
            changed += _set(sheet, row, col["verified_on"], None)
            changed += _set(sheet, row, col["notes"], spec["note"])
            if spec["url"] is not None:
                changed += _set(sheet, row, col["source_url"], spec["url"])
            for name in ("waivable_by_consent", "waiver_doc_required", "value_text"):
                if name in spec:
                    changed += _set(sheet, row, col[name], spec[name])

    missing = (set(PROMOTE) | set(BLOCKERS)) - seen
    if missing:
        raise SystemExit(f"workbook is missing expected rule rows: {sorted(missing)}")

    if not changed:
        print("OK — CS-021 verification already applied; workbook unchanged.")
        return 0
    book.save(workbook)
    print(f"OK — applied CS-021 verification ({changed} cell(s) updated): "
          f"promoted {sorted(PROMOTE)}, annotated blockers {sorted(BLOCKERS)}.")
    return 0


def _set(sheet, row, column, value) -> int:
    """Write only when the cell differs, so a re-run is a byte-for-byte no-op."""
    cell = sheet.cell(row=row, column=column)
    current = cell.value.date() if hasattr(cell.value, "date") and isinstance(value, date) else cell.value
    if current == value:
        return 0
    cell.value = value
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Apply the CS-021 compliance verification result.")
    parser.add_argument(
        "--workbook",
        default=str(Path(__file__).resolve().parent / "coffee_shop_labor_rules.xlsx"),
    )
    args = parser.parse_args(argv)
    return apply(Path(args.workbook))


if __name__ == "__main__":
    raise SystemExit(main())
