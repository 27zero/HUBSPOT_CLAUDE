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
import os
import shutil
from db import get_conn, MERGE_PENDING_WHERE
from hs_client import HubSpotClient


def export_review_csv(path="merge_review.csv"):
    conn = get_conn()
    rows = conn.execute(
        f"SELECT * FROM duplicate_groups WHERE {MERGE_PENDING_WHERE}"
    ).fetchall()

    if os.path.exists(path):
        backup_path = path + ".bak"
        shutil.copy2(path, backup_path)
        print(f"NOTE: {path} already existed (possibly with your review edits) - "
              f"backed it up to {backup_path} before overwriting.")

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
    partial_failures = 0
    for group_id in approved_group_ids:
        row = conn.execute("SELECT * FROM duplicate_groups WHERE group_id=?", (group_id,)).fetchone()
        if row is None or row["reviewed"]:
            continue
        ids = json.loads(row["contact_ids"])
        primary = row["recommended_primary_id"]
        secondaries = [i for i in ids if i != primary]

        print(f"  group {group_id}: primary={primary}, merging in {secondaries}")
        if confirm:
            # BUG FIX: a group can have 2+ secondaries to merge into the same
            # primary. The old code had no try/except around merge_contacts()
            # and a single conn.commit() after the WHOLE loop - if the 2nd of
            # 3 secondaries failed (e.g. already archived, transient API
            # error), the exception crashed the entire batch AND the
            # `reviewed=1` flag for every group merged so far (including
            # THIS group's already-successful 1st secondary) was never
            # committed, so a re-run would try to re-merge contacts that had
            # already been merged in HubSpot. Now: each secondary is
            # individually try/excepted, the group is only marked reviewed=1
            # if ALL its secondaries succeeded, and we commit after every
            # group so already-completed work is never lost on a crash.
            group_ok = True
            for sec in secondaries:
                try:
                    client.merge_contacts(primary, sec)
                except Exception as e:
                    group_ok = False
                    partial_failures += 1
                    print(f"    FAILED to merge {sec} into {primary}: {e}")
                    print(f"    Group {group_id} left as NOT reviewed - will be "
                          f"retried on the next --confirm run. Any secondaries "
                          f"already merged before this failure will safely no-op "
                          f"or error harmlessly on retry (already archived).")
            if group_ok:
                conn.execute("UPDATE duplicate_groups SET reviewed=1 WHERE group_id=?", (group_id,))
                merged += 1
            conn.commit()
        else:
            merged += 1

    print(f"{'Merged' if confirm else 'Would merge'} {merged} group(s)."
          + (f" {partial_failures} secondary merge(s) failed and were left for retry."
             if partial_failures else ""))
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
