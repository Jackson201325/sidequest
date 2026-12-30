#!/usr/bin/env python3
"""sidequest-data run: the crew worker's step and state for a ticket (the ticket folder's run.json).

Writes only <tickets folder>/KEY/run.json (SIDEQUEST_TICKETS_DIR overrides the folder).
`sidequest crew --status` and the dashboard read it.

  sidequest-data run list [--json]
  sidequest-data run APP-123 show [--json]
  sidequest-data run APP-123 set STEP STATE [--note TEXT]
  sidequest-data run APP-123 ran STEP                  exit 0: STEP already finished on this same code
  sidequest-data run APP-123 hook prompt|stop|notify|tool  (Claude Code hooks; always exits 0)
  sidequest-data run APP-123 archive                   move run.json to run.archived.json; lists drop the ticket

A review of a teammate's PR (sidequest crew --review) keeps its own record, review-run.json: `set` and `ran`
choose it by the step (read, test-local, review-app, report); show, hook and archive need --review.

Steps: start, implement, qa-local, ship-check, challenge, qa-review.
States: queued, working, waiting (on you), ready (for you), failed, idle.

The Stop hook reads Claude Code's last_assistant_message: a turn whose end asks a question is
waiting, with the question as the note; a turn that only reports is idle, with its first line.
It stays working while the worktree's `sqapp --wait` still runs.

Run from the ticket's worktree, `set` also counts finished steps under "finished": a step finishes when it
is set ready or the worker moves on to a later step. Each count keeps a fingerprint of the code (commit,
uncommitted diff and untracked files), so `ran` can tell a worker to skip a step it already ran on that code.
A second fingerprint holds only the ticket's own change (its diff from the merge-base with workspace.base_ref),
so `ran qa-review` also exits 0 when only the base branch moved, for example after a merge from main.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sidequest import app_booking, config, hidden, runs
from sidequest.qa import ticket_dir, tickets_dir
from sidequest.ticket_keys import is_key


def _git(folder, *args, data=None):
    return subprocess.run(["git", "-C", str(folder), *args], input=data, capture_output=True, check=True,
                          timeout=30).stdout


def _add_untracked(digest, folder):
    names = _git(folder, "ls-files", "-z", "--others", "--exclude-standard").split(b"\0")
    for name in filter(None, names):
        digest.update(name + b"\0")
        try:
            digest.update(hashlib.sha1((Path(folder) / name.decode()).read_bytes()).digest())
        except (OSError, UnicodeDecodeError):
            continue
    return digest.hexdigest()[:12]


def code_version(folder="."):
    """Fingerprint of the checkout's code: HEAD, the uncommitted diff and untracked files. None outside Git."""
    try:
        digest = hashlib.sha1(_git(folder, "rev-parse", "HEAD"))
        digest.update(_git(folder, "diff", "HEAD", "--binary"))
        return _add_untracked(digest, folder)
    except (OSError, subprocess.SubprocessError):
        return None


def change_version(folder=".", base=None):
    """Fingerprint of the ticket's own change: the diff from the merge-base with the base branch (patch-id,
    so line moves from a base update do not count) and untracked files. None without Git or the base."""
    try:
        start = _git(folder, "merge-base", base or config.base_ref(), "HEAD").strip().decode()
        patch = _git(folder, "patch-id", "--stable", data=_git(folder, "diff", start, "--binary"))
        return _add_untracked(hashlib.sha1(patch.split(b" ")[0]), folder)
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None


def waits_for_app():
    try:
        top = _git(".", "rev-parse", "--show-toplevel").decode().strip()
        return app_booking.is_waiting(Path(top).resolve())
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return False


def main():
    argv = sys.argv[1:]
    if argv and argv[0] == "list":
        parser = argparse.ArgumentParser(prog="sidequest-data run list")
        parser.add_argument("--json", action="store_true")
        parser.add_argument("--at", help=argparse.SUPPRESS)
        options = parser.parse_args(argv[1:])
        clock = datetime.fromisoformat(options.at) if options.at else datetime.now(timezone.utc)
        left_out = hidden.keys()
        records = [r for r in runs.all_records(tickets_dir()) if r["key"] not in left_out]
        print(json.dumps(records, indent=2) if options.json else "\n".join(runs.table(records, clock)))
        return 0
    parser = argparse.ArgumentParser(prog="sidequest-data run", description=__doc__.split("\n")[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    parser.add_argument("key")
    parser.add_argument("--at", help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="command", required=True)
    show = commands.add_parser("show")
    show.add_argument("--json", action="store_true")
    setting = commands.add_parser("set")
    setting.add_argument("step", choices=runs.STEPS + runs.REVIEW_STEPS)
    setting.add_argument("state", choices=runs.STATES)
    setting.add_argument("--note", default="")
    asked = commands.add_parser("ran")
    asked.add_argument("step", choices=runs.STEPS + runs.REVIEW_STEPS)
    event = commands.add_parser("hook")
    event.add_argument("event")
    archived = commands.add_parser("archive")
    for sub in (show, setting, asked, event, archived):
        sub.add_argument("--at", help=argparse.SUPPRESS)
    for sub in (show, event, archived):
        sub.add_argument("--review", action="store_true", help="the review of a teammate's PR")
    options = parser.parse_args(argv)
    review = getattr(options, "review", False) or getattr(options, "step", None) in runs.REVIEW_STEPS
    record_name = runs.REVIEW_FILE if review else "run.json"
    key = options.key.upper()
    at = options.at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    if options.command == "hook":
        # A failing hook must never stop or block the worker.
        try:
            payload = sys.stdin.read() if not sys.stdin.isatty() else ""
            try:
                message = json.loads(payload).get("last_assistant_message")
            except (ValueError, AttributeError):
                message = None
            if is_key(key):
                runs.hook(ticket_dir(key) / record_name, options.event, at, message,
                          app_wait=options.event == "stop" and waits_for_app())
        except (OSError, ValueError) as exc:
            print("sidequest-data run: " + str(exc), file=sys.stderr)
        return 0
    if not is_key(key):
        parser.error("expected a Jira key such as APP-123")
    path = ticket_dir(key) / record_name
    try:
        if options.command == "show":
            record = runs.read(path)
            if options.json:
                print(json.dumps(record, indent=2))
            else:
                print(runs.summary(record, datetime.fromisoformat(at)) if record else "No crew worker for " + key)
                if record and runs.finished_counts(record):
                    print("Finished: " + runs.finished_counts(record))
            return 0
        if options.command == "archive":
            target = runs.archive(path)
            if target is None:
                print("sidequest-data run: No crew worker for " + key, file=sys.stderr)
                return 1
            print("ARCHIVED " + key + " " + str(target))
            return 0
        if options.command == "ran":
            already, message = runs.ran(runs.read(path), options.step, code_version(), change_version())
            print(message)
            return 0 if already else 1
        runs.update(path, key, options.step, options.state, options.note, at, code_version(), change_version())
        print("UPDATED " + key + " " + options.step + " " + options.state + " " + str(path))
        return 0
    except (OSError, ValueError) as exc:
        print("sidequest-data run: " + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
