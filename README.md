# HubSpot Data Quality Cleanup Pipeline (Doctums)

Standalone pipeline that runs **outside chat**, against the real HubSpot API,
to clean up all 104,270+ contacts. It never analyzes only "a few batches" -
it is designed to run to completion (however long that takes) and to be
killed and resumed at any point without losing progress.

## Why this exists

Doing this inside a chat conversation hits a hard context-window ceiling
long before finishing a database this size. This pipeline moves the actual
work to a local SQLite database and a script you run yourself, with no such
limit - it can run for 20 minutes or several hours, whatever it takes.

## Setup

```bash
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt

export HUBSPOT_TOKEN="pat-na1-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
```

Your HubSpot Private App needs these scopes:
`crm.objects.contacts.read`, `crm.objects.contacts.write`,
`crm.objects.companies.read`, `crm.objects.deals.read`,
`crm.objects.tickets.read`.

## Run everything

Validate on a small sample first (recommended before your first full run):

```bash
python main.py --limit 500        # stop once 500 contacts have been fetched
# or:
python main.py --max-pages 5      # stop after 5 pages (~500 contacts at 100/page)
```

This runs every phase (extraction, all 8 duplicate criteria, formatting,
quality checks, report) against just that sample, so you can sanity-check
`report.md` and the CSVs before committing to the full portal. A sample run
is intentionally **not** marked as "extraction complete" - running `python
main.py` again without flags will pick up the checkpoint and keep going to
cover the rest of the portal.

Once you're happy with the sample, run the real thing:

```bash
python main.py
```

### Running one phase independently

```bash
python main.py --duplicates-only     # extraction + duplicate detection only
                                      # writes merge_review.csv only

python main.py --formatting-only     # extraction + formatting detection only
                                      # writes formatting_review.csv only
```

Both still extract all contacts first (or reuse what's already in
`hubspot_dq.db`) - they just skip the phase you didn't ask for and skip the
data-quality validations (those only run on a full, unrestricted pass).
`report.md` / `report.json` reflect whatever is currently in the database, so
if you've previously run a full pass, the other phase's numbers in the report
will still show its last results rather than zero.

If it's interrupted (Ctrl+C, network drop, laptop sleeps, anything):
just run `python main.py` again (with the same flags, if you used any).
Extraction resumes from its last saved cursor in `hubspot_dq.db` - it does
not re-download contacts it already has, and does not lose any progress.

### Progress and logging

Every run prints live progress to the console AND appends structured,
timestamped entries to `pipeline.log` (never truncated - a multi-day run
across several resumes keeps its full history there). Extraction specifically
reports, per page:

```
2026-08-01 09:14:02 | INFO | extract | page 214: +100 contacts (total 21400/104270, 20.5%) | 42.1 contacts/sec | ETA 32m
```

- **processed contacts** and **pages completed** - running totals
- **% of portal complete** - fetched via one lightweight Search API call at
  startup that reports the true total count (search pagination itself caps
  at 10k, but the reported total does not)
- **contacts/sec** and **estimated time remaining** - computed from this
  run's own throughput, recalculated every page

## What it produces

- `hubspot_dq.db` - SQLite database with every contact and every finding.
  This is your durable, resumable state. Back it up if you like.
- `report.json` / `report.md` - the full structured report:
  totals analyzed, duplicates found/merge-ready/manual-review, formatting
  corrections accepted/rejected, data quality issues, risks found.
- `formatting_review.csv` - every formatting fix marked safe to auto-apply,
  for you to review before anything touches HubSpot.
- `merge_review.csv` - every Alta-confidence (>=95%) merge candidate, for
  you to review before anything touches HubSpot.

## Applying changes (both require explicit human approval - nothing is automatic)

```bash
# 1. Open formatting_review.csv, delete any rows you don't want applied.
python apply_formatting.py --approved formatting_review.csv --confirm

# 2. Open merge_review.csv, delete any rows you don't want merged.
python apply_merges.py --approved merge_review.csv --confirm
```

Without `--confirm`, both scripts do a dry run and only print what they
*would* do.

## Duplicate detection logic (matches the agreed criteria, in priority order)

1. Exact email
2. Exact secondary/work email
3. Exact phone number - only counted as a candidate when paired with a name
   match, because raw phone matches in this portal are overwhelmingly shared
   institutional switchboard numbers (confirmed during manual spot-checks),
   not the same person.
4. Exact first + last name - corroborated with a matching email domain, to
   avoid merging two unrelated people who happen to share a common name.
5. Fuzzy name matching - bounded to comparisons within the same email-domain
   cluster (not a full 104k x 104k cross-product), which is both
   computationally tractable and the only way these matches are meaningful.
6. Company + fuzzy name
7. Email domain + fuzzy name
8. HubSpot's own "possible duplicate" suggestions - **not retrievable via the
   public API** (UI-only feature). The pipeline logs this and flags it in the
   report as a recommended manual cross-check; it does not silently skip it
   without telling you.

Every candidate group gets a confidence score. Below 95% it is always routed
to manual review, never merge - matching the original instruction.

## Formatting logic

Only fixes: capitalization (all-caps / all-lowercase / mixed-bad-case),
double spaces, leading/trailing spaces, repeated punctuation, invisible
characters. Preserves `McDonald`, `MacLeod`, `O'Connor`, `D'Amico`,
hyphenated names, particles (`van der`, `de la`, etc.), and accented
characters. Never touches email or company fields. Anything the heuristics
aren't confident about is left untouched and reported for manual review
instead of guessed at.

**Initials / short abbreviations are never auto-corrected.** A name field
consisting of 1-2 uppercase letters (e.g. `MB`, `JD`, `AJ`, `MC`, `KP`, or
`M.B.`) is always routed to manual review instead - collapsing it to title
case (`MB` -> `Mb`) risks destroying a legitimate initialism, so the pipeline
flags it (`possible_initials_or_abbreviation`) and leaves the value as-is.
Only unambiguous surrounding whitespace is cleaned up; the letters themselves
are never touched.

## Safety guarantees

- No contact is ever merged or have its properties changed without you
  running the corresponding `apply_*.py --confirm` script against a CSV you
  reviewed yourself.
- Merges use HubSpot's native merge endpoint, which preserves associations,
  notes, deals, and tickets automatically (re-parents them to the primary
  record) and archives (not permanently deletes) the secondary record.
- All progress is durable in `hubspot_dq.db` - safe to stop and resume at any
  time, on any machine, as long as you keep that file.
