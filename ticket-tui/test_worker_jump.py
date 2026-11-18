"""In the AI tab or AI mode, w goes to the crew worker's own pane; elsewhere it opens the ticket's window."""
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from core import Store
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sidequest import runs
from sidequest.terminal import LaunchResult
import tui


class Flow:
    def __init__(self, pane=True):
        self.pane, self.focused, self.opened = pane, [], []

    def focus(self, role):
        self.focused.append(role)
        return LaunchResult(message="Switched to the pane") if self.pane else None

    def open(self, key, path):
        self.opened.append(key)
        return LaunchResult(message="Switched to the window")


class WorkerJumpTests(unittest.TestCase):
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
        runs.update(self.root / self.ticket.key / "run.json", self.ticket.key, "qa-local", "waiting", "Q2",
                    "2026-11-11T10:00:00+00:00")

    def jump(self, *keys):
        for key in keys:
            self.app.press(key)
        deadline = time.monotonic() + 3
        while self.app.jobs and time.monotonic() < deadline:
            self.app.drain()
        self.app.drain()

    def test_w_in_the_ai_tab_goes_to_the_worker_pane(self):
        self.jump("i", "w")
        self.assertEqual((self.flow.focused, self.flow.opened), (["crew-worker:" + self.ticket.key], []))

    def test_without_a_worker_pane_w_falls_back_to_the_window(self):
        self.flow.pane = False
        self.jump("i", "w")
        self.assertEqual(self.flow.opened, [self.ticket.key])

    def test_w_in_a_ticket_lane_still_opens_the_window(self):
        self.jump("w")
        self.assertEqual((self.flow.focused, self.flow.opened), ([], [self.ticket.key]))


if __name__ == "__main__":
    unittest.main()
