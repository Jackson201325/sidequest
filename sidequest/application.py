"""Workspace use cases shared by CLI and TUI; no curses or UI model dependency."""
from dataclasses import replace
from pathlib import Path
import shlex
import shutil

from sidequest.repository import repository_from
from sidequest.terminal_mode import action_mode, session_name
from sidequest.terminal import ShellTerminal, TmuxTerminal, agent_argv, run_command
from sidequest.workspace import GitWorkspace
from sidequest.herdr import HerdrTerminal


class WorkspaceWorkflow:
    def __init__(self, workspace, terminal, agent_command='claude'):
        self.workspace, self.terminal = workspace, terminal
        self.agent_command = agent_command

    def prepare(self, key, summary, issue_type='', prefix=None, base=None, apply=False):
        plan = self.workspace.preview(key, summary, issue_type, prefix, base)
        return self.workspace.apply(plan) if apply else plan.result()

    def start(self, key, summary, issue_type='', prefix=None, base=None, window=False):
        """Create/reuse the worktree, then open it: its own window when asked and the terminal has
        windows (tmux), else a foreground shell (the CLI --open contract)."""
        ready = self.prepare(key, summary, issue_type, prefix, base, apply=True)
        opener = getattr(self.terminal, 'start_window', None) if window else None
        launched = opener(key, ready['path']) if opener else self.terminal.launch(key, ready['path'], foreground=True)
        return replace(launched, key=key, workspace=ready)

    def open(self, key, path):
        return self.terminal.launch(key, path)

    def agent(self, key, path, prompt, focus=True):
        return self.terminal.launch(key, path, agent_argv(prompt, self.agent_command), focus=focus)

    def send(self, role, text):
        """(sent, note): the person's text pasted into a crew pane and submitted, or why it was not."""
        sender = getattr(self.terminal, 'send_text', None)
        if sender is None:
            return False, 'Sending to a worker needs tmux'
        return (True, '') if sender(role, text) else (False, 'No open worker pane · Space c starts one')

    def send_key(self, role, key, literal=False):
        """(sent, note): one key the person pressed, sent to a crew pane, or why it was not."""
        sender = getattr(self.terminal, 'send_key', None)
        if sender is None:
            return False, 'Sending to a worker needs tmux'
        return (True, '') if sender(role, key, literal) else (False, 'No open worker pane · Space c starts one')

    def capture(self, role, lines=200):
        """(text, note): the tail of a crew pane, or None and why there is none. Read-only."""
        reader = getattr(self.terminal, 'capture', None)
        if reader is None:
            return None, 'Live view needs tmux'
        text = reader(role, lines)
        return (text, '') if text is not None else (None, 'No open worker pane · Space c starts one')


def build_workflow(settings, environ, run=run_command):
    """Capture explicit settings once; select only managed terminals with caller context."""
    values = dict(settings.get('workspace', {}))
    workspace = GitWorkspace(repository_from(environ, settings) or '.',
                             values.get('worktrees_dir'), values.get('base_ref') or 'origin/main',
                             shlex.split(values.get('copy_files') or ''))
    shell = environ.get('SHELL') or '/bin/sh'
    mode = action_mode(environ, settings)
    if mode not in ('shell', 'tmux', 'herdr'):
        raise ValueError('workspace.terminal must be auto, shell, tmux or herdr')
    if mode == 'tmux':
        if not environ.get('TMUX'):
            raise RuntimeError('Run Sidequest inside tmux to use workspace.terminal=tmux')
        terminal = TmuxTerminal(run, session_name(values, environ.get('SIDEQUEST_PROJECT')), shell)
    elif mode == 'herdr':
        shell = shutil.which('zsh', path=environ.get('PATH'))
        if not shell:
            raise RuntimeError('Herdr requires zsh; install zsh and configure Herdr terminal.default_shell to use it')
        home = Path(environ.get('HOME') or Path.home())
        # The same folder as config.STATE_DIR, from this workflow's own environment.
        state = Path(environ.get('XDG_STATE_HOME') or home / '.local/state') / 'sidequest'
        if environ.get('SIDEQUEST_PROJECT'):
            state = state / 'projects' / environ['SIDEQUEST_PROJECT']
        state = Path(environ.get('SIDEQUEST_STATE_DIR') or state) / 'launches'
        terminal = HerdrTerminal(run, environ, shell, state)
        terminal.require_context()
    else:
        terminal = ShellTerminal(shell)
    return WorkspaceWorkflow(workspace, terminal, values.get('agent_command', 'claude'))
