"""
Runs the pipeline end to end, or just one phase independently:
  1. extract          (resumable - safe to interrupt with Ctrl+C, re-run to continue)
  2. detect_duplicates
  3. detect_formatting
  4. detect_quality
  5. report           (writes report.json, report.md, and the relevant review CSV(s))

Nothing is written back to HubSpot by this script. That only happens if you
separately run apply_formatting.py / apply_merges.py with an approved,
human-reviewed CSV and --confirm.

Usage:
  export HUBSPOT_TOKEN=pat-xxxx        (or use a .env file, see .env.example)

  python main.py                       # full run: duplicates + formatting + quality
  python main.py --limit 500           # validate on a small sample first (recommended)
  python main.py --max-pages 5         # or bound by page count instead

  python main.py --duplicates-only     # extraction + duplicate detection only,
                                        # writes merge_review.csv only
  python main.py --formatting-only     # extraction + formatting detection only,
                                        # writes formatting_review.csv only

  # if interrupted, just run it again with the SAME flags - extraction resumes
  # from its checkpoint automatically

All progress and timing is written to pipeline.log in addition to the console.
"""
import argparse
import extract
import detect_duplicates
import detect_formatting
import detect_quality
import report
import apply_formatting
import apply_merges
from logging_setup import get_logger

log = get_logger("main")


def run(limit=None, max_pages=None, duplicates_only=False, formatting_only=False):
    run_duplicates = not formatting_only
    run_formatting = not duplicates_only
    run_quality = not (duplicates_only or formatting_only)

    log.info("=" * 70)
    log.info("PHASE 1: Extraction (all contacts, resumable)")
    log.info("=" * 70)
    extract.run(limit_pages=max_pages, limit_contacts=limit)

    if run_duplicates:
        log.info("")
        log.info("=" * 70)
        log.info("PHASE 2: Duplicate detection (all 8 criteria)")
        log.info("=" * 70)
        detect_duplicates.run()
    else:
        log.info("Skipping duplicate detection (--formatting-only).")

    if run_formatting:
        log.info("")
        log.info("=" * 70)
        log.info("PHASE 3: Formatting detection")
        log.info("=" * 70)
        detect_formatting.run()
    else:
        log.info("Skipping formatting detection (--duplicates-only).")

    if run_quality:
        log.info("")
        log.info("=" * 70)
        log.info("PHASE 4: Data quality validations")
        log.info("=" * 70)
        detect_quality.run()
    else:
        log.info("Skipping data quality validations (only runs on a full, unrestricted pass).")

    log.info("")
    log.info("=" * 70)
    log.info("PHASE 5: Final report")
    log.info("=" * 70)
    rep = report.run()

    if run_duplicates:
        apply_merges.export_review_csv()
    if run_formatting:
        apply_formatting.export_review_csv()

    log.info("")
    log.info("=" * 70)
    log.info("RUN SUMMARY")
    log.info("=" * 70)
    log.info(f"Total contacts analyzed: {rep['total_contacts_analyzed']}")
    if run_duplicates:
        d = rep["duplicates"]
        log.info(f"Duplicate candidate groups: {d['total_candidate_groups']}")
        log.info(f"  -> recommended for merge (Alta, >=95% confidence): "
                 f"{d['recommended_for_merge_alta_confidence']}")
        log.info(f"  -> sent to manual review: {d['sent_to_manual_review']}")
        log.info(f"  -> contacts SKIPPED from auto-merge due to insufficient "
                 f"confidence (<95%): {d['contacts_skipped_low_confidence']}")
    if run_formatting:
        f = rep["formatting"]
        log.info(f"Formatting issues found: {f['total_issues_found']}")
        log.info(f"  -> auto-applicable (safe): {f['auto_applicable_safe_fixes']}")
        log.info(f"  -> held for manual review: {f['held_for_manual_review']}")

    log.info("")
    log.info("Pipeline complete. Nothing was written to HubSpot.")
    if limit or max_pages:
        log.info("NOTE: this was a --limit/--max-pages validation run - extraction "
                 "is NOT marked complete. Re-run `python main.py` (no flags) to "
                 "process the rest of the portal.")
    log.info("Next steps:")
    log.info("  1. Read report.md for the full summary.")
    if run_formatting:
        log.info("  2. Review formatting_review.csv, then run apply_formatting.py --confirm")
    if run_duplicates:
        log.info("  3. Review merge_review.csv, then run apply_merges.py --confirm")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--limit", type=int, default=None,
                    help="Validate on a small sample: stop extraction after N "
                         "total contacts (e.g. --limit 500).")
    p.add_argument("--max-pages", type=int, default=None,
                    help="Validate on a small sample: stop extraction after N pages.")

    phase_group = p.add_mutually_exclusive_group()
    phase_group.add_argument("--duplicates-only", action="store_true",
                              help="Run extraction + duplicate detection only. "
                                   "Skips formatting and data-quality phases; "
                                   "writes merge_review.csv only.")
    phase_group.add_argument("--formatting-only", action="store_true",
                              help="Run extraction + formatting detection only. "
                                   "Skips duplicate detection and data-quality "
                                   "phases; writes formatting_review.csv only.")

    args = p.parse_args()
    run(limit=args.limit, max_pages=args.max_pages,
        duplicates_only=args.duplicates_only,
        formatting_only=args.formatting_only)
