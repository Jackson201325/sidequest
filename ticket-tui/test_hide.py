"""Space h hides the selected ticket from every lane and AI mode; tab 7 Hidden lists them and Space h unhides."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from core import Store
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sidequest import runs
import tui


class HideTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = Store(':memory:')
        self.addCleanup(self.store.close)
        self.plans = patch.object(tui, 'PLANS', self.root)
        self.plans.start()
        self.addCleanup(self.plans.stop)
        self.app = tui.App(self.store, self.root, demo=True)
        self.ticket = self.app.selected()

    def keys(self, view):
        self.app.press(str(tui.VIEWS.index(view) + 1))
        return [t.key for t in self.app.visible()]

    def test_space_h_hides_the_ticket_in_every_lane_and_ai_mode_and_remembers_it(self):
        key = self.ticket.key
        runs.update(self.root / key / 'run.json', key, 'implement', 'waiting', '', '2026-11-11T10:00:00+00:00')
        self.app.press(' ')
        self.app.press('h')
        self.assertIn('Hid ' + key, self.app.message)
        for view in tui.VIEWS:
            if view != 'Hidden':
                self.assertNotIn(key, self.keys(view), view)
        again = tui.App(self.store, self.root, demo=True)
        self.assertNotIn(key, [t.key for t in again.lane_rows('All')])

    def test_a_hidden_worker_outside_the_queue_also_leaves_ai_mode(self):
        runs.update(self.root / 'APP-77' / 'run.json', 'APP-77', 'implement', 'working', '', '2026-11-11T10:00:00+00:00')
        self.assertIn('APP-77', self.keys('AI'))
        while self.app.selected().key != 'APP-77':
            self.app.press('j')
        self.app.press(' ')
        self.app.press('h')
        self.assertNotIn('APP-77', self.keys('AI'))
        self.assertEqual(self.keys('Hidden'), ['APP-77'])

    def test_the_hidden_tab_lists_hidden_tickets_and_space_h_brings_one_back(self):
        key = self.ticket.key
        self.assertEqual(self.keys('Hidden'), [])
        self.app.press('1')
        self.app.press(' ')
        self.app.press('h')
        self.app.press('7')
        self.assertEqual(self.app.view, 'Hidden')
        self.assertEqual([t.key for t in self.app.visible()], [key])
        self.assertTrue(any(line.startswith('Hidden') for line in self.app.summary_card(self.app.selected())))
        self.app.press(' ')
        self.app.press('h')
        self.assertIn('Unhid ' + key, self.app.message)
        self.assertEqual([t.key for t in self.app.visible()], [])
        self.assertIn(key, self.keys('All'))
        self.assertFalse(any(line.startswith('Hidden') for line in self.app.summary_card(self.ticket)))


if __name__ == '__main__':
    unittest.main()
