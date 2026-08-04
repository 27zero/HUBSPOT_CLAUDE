"""
SQLite storage layer. Everything the pipeline learns is persisted here so
that any phase (extract / detect / report) can be interrupted and resumed
without losing progress or re-downloading data.
"""
import sqlite3
import json
import os

DB_PATH = os.path.join(os.path.dirname(__file__), "hubspot_dq.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts (
    id TEXT PRIMARY KEY,
    firstname TEXT,
    lastname TEXT,
    email TEXT,
    work_email TEXT,
    phone TEXT,
    company TEXT,
    hs_email_domain TEXT,
    hubspot_owner_id TEXT,
    createdate TEXT,
    lifecyclestage TEXT,
    notes_last_updated TEXT,
    num_associated_deals TEXT,
    raw_json TEXT
);

CREATE TABLE IF NOT EXISTS checkpoint (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    after_cursor TEXT,
    total_fetched INTEGER DEFAULT 0,
    extraction_complete INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS duplicate_groups (
    group_id INTEGER PRIMARY KEY AUTOINCREMENT,
    criterion TEXT,
    contact_ids TEXT,          -- JSON list
    confidence TEXT,           -- Alta / Media / Baja
    confidence_score REAL,
    evidence TEXT,             -- JSON dict of matched signals
    recommended_primary_id TEXT,
    recommendation TEXT,       -- 'merge' | 'manual_review' | 'reject'
    reviewed INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS formatting_issues (
    issue_id INTEGER PRIMARY KEY AUTOINCREMENT,
    contact_id TEXT,
    field TEXT,
    old_value TEXT,
    new_value TEXT,
    issue_type TEXT,
    safe_to_apply INTEGER DEFAULT 0,
    applied INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS quality_issues (
    issue_id INTEGER PRIMARY KEY AUTOINCREMENT,
    contact_id TEXT,
    issue_type TEXT,
    details TEXT
);

CREATE INDEX IF NOT EXISTS idx_contacts_email ON contacts(email);
CREATE INDEX IF NOT EXISTS idx_contacts_work_email ON contacts(work_email);
CREATE INDEX IF NOT EXISTS idx_contacts_phone ON contacts(phone);
CREATE INDEX IF NOT EXISTS idx_contacts_lastname ON contacts(lastname);
CREATE INDEX IF NOT EXISTS idx_contacts_domain ON contacts(hs_email_domain);
CREATE INDEX IF NOT EXISTS idx_contacts_company ON contacts(company);
CREATE INDEX IF NOT EXISTS idx_formatting_safe_applied ON formatting_issues(safe_to_apply, applied);
CREATE INDEX IF NOT EXISTS idx_duplicate_groups_recommendation ON duplicate_groups(recommendation, reviewed);
CREATE INDEX IF NOT EXISTS idx_quality_issues_contact ON quality_issues(contact_id);
"""


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    # WAL mode: better durability/resilience if the process is killed mid-write
    # (readers never block on a writer, and a half-written transaction can't
    # corrupt the main db file) - relevant given this pipeline is expected to
    # run for a long time against 104k+ contacts and be interrupted/resumed.
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT OR IGNORE INTO checkpoint (id, after_cursor, total_fetched, extraction_complete) "
        "VALUES (1, NULL, 0, 0)"
    )
    conn.commit()
    return conn


# ---------------------------------------------------------------------------
# SINGLE SOURCE OF TRUTH for "what is pending / already-applied / manual
# review" across formatting_issues and duplicate_groups.
#
# report.py, apply_formatting.py, and apply_merges.py must ALL filter using
# these exact same predicates - defined once, here - so report counts and
# CSV row counts can never diverge again. (Root cause of the report/CSV
# mismatch found in audit: report.py used to count ALL safe_to_apply=1 rows
# regardless of `applied`, while the CSV export correctly excluded
# already-applied rows. Same class of bug existed for duplicate_groups vs
# `reviewed`.)
# ---------------------------------------------------------------------------

FORMATTING_PENDING_SAFE_WHERE = "safe_to_apply=1 AND applied=0"
FORMATTING_ALREADY_APPLIED_WHERE = "safe_to_apply=1 AND applied=1"
FORMATTING_MANUAL_REVIEW_WHERE = "safe_to_apply=0"

MERGE_PENDING_WHERE = "recommendation='merge' AND reviewed=0"
MERGE_ALREADY_REVIEWED_WHERE = "recommendation='merge' AND reviewed=1"


def get_formatting_summary(conn):
    """The exact counts that formatting_review.csv will contain, plus the
    related buckets, all computed from the same predicates apply_formatting.py
    uses for its export query. report.py MUST use this instead of filtering
    an in-memory list, so the two can never disagree."""
    total = conn.execute("SELECT COUNT(*) AS n FROM formatting_issues").fetchone()["n"]
    pending_safe = conn.execute(
        f"SELECT COUNT(*) AS n FROM formatting_issues WHERE {FORMATTING_PENDING_SAFE_WHERE}"
    ).fetchone()["n"]
    already_applied = conn.execute(
        f"SELECT COUNT(*) AS n FROM formatting_issues WHERE {FORMATTING_ALREADY_APPLIED_WHERE}"
    ).fetchone()["n"]
    manual_review = conn.execute(
        f"SELECT COUNT(*) AS n FROM formatting_issues WHERE {FORMATTING_MANUAL_REVIEW_WHERE}"
    ).fetchone()["n"]
    return {
        "total": total,
        "pending_safe_auto_apply": pending_safe,   # == formatting_review.csv row count, always
        "already_applied": already_applied,
        "held_for_manual_review": manual_review,
    }


def get_merge_summary(conn):
    """Same pattern for duplicate_groups: pending merge_review.csv rows vs
    already-reviewed ones, from the same predicate apply_merges.py uses."""
    total = conn.execute("SELECT COUNT(*) AS n FROM duplicate_groups").fetchone()["n"]
    pending_merge = conn.execute(
        f"SELECT COUNT(*) AS n FROM duplicate_groups WHERE {MERGE_PENDING_WHERE}"
    ).fetchone()["n"]
    already_reviewed = conn.execute(
        f"SELECT COUNT(*) AS n FROM duplicate_groups WHERE {MERGE_ALREADY_REVIEWED_WHERE}"
    ).fetchone()["n"]
    manual_review = conn.execute(
        "SELECT COUNT(*) AS n FROM duplicate_groups WHERE recommendation='manual_review'"
    ).fetchone()["n"]
    return {
        "total": total,
        "pending_merge": pending_merge,   # == merge_review.csv row count, always
        "already_reviewed": already_reviewed,
        "manual_review": manual_review,
    }


def upsert_contact(conn, c):
    props = c.get("properties", {})
    conn.execute(
        """
        INSERT INTO contacts (id, firstname, lastname, email, work_email, phone, company,
                               hs_email_domain, hubspot_owner_id, createdate, lifecyclestage,
                               notes_last_updated, num_associated_deals, raw_json)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET
            firstname=excluded.firstname, lastname=excluded.lastname, email=excluded.email,
            work_email=excluded.work_email, phone=excluded.phone, company=excluded.company,
            hs_email_domain=excluded.hs_email_domain, hubspot_owner_id=excluded.hubspot_owner_id,
            createdate=excluded.createdate, lifecyclestage=excluded.lifecyclestage,
            notes_last_updated=excluded.notes_last_updated,
            num_associated_deals=excluded.num_associated_deals, raw_json=excluded.raw_json
        """,
        (
            c["id"], props.get("firstname"), props.get("lastname"), props.get("email"),
            props.get("work_email"), props.get("phone"), props.get("company"),
            props.get("hs_email_domain"), props.get("hubspot_owner_id"), props.get("createdate"),
            props.get("lifecyclestage"), props.get("notes_last_updated"),
            props.get("num_associated_deals"), json.dumps(props),
        ),
    )


def save_checkpoint(conn, after_cursor, total_fetched, complete=False):
    conn.execute(
        "UPDATE checkpoint SET after_cursor=?, total_fetched=?, extraction_complete=? WHERE id=1",
        (after_cursor, total_fetched, 1 if complete else 0),
    )
    conn.commit()


def load_checkpoint(conn):
    row = conn.execute("SELECT * FROM checkpoint WHERE id=1").fetchone()
    return dict(row) if row else {"after_cursor": None, "total_fetched": 0, "extraction_complete": 0}
