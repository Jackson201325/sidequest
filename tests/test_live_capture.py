"""Phase 1 of specs/interactive-ai.md: read a crew worker's pane through the terminal adapter (read-only)."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sidequest import tmux
from sidequest.application import WorkspaceWorkflow
from sidequest.terminal import ShellTerminal, TmuxTerminal


class FakeTmux:
    def __init__(self, panes="%7\t0\tcrew-worker:APP-1\n", screen="line one\x07\n\x1b[1mline two\n\n\n"):
        self.calls, self.panes, self.screen = [], panes, screen

    def __call__(self, args, timeout=45):
        self.calls.append(args)
        if args[1] == "list-panes":
            return self.panes
        if args[1] == "capture-pane":
            return self.screen
        raise AssertionError("unexpected tmux call: " + " ".join(args))


class CaptureTests(unittest.TestCase):
    def test_capture_reads_the_pane_tail_as_plain_text(self):
        run = FakeTmux()
        self.assertEqual(tmux.capture(run, "%7", 50), "line one\nline two")
        self.assertEqual(run.calls[0], ["tmux", "capture-pane", "-p", "-J", "-t", "%7", "-S", "-50"])

    def test_the_tmux_terminal_finds_the_role_pane_and_sends_nothing(self):
        run = FakeTmux()
        terminal = TmuxTerminal(run, "proj", "/bin/sh")
        self.assertEqual(terminal.capture("crew-worker:APP-1", 50), "line one\nline two")
        self.assertIsNone(terminal.capture("crew-worker:APP-2", 50))
        self.assertTrue(all(call[1] in ("list-panes", "capture-pane") for call in run.calls))

    def test_the_workflow_says_why_there_is_no_live_view(self):
        tmux_flow = WorkspaceWorkflow(None, TmuxTerminal(FakeTmux(panes=""), "proj", "/bin/sh"))
        self.assertEqual(tmux_flow.capture("crew-worker:APP-1"), (None, "No open worker pane · Space c starts one"))
        shell_flow = WorkspaceWorkflow(None, ShellTerminal("/bin/sh"))
        self.assertEqual(shell_flow.capture("crew-worker:APP-1"), (None, "Live view needs tmux"))
        live = WorkspaceWorkflow(None, TmuxTerminal(FakeTmux(), "proj", "/bin/sh"))
        self.assertEqual(live.capture("crew-worker:APP-1"), ("line one\nline two", "proj · pane %7"))


if __name__ == "__main__":
    unittest.main()
