"""Phase 2 of specs/interactive-ai.md: t tells the worker anything, A answers an open question."""
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from core import Store
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sidequest import runs
import tui

QUESTIONS = """# Questions

## Q1 · Which copy for the empty state?
- Status: open

## Q2 · Is the export limited to admins?
- Status: answered
- Answer: yes
"""


class Flow:
    def __init__(self, sent=(True, "")):
        self.sent, self.sends = sent, []

    def send(self, role, text):
        self.sends.append((role, text))
        return self.sent

    def capture(self, role, lines=200):
        return None, "No open worker pane · Space c starts one"


class TellAnswerTests(unittest.TestCase):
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

    def record(self, step="qa-local", state="waiting"):
        runs.update(self.root / self.key / "run.json", self.key, step, state, "Q1: Which copy?", "2026-11-11T10:00:00+00:00")

    def wait(self):
        deadline = time.monotonic() + 3
        while self.app.jobs and time.monotonic() < deadline:
            self.app.drain()
        self.app.drain()

    def test_t_sends_the_typed_text_to_the_worker_pane(self):
        self.record()
        with patch.object(tui.App, "prompt", return_value="Use the blue copy"):
            self.app.press("t")
            self.wait()
        self.assertEqual(self.flow.sends, [("crew-worker:" + self.key, "Use the blue copy")])
        self.assertIn("Sent to", self.app.message)

    def test_t_without_a_worker_or_with_an_empty_line_sends_nothing(self):
        with patch.object(tui.App, "prompt", return_value="hi"):
            self.app.press("t")
        self.assertIn("No crew worker", self.app.message)
        self.record()
        with patch.object(tui.App, "prompt", return_value="  "):
            self.app.press("t")
        self.assertEqual(self.flow.sends, [])

    def test_t_with_the_pane_closed_offers_to_start_the_worker_with_the_message(self):
        self.record()
        self.app.views.live[self.key] = (None, "No open worker pane · Space c starts one", 0.0)
        crews = []
        with patch.object(tui.App, "prompt", return_value="Use the blue copy"), \
                patch.object(tui.App, "choose", return_value=0) as choose, \
                patch.object(tui, "run_crew", lambda args: crews.append(list(args)) or "worker started"):
            self.app.press("t")
            self.wait()
        self.assertIn("Start the worker", choose.call_args[0][1][0])
        self.assertEqual(crews, [[self.key, "--again", "--message", "Use the blue copy"]])
        self.assertEqual(self.flow.sends, [])

    def test_a_failed_send_marks_the_pane_closed_so_the_next_t_offers_a_start(self):
        self.record()
        self.flow.sent = (False, "No open worker pane · Space c starts one")
        with patch.object(tui.App, "prompt", return_value="hi"):
            self.app.press("t")
            self.wait()
        self.assertIn("press t again", self.app.message)
        self.assertIsNone(self.app.views.live[self.key][0])

    def test_shift_a_records_the_answer_then_tells_the_worker(self):
        self.record()
        (self.root / self.key / "questions.md").write_text(QUESTIONS)
        answers = []
        with patch.object(tui.App, "prompt", return_value="the blue one"), \
                patch.object(tui, "run_answer", lambda key, qid, text: answers.append((key, qid, text)) or ""):
            self.app.press("A")
            self.wait()
        self.assertEqual(answers, [(self.key, "Q1", "the blue one")])
        role, text = self.flow.sends[0]
        self.assertEqual(role, "crew-worker:" + self.key)
        self.assertIn("Q1 is answered and already recorded: the blue one", text)

    def test_shift_a_with_several_open_questions_asks_which_one(self):
        self.record()
        (self.root / self.key / "questions.md").write_text(QUESTIONS.replace("- Status: answered\n- Answer: yes\n",
                                                                              "- Status: asked\n"))
        with patch.object(tui.App, "choose", return_value=1) as choose, \
                patch.object(tui.App, "prompt", return_value="admins only"), \
                patch.object(tui, "run_answer", lambda key, qid, text: ""):
            self.app.press("A")
            self.wait()
        self.assertEqual(choose.call_args[0][1][:2], ["Q1  Which copy for the empty state?",
                                                      "Q2  Is the export limited to admins?"])
        self.assertIn("Q2 is answered", self.flow.sends[0][1])

    def test_shift_a_restarts_a_closed_worker_with_the_answer(self):
        self.record()
        (self.root / self.key / "questions.md").write_text(QUESTIONS)
        self.flow.sent = (False, "No open worker pane · Space c starts one")
        crews = []
        with patch.object(tui.App, "prompt", return_value="the blue one"), \
                patch.object(tui, "run_answer", lambda key, qid, text: ""), \
                patch.object(tui, "run_crew", lambda args: crews.append(list(args)) or "worker started"):
            self.app.press("A")
            self.wait()
        self.assertEqual(crews[0][:3], [self.key, "--again", "--message"])
        self.assertIn("Q1 is answered", crews[0][3])

    def test_a_failed_answer_record_tells_nothing(self):
        self.record()
        (self.root / self.key / "questions.md").write_text(QUESTIONS)
        with patch.object(tui.App, "prompt", return_value="x"), \
                patch.object(tui, "run_answer", lambda key, qid, text: "questions: unknown id"):
            self.app.press("A")
            self.wait()
        self.assertEqual(self.flow.sends, [])
        self.assertIn("unknown id", self.app.message)

    def test_shift_a_without_open_questions_says_so(self):
        self.record()
        self.app.press("A")
        self.assertIn("No open questions", self.app.message)

    def test_demo_mode_sends_nothing(self):
        self.app.demo = True
        self.record()
        self.app.press("t")
        self.app.press("A")
        self.assertEqual(self.flow.sends, [])
        self.assertIn("Demo", self.app.message)


class RunAnswerTests(unittest.TestCase):
    def test_run_answer_records_through_sidequest_data(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(tui, "PLANS", Path(folder)):
            path = Path(folder) / "DEMO-901" / "questions.md"
            path.parent.mkdir()
            path.write_text(QUESTIONS)
            self.assertEqual(tui.run_answer("DEMO-901", "Q1", "the blue one"), "")
            text = path.read_text()
        q1 = text.split("## Q2")[0]
        self.assertIn("- Status: answered", q1)
        self.assertIn("the blue one", q1)
        self.assertIn("dashboard", q1)


if __name__ == "__main__":
    unittest.main()
