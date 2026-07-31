"""
Phase 5: Final structured report.
Generates report.json (machine-readable) and report.md (human-readable),
matching exactly the deliverables requested:
  - Total contacts analyzed
  - Duplicates found / recommended for merge / manual review
  - Formatting corrections accepted / rejected
  - Incomplete contacts
  - Data quality issues
  - Risks found
"""
import json
from collections import Counter, defaultdict
from db import get_conn, get_formatting_summary, get_merge_summary
from logging_setup import get_logger

log = get_logger("report")


def run():
    conn = get_conn()

    total_contacts = conn.execute("SELECT COUNT(*) AS n FROM contacts").fetchone()["n"]

    groups = conn.execute("SELECT * FROM duplicate_groups").fetchall()
    by_criterion = Counter(g["criterion"] for g in groups)
    merge_summary = get_merge_summary(conn)  # single source of truth - matches merge_review.csv exactly
    merge_ready = [g for g in groups if g["recommendation"] == "merge" and not g["reviewed"]]
    manual_review = [g for g in groups if g["recommendation"] == "manual_review"]

    fmt = conn.execute("SELECT * FROM formatting_issues").fetchall()
    fmt_summary = get_formatting_summary(conn)  # single source of truth - matches formatting_review.csv exactly
    fmt_by_type = Counter()
    for f in fmt:
        for t in f["issue_type"].split(","):
            fmt_by_type[t] += 1

    quality = conn.execute("SELECT * FROM quality_issues").fetchall()
    quality_by_type = Counter(q["issue_type"] for q in quality)

    # Contacts skipped from auto-merge because confidence was below the 95%
    # threshold - these were NOT merged and NOT lost, they were routed to
    # manual review instead (per the "never merge below 95% confidence" rule).
    skipped_contact_ids = set()
    for g in manual_review:
        skipped_contact_ids.update(json.loads(g["contact_ids"]))
    contacts_skipped_low_confidence = len(skipped_contact_ids)

    report = {
        "total_contacts_analyzed": total_contacts,
        "duplicates": {
            "total_candidate_groups": len(groups),
            "by_criterion": dict(by_criterion),
            "recommended_for_merge_alta_confidence": merge_summary["pending_merge"],
            "already_merged_or_reviewed": merge_summary["already_reviewed"],
            "sent_to_manual_review": len(manual_review),
            "contacts_skipped_low_confidence": contacts_skipped_low_confidence,
            "merge_candidates": [
                {
                    "group_id": g["group_id"],
                    "criterion": g["criterion"],
                    "contact_ids": json.loads(g["contact_ids"]),
                    "confidence": g["confidence"],
                    "confidence_score": g["confidence_score"],
                    "evidence": json.loads(g["evidence"]),
                    "recommended_primary_id": g["recommended_primary_id"],
                }
                for g in merge_ready
            ],
            "manual_review_cases": [
                {
                    "group_id": g["group_id"],
                    "criterion": g["criterion"],
                    "contact_ids": json.loads(g["contact_ids"]),
                    "confidence": g["confidence"],
                    "confidence_score": g["confidence_score"],
                    "evidence": json.loads(g["evidence"]),
                }
                for g in manual_review
            ],
            "hubspot_native_duplicate_flag": (
                "HubSpot's built-in 'Manage Duplicates' suggestions could not be "
                "retrieved via API (UI-only feature). Recommend a manual cross-check "
                "of that panel in the HubSpot UI as a complement to this report."
            ),
        },
        "formatting": {
            "total_issues_found": fmt_summary["total"],
            "auto_applicable_safe_fixes": fmt_summary["pending_safe_auto_apply"],
            "already_applied": fmt_summary["already_applied"],
            "held_for_manual_review": fmt_summary["held_for_manual_review"],
            "by_issue_type": dict(fmt_by_type),
        },
        "data_quality": {
            "total_issues": len(quality),
            "by_type": dict(quality_by_type),
        },
        "risks": [
            "Duplicate detection for fuzzy/company/domain criteria is bounded to "
            "within-cluster comparisons (same company or email domain) - two "
            "genuinely duplicate people who differ in both company AND domain "
            "fields would not be caught by this pass.",
            "Phone-number matching required a corroborating name match to avoid "
            "false positives from shared institutional switchboard numbers "
            "(confirmed common in this portal) - any true duplicate sharing only "
            "a phone number with a very different name would not surface here.",
            "HubSpot's native duplicate suggestions were not accessible via API; "
            "a manual check of that UI panel is recommended before considering "
            "duplicate cleanup fully complete.",
            f"{quality_by_type.get('invalid_or_placeholder_phone', 0)} contacts have "
            "placeholder/garbage phone values that may affect any future phone-based dedup.",
            f"{quality_by_type.get('stale_no_recent_activity', 0) + quality_by_type.get('never_had_activity', 0)} "
            "contacts show no activity in the configured window and may be candidates "
            "for a separate re-engagement or archival review (not acted on here).",
        ],
    }

    with open("report.json", "w") as f:
        json.dump(report, f, indent=2)

    md = []
    md.append("# HubSpot Data Quality Report - Doctums\n")
    md.append(f"**Total contacts analyzed:** {total_contacts}\n")
    md.append("## Duplicates\n")
    md.append(f"- Candidate groups found: {len(groups)}")
    md.append(f"- Recommended for merge (Alta confidence, >=95%): {merge_summary['pending_merge']}")
    md.append(f"- Already merged/reviewed previously: {merge_summary['already_reviewed']}")
    md.append(f"- Sent to manual review: {len(manual_review)}")
    md.append(f"- Contacts skipped from auto-merge due to insufficient confidence "
              f"(<95%): {contacts_skipped_low_confidence}")
    for crit, n in by_criterion.items():
        md.append(f"  - {crit}: {n}")
    md.append("")
    md.append("## Formatting\n")
    md.append(f"- Total issues found: {fmt_summary['total']}")
    md.append(f"- Safe to auto-apply (pending, matches formatting_review.csv): "
              f"{fmt_summary['pending_safe_auto_apply']}")
    md.append(f"- Already applied previously: {fmt_summary['already_applied']}")
    md.append(f"- Held for manual review: {fmt_summary['held_for_manual_review']}")
    for t, n in fmt_by_type.items():
        md.append(f"  - {t}: {n}")
    md.append("")
    md.append("## Data Quality Issues\n")
    for t, n in quality_by_type.items():
        md.append(f"- {t}: {n}")
    md.append("")
    md.append("## Risks\n")
    for r in report["risks"]:
        md.append(f"- {r}")

    with open("report.md", "w") as f:
        f.write("\n".join(md))

    log.info("Wrote report.json and report.md")
    log.info(f"Total contacts analyzed: {total_contacts}")
    log.info(f"Duplicate groups: {len(groups)} ({merge_summary['pending_merge']} merge-ready, "
             f"{len(manual_review)} manual review, {merge_summary['already_reviewed']} already reviewed)")
    log.info(f"Contacts skipped from auto-merge due to insufficient confidence (<95%): "
             f"{contacts_skipped_low_confidence}")
    log.info(f"Formatting issues: {fmt_summary['total']} "
             f"({fmt_summary['pending_safe_auto_apply']} auto-applicable pending, "
             f"{fmt_summary['already_applied']} already applied, "
             f"{fmt_summary['held_for_manual_review']} held for manual review)")
    log.info(f"Data quality issues: {len(quality)}")

    conn.close()
    return report


if __name__ == "__main__":
    run()
