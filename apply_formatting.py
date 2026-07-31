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
from db import get_conn
from hs_client import HubSpotClient


def export_review_csv(path="formatting_review.csv"):
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM formatting_issues WHERE safe_to_apply=1 AND applied=0"
    ).fetchall()
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["issue_id", "contact_id", "field", "old_value", "new_value", "issue_type"])
        for r in rows:
            w.writerow([r["issue_id"], r["contact_id"], r["field"], r["old_value"],
                        r["new_value"], r["issue_type"]])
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
    for issue_id in approved_ids:
        row = conn.execute("SELECT * FROM formatting_issues WHERE issue_id=?", (issue_id,)).fetchone()
        if row is None or row["applied"]:
            continue
        print(f"  contact {row['contact_id']}: {row['field']} "
              f"{row['old_value']!r} -> {row['new_value']!r}")
        if confirm:
            client.update_contact(row["contact_id"], {row["field"]: row["new_value"]})
            conn.execute("UPDATE formatting_issues SET applied=1 WHERE issue_id=?", (issue_id,))
        applied += 1

    if confirm:
        conn.commit()
    print(f"{'Applied' if confirm else 'Would apply'} {applied} formatting fixes.")
    conn.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--export-only", action="store_true", help="just write the review CSV")
    p.add_argument("--approved", help="path to human-approved CSV (from export step)")
    p.add_argument("--confirm", action="store_true", help="actually write changes to HubSpot")
    args = p.parse_args()

    if args.export_only or not args.approved:
        export_review_csv()
    else:
        apply(args.approved, confirm=args.confirm)
