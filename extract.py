"""
Phase 1: Extraction.
Pulls contacts into the local SQLite database using cursor-based pagination
(not offset - offset-based search caps at 10,000 results in HubSpot's API;
cursor pagination has no such cap, so this scales to the full portal).

Safe to Ctrl+C and re-run: it resumes from the last saved cursor.

Options:
  --limit N       Stop once N total contacts have been fetched (validate the
                  pipeline on a small sample before running against the whole
                  CRM). Example: --limit 500
  --max-pages N   Stop after N pages instead (alias/alternative to --limit,
                  useful if you'd rather bound by request count).
  (omit both to run to completion)
"""
import sys
import time
from hs_client import HubSpotClient
from db import get_conn, upsert_contact, save_checkpoint, load_checkpoint
from logging_setup import get_logger

log = get_logger("extract")

PROPERTIES = [
    "firstname", "lastname", "email", "work_email", "phone", "company",
    "hs_email_domain", "hubspot_owner_id", "createdate", "lifecyclestage",
    "notes_last_updated", "num_associated_deals",
]

PAGE_SIZE = 100


def format_eta(seconds):
    if seconds is None or seconds < 0:
        return "unknown"
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"


def run(limit_pages=None, limit_contacts=None):
    conn = get_conn()
    ck = load_checkpoint(conn)

    if ck["extraction_complete"]:
        if not limit_pages and not limit_contacts:
            log.info(f"Extraction already complete ({ck['total_fetched']} contacts). "
                     f"Delete hubspot_dq.db or its checkpoint row to re-extract from scratch.")
            return
        if limit_contacts and ck["total_fetched"] >= limit_contacts:
            log.info(f"Extraction already complete with {ck['total_fetched']} contacts, "
                     f"which already meets the requested --limit {limit_contacts}. "
                     f"Nothing to fetch - skipping (no HubSpot connection needed).")
            return
        if limit_pages and not limit_contacts:
            log.info(f"Extraction already complete ({ck['total_fetched']} contacts). "
                     f"--max-pages only applies to a fresh/incomplete extraction - "
                     f"nothing to do (no HubSpot connection needed).")
            return

    client = HubSpotClient()

    try:
        portal_total = client.get_total_contact_count()
        log.info(f"Portal reports {portal_total} total contacts.")
    except Exception as e:
        portal_total = None
        log.warning(f"Could not fetch portal total count (non-fatal, continuing "
                    f"without ETA/percentage): {e}")

    after = ck["after_cursor"]
    total = ck["total_fetched"]
    pages_done = 0
    run_start = time.time()

    mode_note = ""
    if limit_contacts:
        mode_note = f" (SAMPLE MODE: will stop after {limit_contacts} contacts)"
    elif limit_pages:
        mode_note = f" (SAMPLE MODE: will stop after {limit_pages} pages)"

    log.info(f"Resuming extraction from cursor={after!r}, {total} contacts already "
             f"fetched.{mode_note}")

    try:
        while True:
            try:
                page = client.list_contacts_page(PROPERTIES, after=after, limit=PAGE_SIZE)
            except Exception as e:
                log.error(f"FATAL error fetching page (checkpoint saved up to "
                          f"cursor={after!r}, {total} contacts so far - just re-run "
                          f"`python main.py` or `python extract.py` to continue): {e}")
                sys.exit(1)

            results = page.get("results", [])
            for c in results:
                upsert_contact(conn, c)
            conn.commit()

            total += len(results)
            next_after = page.get("paging", {}).get("next", {}).get("after")
            pages_done += 1

            elapsed = time.time() - run_start
            rate = None
            contacts_this_run = total - ck["total_fetched"]
            if elapsed > 0 and contacts_this_run > 0:
                rate = contacts_this_run / elapsed  # contacts/sec, this run only

            pct = None
            eta_s = None
            if portal_total:
                pct = 100.0 * total / portal_total
                if rate:
                    remaining = max(portal_total - total, 0)
                    eta_s = remaining / rate

            stats = f"page {pages_done}: +{len(results)} contacts (total {total}"
            if portal_total:
                stats += f"/{portal_total}, {pct:.1f}%"
            stats += ")"
            if rate:
                stats += f" | {rate:.1f} contacts/sec | ETA {format_eta(eta_s)}"
            log.info(stats)

            save_checkpoint(conn, next_after, total, complete=(next_after is None))

            if next_after is None:
                log.info(f"Extraction complete. Total contacts fetched: {total} "
                         f"in {format_eta(elapsed)}.")
                break

            after = next_after

            if limit_contacts and total >= limit_contacts:
                log.info(f"Reached --limit of {limit_contacts} contacts. Stopping "
                         f"(this was a validation sample - extraction is NOT marked "
                         f"complete). Re-run without --limit to continue from "
                         f"cursor={after!r} and fetch the rest of the portal.")
                break

            if limit_pages and pages_done >= limit_pages:
                log.info(f"Reached --max-pages of {limit_pages}. Stopping (this was "
                         f"a validation sample - extraction is NOT marked complete). "
                         f"Re-run without --max-pages to continue from "
                         f"cursor={after!r}.")
                break

            time.sleep(0.15)  # gentle pacing, well under HubSpot's rate limits

    except KeyboardInterrupt:
        elapsed = time.time() - run_start
        log.warning(f"Interrupted by user after {format_eta(elapsed)}. Progress IS "
                    f"saved - {total} contacts fetched so far, checkpoint "
                    f"cursor={after!r}.")
        log.warning("Just run `python main.py` (or `python extract.py`) again "
                    "whenever you're ready - it will pick up exactly where it left off.")
        conn.close()
        sys.exit(130)

    conn.close()


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--limit", type=int, default=None,
                    help="Stop once this many total contacts have been fetched "
                         "(validate on a small sample, e.g. --limit 500).")
    p.add_argument("--max-pages", type=int, default=None,
                    help="Stop after N pages instead of using --limit.")
    args = p.parse_args()
    run(limit_pages=args.max_pages, limit_contacts=args.limit)
