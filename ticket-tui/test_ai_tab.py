"""The details panel has an AI tab (i): the selected ticket's pipeline and how Jira and the worker line up."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from core import Store
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sidequest import runs
import tui


class AiTabTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.app = tui.App(self.store, self.root, demo=True)
        self.app.workflow_factory = lambda: self.fail("a test reached the real workspace workflow")
        plans = patch.object(tui, "PLANS", self.root)
        plans.start()
        self.addCleanup(plans.stop)
        self.ticket = self.app.selected()

    def text(self):
        return "\n".join(self.app.details(self.ticket))

    def test_i_opens_the_ai_tab_in_a_ticket_lane(self):
        self.assertEqual(self.app.view, "All")
        self.app.press("i")
        self.assertEqual((self.app.detail_tab, self.app.focus_pane), ("AI", "preview"))
        self.assertIn(" i AI ", "".join(f" {k} {label} " for k, label, _ in tui.TABS))

    def test_without_a_worker_it_says_how_to_start_one(self):
        self.app.press("i")
        self.assertIn(f"No worker for {self.ticket.key} yet.", self.text())

    def test_with_a_worker_it_shows_the_pipeline_and_the_sync_block(self):
        self.ticket.status, self.ticket.court, self.ticket.assigned_me = "QA Failed", "me", True
        runs.update(self.root / self.ticket.key / "run.json", self.ticket.key, "qa-review", "ready", "QA passed",
                    "2026-11-11T10:00:00+00:00")
        self.app.press("i")
        text = self.text()
        self.assertIn("PIPELINE", text)
        self.assertIn("SYNC", text)
        self.assertIn("Jira    QA Failed (Build, your turn)", text)
        self.assertIn("Worker  qa-review · ready for you", text)
        self.assertIn("Shown   implement · rework", text)
        self.assertIn("⚠ Jira: QA Failed · worker at qa-review", text)


if __name__ == "__main__":
    unittest.main()
