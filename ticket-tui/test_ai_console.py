"""Phase 4 of specs/interactive-ai.md: AI mode is the manager's console."""
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from core import Store, Ticket
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sidequest import runs
from sidequest.terminal import LaunchResult
import layout
import tui


class Flow:
    def __init__(self, sent=(True, "")):
        self.sent, self.sends, self.opened = sent, [], []

    def send(self, role, text):
        self.sends.append((role, text))
        return self.sent

    def capture(self, role, lines=200):
        return "live tail", ""

    def open(self, key, path):
        self.opened.append(key)
        return LaunchResult(message="Switched to " + key)


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.app = tui.App(self.store, self.root, demo=True)
        self.flow = Flow()
        self.app.workflow_factory = lambda: self.flow
        plans = patch.object(tui, "PLANS", self.root)
        plans.start()
        self.addCleanup(plans.stop)
        self.app.tickets.append(Ticket("DEMO-905", "No worker yet", status="In Dev", court="me", lane="Needs me"))
        self.open = [t for t in self.app.tickets if t.lane != "Done"]
        for ticket in self.open:
            ticket.prs = []
        self.waiting, self.back, self.busy, self.held = self.open[:4]
        self.none = self.open[4:]
        for ticket in (self.waiting, self.busy):
            ticket.status, ticket.court, ticket.assigned_me = "In Dev", "me", True
        self.back.status, self.back.court, self.back.assigned_me = "QA Failed", "me", True
        self.held.status, self.held.court, self.held.assignee, self.held.assigned_me = "In Code Review", "them", "Ana", False
        self.record(self.waiting, "implement", "waiting", "2026-11-11T10:00:00+00:00")
        self.record(self.back, "qa-review", "ready", "2026-11-11T11:00:00+00:00")
        self.record(self.busy, "ship-check", "working", "2026-11-11T12:00:00+00:00")
        self.record(self.held, "implement", "waiting", "2026-11-11T13:00:00+00:00")
        self.app.press("2")

    def record(self, ticket, step, state, at):
        runs.update(self.root / ticket.key / "run.json", ticket.key, step, state, "note " + ticket.key, at)

    def keys(self):
        return [t.key for t in self.app.visible()]

    def test_groups_put_the_persons_turn_first_and_fold_the_rest(self):
        self.assertEqual(self.keys(), [self.back.key, self.waiting.key, self.busy.key])
        lines = self.app.ai_lines(self.app.visible())
        heads = [text for kind, text in lines if kind == "head"]
        self.assertEqual(heads[:2], ["NEEDS YOU", "WORKING"])
        self.assertIn(f"WITH OTHERS · NO WORKER ({1 + len(self.none)}) · z shows them", heads[2])
        self.app.press("z")
        self.assertEqual(self.keys()[:4], [self.back.key, self.waiting.key, self.busy.key, self.held.key])
        self.assertEqual(set(self.keys()[4:]), {t.key for t in self.none})
        heads = [text for kind, text in self.app.ai_lines(self.app.visible()) if kind == "head"]
        self.assertEqual(heads, ["NEEDS YOU", "WORKING", "WITH OTHERS", "NO WORKER"])

    def test_the_title_counts_each_state(self):
        title = self.app.ai_title(self.app.lane_rows("AI"))
        self.assertIn("✦ AI · 4 workers · ● 2 need you · ⠋ 1 working · ⚠ 1 · ◌ 1 with others", title)

    def test_rows_are_compact_until_v(self):
        ticket = Ticket("APP-9", title="Totals", court="me")
        record = {"key": "APP-9", "step": "implement", "state": "waiting", "note": "Q1", "updated": None}
        _, compact = layout.pipeline_row(ticket, record, 0, 180, None, compact=True)
        _, cells = layout.pipeline_row(ticket, record, 0, 180, None)
        self.assertIn("implement · waiting on you", compact)
        self.assertNotIn("━", compact)
        self.assertIn("STEP · AGENT", layout.pipeline_header(180, compact=True))
        self.assertIn("IMPLEMENT", layout.pipeline_header(180))
        self.assertNotEqual(compact, cells)
        self.assertTrue(self.app.ai_compact)
        self.app.press("v")
        self.assertFalse(self.app.ai_compact)

    def test_details_show_the_live_pane_before_the_pipeline(self):
        self.app.views.live[self.waiting.key] = ("live tail", "", 0.0)
        text = "\n".join(self.app.details(self.waiting))
        self.assertLess(text.index("LIVE"), text.index("PIPELINE"))
        self.assertIn("│ live tail", text)

    def test_l_shows_every_workers_activity_newest_first(self):
        self.app.press("L")
        text = "\n".join(self.app.details(self.app.selected()))
        self.assertIn("ACTIVITY", text)
        lines = [line for line in text.splitlines() if "note " in line]
        self.assertTrue(lines[0].strip().endswith("note " + self.held.key), lines[:2])
        self.assertIn(self.waiting.key, text)
        self.app.press("L")
        self.assertNotIn("ACTIVITY", "\n".join(self.app.details(self.app.selected())))

    def test_activity_leaves_hidden_tickets_out(self):
        self.app.hidden.add(self.held.key)
        self.app.press("L")
        self.assertNotIn(self.held.key, "\n".join(self.app.details(self.app.selected())))

    def test_enter_jumps_to_the_selected_worker(self):
        self.app.demo = False
        self.app.press("\n")
        deadline = time.monotonic() + 3
        while self.app.jobs and time.monotonic() < deadline:
            self.app.drain()
        self.assertEqual(self.flow.opened, [self.app.selected().key])

    def test_m_asks_the_manager_pane_or_opens_the_manager_with_the_words(self):
        self.app.demo = False
        with patch.object(tui.App, "prompt", return_value="Which ticket is riskiest?"):
            self.app.press("m")
            self.wait()
        self.assertEqual(self.flow.sends, [("crew", "Which ticket is riskiest?")])
        self.flow.sent = (False, "No open worker pane · Space c starts one")
        crews = []
        with patch.object(tui.App, "prompt", return_value="Status?"), \
                patch.object(tui, "run_crew", lambda args: crews.append(list(args)) or "Opened crew"):
            self.app.press("m")
            self.wait()
        self.assertEqual(crews, [["--new", "--message", "Status?"]])

    def wait(self):
        deadline = time.monotonic() + 3
        while self.app.jobs and time.monotonic() < deadline:
            self.app.drain()
        self.app.drain()


if __name__ == "__main__":
    unittest.main()
