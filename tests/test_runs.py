"""sidequest-data run keeps each crew worker's step and state in the ticket folder's run.json."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "bin/sidequest-data"


class RunCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tickets = Path(self.tmp.name)

    def run_cmd(self, *args, at="2026-11-11T10:00:00+00:00", stdin=""):
        env = dict(os.environ, SIDEQUEST_TICKETS_DIR=str(self.tickets))
        return subprocess.run([sys.executable, "-B", str(SCRIPT), "run", *args, "--at", at],
                              text=True, capture_output=True, env=env, input=stdin)

    def show(self, key="DEMO-9"):
        shown = self.run_cmd(key, "show", "--json")
        self.assertEqual(shown.returncode, 0, shown.stderr)
        return json.loads(shown.stdout)

    def test_worker_records_its_step_state_and_note_with_history(self):
        first = self.run_cmd("DEMO-9", "set", "implement", "working", "--note", "Building criterion 1")
        self.assertEqual((first.returncode, first.stdout.strip()),
                         (0, "UPDATED DEMO-9 implement working " + str(self.tickets / "DEMO-9" / "run.json")))
        self.run_cmd("demo-9", "set", "implement", "waiting", "--note", "Q2: Which copy?", at="2026-11-11T10:05:00+00:00")
        record = self.show()
        self.assertEqual((record["key"], record["step"], record["state"], record["note"], record["updated"]),
                         ("DEMO-9", "implement", "waiting", "Q2: Which copy?", "2026-11-11T10:05:00+00:00"))
        self.assertEqual([h["state"] for h in record["history"]], ["working", "waiting"])

    def test_archive_moves_the_record_aside_so_no_list_shows_it(self):
        self.run_cmd("DEMO-9", "set", "qa-review", "ready", "--note", "Merged")
        archived = self.run_cmd("demo-9", "archive")
        folder = self.tickets / "DEMO-9"
        self.assertEqual((archived.returncode, archived.stdout.strip()),
                         (0, "ARCHIVED DEMO-9 " + str(folder / "run.archived.json")))
        self.assertFalse((folder / "run.json").exists())
        self.assertEqual(json.loads((folder / "run.archived.json").read_text())["note"], "Merged")
        listed = self.run_cmd("list", "--json")
        self.assertEqual(json.loads(listed.stdout), [])
        self.assertEqual(self.run_cmd("DEMO-9", "show").stdout.strip(), "No crew worker for DEMO-9")

    def test_archive_without_a_record_changes_nothing(self):
        missing = self.run_cmd("DEMO-9", "archive")
        self.assertEqual(missing.returncode, 1)
        self.assertIn("No crew worker for DEMO-9", missing.stderr)
        self.assertFalse((self.tickets / "DEMO-9").exists())

    def test_unknown_step_or_state_is_refused_without_writing(self):
        bad = self.run_cmd("DEMO-9", "set", "deploy", "working")
        self.assertNotEqual(bad.returncode, 0)
        self.assertNotEqual(self.run_cmd("DEMO-9", "set", "implement", "sleeping").returncode, 0)
        self.assertFalse((self.tickets / "DEMO-9" / "run.json").exists())

    def test_hooks_mark_a_finished_turn_as_waiting_for_the_person(self):
        self.run_cmd("DEMO-9", "set", "implement", "working")
        stop = self.run_cmd("DEMO-9", "hook", "stop", stdin='{"hook_event_name": "Stop"}')
        self.assertEqual(stop.returncode, 0)
        self.assertEqual(self.show()["state"], "waiting")
        self.run_cmd("DEMO-9", "hook", "prompt")
        self.assertEqual((self.show()["state"], self.show()["step"]), ("working", "implement"))
        self.run_cmd("DEMO-9", "hook", "notify")
        self.assertEqual(self.show()["state"], "waiting")

    def test_a_tool_that_runs_after_a_permission_prompt_marks_the_worker_working_again(self):
        self.run_cmd("DEMO-9", "set", "implement", "working")
        self.run_cmd("DEMO-9", "hook", "notify")
        self.run_cmd("DEMO-9", "hook", "tool", stdin='{"hook_event_name": "PostToolUse"}')
        record = self.show()
        self.assertEqual((record["state"], record["note"]), ("working", ""))
        self.run_cmd("DEMO-9", "set", "implement", "waiting", "--note", "Q1: Which copy?")
        self.run_cmd("DEMO-9", "hook", "tool")
        self.assertEqual((self.show()["state"], self.show()["note"]), ("waiting", "Q1: Which copy?"))
        self.run_cmd("DEMO-9", "set", "implement", "working")
        self.run_cmd("DEMO-9", "hook", "stop")
        self.run_cmd("DEMO-9", "hook", "tool")
        self.assertEqual(self.show()["state"], "waiting")
        history = len(self.show()["history"])
        self.run_cmd("DEMO-9", "hook", "tool")
        self.assertEqual(len(self.show()["history"]), history)

    def stop(self, message):
        return self.run_cmd("DEMO-9", "hook", "stop",
                            stdin=json.dumps({"hook_event_name": "Stop", "last_assistant_message": message}))

    def test_a_turn_that_only_reports_status_is_idle_with_the_status_as_its_note(self):
        for message, note in (
                ("No new activity from Eddie since yesterday's comment.",
                 "No new activity from Eddie since yesterday's comment."),
                ("## Status\n\n**Fix pushed**, reply posted.\nRSpec still running for `paid?` "
                 "(see https://ci.example.test/run?id=4).", "Fix pushed, reply posted."),
                ("Work finished. PR screenshot added; waiting on merge.\n\n> Is this ready?\n\n"
                 "```ruby\nvalid?\n```", "Work finished. PR screenshot added; waiting on merge.")):
            with self.subTest(note=note):
                self.run_cmd("DEMO-9", "set", "implement", "working")
                self.assertEqual(self.stop(message).returncode, 0)
                record = self.show()
                self.assertEqual((record["state"], record["note"]), ("idle", note))
                self.run_cmd("DEMO-9", "hook", "notify")
                self.assertEqual(self.show()["state"], "idle")

    def test_a_note_keeps_the_words_in_code_marks_without_reading_them_as_a_question(self):
        for message, state, note in (
                ("The PR merges cleanly with today's `main`, and `paid?` is covered.", "idle",
                 "The PR merges cleanly with today's main, and paid? is covered."),
                ("Pushed at head `ab12cd3`.", "idle", "Pushed at head ab12cd3."),
                ("`__init__` is fixed.", "idle", "__init__ is fixed."),
                ("Specs pass. Should `app/a.rb` call `paid?` or `sold!` here?", "waiting",
                 "Should app/a.rb call paid? or sold! here?")):
            with self.subTest(note=note):
                self.run_cmd("DEMO-9", "set", "implement", "working")
                self.stop(message)
                record = self.show()
                self.assertEqual((record["state"], record["note"]), (state, note))

    def test_a_turn_that_asks_the_person_waits_with_the_question_as_its_note(self):
        for message, question in (
                ("I need the order IDs to reproduce it. Which order IDs should I use?", "Which order IDs should I use?"),
                ("The fixture is empty.\n\nShould I seed demo data, or use the staging copy?\n\n"
                 "1. Seed demo data\n2. Use the staging copy", "Should I seed demo data, or use the staging copy?")):
            with self.subTest(question=question):
                self.run_cmd("DEMO-9", "set", "implement", "working")
                self.stop(message)
                record = self.show()
                self.assertEqual((record["state"], record["note"]), ("waiting", question))

    def test_a_stop_without_the_last_message_still_waits_for_the_person(self):
        self.run_cmd("DEMO-9", "set", "implement", "working")
        self.run_cmd("DEMO-9", "hook", "stop", stdin="not json")
        self.assertEqual((self.show()["state"], self.show()["note"]),
                         ("waiting", "The worker ended its turn and waits for you"))

    def test_hooks_keep_a_state_the_worker_reported_itself(self):
        self.run_cmd("DEMO-9", "set", "ship-check", "ready", "--note", "Diff clean; ready to ship")
        self.run_cmd("DEMO-9", "hook", "stop")
        self.run_cmd("DEMO-9", "hook", "notify")
        record = self.show()
        self.assertEqual((record["state"], record["note"]), ("ready", "Diff clean; ready to ship"))
        self.run_cmd("DEMO-9", "set", "implement", "waiting", "--note", "Q1: Which copy?")
        self.stop("Logged Q1. Which copy should the banner use?")
        self.assertEqual((self.show()["state"], self.show()["note"]), ("waiting", "Q1: Which copy?"))
        self.run_cmd("DEMO-9", "set", "implement", "ready", "--note", "Implement done")
        self.stop("Implement is done. All criteria have tests.")
        self.assertEqual((self.show()["state"], self.show()["note"]), ("ready", "Implement done"))

    def test_a_permission_prompt_still_waits_for_the_person(self):
        self.run_cmd("DEMO-9", "set", "implement", "working")
        self.run_cmd("DEMO-9", "hook", "notify", stdin='{"hook_event_name": "Notification", "message": "x"}')
        self.assertEqual((self.show()["state"], self.show()["note"]),
                         ("waiting", "The worker asks for permission or input"))

    def test_hook_without_a_run_writes_nothing_and_never_fails(self):
        for event in ("prompt", "stop", "notify", "tool", "bogus"):
            self.assertEqual(self.run_cmd("DEMO-9", "hook", event).returncode, 0)
        self.assertFalse((self.tickets / "DEMO-9").exists())

    def test_list_puts_tickets_that_need_the_person_first(self):
        self.run_cmd("DEMO-1", "set", "implement", "working")
        self.run_cmd("DEMO-2", "set", "qa-local", "waiting", "--note", "Q1: Staging data?")
        self.run_cmd("DEMO-3", "set", "ship-check", "ready")
        listed = self.run_cmd("list", "--json")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual([r["key"] for r in json.loads(listed.stdout)], ["DEMO-2", "DEMO-3", "DEMO-1"])
        text = self.run_cmd("list", at="2026-11-11T10:12:00+00:00").stdout
        self.assertIn("DEMO-2  qa-local  waiting on you  12m  Q1: Staging data?", text)


class FinishedStepTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tickets = Path(self.tmp.name) / "tickets"
        self.repo = Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        git = lambda *args: subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)
        git("init", "-q")
        (self.repo / "app.rb").write_text("one\n")
        git("add", "app.rb")
        git("-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "base")

    def run_cmd(self, *args, cwd=None):
        env = dict(os.environ, SIDEQUEST_TICKETS_DIR=str(self.tickets))
        return subprocess.run([sys.executable, "-B", str(SCRIPT), "run", *args],
                              text=True, capture_output=True, env=env, cwd=cwd or self.repo, input="")

    def finished(self):
        return json.loads(self.run_cmd("DEMO-9", "show", "--json").stdout).get("finished", {})

    def test_a_step_counts_as_finished_on_the_code_it_left(self):
        self.run_cmd("DEMO-9", "set", "implement", "working")
        (self.repo / "app.rb").write_text("two\n")
        self.run_cmd("DEMO-9", "set", "qa-local", "working")
        self.assertEqual(self.finished()["implement"]["count"], 1)
        self.assertNotIn("qa-local", self.finished())
        self.assertEqual(self.run_cmd("DEMO-9", "ran", "implement").returncode, 0)
        self.assertNotEqual(self.run_cmd("DEMO-9", "ran", "qa-local").returncode, 0)
        (self.repo / "new.rb").write_text("three\n")
        changed = self.run_cmd("DEMO-9", "ran", "implement")
        self.assertNotEqual(changed.returncode, 0)
        self.assertIn("changed", changed.stdout)

    def test_each_ready_ship_check_adds_one_run_and_hooks_add_none(self):
        for _ in range(2):
            self.run_cmd("DEMO-9", "set", "ship-check", "working")
            self.run_cmd("DEMO-9", "hook", "stop")
            self.run_cmd("DEMO-9", "hook", "prompt")
            self.run_cmd("DEMO-9", "set", "ship-check", "ready")
        self.assertEqual(self.finished()["ship-check"]["count"], 2)
        shown = self.run_cmd("DEMO-9", "show").stdout
        self.assertIn("Finished: ship-check ×2", shown)

    def test_qa_review_is_not_due_again_when_only_the_base_branch_moved(self):
        git = lambda *args: subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t",
                                            "-c", "user.email=t@example.test", *args], check=True, capture_output=True)
        git("branch", "-M", "main")
        git("update-ref", "refs/remotes/origin/main", "main")
        git("checkout", "-qb", "feature")
        (self.repo / "app.rb").write_text("two\n")
        git("commit", "-qam", "ticket change")
        self.run_cmd("DEMO-9", "set", "qa-review", "working")
        self.run_cmd("DEMO-9", "set", "qa-review", "ready")
        git("checkout", "-q", "main")
        (self.repo / "other.rb").write_text("base\n")
        git("add", "other.rb")
        git("commit", "-qm", "base moved")
        git("update-ref", "refs/remotes/origin/main", "main")
        git("checkout", "-q", "feature")
        git("merge", "-q", "--no-edit", "origin/main")
        same = self.run_cmd("DEMO-9", "ran", "qa-review")
        self.assertEqual(same.returncode, 0, same.stdout)
        self.assertIn("only the base branch", same.stdout)
        self.assertNotEqual(self.run_cmd("DEMO-9", "ran", "ship-check").returncode, 0)
        (self.repo / "app.rb").write_text("three\n")
        self.assertNotEqual(self.run_cmd("DEMO-9", "ran", "qa-review").returncode, 0)

    def test_outside_a_git_checkout_nothing_is_counted(self):
        self.run_cmd("DEMO-9", "set", "implement", "working", cwd=self.tmp.name)
        self.run_cmd("DEMO-9", "set", "qa-local", "working", cwd=self.tmp.name)
        self.assertEqual(self.finished(), {})


class QaReviewStepTests(unittest.TestCase):
    def test_qa_review_is_the_last_step(self):
        sys.path.insert(0, str(SCRIPT.parents[1]))
        from sidequest import runs
        self.assertEqual(runs.STEPS[-1], "qa-review")
        self.assertEqual(runs.STEPS[-3:-1], ("ship-check", "challenge"))

    def test_an_open_pr_shows_qa_review_done_when_only_the_base_moved_since(self):
        sys.path.insert(0, str(SCRIPT.parents[1]))
        from sidequest import runs
        finished = {"qa-review": {"count": 1, "version": "v1", "change": "c1", "at": "2026-11-18T10:00:00+00:00"},
                    "challenge": {"count": 2, "version": "v2", "change": "c1", "at": "2026-11-18T12:00:00+00:00"}}
        record = {"key": "DEMO-9", "step": "challenge", "state": "ready", "note": "0 wrong", "finished": finished}
        shown = runs.after_ship(record)
        self.assertEqual((shown["step"], shown["state"]), ("qa-review", "ready"))
        self.assertIn("qa-review already done", shown["note"])
        self.assertTrue(runs.track(shown["step"], shown["state"], 0).endswith("✓ qa-review"))
        reworked = dict(record, finished=dict(finished, challenge=dict(finished["challenge"], change="c2")))
        self.assertEqual(runs.after_ship(reworked)["state"], "waiting")
        asking = dict(record, state="waiting", note="Q1: Copy?")
        self.assertEqual(runs.after_ship(asking)["state"], "waiting")


if __name__ == "__main__":
    unittest.main()
