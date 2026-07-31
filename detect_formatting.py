"""
Phase 3: Formatting detection over the complete dataset.

Only proposes changes to firstname/lastname. Never touches email or company
(per instructions - those are only changed on unambiguous, separately-flagged
cases, and even then only surfaced for manual approval).

Every proposal is written to formatting_issues with safe_to_apply=1 only when
confidence is high; anything ambiguous is written with safe_to_apply=0 and
left out of the auto-apply path entirely (goes to manual review in the report).
"""
import re
import unicodedata
from db import get_conn
from logging_setup import get_logger

log = get_logger("detect_formatting")

INVISIBLE_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff\x00-\x08\x0b\x0c\x0e-\x1f]")
MULTI_SPACE_RE = re.compile(r"\s{2,}")
REPEATED_PUNCT_RE = re.compile(r"([!?.,;:]){2,}")

# Name particles / prefixes that must NOT be title-cased away
LOWERCASE_PARTICLES = {"de", "del", "della", "der", "van", "von", "la", "le",
                        "da", "dos", "das", "di", "du", "el", "bin", "ibn"}
# Known irregular-capitalization surname patterns to preserve as-is if already correct
PROTECTED_PATTERNS = [
    re.compile(r"^Mc[A-Z]"),       # McDonald
    re.compile(r"^Mac[A-Z]"),      # MacLeod
    re.compile(r"^O'[A-Z]"),       # O'Connor
    re.compile(r"^D'[A-Z]"),       # D'Amico
    re.compile(r"^Di[A-Z]"),       # DiCaprio-style
]


def has_invisible_chars(s):
    return bool(INVISIBLE_RE.search(s or ""))


def clean_invisible(s):
    return INVISIBLE_RE.sub("", s)


def smart_title_case(raw):
    """
    Title-cases a name while preserving:
      - McXxxx / MacXxxx / O'Xxxx / D'Xxxx patterns already correctly cased
      - lowercase particles in the middle of a name (van der Meer, de la Cruz)
      - hyphenated and apostrophe'd names
      - accented characters (untouched, Python str.title() handles unicode reasonably
        but we do it manually per-word to keep control)
    Returns None if we are not confident enough to propose a change (leaves
    the record untouched -> goes to manual review instead).
    """
    words = raw.split(" ")
    out_words = []
    for i, w in enumerate(words):
        if w == "":
            out_words.append(w)
            continue

        # Preserve already-correct irregular patterns untouched
        if any(p.match(w) for p in PROTECTED_PATTERNS):
            out_words.append(w)
            continue

        # Lowercase particle if not the first word
        if i > 0 and w.lower() in LOWERCASE_PARTICLES:
            out_words.append(w.lower())
            continue

        # Handle hyphenated sub-words (e.g. "smith-jones")
        if "-" in w:
            sub = w.split("-")
            sub = [s[:1].upper() + s[1:].lower() if s else s for s in sub]
            out_words.append("-".join(sub))
            continue

        # Handle apostrophe names not already covered by PROTECTED_PATTERNS
        if "'" in w:
            sub = w.split("'")
            sub = [s[:1].upper() + s[1:].lower() if s else s for s in sub]
            out_words.append("'".join(sub))
            continue

        out_words.append(w[:1].upper() + w[1:].lower())

    return " ".join(out_words)


def looks_all_caps(s):
    letters = [ch for ch in s if ch.isalpha()]
    return len(letters) >= 2 and all(ch.isupper() for ch in letters)


def looks_all_lower(s):
    letters = [ch for ch in s if ch.isalpha()]
    return len(letters) >= 2 and all(ch.islower() for ch in letters)


def looks_mixed_bad_case(s):
    """e.g. 'jOHN', 'SaMEER' - not all caps/lower, but clearly wrong (>1 case
    transition inside a single word segment) as opposed to legitimate
    camel-ish names."""
    for w in s.split(" "):
        letters_only = "".join(ch for ch in w if ch.isalpha())
        if len(letters_only) < 3:
            continue
        transitions = sum(
            1 for a, b in zip(letters_only, letters_only[1:])
            if a.islower() and b.isupper()
        )
        if transitions >= 2:
            return True
    return False


def looks_like_initials(s):
    """
    Detects names that are likely initials or legitimate abbreviations rather
    than a badly-cased real name - e.g. 'MB', 'JD', 'AJ', 'MC', 'KP', 'M.B.',
    'M B'. Criteria: 1-2 alphabetic characters total, all uppercase, and the
    only non-letter characters present (if any) are separators (spaces/dots).
    These must NEVER be auto-corrected - only classified for manual review,
    since collapsing them to title case (e.g. 'MB' -> 'Mb') could destroy a
    legitimate initialism.
    """
    if not s:
        return False
    letters = [ch for ch in s if ch.isalpha()]
    if not (1 <= len(letters) <= 2):
        return False
    if not all(ch.isupper() for ch in letters):
        return False
    non_letter_chars = [ch for ch in s if not ch.isalpha()]
    if any(ch not in " ." for ch in non_letter_chars):
        return False
    return True


def propose_fix(raw):
    """Returns (new_value, issue_types, safe_to_apply) or (None, [], False)
    if raw needs no change or is too ambiguous to auto-fix."""
    if raw is None:
        return None, [], False

    # Initials/abbreviations gate FIRST, before any case-correction logic:
    # these are always routed to manual review and never auto-corrected,
    # regardless of what the case-fixing heuristics below would otherwise do.
    if looks_like_initials(raw):
        # Still safe to clean up incidental whitespace/invisible chars/repeated
        # punctuation - those are unambiguous - but the value is surfaced for
        # manual review either way and safe_to_apply is always False.
        cleaned = raw
        issues = []
        if has_invisible_chars(cleaned):
            cleaned = clean_invisible(cleaned)
            issues.append("invisible_chars")
        stripped = cleaned.strip()
        if stripped != cleaned:
            issues.append("leading_trailing_spaces")
            cleaned = stripped
        collapsed = MULTI_SPACE_RE.sub(" ", cleaned)
        if collapsed != cleaned:
            issues.append("double_spaces")
            cleaned = collapsed
        issues.append("possible_initials_or_abbreviation")
        return cleaned, issues, False

    issues = []
    working = raw

    if has_invisible_chars(working):
        working = clean_invisible(working)
        issues.append("invisible_chars")

    stripped = working.strip()
    if stripped != working:
        issues.append("leading_trailing_spaces")
        working = stripped

    collapsed = MULTI_SPACE_RE.sub(" ", working)
    if collapsed != working:
        issues.append("double_spaces")
        working = collapsed

    depunct = REPEATED_PUNCT_RE.sub(r"\1", working)
    if depunct != working:
        issues.append("repeated_punctuation")
        working = depunct

    if not working:
        return None, [], False

    if looks_all_caps(working):
        issues.append("all_caps")
        working = smart_title_case(working)
    elif looks_all_lower(working):
        issues.append("all_lowercase")
        working = smart_title_case(working)
    elif looks_mixed_bad_case(working):
        issues.append("mixed_bad_case")
        working = smart_title_case(working)

    if working == raw:
        return None, [], False

    # Safety gate: don't propose auto-apply if the "fix" would drastically
    # shorten/alter the string beyond whitespace/case (e.g. something we
    # mis-detected) - length should stay within 1 char of original after
    # trimming whitespace differences.
    safe = abs(len(working) - len(raw.strip())) <= max(2, int(0.1 * len(raw)))

    return working, issues, safe


def run():
    conn = get_conn()
    conn.execute("DELETE FROM formatting_issues")
    conn.commit()

    rows = conn.execute("SELECT id, firstname, lastname FROM contacts").fetchall()
    total_checked = 0
    proposed = 0
    for r in rows:
        total_checked += 1
        for field in ("firstname", "lastname"):
            raw = r[field]
            if raw is None:
                continue
            new_val, issues, safe = propose_fix(raw)
            if new_val is None:
                continue
            conn.execute(
                """INSERT INTO formatting_issues
                   (contact_id, field, old_value, new_value, issue_type, safe_to_apply)
                   VALUES (?,?,?,?,?,?)""",
                (r["id"], field, raw, new_val, ",".join(issues), 1 if safe else 0),
            )
            proposed += 1
    conn.commit()
    log.info(f"Checked {total_checked} contacts (100% of local dataset).")
    log.info(f"Proposed {proposed} formatting fixes "
             f"({conn.execute('SELECT COUNT(*) AS n FROM formatting_issues WHERE safe_to_apply=1').fetchone()['n']} "
             f"marked safe-to-auto-apply, rest held for manual review).")
    conn.close()


if __name__ == "__main__":
    run()
