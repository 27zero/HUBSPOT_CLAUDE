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
"""


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT OR IGNORE INTO checkpoint (id, after_cursor, total_fetched, extraction_complete) "
        "VALUES (1, NULL, 0, 0)"
    )
    conn.commit()
    return conn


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
