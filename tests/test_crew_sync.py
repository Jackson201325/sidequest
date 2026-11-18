"""Step 5 of specs/state-sync.md: the crew sees rework, restarts at implement and reports the shared view."""
import importlib.util
import json
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sidequest import crew, hidden, reconcile, runs
from sidequest.snapshots import SnapshotStore

DATA = "/opt/sidequest/bin/sidequest-data"
CAUSE = "Jira: QA Failed · worker at qa-review"
AT = "2026-11-18T10:00:00+00:00"


def load_cli():
    spec = importlib.util.spec_from_file_location("crew_cli_sync", ROOT / "bin/sidequest-crew.py")
    cli = importlib.util.module_from_spec(spec)
    with unittest.mock.patch.object(sys, "argv", ["sidequest-crew.py"]):
        spec.loader.exec_module(cli)
    return cli


def record(step="qa-review", state="ready", note="QA passed"):
    return {"key": "APP-1", "step": step, "state": state, "note": note, "updated": AT}


class ReworkRestartTests(unittest.TestCase):
    def test_rework_starts_at_implement(self):
        self.assertEqual(crew.first_step(record(), True, CAUSE), "implement")
        self.assertEqual(crew.first_step(record(), True), "qa-review")

    def test_the_rework_prompt_names_the_cause_and_reads_the_feedback_first(self):
        prompt = crew.worker_prompt("APP-1", record(), DATA, True, CAUSE)
        self.assertIn(CAUSE, prompt)
        self.assertIn("Continue from implement", prompt)
        self.assertNotIn("Continue from qa-review", prompt)
        self.assertIn("sidequest-feedback", prompt)
        self.assertIn(f"`{DATA} run APP-1 ran implement`", prompt)
        self.assertIn("do not skip implement", prompt)

    def test_dispatch_restarts_rework_at_implement_even_when_jira_would_skip(self):
        with tempfile.TemporaryDirectory() as folder:
            tickets = Path(folder)
            runs.update(tickets / "APP-1" / "run.json", "APP-1", "qa-review", "ready", "QA passed", AT)
            prompts = []
            lines, skipped = crew.dispatch(
                ["APP-1"], lambda key: {"state": "worktree", "path": "/w/app-1"}, tickets,
                lambda key, path, prompt: prompts.append(prompt), DATA, AT,
                waiting=lambda key: "Jira status is In Code Review; it is with someone else",
                rework=lambda key, rec: CAUSE)
            self.assertFalse(skipped)
            self.assertEqual(lines, [f"APP-1: worker started at implement (rework: {CAUSE})"])
            self.assertEqual(runs.read(tickets / "APP-1" / "run.json")["step"], "implement")
            self.assertIn(CAUSE, prompts[0])

    def test_a_busy_worker_is_not_restarted_for_rework(self):
        with tempfile.TemporaryDirectory() as folder:
            tickets = Path(folder)
            runs.update(tickets / "APP-1" / "run.json", "APP-1", "qa-review", "working", "", AT)
            lines, skipped = crew.dispatch(
                ["APP-1"], lambda key: {"state": "worktree", "path": "/w/app-1"}, tickets,
                lambda *a: self.fail("started a second worker"), DATA, AT, rework=lambda key, rec: CAUSE)
            self.assertTrue(skipped)
            self.assertIn("already working", lines[0])


class FactsTests(unittest.TestCase):
    def test_jira_json_and_snapshot_prs_become_the_shared_view(self):
        ticket = reconcile.from_jira({"status": "In Code Review", "assignee": "Me", "assignee_ok": True},
                                     [{"number": 4, "review_decision": "CHANGES_REQUESTED", "unresolved_count": 1}])
        self.assertEqual(ticket.court, "me")
        shown = reconcile.view(ticket, record("challenge", "ready"))
        self.assertEqual(shown.conflict, "PR: changes requested · worker at challenge")

    def test_an_unreadable_ticket_has_no_facts(self):
        self.assertIsNone(reconcile.from_jira(None, []))


class CrewCliTests(unittest.TestCase):
    def setUp(self):
        self.cli = load_cli()
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.snapshots = Path(self.folder.name) / "snapshots"

    def test_snapshot_prs_are_read_from_the_last_published_snapshot(self):
        SnapshotStore(self.snapshots).publish({"prs": {"generated_at": AT, "open_prs": [
            {"number": 4, "title": "APP-1 Copy", "branch": "feature/APP-1", "mergeable": "CONFLICTING"},
            {"number": 5, "title": "APP-2 Other", "branch": "feature/APP-2"}]}})
        with unittest.mock.patch.object(self.cli, "SNAPSHOTS", self.snapshots):
            prs = self.cli.snapshot_prs(["APP-1"])
        self.assertEqual([p["number"] for p in prs["APP-1"]], [4])

    def test_a_missing_snapshot_gives_no_prs(self):
        with unittest.mock.patch.object(self.cli, "SNAPSHOTS", self.snapshots / "none"):
            self.assertEqual(self.cli.snapshot_prs(["APP-1"]), {})

    def test_status_lines_and_json_show_the_shared_view(self):
        records = [record()]
        tickets = {"APP-1": {"status": "QA Failed", "assignee": "Me", "assignee_ok": True}}
        lines = self.cli.status_lines(records, None, tickets, {})
        self.assertIn("[Jira: QA Failed]", lines[0])
        self.assertIn("shown: implement · rework", lines[0])
        self.assertIn("⚠ " + CAUSE, lines[0])
        data = json.loads(self.cli.status_json(records, tickets, {}))["workers"]
        self.assertEqual(data[0]["record"]["step"], "qa-review")
        self.assertEqual(data[0]["view"], {
            "step": "implement", "state": "waiting", "label": "rework", "needs_person": True,
            "conflict": CAUSE, "rework": True, "jira_status": "QA Failed", "court": "me"})

    def test_status_without_jira_keeps_the_raw_record(self):
        lines = self.cli.status_lines([record()], None, {}, {})
        self.assertNotIn("shown:", lines[0])
        data = json.loads(self.cli.status_json([record()], {}, {}))["workers"]
        self.assertIsNone(data[0]["view"])


class HiddenTests(unittest.TestCase):
    """Tickets hidden in the dashboard (Space h) stay out of the manager's context."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.db = Path(self.folder.name) / "tickets.sqlite3"

    def hide(self, *keys):
        import sqlite3
        with sqlite3.connect(self.db) as db:
            db.execute("CREATE TABLE local (key TEXT PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("INSERT INTO local VALUES ('@hidden', ?)", (json.dumps({"keys": list(keys)}),))

    def test_reads_the_dashboard_hidden_list_without_creating_the_database(self):
        self.assertEqual(hidden.keys(self.db), set())
        self.assertFalse(self.db.exists())
        self.hide("APP-2")
        self.assertEqual(hidden.keys(self.db), {"APP-2"})

    def test_status_leaves_hidden_tickets_out_and_counts_them(self):
        cli = load_cli()
        tickets = Path(self.folder.name) / "tickets"
        for key in ("APP-1", "APP-2"):
            runs.update(tickets / key / "run.json", key, "implement", "waiting", "", AT)
        self.hide("APP-2")
        for extra, check in (([], lambda out: ("APP-1" in out and "APP-2" not in out
                                                and "1 hidden ticket left out" in out)),
                             (["--json"], lambda out: [w["key"] for w in json.loads(out)["workers"]] == ["APP-1"]
                              and json.loads(out)["hidden"] == 1 and "APP-2" not in out)):
            with self.subTest(extra=extra), \
                    unittest.mock.patch.object(sys, "argv", ["sidequest-crew.py", "--status", *extra]), \
                    unittest.mock.patch.object(cli, "tickets_dir", lambda: tickets), \
                    unittest.mock.patch.object(cli, "jira_tickets", lambda keys: {}), \
                    unittest.mock.patch.object(cli, "HIDDEN_DB", self.db), \
                    unittest.mock.patch("builtins.print") as printed:
                self.assertEqual(cli.main(), 0)
                self.assertTrue(check(printed.call_args[0][0]), printed.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
