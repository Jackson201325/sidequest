"""Lane 8 Code reviews: teammates' PRs that are ready, and Space c starts a review worker."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from core import Store
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sidequest import runs
from queue_evidence import QueueEvidence
import tui

REVIEWS = {'generated_at': '2026-12-28T10:00:00+00:00', 'prs': [
    {'number': 12, 'ticket': 'APP-1', 'author': 'ana', 'title': 'APP-1 Totals', 'ci': 'green',
     'url': 'https://github.com/example/app/pull/12', 'created_at': '2026-12-21T10:00:00+00:00',
     'jira': {'summary': 'Fix totals', 'status': 'Ready for Code Review', 'assignee': 'Ana', 'assignee_ok': False}},
    {'number': 13, 'ticket': 'APP-1', 'author': 'ana', 'title': 'APP-1 part two', 'ci': 'failing', 'jira': {}}]}


class ReviewsTabTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(':memory:')
        self.addCleanup(self.store.close)
        plans = patch.object(tui, 'PLANS', self.root)
        plans.start()
        self.addCleanup(plans.stop)
        self.app = tui.App(self.store, self.root, demo=True)
        self.app.evidence.reviews = REVIEWS
        self.app.rebuild()
        self.app.press('8')

    def test_tab_8_lists_ready_prs_and_keeps_them_out_of_the_other_lanes(self):
        self.assertEqual(self.app.view, 'Code reviews')
        self.assertEqual([t.key for t in self.app.visible()], ['APP-1'])
        ticket = self.app.selected()
        self.assertEqual([p['number'] for p in ticket.prs], [12, 13])
        self.assertIn('ana', ticket.action)
        for view in ('All', 'AI', 'In Dev', 'Needs me', 'Waiting', 'Clarify'):
            self.assertNotIn('APP-1', [t.key for t in self.app.lane_rows(view)], view)

    def test_every_details_tab_opens_for_a_review(self):
        runs.update(self.root / 'APP-1' / 'review-run.json', 'APP-1', 'review-app', 'working', '',
                    '2026-12-28T10:00:00+00:00')
        for key, _, name in tui.TABS:
            self.app.press(key)
            self.assertTrue(self.app.details(self.app.selected()), name)
        self.assertIn('review-app', '\n'.join(self.app.views.agent_line(self.app.selected(), self.root)))
        self.assertNotEqual(self.app.agent_glyph(self.app.selected()), ' ')

    def test_space_c_starts_the_review_worker_not_the_ticket_worker(self):
        self.app.demo = False
        started = []
        with patch.object(tui.terminal_mode, 'action_mode', return_value='tmux'), \
                patch.object(self.app, 'choose', return_value=0), patch.object(tui, 'run_crew', started.append), \
                patch.object(self.app, 'background', side_effect=lambda name, label, task, *a, **k: task()):
            self.app.press(' ')
            self.app.press('c')
            runs.update(self.root / 'APP-1' / 'review-run.json', 'APP-1', 'read', 'working', '',
                        '2026-12-28T10:00:00+00:00')
            self.app.press(' ')
            self.app.press('c')
        self.assertEqual(started, [['--review', 'APP-1'], ['--review', 'APP-1', '--again']])

    def test_space_n_never_moves_a_teammates_ticket(self):
        self.app.demo = False
        self.app.workflow_factory = lambda: self.fail('started the ticket')
        self.app.press(' ')
        self.app.press('n')
        self.assertIn('Space c', self.app.message)

    def test_a_hidden_review_moves_to_the_hidden_lane(self):
        self.app.press(' ')
        self.app.press('h')
        self.assertEqual(self.app.visible(), [])
        self.app.press('7')
        self.assertEqual([t.key for t in self.app.visible()], ['APP-1'])

    def test_a_refresh_saves_reviews_and_an_old_snapshot_without_them_is_no_failure(self):
        evidence = QueueEvidence(self.store, self.root)
        evidence.finish_refresh(({'reviews': REVIEWS}, [], set()))
        self.assertEqual(QueueEvidence(self.store, self.root).reviews, REVIEWS)
        data = '{"sources": {"jira": {"jira_available": true, "tickets": []}, "prs": {"open_prs": []}}, "failures": {}}'
        updates, messages, failed = evidence.collect(lambda *a, **k: data)
        self.assertEqual((set(updates), messages, failed), ({'jira', 'prs'}, [], set()))


if __name__ == '__main__':
    unittest.main()
