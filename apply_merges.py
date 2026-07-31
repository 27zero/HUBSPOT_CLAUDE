"""
Executes contact merges via the HubSpot CRM v3 merge endpoint
(POST /crm/v3/objects/contacts/merge) - and ONLY for merges a human has
explicitly approved.

HubSpot's merge endpoint already preserves associations (deals, tickets,
companies), notes, and timeline history automatically when merging - it does
NOT delete the secondary record's engagement history, it re-parents it to the
primary record. The secondary contact record itself is archived (not
permanently deleted) after a successful merge, and can be restored from the
HubSpot recycle bin if needed.

Usage:
  python report.py                                  # generates merge_review.csv
  # human reviews merge_review.csv, deletes any rows they reject
  python apply_merges.py --approved merge_review.csv --confirm
"""
import csv
import argparse
import json
from db import get_conn
from hs_client import HubSpotClient


def export_review_csv(path="merge_review.csv"):
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM duplicate_groups WHERE recommendation='merge' AND reviewed=0"
    ).fetchall()
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["group_id", "criterion", "confidence_score", "contact_ids",
                    "recommended_primary_id", "evidence"])
        for r in rows:
            w.writerow([r["group_id"], r["criterion"], r["confidence_score"],
                        r["contact_ids"], r["recommended_primary_id"], r["evidence"]])
    print(f"Exported {len(rows)} Alta-confidence merge candidates to {path}.")
    print("Review it, delete any rows you do NOT approve, then run:")
    print(f"  python apply_merges.py --approved {path} --confirm")
    conn.close()


def apply(approved_csv, confirm=False):
    if not confirm:
        print("Dry run (pass --confirm to actually merge in HubSpot).")

    approved_group_ids = []
    with open(approved_csv) as f:
        for row in csv.DictReader(f):
            approved_group_ids.append(int(row["group_id"]))

    conn = get_conn()
    client = HubSpotClient() if confirm else None

    merged = 0
    for group_id in approved_group_ids:
        row = conn.execute("SELECT * FROM duplicate_groups WHERE group_id=?", (group_id,)).fetchone()
        if row is None or row["reviewed"]:
            continue
        ids = json.loads(row["contact_ids"])
        primary = row["recommended_primary_id"]
        secondaries = [i for i in ids if i != primary]

        print(f"  group {group_id}: primary={primary}, merging in {secondaries}")
        if confirm:
            for sec in secondaries:
                client.merge_contacts(primary, sec)
            conn.execute("UPDATE duplicate_groups SET reviewed=1 WHERE group_id=?", (group_id,))
        merged += 1

    if confirm:
        conn.commit()
    print(f"{'Merged' if confirm else 'Would merge'} {merged} group(s).")
    conn.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--export-only", action="store_true")
    p.add_argument("--approved", help="path to human-approved CSV (from export step)")
    p.add_argument("--confirm", action="store_true", help="actually execute merges in HubSpot")
    args = p.parse_args()

    if args.export_only or not args.approved:
        export_review_csv()
    else:
        apply(args.approved, confirm=args.confirm)
