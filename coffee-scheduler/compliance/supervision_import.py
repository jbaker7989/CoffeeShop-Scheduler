"""Import or assess reviewed supervision for a store day."""

import argparse
import json
import os
import sys
from datetime import date
from uuid import UUID
from zoneinfo import ZoneInfoNotFoundError

import psycopg

from data_access.session import SessionContextError, tenant_session

from . import actual_supervision
from .site_supervision import ReviewedDay, record_reviewed_day

MAX_BYTES = 512 * 1024


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant-id", type=UUID, required=True)
    parser.add_argument("--location-id", type=int, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--actual", action="store_true", help="Import a completed day's actual observations.")
    mode.add_argument("--assess-actual", type=date.fromisoformat, metavar="DATE")
    parser.add_argument("reviewed_json", nargs="?")
    args = parser.parse_args(argv)
    if bool(args.assess_actual) == bool(args.reviewed_json):
        parser.error("Provide a reviewed file for import, or use --assess-actual with a date.")
    dsn = os.environ.get("SUPERVISION_DATABASE_URL")
    if not dsn:
        print("SUPERVISION_DATABASE_URL is required.", file=sys.stderr)
        return 2
    try:
        if args.assess_actual:
            with tenant_session(dsn, role="app_ro", tenant_id=args.tenant_id, repeatable_read=True) as conn:
                assessment = actual_supervision.assess_day(conn, args.location_id, args.assess_actual)
            print(json.dumps(assessment.to_dict()))
            return 0 if assessment.status == "covered" else 1
        with open(args.reviewed_json, "rb") as source:
            content = source.read(MAX_BYTES + 1)
        if len(content) > MAX_BYTES:
            raise ValueError("Reviewed day exceeds the upload limit.")
        evidence = ReviewedDay.model_validate_json(content)
        with tenant_session(dsn, role="supervision_ops", tenant_id=args.tenant_id) as conn:
            record = actual_supervision.record_day if args.actual else record_reviewed_day
            revision = record(conn, args.location_id, evidence)
    except (OSError, psycopg.Error, SessionContextError, ValueError, ZoneInfoNotFoundError):
        print("Reviewed day rejected. Check its scope, timestamps, credentials and expected revision.", file=sys.stderr)
        return 1
    print(f"Stored reviewed day revision {revision}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
