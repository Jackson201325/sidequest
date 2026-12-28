"""Code reviews: teammates' PRs whose ticket is ready for review, and the worker that checks one."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sidequest import collector, config, court, crew, github, runs, skills
from sidequest.jira import client
from sidequest.snapshots import SnapshotStore
from sidequest.workspace import GitWorkspace

DATA = '/opt/sidequest/bin/sidequest-data'
AT = '2026-12-28T10:00:00+00:00'
SETTINGS = {'jira': {'site': 'https://example.atlassian.net', 'projects': ['APP']},
            'github': {'repository': 'example/app'}}


def pr(number, title, **extra):
    return dict({'number': number, 'title': title, 'url': 'https://github.com/example/app/pull/%d' % number,
                 'headRefName': 'feature/x', 'author': {'login': 'ana'}, 'isDraft': False}, **extra)


def issue(key, status, account='them'):
    return {'key': key, 'fields': {'summary': 'About ' + key, 'status': {'name': status},
                                   'assignee': {'accountId': account, 'displayName': 'Ana'}}}


class CollectionTests(unittest.TestCase):
    def setUp(self):
        for target, name, value in ((config, 'SETTINGS', SETTINGS), (collector.identity, 'GITHUB_REPO', 'example/app'),
                                    (collector.identity, 'JIRA_ACCOUNT_ID', 'me')):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def collect(self, prs, issues):
        with patch.object(github.tr, 'run_tool', return_value=json.dumps(prs)) as gh, \
                patch.object(client, 'search', side_effect=issues if callable(issues) else lambda *a: issues) as search:
            return collector.collect_reviews(), gh, search

    def test_only_prs_whose_ticket_is_ready_for_review_are_listed(self):
        rows = [pr(1, 'APP-1 ready'), pr(2, 'APP-2 in dev'), pr(3, 'APP-3 draft', isDraft=True),
                pr(4, '[WIP] APP-4'), pr(5, 'Bump rails'), pr(6, 'APP-6 taken'), pr(7, 'APP-7 mine to review'),
                pr(8, 'APP-8 fixed again', reviewDecision='CHANGES_REQUESTED'),
                pr(9, 'APP-9 approved', reviewDecision='APPROVED')]
        issues = [issue('APP-1', 'Ready for Code Review'), issue('APP-2', 'In Dev'), issue('APP-6', 'In Code Review'),
                  issue('APP-7', 'In Code Review', 'me'), issue('APP-8', 'Ready for Code Review'),
                  issue('APP-9', 'Ready for Code Review')]
        data, gh, search = self.collect(rows, issues)
        self.assertEqual([(p['number'], p['ticket'], p['author']) for p in data['prs']],
                         [(1, 'APP-1', 'ana'), (7, 'APP-7', 'ana'), (8, 'APP-8', 'ana')])
        self.assertEqual(data['prs'][0]['jira']['status'], 'Ready for Code Review')
        argv = gh.call_args[0][0]
        self.assertIn('-author:', argv[argv.index('--search') + 1])
        jql = search.call_args[0][0]
        self.assertNotIn('APP-3', jql)
        self.assertNotIn('APP-4', jql)

    def test_a_key_jira_does_not_know_drops_out_and_the_others_stay(self):
        def search(jql, *_):
            if 'APP-404' in jql:
                raise client.JiraError('Jira HTTP 400', 400)
            return [issue('APP-1', 'Ready for Code Review')] if '"APP-1"' in jql else []
        data, _, _ = self.collect([pr(1, 'APP-1 a'), pr(2, 'APP-404 b')], search)
        self.assertEqual([p['ticket'] for p in data['prs']], ['APP-1'])

        def offline(*_):
            raise client.JiraError('Jira HTTP 503', 503)
        with self.assertRaises(client.JiraError):
            self.collect([pr(1, 'APP-1 a')], offline)

    def test_a_failed_reviews_source_keeps_its_data_and_date(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(collector, 'collect_prs', return_value={'enabled': True, 'open_prs': []}), \
                patch.object(collector, 'collect_jira',
                             return_value={'enabled': True, 'jira_available': True, 'tickets': []}):
            with patch.object(collector, 'collect_reviews', return_value={'enabled': True, 'prs': [{'number': 1}]}):
                first = collector.collect(folder)
            with patch.object(collector, 'collect_reviews', side_effect=RuntimeError('HTTP 401')):
                second = collector.collect(folder)
        self.assertEqual(second['sources']['reviews'], first['sources']['reviews'])
        self.assertIn('reviews', second['failures'])

    def test_ready_statuses(self):
        self.assertTrue(court.ready_for_review('ready for code review', False))
        self.assertTrue(court.ready_for_review('In Code Review', True))
        for status, mine in (('In Code Review', False), ('In Dev', True), ('Approved', False), ('', None)):
            self.assertFalse(court.ready_for_review(status, mine), status)


class RecordTests(unittest.TestCase):
    def test_review_progress_has_its_own_file_and_never_enters_the_ticket_pipeline(self):
        with tempfile.TemporaryDirectory() as folder:
            run = lambda *args, text='': subprocess.run(
                [sys.executable, '-B', str(ROOT / 'bin/sidequest-run.py'), *args], capture_output=True, text=True,
                input=text, env={'SIDEQUEST_TICKETS_DIR': folder, 'PATH': '/usr/bin:/bin', 'HOME': folder,
                                 'SIDEQUEST_CONFIG': str(ROOT / 'tests/fixture-config.json')}, cwd=folder)
            self.assertEqual(run('APP-1', 'set', 'test-local', 'working').returncode, 0)
            path = Path(folder) / 'APP-1' / 'review-run.json'
            self.assertEqual(runs.read(path)['step'], 'test-local')
            self.assertFalse((Path(folder) / 'APP-1' / 'run.json').exists())
            self.assertEqual(runs.all_records(Path(folder)), [])
            run('APP-1', 'hook', 'stop', '--review', text=json.dumps({'last_assistant_message': 'Post these?'}))
            self.assertEqual(runs.read(path)['state'], 'waiting')
            self.assertIn('test-local', run('APP-1', 'show', '--review').stdout)
            self.assertEqual(run('APP-1', 'archive', '--review').returncode, 0)
            self.assertFalse(path.exists())


class DispatchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tickets = Path(folder.name)
        self.launched = []
        self.prs = {'APP-1': [{'number': 12, 'author': 'ana', 'url': 'https://github.com/example/app/pull/12'}]}

    def dispatch(self, keys, **options):
        return crew.dispatch_reviews(keys, self.prs, lambda key, number: '/w/review-' + key, self.tickets,
                                     lambda *args: self.launched.append(args), DATA, AT, **options)

    def test_a_listed_review_starts_a_worker_and_queues_its_record(self):
        lines, skipped = self.dispatch(['APP-1'])
        self.assertFalse(skipped, lines)
        key, path, prompt = self.launched[0]
        self.assertEqual((key, path), ('APP-1', '/w/review-APP-1'))
        self.assertIn('#12', prompt)
        record = runs.read(self.tickets / 'APP-1' / 'review-run.json')
        self.assertEqual((record['step'], record['state']), ('read', 'queued'))

    def test_unlisted_fork_and_running_reviews_are_skipped(self):
        self.prs['APP-2'] = [{'number': 13, 'author': 'eve', 'is_cross_repository': True}]
        self.dispatch(['APP-1'])
        lines, skipped = self.dispatch(['APP-1', 'APP-2', 'APP-3'])
        self.assertTrue(skipped)
        self.assertEqual(len(self.launched), 1)
        self.assertIn('already queued', lines[0])
        self.assertIn('fork', lines[1])
        self.assertIn('not in the Code reviews list', lines[2])
        self.dispatch(['APP-1'], again=True)
        self.dispatch(['APP-1'], alive=lambda key: False)
        self.assertEqual(len(self.launched), 3)

    def test_dry_run_changes_nothing(self):
        lines, _ = crew.dispatch_reviews(['APP-1'], self.prs, lambda *a: self.fail('created a worktree'), self.tickets,
                                         lambda *a: self.fail('launched'), DATA, AT, dry_run=True)
        self.assertIn('would review APP-1', lines[0])
        self.assertEqual(list(self.tickets.iterdir()), [])

    def test_a_failed_worktree_is_reported_and_leaves_no_queued_record(self):
        def broken(key, number):
            raise RuntimeError('Git command failed: fatal: no such ref')
        lines, skipped = crew.dispatch_reviews(['APP-1'], self.prs, broken, self.tickets, None, DATA, AT)
        self.assertTrue(skipped)
        self.assertIn('no such ref', lines[0])
        self.assertIsNone(runs.read(self.tickets / 'APP-1' / 'review-run.json'))

    def test_the_prompt_checks_locally_and_on_the_review_app_and_double_checks_findings(self):
        prompt = crew.review_prompt('APP-1', self.prs['APP-1'], DATA)
        for text in (DATA + ' skill review', 'set test-local working', 'set review-app working', 'set report ready',
                     DATA + ' review-app --pr 12', 'Never post', 'conversation'):
            self.assertIn(text, prompt)
        hooks = crew.worker_command('claude', 'APP-1', DATA, review=True)
        self.assertIn('hook stop --review', hooks)
        self.assertNotIn('--after-stop', hooks)

    def test_the_reviewer_uses_the_window_that_sidequest_up_gives_its_worktree(self):
        from sidequest import sync
        spec = importlib.util.spec_from_file_location('crew_cli_window', ROOT / 'bin/sidequest-crew.py')
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        opened = []

        class Flow:
            def agent(self, name, path, prompt, focus=True):
                opened.append(name)
                return type('Result', (), {'message': ''})
        cli.worker_launcher(Flow(), 'claude', DATA, 'review')('APP-1', '/w/review-APP-1', 'prompt')
        windows = sync.layout({}, [('/repo', 'main'), ('/w/review-APP-1', None)], [], '/w')
        self.assertEqual(opened, [windows[-1].name])

    def test_the_cli_reads_the_list_from_the_snapshot(self):
        spec = importlib.util.spec_from_file_location('crew_cli_reviews', ROOT / 'bin/sidequest-crew.py')
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        with tempfile.TemporaryDirectory() as folder, patch.object(cli, 'SNAPSHOTS', Path(folder)), \
                patch.object(cli, 'tickets_dir', lambda: self.tickets), patch('builtins.print') as shown:
            SnapshotStore(folder).publish({'reviews': {'generated_at': AT, 'prs': [
                {'number': 12, 'ticket': 'APP-1', 'author': 'ana', 'title': 'Totals'}]}})
            with patch.object(sys, 'argv', ['crew', '--review', 'APP-1', '--dry-run']):
                self.assertEqual(cli.main(), 0)
            self.assertIn('would review APP-1', shown.call_args[0][0])
            with patch.object(sys, 'argv', ['crew', '--review']):
                self.assertEqual(cli.main(), 0)
            self.assertIn('#12', shown.call_args[0][0])


class WorktreeTests(unittest.TestCase):
    def test_the_pr_head_is_checked_out_detached_beside_the_other_worktrees(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            git = lambda where, *args: subprocess.run(
                ['git', '-C', str(where), '-c', 'user.name=T', '-c', 'user.email=t@example.com', *args],
                check=True, capture_output=True, text=True).stdout.strip()
            origin, repo = root / 'origin', root / 'repo'
            origin.mkdir()
            git(origin, 'init', '-q', '-b', 'main')
            git(origin, 'commit', '-q', '--allow-empty', '-m', 'base')
            git(root, 'clone', '-q', str(origin), str(repo))
            git(origin, 'checkout', '-q', '-b', 'feature/APP-1-x')
            git(origin, 'commit', '-q', '--allow-empty', '-m', 'change')
            head = git(origin, 'rev-parse', 'HEAD')
            git(origin, 'update-ref', 'refs/pull/12/head', head)
            (repo / '.env').write_text('LOCAL=1\n')
            workspace = GitWorkspace(repo, root / 'trees', copy_files=['.env'])
            path = workspace.review_worktree('APP-1', 12)
            self.assertEqual(path, str(root / 'trees' / 'review-APP-1'))
            self.assertEqual(git(path, 'rev-parse', 'HEAD'), head)
            self.assertEqual(git(path, 'branch', '--show-current'), '')
            self.assertTrue((Path(path) / '.env').is_file())
            (Path(path) / 'notes.txt').write_text('keep')
            self.assertEqual(workspace.review_worktree('APP-1', 12), path)
            self.assertTrue((Path(path) / 'notes.txt').is_file())
            (root / 'trees' / 'review-APP-2').mkdir()
            with self.assertRaisesRegex(RuntimeError, 'already exists'):
                workspace.review_worktree('APP-2', 12)


class SkillTests(unittest.TestCase):
    def test_the_review_skill_covers_both_checks_and_the_missing_context_rule(self):
        text = skills.instructions('review')
        for part in ('review-app --pr', 'Always test locally', 'code-review.md', 'conversation'):
            self.assertIn(part, text)
        self.assertIn('Before you say that something is wrong', (ROOT / 'agents/RULES.md').read_text())


if __name__ == '__main__':
    unittest.main()
