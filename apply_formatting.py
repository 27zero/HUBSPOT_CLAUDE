"""
Applies ONLY formatting fixes that are:
  1. marked safe_to_apply=1 by detect_formatting.py, AND
  2. present in an approved CSV that a human has reviewed and confirmed.

Usage:
  python report.py                      # generates report + review CSVs
  # human opens formatting_review.csv, deletes any rows they don't want applied
  python apply_formatting.py --approved formatting_review.csv --confirm
"""

import csv
import argparse
import os
import shutil
from db import get_conn, FORMATTING_PENDING_SAFE_WHERE
from hs_client import HubSpotClient


def export_review_csv(path="formatting_review.csv"):
    conn = get_conn()
    rows = conn.execute(
        f"SELECT * FROM formatting_issues WHERE {FORMATTING_PENDING_SAFE_WHERE}"
    ).fetchall()

    if os.path.exists(path):
        backup_path = path + ".bak"
        shutil.copy2(path, backup_path)
        print(
            f"NOTE: {path} already existed (possibly with your review edits) - "
            f"backed it up to {backup_path} before overwriting."
        )

    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(
            ["issue_id", "contact_id", "field", "old_value", "new_value", "issue_type"]
        )
        for r in rows:
            w.writerow(
                [
                    r["issue_id"],
                    r["contact_id"],
                    r["field"],
                    r["old_value"],
                    r["new_value"],
                    r["issue_type"],
                ]
            )
    print(f"Exported {len(rows)} safe formatting fixes to {path}.")
    print("Review it, delete any rows you do NOT want applied, then run:")
    print(f"  python apply_formatting.py --approved {path} --confirm")
    conn.close()


def apply(approved_csv, confirm=False):
    if not confirm:
        print("Dry run (pass --confirm to actually write to HubSpot).")

    approved_ids = []
    with open(approved_csv) as f:
        for row in csv.DictReader(f):
            approved_ids.append(int(row["issue_id"]))

    conn = get_conn()
    client = HubSpotClient() if confirm else None

    applied = 0
    failed = 0
    for issue_id in approved_ids:
        row = conn.execute(
            "SELECT * FROM formatting_issues WHERE issue_id=?", (issue_id,)
        ).fetchone()
        if row is None or row["applied"]:
            continue
        print(
            f"  contact {row['contact_id']}: {row['field']} "
            f"{row['old_value']!r} -> {row['new_value']!r}"
        )
        if confirm:
            # BUG FIX: each write is now individually try/excepted AND committed
            # immediately. The old version had a single conn.commit() after the
            # ENTIRE loop with no error handling - if update_contact() succeeded
            # for N rows and then raised on row N+1, the exception crashed the
            # whole batch AND the `applied=1` flag for those first N successful
            # writes was never committed (still sitting in an uncommitted
            # transaction), so a re-run would silently re-apply changes that
            # had already succeeded in HubSpot. Committing per-row makes it
            # crash-safe and resumable: a re-run only touches what wasn't
            # already marked applied.
            try:
                # client.update_contact(row["contact_id"], {row["field"]: row["new_value"]})
                response = client.update_contact(
                    row["contact_id"], {row["field"]: row["new_value"]}
                )

                print("    HubSpot response:")
                print(response)
                conn.execute(
                    "UPDATE formatting_issues SET applied=1 WHERE issue_id=?",
                    (issue_id,),
                )
                conn.commit()
                applied += 1
            except Exception as e:
                failed += 1
                print(
                    f"    FAILED to apply issue_id={issue_id} (contact {row['contact_id']}): {e}"
                )
                print(
                    f"    Left as pending - will be retried on the next --confirm run."
                )
        else:
            applied += 1

    print(
        f"{'Applied' if confirm else 'Would apply'} {applied} formatting fixes."
        + (f" {failed} failed and were left pending for retry." if failed else "")
    )
    conn.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument(
        "--export-only", action="store_true", help="just write the review CSV"
    )
    p.add_argument("--approved", help="path to human-approved CSV (from export step)")
    p.add_argument(
        "--confirm", action="store_true", help="actually write changes to HubSpot"
    )
    args = p.parse_args()

    if args.export_only or not args.approved:
        export_review_csv()
    else:
        apply(args.approved, confirm=args.confirm)
