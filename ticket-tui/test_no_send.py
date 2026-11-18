"""The dashboard only shows crew workers (LIVE, P, D) and goes to their pane with w; it never sends to them."""
import importlib.util
import inspect
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from core import Store
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sidequest import crew, runs, tmux
from sidequest.application import WorkspaceWorkflow
from sidequest.terminal import TmuxTerminal
import tui

DIALOG = "Do you want to proceed?\n❯ 1. Yes\n  2. Yes, and don't ask again\n  3. No, and tell Claude what to do differently"


class Flow:
    def __getattr__(self, name):
        raise AssertionError("the dashboard reached the workflow: " + name)


class NoSendTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.app = tui.App(self.store, self.root, demo=True)
        self.app.demo = False
        self.app.workflow_factory = Flow
        plans = patch.object(tui, "PLANS", self.root)
        plans.start()
        self.addCleanup(plans.stop)
        self.ticket = self.app.selected()
        runs.update(self.root / self.ticket.key / "run.json", self.ticket.key, "implement", "waiting", "Q1: Copy?",
                    "2026-11-11T10:00:00+00:00")
        (self.root / self.ticket.key / "questions.md").write_text("# Questions\n\n## Q1 · Copy?\n- Status: open\n")

    def test_no_key_sends_anything_to_a_worker_or_the_manager(self):
        self.app.press("i")
        self.app.views.live[self.ticket.key] = (DIALOG, "tierrewards:6 X · pane %1", 0.0)
        with patch.object(tui.App, "prompt", side_effect=AssertionError("asked for text to send")), \
                patch.object(tui.App, "choose", side_effect=AssertionError("offered to send")):
            for key in ("i", "t", "A", "y", "n"):
                self.app.press(key)
            self.app.press("2")
            self.app.press("m")
        self.assertEqual(self.app.jobs, {})
        self.assertEqual(self.app.detail_tab, "AI")

    def test_the_live_box_offers_no_dialog_keys(self):
        self.app.press("i")
        self.app.views.live[self.ticket.key] = (DIALOG, "tierrewards:6 X · pane %1", 0.0)
        text = "\n".join(self.app.details(self.ticket))
        self.assertIn("LIVE · tierrewards:6 X · pane %1", text)
        self.assertNotIn("Permission asked", text)
        self.assertNotIn("t tells", text)

    def test_the_send_code_is_gone(self):
        for owner, names in ((tui.App, ("tell", "answer", "dialog_key", "ask_manager", "crew_record", "pane_closed")),
                             (tui, ("run_answer",)), (WorkspaceWorkflow, ("send", "send_key")),
                             (TmuxTerminal, ("send_text", "send_key")), (tmux, ("send_keys",)), (crew, ("permission_keys",))):
            for name in names:
                with self.subTest(name=name):
                    self.assertFalse(hasattr(owner, name))
        for function in (crew.worker_prompt, crew.dispatch, crew.manager_argv):
            self.assertNotIn("message", inspect.signature(function).parameters)

    def test_sidequest_crew_has_no_message_option(self):
        spec = importlib.util.spec_from_file_location("crew_cli_no_message", ROOT / "bin/sidequest-crew.py")
        cli = importlib.util.module_from_spec(spec)
        with patch.object(sys, "argv", ["sidequest-crew.py"]):
            spec.loader.exec_module(cli)
        self.assertNotIn("--message", cli.__doc__)
        with patch.object(sys, "argv", ["sidequest-crew.py", "APP-1", "--message", "hi"]), \
                patch("sys.stderr"), self.assertRaises(SystemExit):
            cli.main()


if __name__ == "__main__":
    unittest.main()
