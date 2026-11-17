"""The team chat check: `sidequest-data chat` keeps the last read time, digests and ticket notes."""
from datetime import datetime, timedelta, timezone
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class ChatHelperTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='sq-chat-')
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.settings = self.home / 'settings.json'
        self.settings.write_text(json.dumps({'identity': {'timezone': 'UTC'}, 'workspace': {'chat': 'teams'}}))

    def chat(self, *args, stdin=''):
        env = {key: value for key, value in os.environ.items() if not key.startswith('SIDEQUEST_')}
        env.update(HOME=str(self.home), SIDEQUEST_CONFIG=str(self.settings), SIDEQUEST_STATE_DIR=str(self.home / 'state'),
                   SIDEQUEST_DATA_DIR=str(self.home / 'data'), SIDEQUEST_TICKETS_DIR=str(self.home / 'tickets'),
                   PYTHONDONTWRITEBYTECODE='1')
        return subprocess.run([sys.executable, '-B', str(ROOT / 'bin/sidequest-data'), 'chat', *args],
                              cwd=self.home, env=env, input=stdin, capture_output=True, text=True)

    def fields(self, ran):
        self.assertEqual(ran.returncode, 0, ran.stderr)
        return dict(line.split(': ', 1) for line in ran.stdout.splitlines() if ': ' in line)

    def test_first_read_covers_the_last_day_and_done_moves_the_start(self):
        first = self.fields(self.chat('since'))
        self.assertEqual(first['chat'], 'Microsoft Teams')
        until = datetime.fromisoformat(first['until'])
        self.assertEqual(until - datetime.fromisoformat(first['since'].split(' ')[0]), timedelta(hours=24))
        done = self.chat('done', '--until', first['until'])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.fields(self.chat('since'))['since'], first['until'])

    def test_a_failed_read_keeps_the_start(self):
        first = self.fields(self.chat('since'))
        self.chat('done', '--until', first['until'])
        future = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(timespec='seconds')
        self.assertEqual(self.chat('done', '--until', future).returncode, 1, 'a time after now is refused')
        older = (datetime.fromisoformat(first['until']) - timedelta(hours=1)).isoformat(timespec='seconds')
        self.assertEqual(self.chat('done', '--until', older).returncode, 1, 'the start never moves back')
        self.assertEqual(self.chat('done', '--until', 'yesterday').returncode, 1)
        self.assertEqual(self.fields(self.chat('since'))['since'], first['until'])

    def test_digest_and_ticket_notes_are_appended_outside_the_repository(self):
        saved = self.chat('save', stdin='- Alex (09:12): APP-12 should skip archived rewards\n')
        self.assertEqual(saved.returncode, 0, saved.stderr)
        digests = list((self.home / 'data/chat').glob('*.md'))
        self.assertEqual(len(digests), 1)
        self.chat('save', stdin='- Sam (10:00): deploy freeze on Friday\n')
        text = digests[0].read_text()
        self.assertIn('archived rewards', text)
        self.assertIn('deploy freeze', text)
        note = self.chat('ticket', 'app-12', stdin='- Alex (09:12): skip archived rewards\n')
        self.assertEqual(note.returncode, 0, note.stderr)
        self.assertIn('skip archived rewards', (self.home / 'tickets/APP-12/chat.md').read_text())
        self.assertEqual(self.chat('ticket', 'not-a-key', stdin='x').returncode, 2)
        self.assertEqual(self.chat('save', stdin='  \n').returncode, 1, 'an empty digest is refused')

    def test_without_a_team_chat_nothing_is_read(self):
        self.settings.write_text(json.dumps({}))
        ran = self.chat('since')
        self.assertEqual(ran.returncode, 1)
        self.assertIn('workspace.chat', ran.stderr)


class ChatWindowTests(unittest.TestCase):
    def test_up_opens_a_chat_window_only_online_with_a_team_chat(self):
        from sidequest import chat
        window = chat.window('teams', offline=False, agent_command='claude --chrome', cwd='/repo')
        self.assertEqual((window.name, window.path, window.stay), ('chat', '/repo', True))
        self.assertTrue(window.command.startswith('claude --chrome '), window.command)
        self.assertIn('sidequest-data', window.command)
        self.assertIn('skill chat', window.command)
        self.assertIsNone(chat.window('teams', offline=True, agent_command='claude', cwd='/repo'))
        self.assertIsNone(chat.window('', offline=False, agent_command='claude', cwd='/repo'))


    @unittest.skipUnless(shutil.which('tmux'), 'tmux is not installed')
    def test_an_offline_up_says_it_skips_the_chat_read(self):
        with tempfile.TemporaryDirectory(prefix='sq-chat-up-') as folder:
            home = Path(folder).resolve()
            repo = home / 'repo'
            subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)
            settings = home / 'settings.json'
            settings.write_text(json.dumps({'workspace': {'repository': str(repo), 'terminal': 'tmux',
                                                          'tmux_session': 'proj', 'chat': 'teams'}}))
            env = {k: v for k, v in os.environ.items() if not k.startswith(('SIDEQUEST_', 'TMUX'))}
            env.update(SIDEQUEST_CONFIG=str(settings), SIDEQUEST_STATE_DIR=str(home / 'state'),
                       SIDEQUEST_DATA_DIR=str(home / 'data'), HOME=str(home), TMUX_TMPDIR=str(home / 'tmux'))
            (home / 'tmux').mkdir()
            ran = subprocess.run([sys.executable, '-B', str(ROOT / 'bin/sidequest'), 'up', '-n', '--dry-run'],
                                 cwd=repo, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
            self.assertIn('Dry run: nothing changed.', ran.stdout, ran.stderr)
            self.assertIn('chat     skipped with --offline', ran.stdout)
            self.assertNotIn('window   chat', ran.stdout)

if __name__ == '__main__':
    unittest.main()
