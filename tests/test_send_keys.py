"""Phase 3 of specs/interactive-ai.md: single keys to a crew pane, and spotting Claude Code's permission dialog."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sidequest import crew, tmux
from sidequest.application import WorkspaceWorkflow
from sidequest.terminal import ShellTerminal, TmuxTerminal

DIALOG = """⏺ Bash(npm test)
╭──────────────────────────────────────────╮
│ Bash command                             │
│   npm test                               │
│ Do you want to proceed?                  │
│ ❯ 1. Yes                                 │
│   2. Yes, and don't ask again for npm    │
│   3. No, and tell Claude what to do differently (esc) │
╰──────────────────────────────────────────╯"""


class FakeTmux:
    def __init__(self, panes="%7\t0\tcrew-worker:APP-1\n"):
        self.calls, self.panes = [], panes

    def __call__(self, args, timeout=45):
        self.calls.append(args)
        return self.panes if args[1] == "list-panes" else ""


class SendKeyTests(unittest.TestCase):
    def test_literal_text_and_named_keys(self):
        run = FakeTmux()
        tmux.send_keys(run, "%7", "q", literal=True)
        tmux.send_keys(run, "%7", "Escape")
        self.assertEqual(run.calls, [["tmux", "send-keys", "-t", "%7", "-l", "q"], ["tmux", "send-keys", "-t", "%7", "Escape"]])

    def test_the_adapter_and_workflow_need_an_open_pane(self):
        run = FakeTmux()
        self.assertIs(TmuxTerminal(run, "p", "/bin/sh").send_key("crew-worker:APP-1", "Enter"), True)
        self.assertEqual(run.calls[-1], ["tmux", "send-keys", "-t", "%7", "Enter"])
        self.assertIs(TmuxTerminal(FakeTmux(""), "p", "/bin/sh").send_key("crew-worker:APP-1", "Enter"), False)
        self.assertEqual(WorkspaceWorkflow(None, ShellTerminal("/bin/sh")).send_key("crew-worker:APP-1", "x"),
                         (False, "Sending to a worker needs tmux"))
        self.assertEqual(WorkspaceWorkflow(None, TmuxTerminal(FakeTmux(""), "p", "/bin/sh")).send_key("r", "x"),
                         (False, "No open worker pane · Space c starts one"))


class PermissionDialogTests(unittest.TestCase):
    def test_a_visible_dialog_gives_its_allow_and_deny_keys(self):
        self.assertEqual(crew.permission_keys(DIALOG), ("1", "3"))
        two = DIALOG.replace("   2. Yes, and don't ask again for npm    │\n", "").replace("3. No", "2. No")
        self.assertEqual(crew.permission_keys(two), ("1", "2"))

    def test_no_dialog_or_an_old_one_gives_none(self):
        self.assertIsNone(crew.permission_keys("⏺ Running tests…\n> "))
        self.assertIsNone(crew.permission_keys(DIALOG + "\n" + "\n".join(f"line {i}" for i in range(20))),
                          "a dialog that scrolled away was answered already")
        self.assertIsNone(crew.permission_keys(None))


if __name__ == "__main__":
    unittest.main()
