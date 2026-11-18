"""sidequest up opens no window for a ticket hidden in the dashboard (Space h)."""
import importlib.util
import sys
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sidequest import sync

WORKTREES = [('/p/app', 'main'), ('/p/APP-3-c', 'feature/APP-3-c'), ('/p/APP-1-a', 'fix/APP-1-a'),
             ('/p/APP-9-z', 'feature/APP-9-z')]
EXTRAS = [{'name': 'queue', 'command': 'sidequest', 'at': 'start', 'stay': True}]


def load_up():
    spec = importlib.util.spec_from_file_location('sidequest_up_hidden', ROOT / 'bin/sidequest-up.py')
    module = importlib.util.module_from_spec(spec)
    with unittest.mock.patch.object(sys, 'argv', ['sidequest-up.py']):
        spec.loader.exec_module(module)
    return module


class HiddenWindowTests(unittest.TestCase):
    def test_layout_leaves_hidden_tickets_out_and_keeps_main_and_extras(self):
        windows = sync.layout({}, WORKTREES, EXTRAS, '/p', hidden={'APP-3', 'APP-9'})
        self.assertEqual([w.name for w in windows], ['queue', 'Main', 'APP-1'])
        self.assertEqual([w.name for w in sync.layout({}, WORKTREES, EXTRAS, '/p')],
                         ['queue', 'Main', 'APP-1', 'APP-3', 'APP-9'])

    def test_sidequest_up_reads_the_dashboard_hidden_list(self):
        up = load_up()
        with unittest.mock.patch.object(up, 'parse_worktrees', return_value=WORKTREES), \
                unittest.mock.patch.object(up.subprocess, 'run'), \
                unittest.mock.patch.object(up.sync, 'remember_order', return_value={}), \
                unittest.mock.patch.object(up.hidden, 'keys', return_value={'APP-1'}):
            _, windows = up.session_windows({}, '/p/app', save=False)
        self.assertNotIn('APP-1', [w.name for w in windows])
        self.assertIn('APP-3', [w.name for w in windows])


if __name__ == '__main__':
    unittest.main()
