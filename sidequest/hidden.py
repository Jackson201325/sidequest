"""Tickets the person hid in the dashboard (Space h). Read-only view of its Store's "@hidden" entry."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from sidequest import config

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
