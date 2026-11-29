"""CS-021 / F19 — apply the compliance verification-pass result to the Labor_Rules workbook.

This is the deterministic, idempotent, cell-scoped update path for the CS-021 evidence pass
(mirrors ``data/apply_minor_occupation_roles.py``). It writes ONLY three kinds of cells:

* promotes the rules whose encoded meaning is both source-supported and fully evaluable by the
  F10 engine to ``verification_status='VERIFIED'`` with ``verified_on`` and a resolving primary
  ``source_url``; and
* records the exact blocker, with its rule ID, in the ``notes`` of each rule that stays ``VERIFY``.

It does NOT touch the ``ASSUMPTION`` row, any already-``VERIFIED`` row, thresholds, or any other
cell. A rule is promoted only after both the primary source (see
``docs/compliance/CS-021-evidence-matrix.md``) and the engine behavior were confirmed; a confirmed
source over a rule the engine cannot fully evaluate is not a verification. Re-running is a no-op.

    python3 data/apply_cs021_verification.py [--workbook data/coffee_shop_labor_rules.xlsx]
"""
from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

import openpyxl

VERIFIED_ON = date(2026, 11, 28)  # CS-021 evidence-pass retrieval/verification date.

# rule_id -> primary-source URL. ONLY rules whose encoded meaning is both source-supported AND
# fully evaluable by the F10 engine are promoted. After the Codex audit (2026-11-28) that is just
# NY-MEAL-EVENING: s162(3)'s "at least twenty minutes between five and seven o'clock" has no
# placement ambiguity, and the engine now requires one contiguous clipped >=20-min break. Evidence
# per rule is in docs/compliance/CS-021-evidence-matrix.md.
PROMOTE = {
    # NY Labor Law s162(3): start before 11:00 and end after 19:00 -> extra 20-min meal in 17:00-19:00.
    "NY-MEAL-EVENING": "https://www.nysenate.gov/legislation/laws/LAB/162",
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
        "note": (
            "BLOCKER (CS-021): metric=premium_amount/USD is an unstructured tier string ($10-$75 by notice "
            "window and change type) that the engine refuses to score (NYC Admin Code 20-1222). Split into one "
            "structured row per tier with a modeled amount before verifying. Stays VERIFY."
        ),
    },
    "NYC-FWW-CLOPEN": {
        "url": None,
        "note": (
            "BLOCKER (CS-021): NYC Admin Code 20-1231 owes a $100 premium for EACH sub-11h clopening REGARDLESS "
            "of written consent; the engine models only a rest>=11h PASS/FAIL and prices no premium, and "
            "waivable_by_consent=TRUE risks a general consent suppressing the premium. Stays VERIFY until the "
            "$100 premium is modeled and consent cannot suppress it."
        ),
    },
    "NYC-ESSTA-NO-REPLACE": {
        "url": None,
        "note": (
            "The no-replacement prohibition is confirmed (NYC DCWP Paid Safe and Sick Leave / ESSTA Final Rule). "
            "BLOCKER (CS-021): the engine triggers only on call_out_reason='sick', but ESSTA covers safe AND sick "
            "time; safe-time call-outs are unmodeled, so the encoded scope is narrower than the Act. Stays VERIFY "
            "until the trigger covers all ESSTA-protected reasons."
        ),
    },
    "NYC-FPC-COVERAGE": {
        "url": None,
        "note": (
            "BLOCKER (CS-021): NYC Health Code Art. 81 (s81.15) requires a Food Protection Certificate-holding "
            "SUPERVISOR on the premises and supervising during ALL hours of operation. The engine checks only "
            ">=1 cert-holder in the evaluated crew (not the supervisor role, not continuous open-hours coverage; "
            "that staffed-hour model is the solver's COV-FPC assumption, distinct from the statute). The F26/CS-022 "
            "coverage<->law gate stays fail-closed while this is VERIFY. Stays VERIFY."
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
        "rule_id", "verification_status", "verified_on", "source_url", "notes",
    )}

    changed = 0
    seen = set()
    for row in range(2, sheet.max_row + 1):
        rid = sheet.cell(row=row, column=col["rule_id"]).value
        if rid in PROMOTE:
            seen.add(rid)
            changed += _set(sheet, row, col["verification_status"], "VERIFIED")
            changed += _set(sheet, row, col["verified_on"], VERIFIED_ON)
            changed += _set(sheet, row, col["source_url"], PROMOTE[rid])
        elif rid in BLOCKERS:
            seen.add(rid)
            spec = BLOCKERS[rid]
            # Declarative: force VERIFY and clear verified_on, correcting any prior over-promotion.
            changed += _set(sheet, row, col["verification_status"], "VERIFY")
            changed += _set(sheet, row, col["verified_on"], None)
            changed += _set(sheet, row, col["notes"], spec["note"])
            if spec["url"] is not None:
                changed += _set(sheet, row, col["source_url"], spec["url"])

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
