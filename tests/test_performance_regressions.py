"""
Performance regression tests for the two O(n^2)/hang bugs found during the
production audit:

  BUG #2: detect_duplicates.already_grouped() re-scanned and JSON-parsed the
  ENTIRE duplicate_groups table on every pair comparison inside nested loops.
  Confirmed by stress test: 13.82s for 300 contacts in one cluster, and a
  full hang (>60s) at 1,500 - both would be catastrophic at real portal scale
  (a single large institution sharing one company/domain is completely
  plausible in a 104k-contact portal).

  BUG #3: detect_quality's company-name fuzzy matching was an unbounded
  O(n^2) comparison across every distinct company string. Confirmed scaling
  quadratically (0.99s @ 8k distinct companies, 5.61s @ 20k) - extrapolates
  to 90-140s+ at a realistic 80k-100k distinct company count.

  These tests use generous but real time bounds (not just "does it return"),
  so if either bug regresses, the test suite fails loudly instead of the
  pipeline silently getting slow or hanging in production.

Run with:
    python -m unittest tests.test_performance_regressions -v
"""
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db  # noqa: E402


class DuplicateDetectionPerformanceTestCase(unittest.TestCase):
    """Guards against BUG #2 regressing (the already_grouped() full-table scan)."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="hs_dq_perf_")
        self._orig_cwd = os.getcwd()
        os.chdir(self.tmpdir)
        self._orig_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.tmpdir, "hubspot_dq_test.db")

        import importlib
        global detect_duplicates
        import detect_duplicates as _dd
        detect_duplicates = importlib.reload(_dd)

    def tearDown(self):
        os.chdir(self._orig_cwd)
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        db.DB_PATH = self._orig_db_path

    def test_large_shared_cluster_completes_quickly(self):
        """1,500 contacts sharing one company+domain cluster (this exact
        scale HUNG - exceeded 60s - before the fix). Must now complete in
        well under 10s."""
        conn = db.get_conn()
        conn.execute("DELETE FROM contacts")
        N = 1500
        for i in range(N):
            conn.execute(
                "INSERT INTO contacts (id, firstname, lastname, hs_email_domain, company) "
                "VALUES (?,?,?,?,?)",
                (str(i), f"Person{i % 50}", f"Lastname{i % 50}", "biguniversity.edu", "Big University"),
            )
        conn.commit()
        conn.close()

        t0 = time.time()
        detect_duplicates.run()
        elapsed = time.time() - t0

        self.assertLess(
            elapsed, 10.0,
            f"Duplicate detection took {elapsed:.1f}s for a 1,500-contact single "
            f"cluster - this exact scale hung (>60s) before the already_grouped() "
            f"fix. Regression suspected."
        )


class CompanyFuzzyMatchPerformanceTestCase(unittest.TestCase):
    """Guards against BUG #3 regressing (unbounded company-name fuzzy matching)."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="hs_dq_perf_company_")
        self._orig_cwd = os.getcwd()
        os.chdir(self.tmpdir)
        self._orig_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.tmpdir, "hubspot_dq_test.db")

        import importlib
        global detect_quality
        import detect_quality as _dq
        detect_quality = importlib.reload(_dq)

    def tearDown(self):
        os.chdir(self._orig_cwd)
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        db.DB_PATH = self._orig_db_path

    def test_adversarial_same_prefix_companies_completes_quickly(self):
        """20,000 distinct companies all sharing the same normalized prefix -
        the worst case for prefix-based blocking. Must still complete
        quickly via the per-block safety cap, not silently fall back to
        O(n^2)."""
        conn = db.get_conn()
        conn.execute("DELETE FROM contacts")
        N = 20000
        for i in range(N):
            conn.execute(
                "INSERT INTO contacts (id, firstname, lastname, company) VALUES (?,?,?,?)",
                (str(i), f"F{i}", f"L{i}", f"Company Name {i} LLC"),
            )
        conn.commit()
        conn.close()

        t0 = time.time()
        detect_quality.run()
        elapsed = time.time() - t0

        self.assertLess(
            elapsed, 15.0,
            f"Quality validation took {elapsed:.1f}s for 20,000 adversarial "
            f"same-prefix companies - should be capped well under this via the "
            f"per-block size safety cap. Regression suspected."
        )

    def test_real_near_duplicates_still_detected(self):
        """Correctness check: the blocking fix must not lose real near-duplicate
        detections (exact-normalized AND fuzzy-typo cases)."""
        conn = db.get_conn()
        conn.execute("DELETE FROM contacts")
        conn.execute("DELETE FROM quality_issues")
        variants = [
            ("1", "Acme Inc"), ("2", "ACME, INC."), ("3", "acme inc"),
            ("4", "Springfield University"), ("5", "Springfield Univeristy"),
            ("6", "Totally Different Company"),
        ]
        for cid, company in variants:
            conn.execute("INSERT INTO contacts (id, firstname, lastname, company) VALUES (?,?,?,?)",
                         (cid, f"F{cid}", f"L{cid}", company))
        conn.commit()
        conn.close()

        detect_quality.run()

        conn = db.get_conn()
        rows = conn.execute(
            "SELECT details FROM quality_issues WHERE issue_type='duplicate_company_name_variant'"
        ).fetchall()
        conn.close()
        details = [r["details"] for r in rows]
        self.assertEqual(len(details), 2, f"Expected 2 duplicate-company groups, got: {details}")
        self.assertTrue(any("Acme" in d for d in details))
        self.assertTrue(any("Springfield" in d for d in details))
        self.assertFalse(any("Totally Different" in d for d in details))


if __name__ == "__main__":
    unittest.main(verbosity=2)
