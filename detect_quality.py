"""
Phase 4: Additional data-quality validations (the report's "Fase 3") over the
complete local dataset.
"""
import re
from datetime import datetime, timedelta, timezone
from collections import defaultdict
from rapidfuzz import fuzz
from db import get_conn
from logging_setup import get_logger

log = get_logger("detect_quality")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
STALE_YEARS = 2
FUZZY_COMPANY_THRESHOLD = 92


def run():
    conn = get_conn()
    conn.execute("DELETE FROM quality_issues")
    conn.commit()

    rows = conn.execute("SELECT * FROM contacts").fetchall()
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=365 * STALE_YEARS)

    counters = defaultdict(int)

    for r in rows:
        cid = r["id"]

        if not r["email"] or not r["email"].strip():
            conn.execute("INSERT INTO quality_issues (contact_id, issue_type, details) VALUES (?,?,?)",
                         (cid, "no_email", ""))
            counters["no_email"] += 1
        elif not EMAIL_RE.match(r["email"].strip()):
            conn.execute("INSERT INTO quality_issues (contact_id, issue_type, details) VALUES (?,?,?)",
                         (cid, "invalid_email_format", r["email"]))
            counters["invalid_email_format"] += 1

        if not r["firstname"] or not r["firstname"].strip():
            conn.execute("INSERT INTO quality_issues (contact_id, issue_type, details) VALUES (?,?,?)",
                         (cid, "no_firstname", ""))
            counters["no_firstname"] += 1

        if not r["lastname"] or not r["lastname"].strip():
            conn.execute("INSERT INTO quality_issues (contact_id, issue_type, details) VALUES (?,?,?)",
                         (cid, "no_lastname", ""))
            counters["no_lastname"] += 1

        if r["phone"]:
            p = r["phone"].strip()
            digits = re.sub(r"\D", "", p)
            # Flag phones that are clearly placeholders/garbage, not just
            # differently-formatted valid numbers (formatting alone isn't an error)
            if p.lower() in ("n/a", "na", "none", "-", "0", "1231234") or len(digits) < 7:
                conn.execute("INSERT INTO quality_issues (contact_id, issue_type, details) VALUES (?,?,?)",
                             (cid, "invalid_or_placeholder_phone", p))
                counters["invalid_or_placeholder_phone"] += 1

        if not r["hubspot_owner_id"] or not r["hubspot_owner_id"].strip():
            conn.execute("INSERT INTO quality_issues (contact_id, issue_type, details) VALUES (?,?,?)",
                         (cid, "no_owner", ""))
            counters["no_owner"] += 1

        if r["notes_last_updated"]:
            try:
                last = datetime.fromisoformat(r["notes_last_updated"].replace("Z", "+00:00"))
                if last < cutoff:
                    conn.execute("INSERT INTO quality_issues (contact_id, issue_type, details) VALUES (?,?,?)",
                                 (cid, "stale_no_recent_activity", r["notes_last_updated"]))
                    counters["stale_no_recent_activity"] += 1
            except ValueError:
                pass
        else:
            conn.execute("INSERT INTO quality_issues (contact_id, issue_type, details) VALUES (?,?,?)",
                         (cid, "never_had_activity", ""))
            counters["never_had_activity"] += 1

        # Incomplete = missing 3 or more of the key fields
        key_fields = [r["firstname"], r["lastname"], r["email"], r["phone"],
                      r["company"], r["hubspot_owner_id"]]
        missing = sum(1 for f in key_fields if not f or not str(f).strip())
        if missing >= 3:
            conn.execute("INSERT INTO quality_issues (contact_id, issue_type, details) VALUES (?,?,?)",
                         (cid, "incomplete_contact", f"{missing} of 6 key fields missing"))
            counters["incomplete_contact"] += 1

    conn.commit()

    # Duplicate / near-duplicate company names (free-text variants like
    # "Acme Inc" vs "Acme, Inc." vs "ACME INC")
    company_rows = conn.execute(
        "SELECT DISTINCT company FROM contacts WHERE company IS NOT NULL AND TRIM(company) != ''"
    ).fetchall()
    companies = [c["company"] for c in company_rows]
    seen = set()
    dup_company_groups = 0
    for i, a in enumerate(companies):
        if a in seen:
            continue
        group = [a]
        for b in companies[i + 1:]:
            if b in seen:
                continue
            norm_a = re.sub(r"[^a-z0-9]", "", a.lower())
            norm_b = re.sub(r"[^a-z0-9]", "", b.lower())
            if norm_a == norm_b or fuzz.ratio(a.lower(), b.lower()) >= FUZZY_COMPANY_THRESHOLD:
                group.append(b)
                seen.add(b)
        if len(group) > 1:
            dup_company_groups += 1
            conn.execute(
                "INSERT INTO quality_issues (contact_id, issue_type, details) VALUES (?,?,?)",
                ("N/A", "duplicate_company_name_variant", " | ".join(group)),
            )
        seen.add(a)
    conn.commit()

    log.info("Quality validation complete over 100% of local dataset:")
    for k, v in sorted(counters.items()):
        log.info(f"  {k}: {v}")
    log.info(f"  duplicate_company_name_variants: {dup_company_groups} groups")

    conn.close()


if __name__ == "__main__":
    run()
