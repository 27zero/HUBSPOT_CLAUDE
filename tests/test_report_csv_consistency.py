"""
Regression tests for BUG #1: report.py used to count ALL rows with
safe_to_apply=1 regardless of the `applied` flag, while the CSV export
correctly excluded already-applied rows (safe_to_apply=1 AND applied=0).
Same class of bug existed for duplicate_groups (recommendation='merge' vs
`reviewed`).

Run with:
    python -m unittest tests.test_report_csv_consistency -v
"""
import csv
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db  # noqa: E402


def count_csv_rows(path):
    with open(path, newline="") as f:
        rows = list(csv.reader(f))
    return max(len(rows) - 1, 0)


class FormattingConsistencyTestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="hs_dq_test_")
        self._orig_cwd = os.getcwd()
        os.chdir(self.tmpdir)
        self._orig_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.tmpdir, "hubspot_dq_test.db")

        import importlib
        global report, apply_formatting, apply_merges
        import report as _report
        import apply_formatting as _apply_formatting
        import apply_merges as _apply_merges
        report = importlib.reload(_report)
        apply_formatting = importlib.reload(_apply_formatting)
        apply_merges = importlib.reload(_apply_merges)

        conn = db.get_conn()
        conn.execute("DELETE FROM contacts")
        conn.execute("DELETE FROM formatting_issues")
        conn.execute("DELETE FROM duplicate_groups")
        conn.execute("DELETE FROM quality_issues")
        conn.commit()
        conn.close()

    def tearDown(self):
        os.chdir(self._orig_cwd)
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        db.DB_PATH = self._orig_db_path

    def _insert_contact(self, conn, cid):
        conn.execute("INSERT INTO contacts (id, firstname, lastname) VALUES (?,?,?)",
                     (cid, "Test", "Contact"))

    def _insert_formatting_issue(self, conn, cid, safe_to_apply=1, applied=0,
                                  field="firstname", old="juan", new="Juan"):
        conn.execute(
            """INSERT INTO formatting_issues
               (contact_id, field, old_value, new_value, issue_type, safe_to_apply, applied)
               VALUES (?,?,?,?,?,?,?)""",
            (cid, field, old, new, "all_lowercase", safe_to_apply, applied),
        )

    def _assert_consistent(self):
        rep = report.run()
        apply_formatting.export_review_csv()
        csv_rows = count_csv_rows("formatting_review.csv")
        report_count = rep["formatting"]["auto_applicable_safe_fixes"]
        self.assertEqual(
            report_count, csv_rows,
            f"INCONSISTENCY: report says {report_count}, CSV has {csv_rows} rows."
        )
        return rep, csv_rows

    def test_zero_formatting_issues(self):
        conn = db.get_conn()
        self._insert_contact(conn, "1")
        conn.commit()
        conn.close()
        rep, csv_rows = self._assert_consistent()
        self.assertEqual(csv_rows, 0)

    def test_one_formatting_issue(self):
        conn = db.get_conn()
        self._insert_contact(conn, "1")
        self._insert_formatting_issue(conn, "1", safe_to_apply=1, applied=0)
        conn.commit()
        conn.close()
        rep, csv_rows = self._assert_consistent()
        self.assertEqual(csv_rows, 1)

    def test_multiple_formatting_issues_mixed(self):
        conn = db.get_conn()
        for i in range(1, 6):
            self._insert_contact(conn, str(i))
            self._insert_formatting_issue(conn, str(i), safe_to_apply=1 if i <= 3 else 0)
        conn.commit()
        conn.close()
        rep, csv_rows = self._assert_consistent()
        self.assertEqual(csv_rows, 3)

    def test_manual_review_only(self):
        conn = db.get_conn()
        for i in range(1, 4):
            self._insert_contact(conn, str(i))
            self._insert_formatting_issue(conn, str(i), safe_to_apply=0)
        conn.commit()
        conn.close()
        rep, csv_rows = self._assert_consistent()
        self.assertEqual(csv_rows, 0)
        self.assertEqual(rep["formatting"]["held_for_manual_review"], 3)

    def test_safe_but_already_applied(self):
        """THE EXACT REGRESSION CASE for BUG #1."""
        conn = db.get_conn()
        self._insert_contact(conn, "1")
        self._insert_formatting_issue(conn, "1", safe_to_apply=1, applied=1)
        conn.commit()
        conn.close()
        rep, csv_rows = self._assert_consistent()
        self.assertEqual(csv_rows, 0)
        self.assertEqual(rep["formatting"]["auto_applicable_safe_fixes"], 0)
        self.assertEqual(rep["formatting"]["already_applied"], 1)
        self.assertEqual(rep["formatting"]["total_issues_found"], 1)  # never lost


class MergeConsistencyTestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="hs_dq_test_merge_")
        self._orig_cwd = os.getcwd()
        os.chdir(self.tmpdir)
        self._orig_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.tmpdir, "hubspot_dq_test.db")

        import importlib
        global report, apply_merges
        import report as _report
        import apply_merges as _apply_merges
        report = importlib.reload(_report)
        apply_merges = importlib.reload(_apply_merges)

        conn = db.get_conn()
        conn.execute("DELETE FROM contacts")
        conn.execute("DELETE FROM duplicate_groups")
        conn.commit()
        conn.close()

    def tearDown(self):
        os.chdir(self._orig_cwd)
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        db.DB_PATH = self._orig_db_path

    def test_already_reviewed_merge_excluded_from_both(self):
        conn = db.get_conn()
        conn.execute("INSERT INTO contacts (id, firstname, lastname) VALUES ('1','A','B')")
        conn.execute("INSERT INTO contacts (id, firstname, lastname) VALUES ('2','A','B')")
        conn.execute(
            """INSERT INTO duplicate_groups
               (criterion, contact_ids, confidence, confidence_score, evidence,
                recommended_primary_id, recommendation, reviewed)
               VALUES (?,?,?,?,?,?,?,?)""",
            ("exact_email", json.dumps(["1", "2"]), "Alta", 99.0, "{}", "1", "merge", 1),
        )
        conn.commit()
        conn.close()

        rep = report.run()
        apply_merges.export_review_csv()
        csv_rows = count_csv_rows("merge_review.csv")

        self.assertEqual(rep["duplicates"]["recommended_for_merge_alta_confidence"], 0)
        self.assertEqual(rep["duplicates"]["already_merged_or_reviewed"], 1)
        self.assertEqual(csv_rows, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
