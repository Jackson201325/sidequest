"""Local check: does the ticket branch conflict with the last fetched base? Read-only toward the repository."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import branch_state as local_state
from core import Ticket
import layout


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


class LocalConflictTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.repo = Path(self.folder.name) / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "test@example.invalid")
        git(self.repo, "config", "user.name", "Test")
        (self.repo / "copy.txt").write_text("hello\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "base")
        git(self.repo, "checkout", "-qb", "feature/APP-42")
        (self.repo / "copy.txt").write_text("hello from the ticket\n")
        git(self.repo, "commit", "-qam", "ticket")
        git(self.repo, "checkout", "-q", "main")
        (self.repo / "copy.txt").write_text("hello from main\n")
        git(self.repo, "commit", "-qam", "main")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "checkout", "-q", "feature/APP-42")

    def state(self):
        with patch.dict(os.environ, {"SIDEQUEST_TICKETS_DIR": str(Path(self.folder.name) / "tickets")}):
            return local_state.branch_state(str(self.repo), "APP-42", "origin/main")

    def objects(self):
        return git(self.repo, "count-objects", "-v")

    def test_a_conflicting_branch_is_reported_without_writing_to_the_repository(self):
        before = self.objects()
        state = self.state()
        self.assertIs(state["conflict"], True)
        self.assertEqual(state["base"], "origin/main")
        self.assertEqual(self.objects(), before)
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_a_clean_branch_is_not_a_conflict(self):
        git(self.repo, "reset", "-q", "--hard", "origin/main")
        (self.repo / "other.txt").write_text("x\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "other")
        self.assertIs(self.state()["conflict"], False)

    def test_the_row_shows_the_local_conflict(self):
        ticket = Ticket("APP-42", title="Copy", status="In Dev", assignee="Me", assigned_me=True, court="me")
        record = {"key": "APP-42", "step": "implement", "state": "waiting", "note": "", "updated": None}
        glyph, rest = layout.pipeline_row(ticket, record, 0, 200, None, local=self.state())
        self.assertEqual(glyph, "⚠")
        self.assertIn("merge conflict", rest)
        self.assertIn("→ conflicts with origin/main", rest)


if __name__ == "__main__":
    unittest.main()
