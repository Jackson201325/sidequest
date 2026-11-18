"""The LIVE view names the pane it reads, and the AI views jump to that same pane."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sidequest import tmux
from sidequest.application import WorkspaceWorkflow
from sidequest.terminal import ShellTerminal, TmuxTerminal

PANES = "%5\t0\t\t6\tTRD-725\n%24\t0\tcrew-worker:TRD-725\t6\tTRD-725\n"


class FakeTmux:
    def __init__(self, panes=PANES, screen="worker screen\n"):
        self.calls, self.panes, self.screen = [], panes, screen

    def __call__(self, args, timeout=45):
        self.calls.append(args)
        if args[1] == "list-panes":
            return self.panes
        return self.screen if args[1] == "capture-pane" else ""


class PlaceTests(unittest.TestCase):
    def test_the_place_names_session_window_and_pane(self):
        self.assertEqual(tmux.role_place(FakeTmux(), "tierrewards", "crew-worker:TRD-725"),
                         "tierrewards:6 TRD-725 · pane %24")
        self.assertIsNone(tmux.role_place(FakeTmux(""), "tierrewards", "crew-worker:TRD-725"))

    def test_capture_returns_the_place_with_the_text(self):
        flow = WorkspaceWorkflow(None, TmuxTerminal(FakeTmux(), "tierrewards", "/bin/sh"))
        self.assertEqual(flow.capture("crew-worker:TRD-725"), ("worker screen", "tierrewards:6 TRD-725 · pane %24"))


class FocusTests(unittest.TestCase):
    def test_focus_selects_the_window_and_the_worker_pane(self):
        run = FakeTmux()
        result = WorkspaceWorkflow(None, TmuxTerminal(run, "tierrewards", "/bin/sh")).focus("crew-worker:TRD-725")
        self.assertIn(["tmux", "select-window", "-t", "%24"], run.calls)
        self.assertIn(["tmux", "select-pane", "-t", "%24"], run.calls)
        self.assertNotIn("-Z", sum(run.calls, []), "selecting the pane unzooms a window zoomed on another pane")
        self.assertEqual(result.message, "Switched to tierrewards:6 TRD-725 · pane %24")

    def test_no_pane_or_no_tmux_gives_none(self):
        self.assertIsNone(WorkspaceWorkflow(None, TmuxTerminal(FakeTmux(""), "t", "/bin/sh")).focus("crew-worker:X-1"))
        self.assertIsNone(WorkspaceWorkflow(None, ShellTerminal("/bin/sh")).focus("crew-worker:X-1"))


if __name__ == "__main__":
    unittest.main()
