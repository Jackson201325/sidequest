"""Tickets the person hid in the dashboard (Space h). Read-only view of its Store's "@hidden" entry."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from sidequest import config
from sidequest.ticket_keys import pr_ticket

DATABASE = config.DATA_DIR / "tickets.sqlite3"


def keys(path=None):
    """The hidden ticket keys; an empty set when the dashboard never ran or its database cannot be read."""
    path = Path(path or DATABASE)
    if not path.is_file():
        return set()
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("SELECT data FROM local WHERE key='@hidden'").fetchone()
        return set(json.loads(row[0]).get("keys", [])) if row else set()
    except (sqlite3.Error, ValueError, AttributeError):
        return set()


def filter_snapshot(data, hidden_keys):
    """A copy of a snapshot for agents: hidden tickets and their PRs left out, with only their count.
    The stored snapshot and the dashboard keep everything."""
    hidden_keys = {key.upper() for key in hidden_keys}
    known = {key.rsplit("-", 1)[0] for key in hidden_keys} | {p.upper() for p in config.get("jira", "projects", [])}

    def theirs(row):
        return isinstance(row, dict) and str(row.get("key") or pr_ticket(row, known) or "").upper() in hidden_keys

    sources = {}
    for name, source in ((data or {}).get("sources") or {}).items():
        if isinstance(source, dict) and hidden_keys:
            source = dict(source)
            for field in ("tickets", "open_prs", "prs"):
                if isinstance(source.get(field), list):
                    source[field] = [row for row in source[field] if not theirs(row)]
        sources[name] = source
    return dict(data or {}, sources=sources, hidden_left_out=len(hidden_keys))
