"""Tickets hidden in the dashboard (Space h) stay out of every agent's context: snapshot, run list, chat notes."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sidequest import hidden, runs
from sidequest.snapshots import SnapshotStore

AT = "2026-11-18T10:00:00+00:00"
SOURCES = {
    "jira": {"generated_at": AT, "jira_available": True,
             "tickets": [{"key": "APP-1", "summary": "Shown"}, {"key": "APP-2", "summary": "Secret"}]},
    "prs": {"generated_at": AT, "open_prs": [{"number": 1, "title": "APP-1 Shown", "branch": "feature/APP-1"},
                                             {"number": 2, "title": "APP-2 Secret", "branch": "feature/APP-2"}]},
    "merged_prs": {"generated_at": AT, "prs": [{"number": 3, "branch": "feature/APP-2-old"}]},
}


class HiddenContextTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        self.data, self.tickets, self.out = root / "data", root / "tickets", root / "snapshots"
        self.data.mkdir()
        with sqlite3.connect(self.data / "tickets.sqlite3") as db:
            db.execute("CREATE TABLE local (key TEXT PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("INSERT INTO local VALUES ('@hidden', ?)", (json.dumps({"keys": ["APP-2"]}),))
        settings = json.loads((ROOT / "tests/fixture-config.json").read_text())
        settings["workspace"]["chat"] = "teams"
        (root / "config.json").write_text(json.dumps(settings))
        self.env = dict(os.environ, SIDEQUEST_CONFIG=str(root / "config.json"),
                        SIDEQUEST_DATA_DIR=str(self.data), SIDEQUEST_TICKETS_DIR=str(self.tickets),
                        PYTHONDONTWRITEBYTECODE="1")

    def data_cli(self, *args, stdin=None):
        return subprocess.run([str(ROOT / "bin/sidequest-data"), *args], capture_output=True, text=True,
                              env=self.env, input=stdin, timeout=60)

    def test_filter_snapshot_drops_hidden_tickets_and_their_prs(self):
        data = {"version": 1, "sources": SOURCES, "failures": {}}
        shown = hidden.filter_snapshot(data, {"APP-2"})
        self.assertEqual([t["key"] for t in shown["sources"]["jira"]["tickets"]], ["APP-1"])
        self.assertEqual([p["number"] for p in shown["sources"]["prs"]["open_prs"]], [1])
        self.assertEqual(shown["sources"]["merged_prs"]["prs"], [])
        self.assertEqual(shown["hidden_left_out"], 1)
        self.assertEqual(len(data["sources"]["jira"]["tickets"]), 2, "the stored data is not changed")
        self.assertNotIn("APP-2", json.dumps(shown))

    def test_snapshot_command_leaves_hidden_tickets_out_but_the_file_keeps_them(self):
        SnapshotStore(self.out).publish(SOURCES)
        done = self.data_cli("snapshot", "--json", "--out", str(self.out))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("APP-2", done.stdout)
        self.assertIn("APP-1", done.stdout)
        self.assertIn("APP-2", (self.out / "snapshot.json").read_text())

    def test_run_list_leaves_hidden_workers_out(self):
        for key in ("APP-1", "APP-2"):
            runs.update(self.tickets / key / "run.json", key, "implement", "waiting", "", AT)
        for extra in ([], ["--json"]):
            with self.subTest(extra=extra):
                done = self.data_cli("run", "list", *extra)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn("APP-1", done.stdout)
                self.assertNotIn("APP-2", done.stdout)

    def test_chat_notes_for_a_hidden_ticket_are_not_saved(self):
        done = self.data_cli("chat", "ticket", "APP-2", stdin="Ana: ship it today\n")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("SKIPPED", done.stdout)
        self.assertFalse((self.tickets / "APP-2" / "chat.md").exists())
        saved = self.data_cli("chat", "ticket", "APP-1", stdin="Ana: ship it today\n")
        self.assertIn("SAVED", saved.stdout, saved.stderr)


if __name__ == "__main__":
    unittest.main()
