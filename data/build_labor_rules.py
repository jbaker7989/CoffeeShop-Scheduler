"""Regenerate Labor_Rules in the existing XLSX from the rules below.

Run: python3 data/build_labor_rules.py [--workbook path/to/workbook.xlsx]
The workbook supplies formatting and the other sheets. Rule values come from this file.
"""
from __future__ import annotations

import argparse
from datetime import datetime
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZipFile

from openpyxl import load_workbook

WORKBOOK = Path(__file__).with_name("coffee_shop_labor_rules.xlsx")
COLUMNS = (
    "rule_id",
    "rule_category",
    "jurisdiction",
    "wage_order",
    "enforcement",
    "applies_age_min",
    "applies_age_max",
    "applies_school_status",
    "applies_day_type",
    "applies_season",
    "requires_employer_flag",
    "metric",
    "operator",
    "value_num",
    "value_time",
    "value_text",
    "unit",
    "consequence",
    "waivable_by_consent",
    "waiver_doc_required",
    "priority",
    "effective_from",
    "effective_to",
    "source_citation",
    "source_url",
    "verification_status",
    "verified_on",
    "notes",
)
DEFAULTS = {
    'wage_order': 'ALL',
    'applies_school_status': 'ANY',
    'applies_day_type': 'ANY',
    'waivable_by_consent': False,
    'effective_from': datetime(2026, 1, 1),
}
RULES = {
    'NYC-WAGE-MIN-2026': {
        'rule_category': 'wage',
        'jurisdiction': 'NY-STATE',
        'enforcement': 'PAY_ONLY',
        'metric': 'rate',
        'operator': '>=',
        'value_num': 17,
        'unit': 'USD',
        'consequence': 'Pay below floor = violation',
        'priority': 10,
        'source_citation': 'NY Labor Law §652; NYS DOL minimum wage (NYC/LI/Westchester)',
        'source_url': 'https://dol.ny.gov/minimum-wage',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
        'notes': 'Indexed to CPI-W from 2027; add new row then',
    },
    'NY-OT-WEEKLY': {
        'rule_category': 'overtime',
        'jurisdiction': 'NY-STATE',
        'enforcement': 'SOFT_COST',
        'metric': 'hours_per_week',
        'operator': 'TRIGGER_WHEN_GT',
        'value_num': 40,
        'unit': 'MULTIPLIER',
        'consequence': 'Hours >40/wk paid at 1.5x regular rate (NYC OT floor $25.50)',
        'priority': 20,
        'source_citation': '12 NYCRR 146-1.4 / 142-2.2',
        'source_url': 'https://dol.ny.gov/minimum-wage',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
        'notes': 'No daily overtime in NY',
    },
    'NY-TIPCREDIT-EXCLUDED': {
        'rule_category': 'wage',
        'jurisdiction': 'NY-STATE',
        'wage_order': 'PART_146_HOSPITALITY',
        'enforcement': 'PAY_ONLY',
        'metric': 'rate',
        'value_text': 'Tip credit not modeled',
        'consequence': 'Design decision',
        'priority': 99,
        'source_citation': '12 NYCRR 146-1.3(a)–(c)',
        'source_url': 'https://dol.ny.gov/system/files/documents/2024/12/cr146.pdf#page=4',
        'verification_status': 'ASSUMPTION',
        'notes': (
            'The demo costs labor at the full minimum wage because it has no tip receipts, credit eligibility '
            'records or employee notice records to substantiate a credit.'
        ),
    },
    'NY-SPREAD-10H': {
        'rule_category': 'spread',
        'jurisdiction': 'NY-STATE',
        'wage_order': 'PART_146_HOSPITALITY',
        'enforcement': 'SOFT_COST',
        'metric': 'span_hours',
        'operator': 'TRIGGER_WHEN_GT',
        'value_num': 10,
        'unit': 'HOURS',
        'consequence': 'Add 1 hr pay at basic minimum wage',
        'priority': 30,
        'source_citation': '12 NYCRR 146-1.6(a), (d)',
        'source_url': 'https://dol.ny.gov/system/files/documents/2024/12/cr146.pdf#page=8',
        'verification_status': 'VERIFIED',
        'verified_on': '2026-12-04',
        'notes': (
            'First-to-last workday span includes meal and off-duty intervals. In restaurants and all-year '
            'hotels, the extra hour applies regardless of the regular pay rate.'
        ),
    },
    'NY-MEAL-NOON': {
        'rule_category': 'meal',
        'jurisdiction': 'NY-STATE',
        'enforcement': 'HARD',
        'metric': 'break_minutes',
        'operator': '>=',
        'value_num': 30,
        'value_time': '11:00-14:00',
        'unit': 'MINUTES',
        'consequence': 'Shift >6 hrs spanning 11:00–14:00 needs 30-min meal in that window',
        'priority': 40,
        'source_citation': 'NY Labor Law §162',
        'source_url': 'https://dol.ny.gov/',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
        'notes': 'Non-factory workers',
    },
    'NY-MEAL-EARLY-LATE-START': {
        'rule_category': 'meal',
        'jurisdiction': 'NY-STATE',
        'enforcement': 'HARD',
        'metric': 'break_minutes',
        'operator': '>=',
        'value_num': 45,
        'value_time': 'start 13:00-06:00',
        'unit': 'MINUTES',
        'consequence': 'Shift >6 hrs starting 13:00–06:00 needs 45-min meal midway',
        'priority': 41,
        'source_citation': 'NY Labor Law § 162(4)',
        'source_url': 'https://www.nysenate.gov/legislation/laws/LAB/162',
        'verification_status': 'VERIFIED',
        'verified_on': '2026-12-04',
        'notes': (
            'The 45-minute minimum applies to non-factory establishments, including the demo cafe. Factory '
            'shifts subject to this subdivision require 60 minutes.'
        ),
    },
    'NY-MEAL-EVENING': {
        'rule_category': 'meal',
        'jurisdiction': 'NY-STATE',
        'enforcement': 'HARD',
        'metric': 'break_minutes',
        'operator': '>=',
        'value_num': 20,
        'value_time': '17:00-19:00',
        'unit': 'MINUTES',
        'consequence': 'Workday from before 11:00 to after 19:00 needs extra 20-min evening meal',
        'priority': 42,
        'source_citation': 'NY Labor Law § 162(3)',
        'source_url': 'https://www.nysenate.gov/legislation/laws/LAB/162',
        'verification_status': 'VERIFIED',
        'verified_on': '2026-12-04',
        'notes': 'The additional meal falls between 17:00 and 19:00.',
    },
    'NY-CALLIN-HOSP': {
        'rule_category': 'call_in',
        'jurisdiction': 'NY-STATE',
        'wage_order': 'PART_146_HOSPITALITY',
        'enforcement': 'SOFT_COST',
        'metric': 'hours_paid_min',
        'operator': '>=',
        'value_num': 3,
        'value_text': 'lesser of 3 hrs or scheduled shift',
        'unit': 'HOURS',
        'consequence': 'Employee reporting and sent home paid min hours',
        'priority': 50,
        'source_citation': '12 NYCRR 146-1.5(a)(1)–(3), (b), (d)',
        'source_url': 'https://dol.ny.gov/system/files/documents/2024/12/cr146.pdf#page=8',
        'verification_status': 'ASSUMPTION',
        'notes': (
            'Held as ASSUMPTION pending BUG-097 (the modeled cap does not yet match the wage order). '
            'The three-hour floor for one shift matches. The rule and evaluator cap pay by any scheduled shift, '
            'but the regulation limits that cap to a fixed, repeating shift normally worked on the same '
            'weekday. Follow-up needed for irregular short shifts, multiple shifts and the rates for attendance '
            'versus the balance.'
        ),
    },
    'NY-MINOR-1617-SCH-DAYBEFORE-MAXHRS': {
        'rule_category': 'minor_hours',
        'jurisdiction': 'NY-STATE',
        'enforcement': 'HARD',
        'applies_age_min': 16,
        'applies_age_max': 17,
        'applies_school_status': 'IN_SESSION',
        'applies_day_type': 'DAY_BEFORE_SCHOOL_DAY',
        'metric': 'hours_per_day',
        'operator': '<=',
        'value_num': 4,
        'unit': 'HOURS',
        'consequence': 'Solver infeasible',
        'priority': 60,
        'source_citation': 'NY Labor Law §143; NYS DOL LS171',
        'source_url': 'https://dol.ny.gov/hours-work-minors',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
        'notes': 'Mon–Thu',
    },
    'NY-MINOR-1617-SCH-NONSCHOOL-MAXHRS': {
        'rule_category': 'minor_hours',
        'jurisdiction': 'NY-STATE',
        'enforcement': 'HARD',
        'applies_age_min': 16,
        'applies_age_max': 17,
        'applies_school_status': 'IN_SESSION',
        'applies_day_type': 'NON_SCHOOL_DAY',
        'metric': 'hours_per_day',
        'operator': '<=',
        'value_num': 8,
        'unit': 'HOURS',
        'consequence': 'Solver infeasible',
        'priority': 60,
        'source_citation': 'NY Labor Law §143; LS171',
        'source_url': 'https://dol.ny.gov/hours-work-minors',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
        'notes': 'Fri, Sat, Sun, holidays',
    },
    'NY-MINOR-1617-SCH-WEEK': {
        'rule_category': 'minor_hours',
        'jurisdiction': 'NY-STATE',
        'enforcement': 'HARD',
        'applies_age_min': 16,
        'applies_age_max': 17,
        'applies_school_status': 'IN_SESSION',
        'metric': 'hours_per_week',
        'operator': '<=',
        'value_num': 28,
        'unit': 'HOURS',
        'consequence': 'Solver infeasible',
        'priority': 60,
        'source_citation': 'NY Labor Law §143; LS171',
        'source_url': 'https://dol.ny.gov/hours-work-minors',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
    },
    'NY-MINOR-1617-SCH-DAYS': {
        'rule_category': 'minor_hours',
        'jurisdiction': 'NY-STATE',
        'enforcement': 'HARD',
        'applies_age_min': 16,
        'applies_age_max': 17,
        'applies_school_status': 'IN_SESSION',
        'metric': 'days_per_week',
        'operator': '<=',
        'value_num': 6,
        'unit': 'DAYS',
        'consequence': 'Solver infeasible',
        'priority': 60,
        'source_citation': 'NY Labor Law §143; LS171',
        'source_url': 'https://dol.ny.gov/hours-work-minors',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
    },
    'NY-MINOR-1617-SCH-WINDOW': {
        'rule_category': 'minor_window',
        'jurisdiction': 'NY-STATE',
        'enforcement': 'HARD',
        'applies_age_min': 16,
        'applies_age_max': 17,
        'applies_school_status': 'IN_SESSION',
        'applies_day_type': 'DAY_BEFORE_SCHOOL_DAY',
        'metric': 'work_window',
        'operator': 'BETWEEN',
        'value_time': '06:00-22:00',
        'unit': 'TIME',
        'consequence': 'Solver infeasible unless waiver on file',
        'waivable_by_consent': True,
        'waiver_doc_required': 'Parent/guardian written permission + school certificate of satisfactory academic standing',
        'priority': 61,
        'source_citation': 'NY Labor Law §143',
        'source_url': 'https://dol.ny.gov/hours-work-minors',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
        'notes': 'With waiver: until 24:00',
    },
    'NY-MINOR-1617-NOSCH-DAY': {
        'rule_category': 'minor_hours',
        'jurisdiction': 'NY-STATE',
        'enforcement': 'HARD',
        'applies_age_min': 16,
        'applies_age_max': 17,
        'applies_school_status': 'NOT_IN_SESSION',
        'metric': 'hours_per_day',
        'operator': '<=',
        'value_num': 8,
        'unit': 'HOURS',
        'consequence': 'Solver infeasible',
        'priority': 60,
        'source_citation': 'NY Labor Law §143',
        'source_url': 'https://dol.ny.gov/hours-work-minors',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
    },
    'NY-MINOR-1617-NOSCH-WEEK': {
        'rule_category': 'minor_hours',
        'jurisdiction': 'NY-STATE',
        'enforcement': 'HARD',
        'applies_age_min': 16,
        'applies_age_max': 17,
        'applies_school_status': 'NOT_IN_SESSION',
        'metric': 'hours_per_week',
        'operator': '<=',
        'value_num': 48,
        'unit': 'HOURS',
        'consequence': 'Solver infeasible',
        'priority': 60,
        'source_citation': 'NY Labor Law §143',
        'source_url': 'https://dol.ny.gov/hours-work-minors',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
        'notes': '6 days/week max also applies',
    },
    'NY-MINOR-1617-NOSCH-WINDOW': {
        'rule_category': 'minor_window',
        'jurisdiction': 'NY-STATE',
        'enforcement': 'HARD',
        'applies_age_min': 16,
        'applies_age_max': 17,
        'applies_school_status': 'NOT_IN_SESSION',
        'metric': 'work_window',
        'operator': 'BETWEEN',
        'value_time': '06:00-24:00',
        'unit': 'TIME',
        'consequence': 'Solver infeasible',
        'priority': 61,
        'source_citation': 'NY Labor Law §143',
        'source_url': 'https://dol.ny.gov/hours-work-minors',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
    },
    'NY-MINOR-1415-SCH-SCHOOLDAY': {
        'rule_category': 'minor_hours',
        'jurisdiction': 'NY-STATE',
        'enforcement': 'HARD',
        'applies_age_min': 14,
        'applies_age_max': 15,
        'applies_school_status': 'IN_SESSION',
        'applies_day_type': 'SCHOOL_DAY',
        'metric': 'hours_per_day',
        'operator': '<=',
        'value_num': 3,
        'unit': 'HOURS',
        'consequence': 'Solver infeasible',
        'priority': 60,
        'source_citation': 'NY Labor Law §142; LS171; FLSA 29 CFR 570.35',
        'source_url': 'https://dol.ny.gov/hours-work-minors',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
        'notes': 'Applies to 3 roster employees aged 15',
    },
    'NY-MINOR-1415-SCH-NONSCHOOL': {
        'rule_category': 'minor_hours',
        'jurisdiction': 'NY-STATE',
        'enforcement': 'HARD',
        'applies_age_min': 14,
        'applies_age_max': 15,
        'applies_school_status': 'IN_SESSION',
        'applies_day_type': 'NON_SCHOOL_DAY',
        'metric': 'hours_per_day',
        'operator': '<=',
        'value_num': 8,
        'unit': 'HOURS',
        'consequence': 'Solver infeasible',
        'priority': 60,
        'source_citation': 'NY Labor Law §142; LS171',
        'source_url': 'https://dol.ny.gov/hours-work-minors',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
    },
    'NY-MINOR-1415-SCH-WEEK': {
        'rule_category': 'minor_hours',
        'jurisdiction': 'NY-STATE',
        'enforcement': 'HARD',
        'applies_age_min': 14,
        'applies_age_max': 15,
        'applies_school_status': 'IN_SESSION',
        'metric': 'hours_per_week',
        'operator': '<=',
        'value_num': 18,
        'unit': 'HOURS',
        'consequence': 'Solver infeasible',
        'priority': 60,
        'source_citation': 'NY Labor Law §142; FLSA',
        'source_url': 'https://dol.ny.gov/hours-work-minors',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
        'notes': '6 days/week max',
    },
    'NY-MINOR-1415-WINDOW-SCHOOLYEAR': {
        'rule_category': 'minor_window',
        'jurisdiction': 'NY-STATE',
        'enforcement': 'HARD',
        'applies_age_min': 14,
        'applies_age_max': 15,
        'applies_season': 'Labor Day+1 to Jun 20',
        'metric': 'work_window',
        'operator': 'BETWEEN',
        'value_time': '07:00-19:00',
        'unit': 'TIME',
        'consequence': 'Solver infeasible',
        'priority': 61,
        'source_citation': 'NY Labor Law §142',
        'source_url': 'https://dol.ny.gov/hours-work-minors',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
    },
    'NY-MINOR-1415-WINDOW-SUMMER': {
        'rule_category': 'minor_window',
        'jurisdiction': 'NY-STATE',
        'enforcement': 'HARD',
        'applies_age_min': 14,
        'applies_age_max': 15,
        'applies_season': 'Jun 21 to Labor Day',
        'metric': 'work_window',
        'operator': 'BETWEEN',
        'value_time': '07:00-21:00',
        'unit': 'TIME',
        'consequence': 'Solver infeasible',
        'priority': 61,
        'source_citation': 'NY Labor Law §142',
        'source_url': 'https://dol.ny.gov/hours-work-minors',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
        'notes': 'Strictest-wins vs FED row below',
    },
    'FED-MINOR-1415-WINDOW-SUMMER': {
        'rule_category': 'minor_window',
        'jurisdiction': 'US-FED',
        'enforcement': 'HARD',
        'applies_age_min': 14,
        'applies_age_max': 15,
        'applies_season': 'Jun 1 to Labor Day',
        'metric': 'work_window',
        'operator': 'BETWEEN',
        'value_time': '07:00-21:00',
        'unit': 'TIME',
        'consequence': 'Solver infeasible',
        'priority': 62,
        'source_citation': 'FLSA 29 CFR 570.35',
        'source_url': 'https://webapps.dol.gov/elaws/whd/flsa/cl/e9.asp',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
        'notes': 'NY season starts later (Jun 21) → NY row is stricter Jun 1–20',
    },
    'NY-MINOR-1415-NOSCH': {
        'rule_category': 'minor_hours',
        'jurisdiction': 'NY-STATE',
        'enforcement': 'HARD',
        'applies_age_min': 14,
        'applies_age_max': 15,
        'applies_school_status': 'NOT_IN_SESSION',
        'metric': 'hours_per_week',
        'operator': '<=',
        'value_num': 40,
        'value_text': '8 hrs/day',
        'unit': 'HOURS',
        'consequence': 'Solver infeasible',
        'priority': 60,
        'source_citation': 'NY Labor Law §142; FLSA',
        'source_url': 'https://dol.ny.gov/hours-work-minors',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
    },
    'FED-MINOR-1415-OCCUPATION': {
        'rule_category': 'minor_occupation',
        'jurisdiction': 'US-FED',
        'enforcement': 'HARD',
        'applies_age_min': 14,
        'applies_age_max': 15,
        'metric': 'role_eligibility',
        'value_text': 'Register',
        'unit': 'ROLE',
        'consequence': 'Block ineligible roles',
        'priority': 63,
        'source_citation': '29 CFR §§ 570.33(e), (h), 570.34(d), (f), (i)',
        'source_url': 'https://www.ecfr.gov/current/title-29/subtitle-B/chapter-V/subchapter-A/part-570/subpart-C/section-570.34#p-570.34(i)',
        'verification_status': 'ASSUMPTION',
        'notes': (
            'Held as ASSUMPTION pending BUG-098 (the Register-only allow-list may over-restrict minors). '
            'Cashiering and bagging are permitted. Section 570.34(i) also permits automatic coffee machines, '
            'including espresso makers per 75 FR 28409. The claimed blanket Barista exclusion on that basis is '
            'unsupported. Review actual Barista and Shift lead duties and equipment before verifying the '
            'Register-only allow-list.'
        ),
    },
    'NY-MINOR-ALL-MULTIEMPLOYER': {
        'rule_category': 'minor_hours',
        'jurisdiction': 'NY-STATE',
        'enforcement': 'HARD',
        'applies_age_min': 14,
        'applies_age_max': 17,
        'metric': 'hours_per_week',
        'operator': '<=',
        'value_text': 'Limits are combined across all employers',
        'unit': 'HOURS',
        'consequence': 'Requires employee attestation of outside hours',
        'waiver_doc_required': 'Outside-hours attestation',
        'priority': 64,
        'source_citation': 'NY Labor Law §§142–143',
        'source_url': 'https://dol.ny.gov/hours-work-minors',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
        'notes': 'System only sees its own hours',
    },
    'NYC-FWW-POSTING': {
        'rule_category': 'fww',
        'jurisdiction': 'NYC',
        'enforcement': 'HARD',
        'requires_employer_flag': 'fww_covered=TRUE',
        'metric': 'advance_notice_days',
        'operator': '>=',
        'value_num': 14,
        'unit': 'DAYS',
        'consequence': 'Schedule must be posted ≥14 days ahead',
        'priority': 70,
        'source_citation': 'NYC Admin Code §20-1221',
        'source_url': 'https://nyc.gov/assets/dca/downloads/pdf/workers/FAQs-FairWorkweek-FastFood.pdf',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
        'notes': 'Covered = fast-food chain with 30+ locations nationally',
    },
    'NYC-FWW-CHANGE-PREMIUM': {
        'rule_category': 'fww',
        'jurisdiction': 'NYC',
        'enforcement': 'SOFT_COST',
        'requires_employer_flag': 'fww_covered=TRUE',
        'metric': 'premium_amount',
        'value_text': 'Tiered $10–$75 by notice window and change type',
        'unit': 'USD',
        'consequence': 'Pay premium per change inside 14-day window',
        'waivable_by_consent': True,
        'waiver_doc_required': 'Employee written consent (some tiers)',
        'priority': 71,
        'source_citation': 'NYC Admin Code §§ 20-1201, 20-1222(a)(1)–(5), (c)',
        'source_url': 'https://codelibrary.amlegal.com/codes/newyorkcity/latest/NYCadmin/0-0-0-133714',
        'verification_status': 'ASSUMPTION',
        'notes': (
            'The demo Employer_Config lists 3 locations and fww_covered=FALSE. NYC Admin Code § 20-1201 '
            'requires a qualifying fast-food chain of at least 30 establishments nationally. Retained for a '
            'hypothetical covered-employer scenario. The law sets $10–$75 tiers according to notice and change '
            'type, subject to exceptions.'
        ),
    },
    'NYC-FWW-CLOPEN': {
        'rule_category': 'fww',
        'jurisdiction': 'NYC',
        'enforcement': 'SOFT_COST',
        'requires_employer_flag': 'fww_covered=TRUE',
        'metric': 'rest_hours_between_shifts',
        'operator': '>=',
        'value_num': 11,
        'value_text': 'Close-then-open needs consent + premium',
        'unit': 'HOURS',
        'consequence': 'Premium per clopening if consented',
        'waivable_by_consent': True,
        'waiver_doc_required': 'Written clopening consent',
        'priority': 72,
        'source_citation': 'NYC Admin Code §§ 20-1201, 20-1231',
        'source_url': 'https://www.nyc.gov/assets/dca/downloads/pdf/workers/FAQs-FairWorkweek-FastFood.pdf#page=22',
        'verification_status': 'ASSUMPTION',
        'notes': (
            'The demo Employer_Config lists 3 locations and fww_covered=FALSE. NYC Admin Code § 20-1201 '
            'requires a qualifying fast-food chain of at least 30 establishments nationally. Retained for a '
            'hypothetical covered-employer scenario. For qualifying clopenings under 11 hours, the law requires '
            'a written request or consent and $100 for each clopening worked.'
        ),
    },
    'NYC-FWW-OFFER-FIRST': {
        'rule_category': 'fww',
        'jurisdiction': 'NYC',
        'enforcement': 'PROCESS',
        'requires_employer_flag': 'fww_covered=TRUE',
        'metric': 'process',
        'value_text': 'Offer new shifts to current staff before hiring',
        'unit': 'PROCESS',
        'consequence': 'Staff Comms agent must post open shifts to current staff first',
        'priority': 73,
        'source_citation': 'NYC Admin Code §20-1241',
        'source_url': 'https://nyc.gov/assets/dca/downloads/pdf/workers/FAQs-FairWorkweek-FastFood.pdf',
        'verification_status': 'VERIFIED',
        'verified_on': datetime(2026, 11, 6),
    },
    'NYC-ESSTA-NO-REPLACE': {
        'rule_category': 'sick_leave',
        'jurisdiction': 'NYC',
        'enforcement': 'PROCESS',
        'metric': 'process',
        'value_text': 'Cannot require sick employee to find replacement',
        'unit': 'PROCESS',
        'consequence': 'Agent owns coverage search; never contacts sick employee to find cover',
        'priority': 80,
        'source_citation': 'NYC Admin Code §§ 20-914(e), 20-915(b)',
        'source_url': 'https://codelibrary.amlegal.com/codes/newyorkcity/latest/NYCadmin/0-0-0-136465',
        'verification_status': 'VERIFIED',
        'verified_on': '2026-12-04',
        'notes': 'The employer cannot require a worker using safe/sick time to look for or find shift coverage.',
    },
    'NYC-FPC-COVERAGE': {
        'rule_category': 'staffing',
        'jurisdiction': 'NYC',
        'enforcement': 'HARD',
        'metric': 'certified_staff_on_site',
        'operator': '>=',
        'value_num': 1,
        'value_text': 'Food Protection Certificate holder',
        'unit': 'HEADCOUNT',
        'consequence': 'Solver infeasible if any open hour lacks a holder',
        'priority': 90,
        'source_citation': 'NYC Health Code § 81.15(a)',
        'source_url': 'https://www.nyc.gov/assets/doh/downloads/pdf/about/healthcode/health-code-article81.pdf#page=19',
        'verification_status': 'VERIFIED',
        'verified_on': '2026-12-04',
        'notes': (
            'The roster field food_protection_cert supports the minimum on-site headcount. The certificate '
            'holder must supervise food preparation throughout operating hours.'
        ),
    },
}


def build(path: Path) -> None:
    workbook = load_workbook(path)
    sheet = workbook["Labor_Rules"]
    if tuple(cell.value for cell in sheet[1]) != COLUMNS:
        raise ValueError("Labor_Rules columns differ from the builder schema")

    existing_rows = sheet.max_row
    for row_number, (rule_id, fields) in enumerate(RULES.items(), start=2):
        rule = DEFAULTS | fields | {"rule_id": rule_id}
        unknown_columns = rule.keys() - set(COLUMNS)
        if unknown_columns:
            raise ValueError(f"{rule_id} has unknown columns: {sorted(unknown_columns)}")
        for column, field in enumerate(COLUMNS, start=1):
            sheet.cell(row_number, column).value = rule.get(field)
    rows_to_remove = existing_rows - len(RULES) - 1
    if rows_to_remove > 0:
        sheet.delete_rows(len(RULES) + 2, rows_to_remove)

    rebuilt = BytesIO()
    workbook.save(rebuilt)

    # Keep the original package metadata and every unrelated workbook part intact.
    # The openpyxl serialization numbers sheet parts by their workbook position.
    sheet_part = f"xl/worksheets/sheet{workbook.index(sheet) + 1}.xml"
    with ZipFile(path) as source, ZipFile(rebuilt) as generated:
        updated_sheet = generated.read(sheet_part)
        if source.read(sheet_part) == updated_sheet:
            return
        if source.read("xl/styles.xml") != generated.read("xl/styles.xml"):
            raise ValueError("Regenerating Labor_Rules would change the workbook's style definitions")
        result = BytesIO()
        with ZipFile(result, "w") as output:
            for entry in source.infolist():
                payload = updated_sheet if entry.filename == sheet_part else source.read(entry)
                output.writestr(entry, payload)

    # Publish the complete archive at once so a failed write leaves the original intact.
    with NamedTemporaryFile(dir=path.parent, delete=False) as pending:
        temporary_path = Path(pending.name)
        try:
            pending.write(result.getbuffer())
            pending.close()
            temporary_path.chmod(path.stat().st_mode & 0o777)
            temporary_path.replace(path)
        finally:
            temporary_path.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", type=Path, default=WORKBOOK)
    args = parser.parse_args()
    build(args.workbook)


if __name__ == "__main__":
    main()
