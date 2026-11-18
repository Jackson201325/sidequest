"""Phase 5 of specs/interactive-ai.md: D pages the ticket worktree's whole change, read-only."""
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import branch_state
from core import Store
from test_responsive import KeyScreen
import tui


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


class DiffTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.repo = Path(self.folder.name) / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "test@example.invalid")
        git(self.repo, "config", "user.name", "Test")
        (self.repo / "app.txt").write_text("one\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "base")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "checkout", "-qb", "feature/APP-42")
        (self.repo / "app.txt").write_text("one\ncommitted line\n")
        git(self.repo, "commit", "-qam", "ticket")
        (self.repo / "app.txt").write_text("one\ncommitted line\nuncommitted line\n")
        (self.repo / "new.txt").write_text("fresh\n")

    def state(self):
        stamp = (self.repo / ".git" / "index").stat().st_mtime_ns
        status = subprocess.run(["git", "status", "--porcelain"], cwd=self.repo, capture_output=True, text=True,
                                env=dict(os.environ, GIT_OPTIONAL_LOCKS="0")).stdout
        return stamp, status, git(self.repo, "rev-parse", "HEAD")

    def test_the_diff_holds_committed_uncommitted_and_untracked_work_and_changes_nothing(self):
        before = self.state()
        lines = branch_state.diff_lines(str(self.repo), "origin/main")
        text = "\n".join(lines)
        self.assertIn("since origin/main", lines[0])
        self.assertIn("app.txt", text)
        self.assertIn("+committed line", text)
        self.assertIn("+uncommitted line", text)
        self.assertIn("Untracked:", text)
        self.assertIn("  new.txt", text)
        self.assertEqual(self.state(), before)

    def test_a_long_diff_is_cut_with_a_note(self):
        (self.repo / "big.txt").write_text("".join(f"line {i}\n" for i in range(50)))
        git(self.repo, "add", "big.txt")
        lines = branch_state.diff_lines(str(self.repo), "origin/main", limit=20)
        self.assertEqual(len(lines), 21)
        self.assertIn("cut at 20 lines", lines[-1])

    def test_a_folder_that_is_not_a_worktree_says_so(self):
        self.assertEqual(branch_state.diff_lines(str(Path(self.folder.name) / "missing"), "origin/main"),
                         ["No diff: the worktree folder was not found"])

    def test_shift_d_pages_the_selected_tickets_diff(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        app = tui.App(store, Path(self.folder.name), demo=True)
        ticket = app.selected()
        ticket.worktree = str(self.repo)
        with patch.object(tui.config, "base_ref", return_value="origin/main"):
            app.press("D")
            deadline = time.monotonic() + 5
            while app.jobs and time.monotonic() < deadline:
                app.drain()
            app.drain()
        app.screen = KeyScreen(["x"], height=40, width=100)
        app.show_pending_page()
        frame = "\n".join(app.screen.frames[0])
        self.assertIn("+uncommitted line", frame)
        self.assertIn(f"{ticket.key} · DIFF", frame)
        self.assertIsNone(app.pending_page)

    def test_shift_d_without_a_worktree_says_so(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        app = tui.App(store, Path(self.folder.name), demo=True)
        app.selected().worktree = ""
        app.press("D")
        self.assertIn("No worktree", app.message)

    def test_diff_lines_are_coloured_by_sign(self):
        self.assertEqual(tui.diff_style("+added"), "Waiting")
        self.assertEqual(tui.diff_style("-removed"), "Needs me")
        self.assertEqual(tui.diff_style("@@ -1 +1 @@"), "accent")
        self.assertIsNone(tui.diff_style(" context"))
        self.assertIsNone(tui.diff_style("+++ b/app.txt"))


if __name__ == "__main__":
    unittest.main()
