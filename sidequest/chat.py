"""The team chat check that `sidequest up` starts (workspace.chat): last read time, digests, ticket notes.

Sidequest never reads or sends chat messages. An agent reads them with its own connector or browser
tool (the sidequest-chat skill) and stores what it found through `sidequest-data chat`. The last read
time moves only when the agent reports a finished read, so a failed or stopped read loses nothing.
"""
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import shlex
import tempfile

from sidequest.sync import Window

FIRST_READ = timedelta(hours=24)
WINDOW = 'chat'
DATA = Path(__file__).resolve().parents[1] / 'bin/sidequest-data'


def read_since(state_path, now):
    """(start of the next read, True when there was no earlier read)."""
    try:
        return datetime.fromisoformat(json.loads(Path(state_path).read_text())['last_read']), False
    except (OSError, ValueError, KeyError, TypeError):
        return now - FIRST_READ, True


def mark_read(state_path, until, now):
    """Record a finished read up to `until` (ISO time); refuse a time after now or before the last read."""
    try:
        moment = datetime.fromisoformat(until)
    except ValueError:
        raise ValueError('--until must be an ISO time such as 2026-11-17T09:00:00+00:00') from None
    if moment.tzinfo is None:
        raise ValueError('--until needs a UTC offset, as `chat since` prints it')
    if moment > now + timedelta(minutes=1):
        raise ValueError('--until is after now; use the until time that `chat since` printed')
    start, first = read_since(state_path, now)
    if not first and moment < start:
        raise ValueError('--until is before the last read (' + start.isoformat() + ')')
    _write(Path(state_path), json.dumps({'last_read': moment.isoformat()}) + '\n')
    return moment


def append(path, heading, text):
    """Append `## heading` and the text to a Markdown file; refuse empty text."""
    body = (text or '').strip()
    if not body:
        raise ValueError('nothing to save: the text on standard input is empty')
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as handle:
        handle.write(('\n' if path.stat().st_size else '') + '## ' + heading + '\n\n' + body + '\n')
    return path


def window(chat, offline, agent_command, cwd):
    """The `chat` window that `sidequest up` opens to run the read, or None."""
    if not chat or offline:
        return None
    prompt = ('Read the team chat since the last read (use the sidequest-chat skill: run `'
              + str(DATA) + ' skill chat` and follow it)')
    argv = shlex.split(agent_command or 'claude') + [prompt]
    return Window(WINDOW, str(cwd), shlex.join(argv), stay=True)


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + '.')
    with os.fdopen(handle, 'w') as stream:
        stream.write(text)
    os.replace(temporary, path)
