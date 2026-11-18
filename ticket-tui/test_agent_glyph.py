"""Lane rows show each ticket's worker as one glyph, and every lane says how many workers need the person."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from core import Store, Ticket
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sidequest import runs
from layout import columns, pr_glyph_offset, table_header, table_row
import tui


class AgentColumnTests(unittest.TestCase):
    def test_the_agent_glyph_leads_the_row_and_the_width_is_unchanged(self):
        ticket = Ticket("DEMO-7", "Title", court="me", lane="Needs me", prs=[{"number": 2059, "ci": "failing"}])
        for width in (72, 90, 140):
            cols = columns(width)
            glyph, rest = table_row(ticket, cols, agent="⚠")
            self.assertEqual(glyph, "● ")
            self.assertTrue(rest.startswith("⚠ DEMO-7"))
            self.assertEqual(len(glyph + rest), sum(cols.values()))
            self.assertEqual(len(table_header(cols)), sum(cols.values()))
            self.assertEqual(rest[pr_glyph_offset(cols):].split(" ")[:2], ["#2059", "✗"])
        self.assertTrue(table_row(ticket, columns(90))[1].startswith("  DEMO-7"))


class LaneAgentTests(unittest.TestCase):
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
        self.open = [t for t in self.app.tickets if t.lane != "Done" and t.status != "Blocked"]

    def record(self, ticket, step, state):
        runs.update(self.root / ticket.key / "run.json", ticket.key, step, state, "", "2026-11-11T10:00:00+00:00")

    def test_glyph_follows_the_shared_view(self):
        mine, theirs, back = self.open[0], self.open[1], self.open[2]
        self.assertEqual(self.app.agent_glyph(mine), " ")
        mine.court, mine.prs = "me", []
        self.record(mine, "implement", "waiting")
        self.assertIn(self.app.agent_glyph(mine), "●○")
        theirs.court, theirs.assignee, theirs.prs = "them", "Eddie Sitt", []
        self.record(theirs, "implement", "waiting")
        self.assertEqual(self.app.agent_glyph(theirs), "◌")
        back.status, back.court, back.assigned_me, back.prs = "QA Failed", "me", True, []
        self.record(back, "qa-review", "ready")
        self.assertEqual(self.app.agent_glyph(back), "⚠")

    def test_every_lane_title_counts_workers_that_need_the_person_without_hidden_tickets(self):
        first, second = self.open[0], self.open[1]
        for ticket in (first, second):
            ticket.court, ticket.prs = "me", []
            self.record(ticket, "implement", "waiting")
        self.assertIn("✦ 2 need you", self.app.list_title(self.app.visible()))
        self.app.hidden.add(second.key)
        self.assertIn("✦ 1 need you", self.app.list_title(self.app.visible()))
        self.app.hidden.add(first.key)
        self.assertNotIn("need you", self.app.list_title(self.app.visible()))


if __name__ == "__main__":
    unittest.main()
