"""Phase 1 of specs/interactive-ai.md: the i AI tab shows the worker's LIVE pane; P peeks at it full screen."""
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from core import Store
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sidequest import runs
from sidequest.terminal import LaunchResult
from test_responsive import KeyScreen
import tui


class Flow:
    def __init__(self, result=("$ claude\nQ2: Which copy?\n>", "")):
        self.result, self.roles = result, []

    def capture(self, role, lines=200):
        self.roles.append((role, lines))
        return self.result


class LiveTests(unittest.TestCase):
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
        self.ticket = self.app.selected()

    def record(self, step="qa-local", state="waiting"):
        runs.update(self.root / self.ticket.key / "run.json", self.ticket.key, step, state, "Q2: Which copy?",
                    "2026-11-11T10:00:00+00:00")

    def text(self):
        return "\n".join(self.app.details(self.ticket))

    def test_live_is_read_only_while_the_ai_tab_shows_a_worker(self):
        self.app.demo = False
        self.record()
        self.assertIsNone(self.app.live_target(), "not in the AI tab")
        self.app.press("i")
        self.assertEqual(self.app.live_target(), (self.ticket.key, "crew-worker:" + self.ticket.key))
        key, text, note, _ = self.app.read_live(*self.app.live_target())
        self.assertEqual((key, text, note), (self.ticket.key, "$ claude\nQ2: Which copy?\n>", ""))
        self.record("challenge", "working")
        self.assertEqual(self.app.live_target()[1], "crew-challenger:" + self.ticket.key)

    def test_no_live_reading_without_a_worker_or_in_demo_mode(self):
        self.app.demo = False
        self.app.press("i")
        self.assertIsNone(self.app.live_target())
        self.record()
        self.app.demo = True
        self.assertIsNone(self.app.live_target())

    def test_a_live_event_fills_the_live_box_with_the_pane_tail(self):
        self.record()
        self.app.press("i")
        self.assertIn("Reading the worker pane", self.text())
        self.app.events.put(("live", (self.ticket.key, "\n".join(f"out {i}" for i in range(30)), "", 0.0)))
        self.app.drain()
        text = self.text()
        self.assertIn("LIVE", text)
        self.assertIn("│ out 29", text)
        self.assertNotIn("│ out 10", text, "only the last lines fit in the tab")

    def test_a_missing_pane_says_why(self):
        self.record()
        self.app.press("i")
        self.app.events.put(("live", (self.ticket.key, None, "No open worker pane · Space c starts one", 0.0)))
        self.app.drain()
        self.assertIn("No open worker pane · Space c starts one", self.text())

    def test_shift_p_peeks_at_the_whole_capture_from_the_bottom(self):
        self.record()
        self.app.events.put(("live", (self.ticket.key, "\n".join(f"out {i}" for i in range(80)), "", 0.0)))
        self.app.drain()
        self.app.screen = KeyScreen(["k", "x"], height=24, width=100)
        self.app.press("P")
        frames = ["\n".join(frame) for frame in self.app.screen.frames]
        self.assertIn("out 79", frames[0])
        self.assertIn("LIVE", frames[0])
        self.assertNotIn("out 79", frames[1], "k scrolled up one line")

    def test_shift_p_without_a_capture_says_so(self):
        self.app.press("P")
        self.assertIn("No live view", self.app.message)


class PlaceAndJumpTests(LiveTests):
    def test_the_live_heading_names_the_pane(self):
        self.record()
        self.app.press("i")
        self.app.events.put(("live", (self.ticket.key, "worker screen", "tierrewards:6 TRD-725 · pane %24", 0.0)))
        self.app.drain()
        self.assertIn("LIVE · tierrewards:6 TRD-725 · pane %24", self.text())

    def jumped(self):
        deadline = time.monotonic() + 3
        while self.app.jobs and time.monotonic() < deadline:
            self.app.drain()
        self.app.drain()

    def test_w_in_the_ai_tab_goes_to_the_worker_pane(self):
        self.app.demo = False
        self.record()
        self.flow.focused, self.flow.opened = [], []
        self.flow.focus = lambda role: self.flow.focused.append(role) or LaunchResult(message="Switched to pane")
        self.flow.open = lambda key, path: self.flow.opened.append(key) or LaunchResult(message="window")
        self.app.press("i")
        self.app.press("w")
        self.jumped()
        self.assertEqual((self.flow.focused, self.flow.opened), (["crew-worker:" + self.ticket.key], []))

    def test_without_a_worker_pane_w_falls_back_to_the_window(self):
        self.app.demo = False
        self.record()
        self.flow.opened = []
        self.flow.focus = lambda role: None
        self.flow.open = lambda key, path: self.flow.opened.append(key) or LaunchResult(message="window")
        self.app.press("i")
        self.app.press("w")
        self.jumped()
        self.assertEqual(self.flow.opened, [self.ticket.key])

    def test_w_in_a_ticket_lane_still_opens_the_window(self):
        self.app.demo = False
        self.record()
        self.flow.focused, self.flow.opened = [], []
        self.flow.focus = lambda role: self.flow.focused.append(role)
        self.flow.open = lambda key, path: self.flow.opened.append(key) or LaunchResult(message="window")
        self.app.press("w")
        self.jumped()
        self.assertEqual((self.flow.focused, self.flow.opened), ([], [self.ticket.key]))


if __name__ == "__main__":
    unittest.main()
