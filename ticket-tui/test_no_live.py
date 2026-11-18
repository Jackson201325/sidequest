"""The dashboard shows no live preview of a worker's pane; w goes to the pane instead."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from core import Store
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sidequest import runs, tmux
from sidequest.application import WorkspaceWorkflow
from sidequest.terminal import TmuxTerminal
import detail_views
import tui


class NoLiveTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.app = tui.App(self.store, self.root, demo=True)
        plans = patch.object(tui, "PLANS", self.root)
        plans.start()
        self.addCleanup(plans.stop)
        self.ticket = self.app.selected()
        runs.update(self.root / self.ticket.key / "run.json", self.ticket.key, "implement", "waiting", "Q1",
                    "2026-11-11T10:00:00+00:00")

    def test_the_ai_tab_and_ai_mode_show_no_live_box(self):
        self.app.press("i")
        tab = "\n".join(self.app.details(self.ticket))
        self.app.press("2")
        console = "\n".join(self.app.details(self.app.selected()))
        for text in (tab, console):
            self.assertIn("PIPELINE", text)
            self.assertNotIn("LIVE", text)
            self.assertNotIn("P peeks", text)
        self.assertIn("w goes to the worker's pane", tab)

    def test_p_does_nothing(self):
        self.app.message = ""
        self.app.press("P")
        self.assertEqual(self.app.message, "")

    def test_the_pane_reading_code_is_gone(self):
        for owner, names in ((tui.App, ("peek", "poll_live", "read_live", "live_target")),
                             (detail_views.DetailViews, ("live_rows",)), (WorkspaceWorkflow, ("capture",)),
                             (TmuxTerminal, ("capture",)), (tmux, ("capture",))):
            for name in names:
                with self.subTest(name=name):
                    self.assertFalse(hasattr(owner, name))
        self.assertFalse(hasattr(self.app.views, "live"))


if __name__ == "__main__":
    unittest.main()
