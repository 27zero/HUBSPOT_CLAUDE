"""
Regression tests for:
  BUG #6: check_setup.py crashed with NameError if the portal returned 0
  contacts (the `sample` variable was only defined in the non-empty branch,
  but referenced unconditionally afterward).

  BUG #7/#8: apply_formatting.py / apply_merges.py used to commit only ONCE
  after the entire batch loop, with no error handling around the actual
  HubSpot write call. A failure partway through a batch would crash the
  whole run AND lose track (uncommitted) of everything that had already
  succeeded - a resumability/durability bug given the pipeline is built
  around "safe to interrupt and resume".

Run with:
    python -m unittest tests.test_error_handling -v
"""
import csv
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db  # noqa: E402


class CheckSetupEmptyPortalTestCase(unittest.TestCase):
    """BUG #6 regression: check_setup.main() must not crash on an empty portal."""

    def test_empty_portal_does_not_crash(self):
        import check_setup

        fake_client = mock.MagicMock()
        fake_client.list_contacts_page.return_value = {"results": []}

        with mock.patch("check_setup.HubSpotClient", return_value=fake_client):
            try:
                check_setup.main()
            except NameError as e:
                self.fail(f"check_setup.main() crashed with NameError on an "
                          f"empty portal (BUG #6 regression): {e}")


class ApplyFormattingDurabilityTestCase(unittest.TestCase):
    """BUG #7 regression: a failure partway through a batch must not lose
    track of fixes that were already successfully written to HubSpot."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="hs_dq_apply_test_")
        self._orig_cwd = os.getcwd()
        os.chdir(self.tmpdir)
        self._orig_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.tmpdir, "hubspot_dq_test.db")

        import importlib
        global apply_formatting
        import apply_formatting as _af
        apply_formatting = importlib.reload(_af)

        conn = db.get_conn()
        conn.execute("DELETE FROM contacts")
        conn.execute("DELETE FROM formatting_issues")
        for i in range(1, 4):
            conn.execute("INSERT INTO contacts (id, firstname, lastname) VALUES (?,?,?)",
                         (str(i), "test", "contact"))
            conn.execute(
                """INSERT INTO formatting_issues
                   (contact_id, field, old_value, new_value, issue_type, safe_to_apply, applied)
                   VALUES (?,?,?,?,?,1,0)""",
                (str(i), "firstname", "test", "Test", "all_lowercase"),
            )
        conn.commit()
        conn.close()

        with open("approved.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["issue_id", "contact_id", "field", "old_value", "new_value", "issue_type"])
            for i in (1, 2, 3):
                w.writerow([i, str(i), "firstname", "test", "Test", "all_lowercase"])

    def tearDown(self):
        os.chdir(self._orig_cwd)
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        db.DB_PATH = self._orig_db_path

    def test_partial_failure_persists_successful_writes(self):
        """Simulate issue 1 succeeding, issue 2 failing, issue 3 succeeding.
        After the crash-inducing failure, issue 1's applied=1 MUST already be
        committed - a re-run must not re-apply it."""
        call_count = {"n": 0}

        def fake_update_contact(contact_id, properties):
            call_count["n"] += 1
            if contact_id == "2":
                raise RuntimeError("simulated transient API failure")
            return {}

        fake_client = mock.MagicMock()
        fake_client.update_contact.side_effect = fake_update_contact

        with mock.patch("apply_formatting.HubSpotClient", return_value=fake_client):
            apply_formatting.apply("approved.csv", confirm=True)

        conn = db.get_conn()
        row1 = conn.execute("SELECT applied FROM formatting_issues WHERE issue_id=1").fetchone()
        row2 = conn.execute("SELECT applied FROM formatting_issues WHERE issue_id=2").fetchone()
        row3 = conn.execute("SELECT applied FROM formatting_issues WHERE issue_id=3").fetchone()
        conn.close()

        self.assertEqual(row1["applied"], 1,
                          "Issue 1 succeeded but was not durably marked applied=1 "
                          "(BUG #7 regression: commit only happens at the end of "
                          "the batch, so this would be lost on any later failure).")
        self.assertEqual(row2["applied"], 0,
                          "Issue 2's simulated failure should leave it pending, not applied.")
        self.assertEqual(row3["applied"], 1,
                          "Issue 3 (after the failure) should still succeed independently.")

    def test_rerun_after_partial_failure_does_not_reapply(self):
        """A second run, after fixing whatever caused issue 2 to fail, must
        only touch issue 2 - not re-call update_contact for 1 or 3."""
        def fake_update_contact_first_run(contact_id, properties):
            if contact_id == "2":
                raise RuntimeError("simulated transient API failure")
            return {}

        fake_client = mock.MagicMock()
        fake_client.update_contact.side_effect = fake_update_contact_first_run
        with mock.patch("apply_formatting.HubSpotClient", return_value=fake_client):
            apply_formatting.apply("approved.csv", confirm=True)

        calls = []

        def fake_update_contact_second_run(contact_id, properties):
            calls.append(contact_id)
            return {}

        fake_client2 = mock.MagicMock()
        fake_client2.update_contact.side_effect = fake_update_contact_second_run
        with mock.patch("apply_formatting.HubSpotClient", return_value=fake_client2):
            apply_formatting.apply("approved.csv", confirm=True)

        self.assertEqual(calls, ["2"],
                          f"Re-run after a partial failure should only retry the "
                          f"contact that actually failed, got: {calls}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
