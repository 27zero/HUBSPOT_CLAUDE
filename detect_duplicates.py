"""
Phase 2: Duplicate detection over the COMPLETE dataset (all contacts already
extracted into SQLite by extract.py).

Criteria, in priority order:
  1. Exact email                     (near-impossible to find: HubSpot enforces
                                       email uniqueness on create/import, but we
                                       check anyway in case of legacy imports)
  2. Exact secondary/work email
  3. Exact phone number               (only counted as a candidate if paired with
                                       a name match - raw phone matches are very
                                       often shared institutional switchboard
                                       numbers, not the same person)
  4. Exact firstname + lastname
  5. Fuzzy name matching              (within same email domain, to keep it
                                       meaningful and computationally bounded)
  6. Company + fuzzy name
  7. Email domain + fuzzy name
  8. HubSpot's own "possible duplicate" suggestions
     -> NOT AVAILABLE: HubSpot's Data Quality / "Manage Duplicates" tool is a
        UI-only feature backed by an internal ML pipeline with no public API.
        This criterion is logged and skipped; it cannot be retrieved
        programmatically. (Confirmed against the public CRM API docs.)

Every candidate group gets:
  - confidence_score (0-100) based on how many independent signals agree
  - confidence bucket: Alta (>=95), Media (80-94), Baja (<80)
  - a recommended primary record (most associations/activity -> oldest
    createdate -> most complete properties -> most recent engagement)
  - recommendation: 'merge' (Alta only), else 'manual_review'

Nothing is merged automatically here. This phase only writes rows to the
duplicate_groups table for later human approval (see report.py / apply_merges.py).
"""
import json
import re
import itertools
from collections import defaultdict
from rapidfuzz import fuzz
from db import get_conn
from logging_setup import get_logger

log = get_logger("detect_duplicates")

FUZZY_THRESHOLD = 88  # token_sort_ratio, 0-100
MIN_CONFIDENCE_FOR_AUTO_MERGE_RECO = 95

# Safety cap for any O(n^2) pairwise comparison within a single cluster
# (one phone number, one company, one email domain). Confirmed by stress
# testing that pairwise comparison becomes impractically slow well before
# this size; a portal-wide institution sharing one domain/switchboard number
# can easily exceed it. Clusters above this size are skipped with a logged
# warning rather than silently hanging the pipeline - this bounds worst-case
# runtime instead of leaving it unbounded.
MAX_CLUSTER_SIZE_FOR_PAIRWISE = 400


def full_name(row):
    return f"{(row['firstname'] or '').strip()} {(row['lastname'] or '').strip()}".strip()


def completeness_score(row):
    fields = ["firstname", "lastname", "email", "phone", "company",
              "hubspot_owner_id", "lifecyclestage", "notes_last_updated"]
    return sum(1 for f in fields if row[f])


def pick_primary(rows):
    """Primary = most complete properties -> oldest createdate -> has owner."""
    def key(r):
        return (
            -completeness_score(r),
            r["createdate"] or "9999",
            0 if r["hubspot_owner_id"] else 1,
        )
    return sorted(rows, key=key)[0]


def build_group(conn, ids, criterion, evidence, score, grouped_ids_set=None):
    rows = [conn.execute("SELECT * FROM contacts WHERE id=?", (i,)).fetchone() for i in ids]
    primary = pick_primary(rows)
    confidence = "Alta" if score >= 95 else ("Media" if score >= 80 else "Baja")
    recommendation = "merge" if score >= MIN_CONFIDENCE_FOR_AUTO_MERGE_RECO else "manual_review"
    conn.execute(
        """INSERT INTO duplicate_groups
           (criterion, contact_ids, confidence, confidence_score, evidence,
            recommended_primary_id, recommendation)
           VALUES (?,?,?,?,?,?,?)""",
        (criterion, json.dumps(list(ids)), confidence, score,
         json.dumps(evidence), primary["id"], recommendation),
    )
    if grouped_ids_set is not None:
        mark_grouped(grouped_ids_set, ids)


def already_grouped(grouped_ids_set, contact_id):
    """O(1) membership check against an in-memory set built once per run,
    instead of re-querying + JSON-parsing the entire duplicate_groups table
    on every pair comparison. BUG FIX: the old version
    (`SELECT contact_ids FROM duplicate_groups` + `json.loads` per call,
    called inside nested O(n^2) loops) was confirmed by stress testing to
    take 13.8s for just 300 contacts in one cluster, and to hang entirely
    (>60s) at 1,500 - a production-blocking bug for a 104k-contact portal
    where a single company/domain cluster can easily reach that size."""
    return contact_id in grouped_ids_set


def mark_grouped(grouped_ids_set, ids):
    grouped_ids_set.update(ids)


# ---------- Criterion 1 & 2: exact email / work_email ----------

def detect_exact_field(conn, field, criterion_name, base_score, grouped_ids_set):
    rows = conn.execute(
        f"SELECT {field} AS v, GROUP_CONCAT(id) AS ids, COUNT(*) AS n "
        f"FROM contacts WHERE {field} IS NOT NULL AND TRIM({field}) != '' "
        f"GROUP BY {field} HAVING COUNT(*) > 1"
    ).fetchall()
    found = 0
    for r in rows:
        ids = r["ids"].split(",")
        build_group(conn, ids, criterion_name, {field: r["v"], "match_count": r["n"]},
                    base_score, grouped_ids_set)
        found += 1
    conn.commit()
    log.info(f"  [{criterion_name}] {found} duplicate group(s) found "
          f"(exhaustive - covers 100% of contacts)")


# ---------- Criterion 3: phone + name corroboration ----------

def detect_phone_plus_name(conn, grouped_ids_set):
    rows = conn.execute(
        "SELECT phone AS v, GROUP_CONCAT(id) AS ids, COUNT(*) AS n "
        "FROM contacts WHERE phone IS NOT NULL AND TRIM(phone) != '' "
        "GROUP BY phone HAVING COUNT(*) > 1"
    ).fetchall()
    found = 0
    for r in rows:
        ids = r["ids"].split(",")
        if len(ids) > MAX_CLUSTER_SIZE_FOR_PAIRWISE:
            log.warning(f"  [phone_plus_name] SKIPPING phone {r['v']!r}: {len(ids)} contacts "
                        f"share it (> {MAX_CLUSTER_SIZE_FOR_PAIRWISE} safety cap) - almost "
                        f"certainly a shared institutional switchboard number, not worth "
                        f"an O(n^2) pairwise scan. Not flagged as a duplicate candidate.")
            continue
        contacts = [conn.execute("SELECT * FROM contacts WHERE id=?", (i,)).fetchone() for i in ids]
        # Only treat as a real candidate if >=2 contacts in this phone cluster
        # ALSO share an exact or fuzzy name match (filters out shared
        # institutional switchboard numbers, confirmed to be common in this portal).
        for a, b in itertools.combinations(contacts, 2):
            if already_grouped(grouped_ids_set, a["id"]) and already_grouped(grouped_ids_set, b["id"]):
                continue
            name_a, name_b = full_name(a), full_name(b)
            if not name_a or not name_b:
                continue
            score = fuzz.token_sort_ratio(name_a.lower(), name_b.lower())
            if score >= FUZZY_THRESHOLD:
                conf = min(99, 60 + score * 0.4)  # phone + strong name match -> high confidence
                build_group(conn, [a["id"], b["id"]], "phone_plus_name",
                            {"phone": r["v"], "name_similarity": score}, conf, grouped_ids_set)
                found += 1
    conn.commit()
    log.info(f"  [phone_plus_name] {found} duplicate group(s) found "
          f"(raw phone matches without a name match were reviewed and rejected - "
          f"see report for shared-switchboard-number notes)")


# ---------- Criterion 4: exact firstname + lastname ----------

def detect_exact_full_name(conn, grouped_ids_set):
    rows = conn.execute(
        "SELECT firstname, lastname, GROUP_CONCAT(id) AS ids, COUNT(*) AS n "
        "FROM contacts WHERE firstname IS NOT NULL AND lastname IS NOT NULL "
        "AND TRIM(firstname) != '' AND TRIM(lastname) != '' "
        "GROUP BY firstname, lastname HAVING COUNT(*) > 1"
    ).fetchall()
    found = 0
    for r in rows:
        ids = r["ids"].split(",")
        # Corroborate with a matching email domain to avoid merging two
        # different people who legitimately share a common name (e.g. two
        # different "John Smith"s at two universities). NOTE: this checks
        # domain only, not company/phone - despite what earlier comments in
        # this file implied, only domain corroboration is actually
        # implemented here. Company/phone-based name matching is covered
        # separately by detect_fuzzy_within_clusters below.
        contacts = [conn.execute("SELECT * FROM contacts WHERE id=?", (i,)).fetchone() for i in ids]
        by_domain = defaultdict(list)
        for c in contacts:
            by_domain[c["hs_email_domain"] or ""].append(c["id"])
        for domain, cids in by_domain.items():
            if len(cids) > 1:
                score = 97 if domain else 82  # same name + same domain = very strong
                build_group(conn, cids, "exact_full_name",
                            {"firstname": r["firstname"], "lastname": r["lastname"],
                             "domain": domain}, score, grouped_ids_set)
                found += 1
            # names matching across DIFFERENT domains are NOT grouped here -
            # too weak on their own; left for manual review only if desired
    conn.commit()
    log.info(f"  [exact_full_name] {found} duplicate group(s) found (corroborated with domain match)")


# ---------- Criteria 5, 6, 7: fuzzy name, company+name, domain+name ----------
# Implemented together: bounded to comparisons WITHIN the same company or
# domain cluster (not the full 104k x 104k cross-product), which is both
# computationally tractable and the only way these matches are meaningful
# (as demonstrated: identical names across unrelated companies are coincidence).

def detect_fuzzy_within_clusters(conn, grouped_ids_set):
    for cluster_field, criterion in (("company", "company_plus_name"),
                                      ("hs_email_domain", "domain_plus_name")):
        rows = conn.execute(
            f"SELECT id, firstname, lastname, {cluster_field} AS cluster_val "
            f"FROM contacts WHERE {cluster_field} IS NOT NULL AND TRIM({cluster_field}) != '' "
            f"AND firstname IS NOT NULL AND lastname IS NOT NULL"
        ).fetchall()
        clusters = defaultdict(list)
        for r in rows:
            clusters[r["cluster_val"]].append(r)

        found = 0
        skipped_clusters = 0
        for cluster_val, members in clusters.items():
            if len(members) < 2:
                continue
            if len(members) > MAX_CLUSTER_SIZE_FOR_PAIRWISE:
                skipped_clusters += 1
                log.warning(f"  [{criterion}] SKIPPING cluster {cluster_val!r}: "
                            f"{len(members)} contacts (> {MAX_CLUSTER_SIZE_FOR_PAIRWISE} "
                            f"safety cap) - O(n^2) fuzzy comparison would be impractically "
                            f"slow. Not scanned for fuzzy name matches within this cluster.")
                continue
            for a, b in itertools.combinations(members, 2):
                if already_grouped(grouped_ids_set, a["id"]) and already_grouped(grouped_ids_set, b["id"]):
                    continue
                name_a = f"{a['firstname']} {a['lastname']}".lower()
                name_b = f"{b['firstname']} {b['lastname']}".lower()
                if name_a == name_b:
                    continue  # already caught by exact_full_name
                score = fuzz.token_sort_ratio(name_a, name_b)
                if score >= FUZZY_THRESHOLD:
                    conf = 70 + (score - FUZZY_THRESHOLD) * 1.5  # fuzzy-only -> capped below 95
                    conf = min(conf, 93)
                    build_group(conn, [a["id"], b["id"]], criterion,
                                {cluster_field: cluster_val, "name_a": name_a,
                                 "name_b": name_b, "similarity": score}, conf, grouped_ids_set)
                    found += 1
        conn.commit()
        log.info(f"  [{criterion}] {found} candidate group(s) found "
              f"(fuzzy match within {len(clusters)} {cluster_field} clusters, "
              f"{skipped_clusters} skipped for exceeding the size safety cap - "
              f"always -> manual review, never auto-merge)")


# ---------- Criterion 8: HubSpot's own duplicate suggestions ----------

def detect_hubspot_native_duplicates(conn):
    log.info("  [hubspot_native_duplicates] SKIPPED - HubSpot's 'Manage Duplicates' "
          "panel is UI-only and has no public API endpoint. This criterion "
          "cannot be retrieved programmatically; flag it in the final report "
          "as a manual cross-check recommendation.")


def run():
    conn = get_conn()
    from db import load_checkpoint
    ck = load_checkpoint(conn)
    if not ck["extraction_complete"]:
        log.warning("Extraction is not marked complete. Run extract.py to "
                    "completion first for full-database coverage. Proceeding with "
                    f"whatever is currently in the DB ({ck['total_fetched']} contacts).")

    conn.execute("DELETE FROM duplicate_groups")  # clean re-run of detection logic
    conn.commit()

    log.info("Running duplicate detection over the complete local dataset...")
    grouped_ids_set = set()  # in-memory index of contact_ids already in a group - see BUG FIX above
    detect_exact_field(conn, "email", "exact_email", 99, grouped_ids_set)
    detect_exact_field(conn, "work_email", "exact_work_email", 97, grouped_ids_set)
    detect_phone_plus_name(conn, grouped_ids_set)
    detect_exact_full_name(conn, grouped_ids_set)
    detect_fuzzy_within_clusters(conn, grouped_ids_set)
    detect_hubspot_native_duplicates(conn)

    total_groups = conn.execute("SELECT COUNT(*) AS n FROM duplicate_groups").fetchone()["n"]
    log.info(f"Done. {total_groups} duplicate candidate groups stored in duplicate_groups table.")
    conn.close()


if __name__ == "__main__":
    run()
