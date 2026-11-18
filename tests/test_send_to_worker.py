"""Phase 2 of specs/interactive-ai.md: send the person's words to a crew pane, or start the worker with them."""
import importlib.util
import sys
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sidequest import crew, tmux
from sidequest.application import WorkspaceWorkflow
from sidequest.terminal import ShellTerminal, TmuxTerminal

DATA = "/opt/sidequest/bin/sidequest-data"


class FakeTmux:
    def __init__(self, panes="%7\t0\tcrew-worker:APP-1\n"):
        self.calls, self.panes = [], panes

    def __call__(self, args, timeout=45):
        self.calls.append(args)
        return self.panes if args[1] == "list-panes" else ""


class SendTests(unittest.TestCase):
    def setUp(self):
        sleep = unittest.mock.patch.object(tmux.time, "sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    def test_the_text_is_pasted_into_the_role_pane_and_submitted(self):
        run = FakeTmux()
        self.assertIs(TmuxTerminal(run, "proj", "/bin/sh").send_text("crew-worker:APP-1", "Use the blue copy"), True)
        self.assertIn(["tmux", "set-buffer", "-b", "sidequest-prompt", "--", "Use the blue copy"], run.calls)
        self.assertEqual(run.calls[-1], ["tmux", "send-keys", "-t", "%7", "Enter"])

    def test_no_pane_sends_nothing(self):
        run = FakeTmux(panes="")
        self.assertIs(TmuxTerminal(run, "proj", "/bin/sh").send_text("crew-worker:APP-1", "hi"), False)
        self.assertEqual([call[1] for call in run.calls], ["list-panes"])

    def test_the_workflow_says_why_nothing_was_sent(self):
        self.assertEqual(WorkspaceWorkflow(None, TmuxTerminal(FakeTmux(), "p", "/bin/sh")).send("crew-worker:APP-1", "hi"),
                         (True, ""))
        self.assertEqual(WorkspaceWorkflow(None, TmuxTerminal(FakeTmux(""), "p", "/bin/sh")).send("crew-worker:APP-1", "hi"),
                         (False, "No open worker pane · Space c starts one"))
        self.assertEqual(WorkspaceWorkflow(None, ShellTerminal("/bin/sh")).send("crew-worker:APP-1", "hi"),
                         (False, "Sending to a worker needs tmux"))


class MessageTests(unittest.TestCase):
    def test_the_worker_prompt_carries_the_persons_message(self):
        record = {"key": "APP-1", "step": "qa-local", "state": "waiting", "note": "Q2: Copy?"}
        prompt = crew.worker_prompt("APP-1", record, DATA, True, message="Q2 is answered: use the blue copy")
        self.assertTrue(prompt.endswith("The person says: Q2 is answered: use the blue copy"))
        self.assertNotIn("The person says", crew.worker_prompt("APP-1", record, DATA, True))

    def test_crew_message_reaches_dispatch(self):
        spec = importlib.util.spec_from_file_location("crew_cli_message", ROOT / "bin/sidequest-crew.py")
        cli = importlib.util.module_from_spec(spec)
        with unittest.mock.patch.object(sys, "argv", ["sidequest-crew.py"]):
            spec.loader.exec_module(cli)
        calls = []
        with unittest.mock.patch.object(sys, "argv", ["sidequest-crew.py", "APP-1", "--again", "--message", "Go on"]), \
                unittest.mock.patch.object(cli, "jira_tickets", lambda keys: {}), \
                unittest.mock.patch.object(cli, "snapshot_prs", lambda keys: {}), \
                unittest.mock.patch.object(cli, "workflow", lambda: (object(), False)), \
                unittest.mock.patch.object(cli, "worker_launcher", lambda *a, **kw: None), \
                unittest.mock.patch.object(cli.crew, "dispatch",
                                           lambda keys, *a, **kw: calls.append(kw) or (["APP-1: worker started"], False)):
            self.assertEqual(cli.main(), 0)
        self.assertEqual(calls[0]["message"], "Go on")


class ManagerMessageTests(unittest.TestCase):
    def test_the_manager_starts_or_continues_with_the_persons_words(self):
        with unittest.mock.patch.object(crew, "last_manager_session", return_value="abc"):
            argv, _ = crew.manager_argv("claude", "PROMPT", "/t", resume=True, message="Status?")
        self.assertEqual(argv[-3:], ["--resume", "abc", "Status?"])
        argv, _ = crew.manager_argv("claude", "PROMPT", "/t", message="Status?", new_id=lambda: "n1")
        self.assertTrue(argv[-1].endswith("The person says: Status?"))


if __name__ == "__main__":
    unittest.main()
