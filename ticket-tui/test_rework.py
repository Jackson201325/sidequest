"""AI mode shows work that Jira or the PR sent back: ⚠, the rework label and the conflict line."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from core import Store, Ticket
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sidequest import runs
import layout
import tui


def record(step="qa-review", state="ready", note="QA passed"):
    return {"key": "DEMO-1", "step": step, "state": state, "note": note, "updated": None}


class ReworkRowTests(unittest.TestCase):
    def setUp(self):
        self.ticket = Ticket("DEMO-1", title="Copy fix", status="QA Failed", assignee="Me", assigned_me=True,
                             court="me")

    def test_row_shows_the_warning_the_label_and_the_conflict(self):
        glyph, rest = layout.pipeline_row(self.ticket, record(), 0, 200, None)
        self.assertEqual(glyph, "⚠")
        self.assertIn("rework", rest)
        self.assertIn("→ Jira: QA Failed · worker at", rest)
        cells = rest.split()[1:3]
        self.assertEqual((cells[0][0], cells[1]), ("✓", "⚠"))

    def test_narrow_row_names_the_rework_step(self):
        _, rest = layout.pipeline_row(self.ticket, record(), 0, 90, None)
        self.assertIn("implement · rework", rest)



class NoWorkerTests(unittest.TestCase):
    def test_in_dev_without_a_worker_says_how_to_start_one(self):
        ticket = Ticket("DEMO-2", title="Copy fix", status="In Dev", assignee="Me", assigned_me=True, court="me")
        _, rest = layout.pipeline_row(ticket, None, 0, 200, None)
        self.assertIn("no worker", rest)
        self.assertIn("→ start (Space c)", rest)

    def test_other_stages_without_a_worker_give_no_reason(self):
        ticket = Ticket("DEMO-3", title="Copy fix", status="In Code Review", court="them")
        _, rest = layout.pipeline_row(ticket, None, 0, 200, None)
        self.assertNotIn("→", rest)


class ReworkPanelTests(unittest.TestCase):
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
        self.ticket.status, self.ticket.court, self.ticket.assigned_me = "QA Failed", "me", True
        self.ticket.prs = [{"number": 7}]
        runs.update(self.root / self.ticket.key / "run.json", self.ticket.key, "qa-review", "ready", "QA passed",
                    "2026-11-11T10:00:00+00:00")

    def test_card_shows_rework_and_the_conflict(self):
        agent = [line for line in self.app.summary_card(self.ticket) if line.startswith("Agent ")][0]
        self.assertTrue(agent.startswith("Agent ⚠ implement · rework"), agent)
        self.assertIn("Jira: QA Failed · worker at qa-review", agent)

    def test_details_show_the_whole_conflict_and_the_raw_worker(self):
        text = "\n".join(row.text for row in self.app.views.agent_rows(self.ticket, self.root))
        self.assertIn("⚠ Jira: QA Failed · worker at qa-review", text)
        self.assertIn("qa-review · ready for you", text)

    def test_rework_counts_as_needing_the_person(self):
        self.assertEqual(self.app.ai_needs_you([self.ticket]), 1)


if __name__ == "__main__":
    unittest.main()
