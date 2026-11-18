"""Phase 3 of specs/interactive-ai.md: i types into the worker; y/n answer its permission dialog."""
import curses
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from core import Store
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sidequest import runs
from test_responsive import KeyScreen
import tui

DIALOG = "Bash command\n  npm test\nDo you want to proceed?\n❯ 1. Yes\n  2. Yes, and don't ask again\n  3. No, and tell Claude what to do differently (esc)"


class Flow:
    def __init__(self, sent=(True, "")):
        self.sent, self.keys = sent, []

    def send_key(self, role, key, literal=False):
        self.keys.append((role, key, literal))
        return self.sent

    def capture(self, role, lines=200):
        return "worker output\n>", ""


class InputModeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.app = tui.App(self.store, self.root, demo=True)
        self.app.demo = False
        self.flow = Flow()
        self.app.workflow_factory = lambda: self.flow
        plans = patch.object(tui, "PLANS", self.root)
        plans.start()
        self.addCleanup(plans.stop)
        self.ticket = self.app.selected()
        self.key = self.ticket.key
        self.role = "crew-worker:" + self.key

    def record(self):
        runs.update(self.root / self.key / "run.json", self.key, "implement", "waiting", "", "2026-11-11T10:00:00+00:00")

    def test_keys_map_to_tmux_names(self):
        self.assertEqual(tui.pane_key("a"), ("a", True))
        self.assertEqual(tui.pane_key("\n"), ("Enter", False))
        self.assertEqual(tui.pane_key("\x1b"), ("Escape", False))
        self.assertEqual(tui.pane_key("\x7f"), ("BSpace", False))
        self.assertEqual(tui.pane_key(curses.KEY_BACKSPACE), ("BSpace", False))
        self.assertEqual(tui.pane_key(curses.KEY_UP), ("Up", False))
        self.assertEqual(tui.pane_key("\t"), ("Tab", False))
        self.assertEqual(tui.pane_key("\x03"), ("C-c", False))
        self.assertIsNone(tui.pane_key(curses.KEY_RESIZE))

    def test_the_first_i_opens_the_tab_and_the_second_types_into_the_worker_until_ctrl_bracket(self):
        self.record()
        self.app.screen = KeyScreen(["h", "i", "\n", "\x1b", "\x1d"], height=24, width=100)
        self.app.press("i")
        self.assertEqual(self.app.detail_tab, "AI")
        self.assertEqual(self.flow.keys, [])
        self.app.press("i")
        self.assertEqual(self.flow.keys, [(self.role, "h", True), (self.role, "i", True), (self.role, "Enter", False),
                                          (self.role, "Escape", False)])
        frames = "\n".join("\n".join(frame) for frame in self.app.screen.frames)
        self.assertIn(f"INPUT → {self.key}", frames)
        self.assertIn("Ctrl-] leaves", frames)

    def test_input_mode_stops_when_the_pane_is_closed(self):
        self.record()
        self.flow.sent = (False, "No open worker pane · Space c starts one")
        self.app.screen = KeyScreen(["x", "y"], height=24, width=100)
        self.app.press("i")
        self.app.press("i")
        self.assertEqual(len(self.flow.keys), 1)
        self.assertIn("No open worker pane", self.app.message)

    def test_input_mode_needs_a_worker_and_is_off_in_demo(self):
        self.app.press("i")
        self.app.press("i")
        self.assertIn("No crew worker", self.app.message)
        self.record()
        self.app.demo = True
        self.app.press("i")
        self.assertIn("Demo", self.app.message)
        self.assertEqual(self.flow.keys, [])

    def test_y_and_n_answer_a_visible_permission_dialog(self):
        self.record()
        self.app.press("i")
        self.app.views.live[self.key] = (DIALOG, "", 0.0)
        self.assertIn("y allows · n denies", "\n".join(self.app.details(self.ticket)))
        self.app.press("y")
        self.app.press("n")
        self.assertEqual(self.flow.keys, [(self.role, "1", True), (self.role, "3", True)])

    def test_y_and_n_do_nothing_without_a_dialog(self):
        self.record()
        self.app.press("i")
        self.app.views.live[self.key] = ("working…", "", 0.0)
        self.app.press("y")
        self.app.press("n")
        self.assertEqual(self.flow.keys, [])
        self.assertNotIn("y allows", "\n".join(self.app.details(self.ticket)))


if __name__ == "__main__":
    unittest.main()
