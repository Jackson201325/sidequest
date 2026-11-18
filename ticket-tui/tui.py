#!/usr/bin/env python3
"""Sidequest: local worktrees, a Jira and GitHub queue, environments and your day."""

import argparse
from collections import namedtuple
import curses
import json
import os
import queue
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sidequest.access import AccessFailure, dashboard_text, failure_for
from sidequest import config
from sidequest import app_booking, crew, qa, runs, terminal_mode
from sidequest import terminal
from sidequest.application import build_workflow

from core import Store, Ticket, now, parse_time, rank, tickets_from
from sidequest.environments import fetch_environments
from sidequest.ticket_keys import branch_keys, is_key, linked_ticket
from sidequest import reconcile
from sidequest.worktrees import parse_worktrees
from worklog import collect_worklog
from workflow import stage_context
from sorting import DATE_SORTS, SORT_MODES, activity_date, last_commit, ordered
from layout import (EVENT_INDENT, HEAVY, LIGHT, TONE, border, card, columns, lane_tab, menu_box, pipeline_header, pipeline_row, pr_glyph_offset,
                    relative, scroll_label, table_header, table_row, panel_rects)
import standup
import branch_state
from queue_evidence import EVERY, QueueEvidence
from detail_views import DetailViews, readable_date, source_age, wrap  # noqa: F401 - readable_date is public

WORKFLOW = Path(__file__).resolve().parents[1]
ROOT = Path(config.workspace_repository() or WORKFLOW).expanduser().resolve()
VIEWS = ["All", "AI", "In Dev", "Needs me", "Waiting", "Clarify", "Hidden"]
# Right-pane views: key, tab label, internal name.
TABS = [("a", "Activity", "Activity"), ("i", "AI", "AI"), ("p", "Plan", "Plan"), ("d", "Updates", "Updates"),
        ("c", "Questions", "Questions"), ("m", "Meetings", "Meetings"), ("v", "Overview", "Overview"),
        ("s", "Work log", "Work log"), ("f", "Flow", "Workflow"), ("u", "Standup", "Standup")]
TAB_KEYS = {key: name for key, _, name in TABS}
# Optional per-ticket plans stay outside this source tree.
PLANS = qa.tickets_dir()
# The LIVE box reads the worker's pane this often (seconds), keeping this many lines for P.
LIVE_EVERY, LIVE_LINES = 2.0, 200
AI_GROUPS = ("NEEDS YOU", "WORKING", "WITH OTHERS", "NO WORKER")
# Bottom bar. On narrow terminals descriptions shorten first, then MOVE is dropped, then DO.
# (key, description, short description used when the terminal is narrow)
FOOTER = [("MOVE", [("j/k", "tickets", ""), ("h/l", "pane", ""), ("1-7", "lane", ""), ("/", "search", "search")]),
          ("DO", [("Space", "open menu", "menu"), ("w", "go to worktree", "work"), ("r", "refresh", "refresh"),
                  ("o", "sort", "sort"), ("+/-", "resize sections", "size")]),
          ("", [("?", "help", "help"), ("q", "quit", "quit")])]
SPACE_MENU = [("Open", [("j", "Jira"), ("o", "PR"), ("w", "worktree"), ("s", "agent")]),
              ("Work", [("n", "create/open local worktree"), ("c", "crew worker"), ("C", "crew manager"),
                       ("M", "meeting"), ("x", "clean worker"), ("h", "hide/unhide")])]
CREW = WORKFLOW / 'bin' / 'sidequest-crew.py'
DATA_CLI = WORKFLOW / 'bin' / 'sidequest-data.py'
MEETING = WORKFLOW / 'bin' / 'sidequest-meeting.py'
AI_HIDDEN_STATUSES = ("blocked",)


def run_crew(args):
    """Run `sidequest crew` (the same checks as the shell command); its last line is the result."""
    try:
        done = subprocess.run([sys.executable, '-B', str(CREW), *args], capture_output=True, text=True,
                              timeout=120, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 'sidequest crew timed out; check sidequest crew --status before starting it again'
    lines = [line.strip() for line in (done.stdout + done.stderr).splitlines() if line.strip()]
    return (lines[-1] if lines else 'sidequest crew exited with status ' + str(done.returncode))[:200]


def run_archive(key):
    """Archive a ticket's worker record through `sidequest-data run`, the only writer of run.json."""
    try:
        done = subprocess.run([sys.executable, '-B', str(DATA_CLI), 'run', key, 'archive'], capture_output=True,
                              text=True, timeout=30, stdin=subprocess.DEVNULL,
                              env=dict(os.environ, SIDEQUEST_TICKETS_DIR=str(PLANS)))
    except subprocess.TimeoutExpired:
        return 'sidequest-data run archive timed out'
    if done.returncode == 0:
        return f'Archived the worker record for {key} (run.archived.json)'
    lines = [line.strip() for line in (done.stdout + done.stderr).splitlines() if line.strip()]
    return (lines[-1] if lines else 'sidequest-data run exited with status ' + str(done.returncode))[:200]


PANE_KEYS = {"\n": "Enter", "\r": "Enter", "\x1b": "Escape", "\x7f": "BSpace", "\x08": "BSpace", "\t": "Tab",
             curses.KEY_ENTER: "Enter", curses.KEY_BACKSPACE: "BSpace", curses.KEY_UP: "Up", curses.KEY_DOWN: "Down",
             curses.KEY_LEFT: "Left", curses.KEY_RIGHT: "Right", curses.KEY_HOME: "Home", curses.KEY_END: "End",
             curses.KEY_DC: "DC", curses.KEY_PPAGE: "PPage", curses.KEY_NPAGE: "NPage", curses.KEY_BTAB: "BTab"}
LEAVE_INPUT = "\x1d"  # Ctrl-]: Esc must reach the agent, which uses it to interrupt


def pane_key(key):
    """(tmux key, literal) for a key read by curses in input mode, or None for a key not sent."""
    if key in PANE_KEYS:
        return PANE_KEYS[key], False
    if isinstance(key, str) and len(key) == 1:
        if 1 <= ord(key) <= 26:
            return "C-" + chr(ord(key) + 96), False
        return (key, True) if ord(key) >= 32 else None
    return None


def diff_style(line):
    """The style of a diff line in the D pager: added, removed, hunk header, or None."""
    if line.startswith(("+++", "---")):
        return None
    return "accent" if line.startswith("@@") else {"+": "Waiting", "-": "Needs me"}.get(line[:1])


def run_answer(key, qid, text):
    """Record an answer through `sidequest-data questions`, the only writer of questions.md; '' when done."""
    try:
        done = subprocess.run([sys.executable, '-B', str(DATA_CLI), 'questions', key, 'answer', qid, text,
                               '--by', config.get('identity', 'display_name', 'You'), '--via', 'dashboard'],
                              capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
                              env=dict(os.environ, SIDEQUEST_TICKETS_DIR=str(PLANS)))
    except subprocess.TimeoutExpired:
        return 'sidequest-data questions timed out'
    if done.returncode == 0:
        return ''
    lines = [line.strip() for line in (done.stdout + done.stderr).splitlines() if line.strip()]
    return (lines[-1] if lines else 'sidequest-data questions exited with status ' + str(done.returncode))[:200]


def run_meeting(args):
    """Run `sidequest meeting` inside tmux: it opens or selects the meeting pane and returns at once."""
    try:
        done = subprocess.run([sys.executable, '-B', str(MEETING), *args], capture_output=True, text=True,
                              timeout=30, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 'sidequest meeting timed out'
    lines = [line.strip() for line in (done.stdout + done.stderr).splitlines() if line.strip()]
    return (lines[-1] if lines else 'sidequest meeting exited with status ' + str(done.returncode))[:200]


SUBCOMMANDS = """Subcommands (each has --help):
  sidequest up         build or update the project's session and worktrees
  sidequest start KEY  start one ticket: worktree, window and the optional Jira move
  sidequest crew       the crew manager, or workers with KEY...
  sidequest meeting    run meeting.command, for a ticket with KEY
  sidequest map        the code map for development
  sidequest projects   every project profile, with quick actions
Helpers for agents and scripts: sidequest-data --help"""


# Space s: run the configured agent in the ticket's worktree, using bundled prompts.
# (label, phrase, optional metadata); no company skills are loaded.
AGENT_TASKS = [
    ("Review PR feedback", "Review the PR feedback for {key} and explain the changes needed", 'sidequest-feedback'),
    ("Review this branch", "Review the branch for {key} and report correctness issues", None),
    ("Plan or start ticket", "Start {key}", 'sidequest-start'),
    ("Implement ticket", "Implement {key} from its plan", 'sidequest-implement'),
    ("QA locally", "QA {key} locally", 'sidequest-qa-local'),
    ("QA review app", "QA {key} on its review app", 'sidequest-qa-review-app'),
    ("Ship ticket", "Prepare {key} for shipping", 'sidequest-ship'),
    ("Triage an error", "Investigate the error reported for {key}", 'sidequest-triage'),
    ("Where am I", "Where am I on {key}", 'sidequest-where'),
    ("Custom prompt...", None, None),
]


def reports_dir(snapshots):
    """Daily reports (YYYY-MM-DD.md): workspace.reports_dir, else beside the snapshots folder."""
    configured = config.get('workspace', 'reports_dir')
    return Path(configured).expanduser() if configured else Path(snapshots).parent / "reports"


def show_report(snapshots, forwarded):
    """--report: workspace.report_command when set (it gets the other arguments and replaces this
    process), else the newest daily report through $PAGER."""
    command = config.get('workspace', 'report_command')
    if command:
        argv = shlex.split(command) + forwarded
        os.execvp(argv[0], argv)
    folder = reports_dir(snapshots)
    files = sorted(folder.glob('[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].md')) if folder.is_dir() else []
    if not files:
        print(f"No report yet in {folder}.")
        return 1
    newest = files[-1]
    if newest.stem != now().date().isoformat():
        print(f"Today's report isn't written yet. Showing {newest.stem}.\n", flush=True)
    if sys.stdout.isatty():
        return subprocess.run(shlex.split(os.environ.get('PAGER') or 'less -R') + [str(newest)]).returncode
    print(newest.read_text(), end='')
    return 0


def agent_tasks():
    """workspace.agent_tasks when configured (each skill is a file the agent is pointed at), else the bundled presets."""
    configured = config.get('workspace', 'agent_tasks')
    if not configured:
        return AGENT_TASKS
    return [(task['label'], task['prompt'], Path(task['skill']).expanduser() if task.get('skill') else None)
            for task in configured] + [("Custom prompt...", None, None)]


def agent_prompt(key, phrase, skill):
    if isinstance(skill, Path):
        return f"{phrase.replace('{key}', key)} (use the {skill.stem} skill: {skill})"
    prompt = phrase.format(key=key)
    if skill:
        from sidequest.skills import instructions
        prompt += '\n\n' + instructions(skill)
    return prompt


def run(args, timeout=45):
    executable = [sys.executable, '-B', str(WORKFLOW / 'bin' / 'sidequest-data.py'), *args[1:]] if args[0] == 'sidequest-data' else args
    result = subprocess.run(executable, cwd=ROOT, text=True, capture_output=True, timeout=timeout)
    if result.returncode == 1 and args[:2] == ["sidequest-data", "collect"]:
        # A completed partial collection is a versioned snapshot, not a process failure.
        # The queue applies each healthy source and reports the failed ones separately.
        try:
            partial = json.loads(result.stdout)
        except (ValueError, TypeError):
            partial = None
        if (isinstance(partial, dict) and partial.get("version") == 1
                and isinstance(partial.get("sources"), dict)
                and isinstance(partial.get("failures"), dict) and partial["failures"]):
            return result.stdout
    if result.returncode:
        if args[0] != "sidequest-data":
            raise failure_for(args[0], result.stderr)
        # Show only the message in sidequest-data's failure record; other output may contain secrets.
        marked = [line[len("sidequest-data-failure: "):] for line in result.stderr.splitlines()
                  if line.startswith("sidequest-data-failure: ")]
        text = dashboard_text(marked[-1]) if marked else None
        raise RuntimeError(text) if text else AccessFailure("sidequest-data", "unknown")
    if args[0] == "sidequest-data" and result.stderr.strip():
        # A helper can return valid empty JSON after an API error; never treat that as fresh data.
        raise RuntimeError(f"sidequest-data {args[1]} reported diagnostics; keeping the previous snapshot. Check the helper in your terminal")
    return result.stdout


def unexpected(label, exc):
    return f"{label} failed unexpectedly ({type(exc).__name__}: {exc}); please report this"


def worktrees():
    result = {}
    if not config.workspace_repository():
        return result
    try:
        # Same parsing and key rule as sidequest.worktrees.lookup, so w and Space n agree.
        linked = {}
        for path, branch in parse_worktrees(run(["git", "worktree", "list", "--porcelain"])):
            for key in branch_keys(branch or ""):
                result[key] = path
            if linked_ticket(branch=branch or ""):
                linked[linked_ticket(branch=branch)] = path
        # A confirmed branch link wins over a separate ticket-named worktree, whatever the listing order.
        result.update(linked)
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        pass
    return result


def demo_sources():
    clock = now()
    jira = {"generated_at": clock.isoformat(), "jira_available": True, "tickets": [
        {"key": "DEMO-901", "summary": "Validate bulk request quantities", "status": "In Progress", "priority": "High", "assignee": "Example Developer", "assignee_ok": True},
        {"key": "DEMO-902", "summary": "Keep inventory totals consistent", "status": "Code Review", "priority": "Medium", "assignee": "Reviewer", "assignee_ok": False},
        {"key": "DEMO-903", "summary": "Check tracking status display", "status": "QA", "priority": "Medium", "assignee": "QA team", "assignee_ok": False},
        {"key": "DEMO-904", "summary": "Clarify export acceptance criteria", "status": "Blocked", "priority": "Low", "assignee": "Unknown"},
    ]}
    prs = {"generated_at": clock.isoformat(), "open_prs": [
        {"ticket": "DEMO-901", "number": 901, "title": "Validate bulk request quantities", "review_decision": "CHANGES_REQUESTED", "ci": "green", "unresolved_count": 2},
        {"ticket": "DEMO-902", "number": 902, "title": "Keep inventory totals consistent", "ci": "green", "requested_reviewers": ["reviewer"]},
    ]}
    environments = {"entries": {"901": {"status": "Building", "checked_at": clock.isoformat()},
                                "902": {"status": "Web up", "checked_at": clock.isoformat()}}}
    return jira, prs, environments


EVIDENCE_EVENTS = ("jira", "prs", "worklog", "worktrees", "heroku", "heroku_error")


Viewport = namedtuple("Viewport", "list_rect preview_rect list_rows summary detail_lines detail_rows detail_width detail_top")


class App:
    def __init__(self, store, snapshots, demo=False, stale_days=2, escalate_days=5, standup_time=standup.DEFAULT_TIME,
                 workflow_factory=None):
        self.store, self.snapshots, self.demo = store, snapshots, demo
        self.workflow_factory = workflow_factory or (lambda: build_workflow(config.SETTINGS, os.environ, run))
        self.standup_time = standup_time
        self.stale_days, self.escalate_days = stale_days, escalate_days
        self.view, self.query, self.index, self.offset = "All", "", 0, 0
        self.preview_scroll = 0
        self.list_fraction = 0.3
        self.focus_pane = "list"
        self.detail_tab = "Activity"     # Jira + GitHub events only, newest first
        self.message = "+/- resize sections   = reset   Space: menu   ?: help"
        # A message you caused stays up briefly; background results wait their turn.
        self.user_message_at = 0.0
        self.deferred_message = None
        self.events = queue.Queue()
        self.refreshing = False
        self.refresh_status = ""
        self.refresh_started = 0
        self.jobs = {}
        self.live_busy, self.live_at = False, 0.0
        self.ai_fold, self.ai_compact, self.ai_activity = True, True, False   # AI mode: z, v, L
        self.pending_page = None
        self.again = {}  # automatic reloads asked for while their job ran
        self.crew_skipped = {}
        self.foreground_target = None
        self.pending = self.space_hint = self.space_before = ""
        self.fitted_cache = None
        self.dirty = True
        self.styles = {}
        settings = store.get("@app")
        self.hidden = set(store.get("@hidden").get("keys", []))
        fraction = settings.get("list_fraction", 0.3)
        if isinstance(fraction, (int, float)) and 0 < fraction < 1:
            self.list_fraction = fraction
        self.sort_mode = {"Last work date": "Last commit"}.get(settings.get("sort_mode"), settings.get("sort_mode", "Attention"))
        if self.sort_mode not in SORT_MODES:
            self.sort_mode = "Attention"
        self.sort_descending = settings.get("sort_descending", True)
        self.evidence = QueueEvidence(store, snapshots, demo_sources() if demo else None)
        self.views = DetailViews(self.evidence, stale_days)
        self.rebuild()
        if demo:
            for key in ("DEMO-902", "DEMO-903"):
                self.store.save(key, {"observed_since": (now() - timedelta(days=8)).isoformat()})
            self.rebuild()

    def rebuild(self):
        previous = self.selected() if hasattr(self, "tickets") else None
        self.tickets = [rank(t, self.store, stale_days=self.stale_days, escalate_days=self.escalate_days)
                        for t in tickets_from(self.evidence.jira, self.evidence.prs, self.evidence.fallback, self.evidence.windows,
                                              config.get('jira', 'projects', []))]
        self.tickets = ordered(self.tickets, self.sort_mode, self.sort_descending, self.evidence.worklog)
        if previous:
            self.index = next((i for i, t in enumerate(self.visible()) if t.key == previous.key), self.index)
        self.fitted_cache = None  # new tickets and evidence: the cached view is out of date
        self.fit()
        self.dirty = True

    def set_sort(self, mode, descending=None):
        previous = self.selected()
        self.sort_mode = mode
        self.sort_descending = (mode != "Ticket") if descending is None else descending
        self.tickets = ordered(self.tickets, mode, self.sort_descending, self.evidence.worklog)
        self.index = next((i for i, t in enumerate(self.visible()) if previous and t.key == previous.key), 0)
        self.offset, self.preview_scroll = 0, 0
        self.focus_pane = "list"
        self.store.save("@app", {"sort_mode": mode, "sort_descending": self.sort_descending})
        self.message = "Sorted by " + mode + (" (descending)" if self.sort_descending else " (ascending)")
        self.dirty = True

    def resize_sections(self, change):
        if change == 0:
            self.list_fraction = 0.3
        else:
            height, width = self.screen.getmaxyx()
            ticket_rect, detail_rect = panel_rects(height, width, self.focus_pane, self.list_fraction)
            if not ticket_rect or not detail_rect:
                self.message = "Use at least 18 terminal rows to resize sections"
                return
            available = ticket_rect[2] + detail_rect[2]
            rows = max(5, min(available - 8, ticket_rect[2] + change))
            self.list_fraction = rows / available
        self.store.save("@app", {"list_fraction": self.list_fraction})
        percentage = round(self.list_fraction * 100)
        self.message = f"Tickets {percentage}% / details {100 - percentage}%   +/- resize   = reset"
        self.dirty = True

    def choose_sort(self):
        selected = current = SORT_MODES.index(self.sort_mode)
        arrow = "↓" if self.sort_descending else "↑"
        options = [mode + (f" {arrow}" if i == current else "") for i, mode in enumerate(SORT_MODES)]
        notes = ["Dates: newest first by default. Missing dates always go last.",
                 "Last commit: your git commits on the ticket plus its PR's commits."]
        try:
            while True:
                self.drain()
                self.draw(lambda: self.draw_menu("SORT TICKETS", options, selected, current, notes,
                                                 "j/k · Enter apply · O reverse · Esc"))
                try:
                    key = self.screen.get_wch()
                except curses.error:
                    continue
                if key in ("j", curses.KEY_DOWN):
                    selected = (selected + 1) % len(SORT_MODES)
                elif key in ("k", curses.KEY_UP):
                    selected = (selected - 1) % len(SORT_MODES)
                elif key in ("\n", "\r"):
                    self.set_sort(SORT_MODES[selected])
                    break
                elif key == "O":
                    self.set_sort(self.sort_mode, not self.sort_descending)
                    break
                elif key in ("\x1b", "q"):
                    break
        finally:
            self.dirty = True

    def choose(self, title, options, hint="j/k · Enter apply · Esc cancel"):
        """Picker box over the dashboard; returns the chosen index or None."""
        selected = 0
        try:
            while True:
                self.draw(lambda: self.draw_menu(title, options, selected, hint=hint))
                try:
                    key = self.screen.get_wch()
                except curses.error:
                    continue
                if key in ("j", curses.KEY_DOWN):
                    selected = (selected + 1) % len(options)
                elif key in ("k", curses.KEY_UP):
                    selected = (selected - 1) % len(options)
                elif isinstance(key, str) and key.isdigit() and 1 <= int(key) <= len(options):
                    return int(key) - 1
                elif key in ("\n", "\r"):
                    return selected
                elif key in ("\x1b", "q"):
                    return None
        finally:
            self.dirty = True

    def draw_menu(self, title, options, selected, current=None, notes=(), hint=""):
        height, width = self.screen.getmaxyx()
        rows = menu_box(title, options, selected, width - 4, current, notes, hint)
        top, left = max(2, (height - len(rows)) // 2), max(1, (width - len(rows[0][0])) // 2)
        accent, bold = self.style("accent"), curses.A_BOLD
        for y in range(top - 1, min(height - 2, top + len(rows) + 1)):
            self.put(y, left - 1, " " * (len(rows[0][0]) + 2))
        styles = {"border": bold | accent, "selected": bold | curses.A_REVERSE, "note": curses.A_DIM, "option": 0}
        for y, (text, style) in enumerate(rows[:height - top - 1], top):
            if style == "selected":
                # Keep the side borders in the accent colour; only the row itself is reversed.
                self.put(y, left, text[:2], styles["border"])
                self.put(y, left + 2, text[2:-2], styles["selected"])
                self.put(y, left + len(text) - 2, text[-2:], styles["border"])
            elif style in ("option", "note"):
                self.put(y, left, text[0], styles["border"])
                self.put(y, left + 1, text[1:-1], styles[style])
                self.put(y, left + len(text) - 1, text[-1], styles["border"])
            else:
                self.put(y, left, text, styles["border"])

    def search(self):
        """/: filter the list while typing; Enter keeps the query, Esc restores the previous one."""
        before, index = self.query, self.index

        def changed(value):
            self.query, self.index, self.offset = value, 0, 0
            self.fit()
            return f"  ({len(self.visible())} of {self.lane_count(self.view)})"

        query = self.prompt("Search", self.query, changed)
        if query is None:
            self.query, self.index = before, index
        else:
            self.query, self.index = query, 0
        self.dirty = True
        return query

    def launch_agent(self, ticket):
        if self.demo:
            self.message = "Demo: agent launch disabled"
            return
        tasks = agent_tasks()
        choice = self.choose(f"AGENT WORKFLOW FOR {ticket.key}",
                             [f"{i + 1}  {label}" for i, (label, *_) in enumerate(tasks)],
                             "Runs in the ticket's worktree; exit returns here · j/k · Enter · Esc cancel")
        if choice is None:
            self.message = "Agent launch cancelled"
            return
        _, template, skill = tasks[choice]
        if template is None:
            text = self.prompt(f"Agent prompt ({ticket.key})")
            if not text or not text.strip():
                self.message = "Agent launch cancelled"
                return
            text = text.strip()
            prompt = text if ticket.key.casefold() in text.casefold() else f"{ticket.key}: {text}"
        else:
            prompt = agent_prompt(ticket.key, template, skill)
        path = ticket.worktree
        if not path:
            self.message = f"{ticket.key} has no worktree yet; configure workspace.repository (or SIDEQUEST_REPO) and create or select a local worktree"
            return
        workflow = self.workflow_factory()
        self.background('agent', 'Starting agent for ' + ticket.key,
                        lambda: workflow.agent(ticket.key, path, prompt), 'launch')

    def crew_worker(self, ticket):
        """Space c: confirm, then start (or restart) the ticket's crew worker in its worktree window.
        A ticket without a worktree gets one first (no window opens, no Jira move)."""
        if self.demo:
            self.message = "Demo: crew workers are disabled"
            return
        if terminal_mode.action_mode(os.environ, config.SETTINGS) == 'shell':
            self.message = "Crew workers need their own windows; run Sidequest inside tmux or Herdr (sidequest up)"
            return
        create = not ticket.worktree
        if create and not config.workspace_repository():
            self.message = 'Configure workspace.repository (or SIDEQUEST_REPO) first'
            return
        if create and ticket.key.startswith('PR-'):
            self.message = 'Use the PR branch checkout; creating a ticket worktree needs a Jira key'
            return
        record = self.views.run_record(ticket.key, PLANS)
        running = bool(record and record["state"] in ("working", "queued"))
        step = crew.first_step(record, (PLANS / ticket.key / "plan.md").is_file())
        skipped = None if create else self.crew_skipped.get(ticket.key)
        first = (f"Create the worktree, then start a worker at {step}" if create
                 else f"Start anyway at {step} ({skipped})" if skipped
                 else f"Restart the worker at {step} (recorded as {record['state']})" if running
                 else f"Start a worker at {step}")
        choice = self.choose(f"CREW WORKER FOR {ticket.key}", [first, "Cancel"],
                             "Runs sidequest crew in the ticket's worktree window · Enter · Esc cancel")
        if choice != 0:
            self.message = "Crew worker cancelled"
            return
        self.crew_skipped.pop(ticket.key, None)
        args = [ticket.key] + (["--again"] if running or skipped else [])
        workflow = self.workflow_factory() if create else None

        def remember(result):
            prefix, suffix = f"skip {ticket.key}: ", "; " + crew.AGAIN_HINT
            if result.startswith(prefix) and result.endswith(suffix):
                self.events.put(("crew_skipped", (ticket.key, result[len(prefix):-len(suffix)])))
                return result[:-len(suffix)] + "; press Space c again to start it anyway"
            return result

        def task():
            if workflow is None:
                return remember(run_crew(args))
            workflow.prepare(ticket.key, ticket.title, ticket.issue_type, apply=True)
            result = run_crew(args)
            self.events.put(("worktrees", worktrees()))
            return remember(result)
        self.background("crew", ("Creating the worktree and starting a worker for " if create
                                 else "Starting crew worker for ") + ticket.key, task)

    def toggle_hidden(self, ticket):
        """Space h: hide the ticket from every lane and AI mode, or show a hidden one again. Local only."""
        if ticket.key in self.hidden:
            self.hidden.discard(ticket.key)
            self.message = f"Unhid {ticket.key}"
        else:
            self.hidden.add(ticket.key)
            self.message = f"Hid {ticket.key}; 7 Hidden lists it"
        self.store.save("@hidden", {"keys": sorted(self.hidden)})

    def archive_worker(self, ticket):
        """Space x: confirm, then move the ticket's run.json aside so AI mode and the card drop the worker."""
        if self.demo:
            self.message = "Demo: archiving crew workers is disabled"
            return
        record = self.views.run_record(ticket.key, PLANS)
        if not record:
            self.message = f"No crew worker record for {ticket.key}"
            return
        choice = self.choose(f"CLEAN {ticket.key}", [f"Archive the worker record ({record['step']} · {record['state']})",
                                                     "Cancel"],
                             "Moves run.json to run.archived.json; the worker itself keeps running · Enter · Esc cancel")
        if choice != 0:
            self.message = "Archive cancelled"
            return
        self.background("crew", "Archiving the worker record for " + ticket.key, lambda: run_archive(ticket.key))

    def crew_manager(self):
        """Space C: the manager in a pane below the dashboard inside tmux or Herdr, else in this terminal."""
        if self.demo:
            self.message = "Demo: the crew manager is disabled"
            return
        folder = qa.tickets_dir()
        args = []
        if crew.last_manager_session(folder):
            choice = self.choose("CREW MANAGER", ["Continue the last manager chat", "Start a new manager chat",
                                                  "Cancel"], "An open manager pane is selected instead · Enter · Esc cancel")
            if choice not in (0, 1):
                self.message = "Crew manager cancelled"
                return
            args = ["--continue" if choice == 0 else "--new"]
        if terminal_mode.inside(os.environ) and terminal_mode.action_mode(os.environ, config.SETTINGS) != 'shell':
            self.background("crew", "Opening the crew manager", lambda: run_crew(args))
        else:
            folder.mkdir(parents=True, exist_ok=True)
            self.foreground_target = {"argv": [sys.executable, "-B", str(CREW), *args], "cwd": str(folder),
                                      "label": "Crew manager"}

    def meeting(self):
        """Space M: the meeting companion in a tmux pane below the dashboard, else in this terminal."""
        if self.demo:
            self.message = "Demo: the meeting companion is disabled"
            return
        ticket = self.selected()
        args = []
        if ticket and is_key(ticket.key):
            choice = self.choose("MEETING", [f"Ticket meeting: {ticket.key} (loads its plan, questions and meetings)",
                                             "General meeting (no ticket context)", "Cancel"],
                                 "Runs meeting.command in a pane below · Enter · Esc cancel")
            if choice not in (0, 1):
                self.message = "Meeting cancelled"
                return
            args = [ticket.key] if choice == 0 else []
        if os.environ.get('TMUX') and terminal_mode.action_mode(os.environ, config.SETTINGS) == 'tmux':
            self.background("meeting", "Opening the meeting pane", lambda: run_meeting(args))
        else:
            folder = qa.tickets_dir()
            folder.mkdir(parents=True, exist_ok=True)
            self.foreground_target = {"argv": [sys.executable, "-B", str(MEETING), "--here", *args],
                                      "cwd": str(folder), "label": "Meeting"}

    def start_work(self, ticket):
        if self.demo:
            self.message = 'Demo: creating worktrees is disabled'
            return
        if not config.workspace_repository():
            self.message = 'Configure workspace.repository (or SIDEQUEST_REPO) first'
            return
        if ticket.key.startswith('PR-') and not any(row.get('key') == ticket.key for row in self.evidence.jira.get('tickets', [])):
            self.message = 'Use the PR branch checkout; creating a ticket worktree needs a Jira key'
            return
        workflow = self.workflow_factory()
        target = config.get('jira', 'start_status')
        move, yes = bool(target), []
        ask = {name.strip().casefold() for name in (config.get('jira', 'start_ask') or '').split(',') if name.strip()}
        if move and ticket.status.casefold() in ask:
            choice = self.choose(f"{ticket.key} IS IN {ticket.status.upper()}",
                                 [f"1  Move it to {target} and create/open the worktree",
                                  f"2  Only create/open the worktree (leave it in {ticket.status})"])
            if choice is None:
                self.message = 'Start cancelled'
                return
            move, yes = choice == 0, ['--yes'] if choice == 0 else []

        def task():
            # Like a ticket start: move it to the configured start status (ready statuses only;
            # others are reported, never moved without --yes), then create/open the worktree.
            moved = ''
            if move:
                try:
                    moved = run(["sidequest-data", "jira-start", ticket.key, *yes]).strip()
                except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                    moved = f"Jira move failed for {ticket.key}: {exc}"
                self.events.put(("message", moved))
            # The workspace result replaces the status line, so it repeats the Jira result.
            try:
                result = workflow.start(ticket.key, ticket.title, ticket.issue_type, window=True)
            except (OSError, RuntimeError, ValueError) as exc:
                if not moved:
                    raise
                raise RuntimeError(moved + ' · ' + str(exc)) from exc
            return replace(result, message=moved + ' · ' + result.message) if moved and result.message else result
        self.background('workspace', 'Starting ' + ticket.key if move else 'Opening local worktree for ' + ticket.key,
                        task, 'launch')

    def run_foreground(self, action):
        """Temporarily hand this terminal to a shell/agent and restore curses."""
        curses.def_prog_mode()
        curses.endwin()
        try:
            status = terminal.run_request(action)
            self.message = action['label'] + (' closed; back in Sidequest' if status == 0 else ' exited with status ' + str(status))
        except (OSError, RuntimeError) as exc:
            self.message = 'Could not start ' + Path(action['argv'][0]).name + '; check the command and worktree'
        finally:
            curses.reset_prog_mode()
            self.screen.clear()
            self.dirty = True
        self.load_worktrees()

    def background(self, name, label, task, event="message", quiet=False):
        """quiet: an automatic reload does not replace the status message when its job already runs."""
        if name in self.jobs:
            if quiet:
                self.again[name] = (label, task, event)
            else:
                self.message = self.jobs[name][0] + " already in progress"
            return
        self.jobs[name] = (label, time.monotonic())
        self.dirty = True

        def worker():
            try:
                self.events.put((event, task()))
            except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
                self.events.put(("heroku_error" if name == "heroku" else "message", str(exc)))
            except Exception as exc:  # noqa: BLE001 - a worker bug must reach the status line, not draw a traceback over curses
                self.events.put(("heroku_error" if name == "heroku" else "message", unexpected(label, exc)))
            finally:
                self.events.put(("job_done", name))

        threading.Thread(target=worker, daemon=True).start()

    def load_worktrees(self):
        if not self.demo:
            self.background("worktrees", "Loading worktrees", worktrees, "worktrees", quiet=True)

    def refresh_environments(self, quiet=False):
        """quiet: automatic checks (startup, after refresh) don't replace the status message."""
        if self.demo:
            if not quiet:
                self.message = "Demo: sample Heroku status; external actions disabled"
            return
        if not config.get('heroku', 'pipeline'):
            if not quiet:
                self.message = 'Heroku is disabled; configure heroku.pipeline to enable it'
            return
        numbers = sorted({p["number"] for t in self.tickets for p in t.prs})
        if numbers:
            self.background("heroku", "Loading Heroku environments", lambda: fetch_environments(
                numbers, run, config.get('heroku', 'pipeline')), "heroku", quiet=quiet)
        elif not quiet:
            self.message = "No linked PRs to check for Heroku environments"

    def refresh_worklog(self):
        if not self.demo and config.workspace_repository():
            tickets = [{"key": t.key, "worktree": self.evidence.windows.get(t.key, "")} for t in self.tickets]
            self.background("worklog", "Loading dated work history", lambda: collect_worklog(tickets, ROOT, run), "worklog",
                            quiet=True)

    def environment(self, ticket):
        return self.views.environment(ticket, "heroku" in self.jobs)

    @staticmethod
    def in_view(ticket, view):
        """In Dev is a workflow stage (implementation or rework), not an ownership lane."""
        if ticket.lane == "Done":
            return False
        if view == "In Dev":
            return stage_context(ticket)["index"] == 1
        return view in ("All", "AI") or ticket.lane == view

    def lane_rows(self, view):
        """Every row of a lane, before the search filter and in queue order. Hidden lists only hidden tickets,
        every other lane leaves them out."""
        if view == "Hidden":
            rows = self.all_rows("All")
            keys = {t.key for t in rows}
            rows += [t for t in self.all_rows("AI") if t.key not in keys]
            return [t for t in rows if t.key in self.hidden]
        return [t for t in self.all_rows(view) if t.key not in self.hidden]

    def all_rows(self, view):
        rows = [t for t in self.tickets if self.in_view(t, view)]
        if view == "AI":
            # A ticket that left your queue shows only while its worker still runs.
            known = {t.key for t in self.tickets}
            rows = [t for t in rows if t.status.casefold() not in AI_HIDDEN_STATUSES]
            rows += [Ticket(record["key"], title="(not in your queue)", lane="Clarify",
                            worktree=self.evidence.windows.get(record["key"], ""))
                     for record in self.views.crew_records(PLANS)
                     if record["key"] not in known and record["state"] in ("working", "queued")]
        return rows

    def lane_count(self, view):
        return len(self.lane_rows(view))

    def visible(self):
        rows = self.lane_rows(self.view)
        if self.view == "AI":
            # Groups in attention order; z folds the tickets that are not the person's or a worker's turn.
            order = {t.key: self.ai_order(t) for t in rows}
            rows.sort(key=lambda t: order[t.key])
            if self.ai_fold:
                rows = [t for t in rows if order[t.key][0] < 2]
        return [t for t in rows if self.matches(t)]

    def matches(self, ticket):
        return self.query.casefold() in f"{ticket.key} {ticket.title} {ticket.status} {ticket.action}".casefold()

    def ai_group(self, ticket):
        """0 needs you, 1 working, 2 with others, 3 no worker (AI_GROUPS)."""
        shown = self.ai_view(ticket)
        if not shown:
            return 3
        if shown.needs_person:
            return 0
        return 1 if shown.shown["state"] in ("working", "queued") and not shown.theirs else 2

    def ai_order(self, ticket):
        shown = self.ai_view(ticket)
        return (self.ai_group(ticket), 0 if shown and shown.warn else 1, shown.rank if shown else len(runs.ORDER) + 1)

    def ai_lines(self, rows):
        """AI mode's list as ("head", text) and ("row", ticket) lines; folded groups end it as one line."""
        lines, last = [], None
        for ticket in rows:
            group = self.ai_group(ticket)
            if group != last:
                lines.append(("head", AI_GROUPS[group]))
                last = group
            lines.append(("row", ticket))
        folded = [t for t in self.lane_rows("AI") if self.ai_fold and self.matches(t) and self.ai_group(t) >= 2]
        if folded:
            lines.append(("head", f"WITH OTHERS · NO WORKER ({len(folded)}) · z shows them"))
        return lines

    def ai_title(self, rows):
        views = [v for v in (self.ai_view(t) for t in rows) if v]
        working = sum(v.shown["state"] in ("working", "queued") and not v.theirs for v in views)
        return (f"✦ AI · {len(views)} workers · ● {sum(v.needs_person for v in views)} need you · "
                f"{runs.SPINNER[0]} {working} working · ⚠ {sum(v.warn for v in views)} · "
                f"◌ {sum(bool(v.theirs) for v in views)} with others" + (f"  /{self.query}" if self.query else ""))

    def console_key(self, key):
        """AI mode: z folds, v switches pipeline cells, L shows the activity feed, m asks the manager."""
        if key == "m":
            self.ask_manager()
            return
        selected = self.selected()
        if key == "z":
            self.ai_fold = not self.ai_fold
        elif key == "v":
            self.ai_compact = not self.ai_compact
        else:
            self.ai_activity, self.preview_scroll = not self.ai_activity, 0
        rows = self.visible()
        self.index = next((i for i, t in enumerate(rows) if selected and t.key == selected.key), 0)
        self.dirty = True

    def ask_manager(self):
        """m in AI mode: a typed line to the crew manager's pane, or open the manager with it."""
        if self.demo:
            self.message = "Demo: the crew manager is disabled"
            return
        text = (self.prompt("Ask the crew manager: ") or "").strip()
        if not text:
            self.message = "Nothing sent"
            return
        factory, folder = self.workflow_factory, qa.tickets_dir()

        def task():
            sent, note = factory().send("crew", text)
            if sent:
                return "Sent to the crew manager"
            if not note.startswith("No open"):
                return note
            return run_crew(["--continue" if crew.last_manager_session(folder) else "--new", "--message", text])
        self.background("tell", "Asking the crew manager", task)

    def ai_view(self, ticket):
        return reconcile.view(ticket, self.views.run_record(ticket.key, PLANS), self.views.branch_states.get(ticket.key))

    def ai_record(self, ticket):
        shown = self.ai_view(ticket)
        return shown.shown if shown else None

    def ai_rank(self, ticket):
        """The person's turn first; a worker waiting on someone else sorts after the busy ones."""
        shown = self.ai_view(ticket)
        return shown.rank if shown else len(runs.ORDER) + 1

    def ai_needs_you(self, rows=None, views=None):
        rows = self.visible() if rows is None else rows
        views = views or {t.key: self.ai_view(t) for t in rows}
        return sum(bool(views[t.key] and views[t.key].needs_person) for t in rows)

    def agent_glyph(self, ticket):
        """One character for the ticket's worker in a lane row: ⚠, its state's glyph, or blank."""
        shown = self.ai_view(ticket)
        if not shown:
            return " "
        return "⚠" if shown.warn else runs.glyph(shown.drawn["state"], self.views.frame)

    def list_title(self, rows):
        needs = self.ai_needs_you(self.lane_rows("AI"))
        return (f"Tickets {len(rows)}" + (f" · ✦ {needs} need you" if needs else "")
                + (f"  /{self.query}" if self.query else ""))

    def selected(self):
        rows = self.visible()
        self.index = max(0, min(self.index, len(rows) - 1))
        return rows[self.index] if rows else None

    def refresh(self):
        if self.demo:
            self.message = "Demo: isolated sample data; live refresh disabled"
            return
        if self.refreshing:
            return
        self.refreshing = True
        self.refresh_started = time.monotonic()
        self.refresh_status = "Loading Jira + GitHub"
        self.dirty = True

        def worker():
            result = ({}, [], {EVERY})
            try:
                result = self.evidence.collect(run)
            except Exception as exc:  # noqa: BLE001 - see background(); refresh must still finish
                result = ({}, [unexpected("Refresh", exc)], {EVERY})
            finally:
                # Always finish, or self.refreshing stays True and r silently does nothing.
                self.events.put(("refreshed", result))

        threading.Thread(target=worker, daemon=True).start()

    def drain(self):
        changed = check_branches = False
        while True:
            try:
                name, data = self.events.get_nowait()
            except queue.Empty:
                break
            self.dirty, self.fitted_cache = True, None
            if name in EVIDENCE_EVENTS:
                changed = self.evidence.apply(name, data) or changed
                if name == "worktrees":
                    self.refresh_worklog()
                    check_branches = True
                elif name == "heroku_error":
                    self.notify(data)
            elif name == "message":
                self.notify(data)
            elif name == "branch_state":
                self.views.branch_states = data
            elif name == "diff":
                self.pending_page = data
            elif name == "live":
                self.live_busy = False
                self.views.live[data[0]] = data[1:]
            elif name == "job_done":
                self.jobs.pop(data, None)
                if data in self.again:
                    self.background(data, *self.again.pop(data), quiet=True)
            elif name == "status":
                self.message = data
            elif name == "crew_skipped":
                self.crew_skipped[data[0]] = data[1]
            elif name == 'launch':
                if data.foreground is not None:
                    self.foreground_target = data.foreground
                    if data.key:
                        self.evidence.windows[data.key] = data.foreground['cwd']
                        changed = True
                if data.message:
                    self.notify(data.message)
            elif name == "refreshed":
                changed = self.evidence.finish_refresh(data) or changed
                self.refreshing = False
                self.refresh_status = ""
                messages = data[1]
                self.notify(("Refresh incomplete: " + " | ".join(messages)) if messages else "Refreshed through sidequest-data (read only)")
                self.load_worktrees()
                self.refresh_environments(quiet=True)
        if changed:
            self.rebuild()
        if check_branches:
            self.refresh_branch_state()

    def refresh_branch_state(self):
        if not self.demo:
            folders = {t.key: t.worktree for t in self.tickets if t.worktree and t.lane != "Done"}
            self.background("branch_state", "Checking local branches", lambda: branch_state.collect(folders),
                            "branch_state", quiet=True)

    def summary_card(self, ticket):
        state = self.views.branch_states.get(ticket.key) if ticket.worktree else None
        return card(ticket, now(), last_commit(ticket, self.evidence.worklog), self.environment(ticket),
                    self.stale_days, local=(["Hidden · Space h shows it again"] if ticket.key in self.hidden else []) +
                    ([branch_state.summary(state)] if state else []) +
                    self.views.agent_line(ticket, PLANS),
                    hint=branch_state.qa_hint(ticket, state))

    def notify(self, text):
        """Show a background result without overwriting what you just did."""
        if self.user_message_at and time.monotonic() - self.user_message_at < 4:
            self.deferred_message = text
        else:
            self.message = text

    def put_parts(self, y, x, parts, limit):
        """Draw (text, attr) pieces left to right, stopping at column `limit`."""
        for text, attr in parts:
            if x >= limit:
                break
            self.put(y, x, text, attr, limit - x)
            x += len(text)
        return x

    def key_parts(self, groups, width):
        """Grouped key hints: GROUP key desc  key desc │ GROUP ... ; drops trailing groups that don't fit."""
        bold, dim, accent = curses.A_BOLD, curses.A_DIM, self.style("accent")

        def render(chosen, compact):
            parts = []
            for i, (label, keys) in enumerate(chosen):
                if i:
                    parts.append((" │ " if compact else "  │  ", dim))
                if label:
                    parts.append((label + " ", accent | bold))
                for j, item in enumerate(keys):
                    key, desc = item[0], item[2] if compact and len(item) > 2 else item[1]
                    parts += [("  " if j else "", 0), (key, bold), ((" " + desc) if desc else "", 0)]
            return parts

        def fits(parts):
            return sum(len(t) for t, _ in parts) <= width

        chosen = list(groups)
        for compact in (False, True):
            if fits(render(chosen, compact)):
                return render(chosen, compact)
        while len(chosen) > 1 and not fits(render(chosen, True)):
            chosen.pop(0)           # movement keys are the most familiar; actions and help/quit stay
        return render(chosen, True)

    def put(self, y, x, text, attr=0, width=None):
        height, columns = self.screen.getmaxyx()
        if y < 0 or y >= height or x < 0 or x >= columns:
            return
        clean = "".join(c if c.isprintable() else " " for c in str(text))
        try:
            self.screen.addnstr(y, x, clean, max(0, min(columns - x - 1, width or columns)), attr)
        except curses.error:
            pass

    def standup_data(self):
        data = standup.preview(self.tickets, self.evidence.worklog, now(), self.standup_time, self.escalate_days, self.stale_days)
        if not self.demo:
            # Optional saved standup: the saved report's section, when it covers this meeting.
            data["written"] = standup.written(reports_dir(self.snapshots), data["meeting"])
        return data

    def copy_standup(self):
        text = standup.as_text(self.standup_data())

        def task():
            try:
                subprocess.run(["pbcopy"], input=text, text=True, check=True, timeout=5)
                return "Standup copied to the clipboard"
            except (OSError, subprocess.SubprocessError):
                return "Couldn't copy (pbcopy unavailable); use sidequest --standup in a terminal"
        self.background("copy", "Copying the standup", task, "status")

    def detail_rows(self, ticket):
        ages = lambda: (f"Jira {source_age((self.evidence.jira or self.evidence.fallback).get('generated_at'))} · "
                        f"GitHub {source_age(self.evidence.prs.get('generated_at'))} · "
                        f"git {source_age(self.evidence.worklog.get('generated_at'))}")
        if self.view == "AI" and self.ai_activity:
            return self.views.crew_activity_rows([r for r in self.views.crew_records(PLANS) if r["key"] not in self.hidden])
        if self.view == "AI":
            return self.views.agent_rows(ticket, PLANS, live_first=True)
        return self.views.rows(self.detail_tab, ticket, PLANS, "heroku" in self.jobs,
                               lambda: standup.view_lines(self.standup_data(), ages()))

    def animating(self):
        """True while an agent shown on screen is active, so its glyph keeps moving."""
        records = [self.views.run_record(t.key, PLANS) for t in self.visible()]
        return any(record and record["state"] in runs.ACTIVE for record in records)

    def details(self, ticket):
        return [row.text for row in self.detail_rows(ticket)]

    def open_question_count(self, ticket):
        return self.views.open_question_count(ticket, PLANS)

    def viewport(self):
        """Panel sizes, page sizes and the wrapped detail rows for the current terminal size."""
        height, width = self.screen.getmaxyx() if getattr(self, "screen", None) else (24, 80)
        list_rect, preview_rect = panel_rects(height, width, self.focus_pane, self.list_fraction)
        summary, lines, detail_rows, detail_width, detail_top = [], [], 1, 10, 0
        ticket = self.selected()
        if preview_rect:
            top, _, panel_h, pw = preview_rect
            detail_width, detail_top = pw - 4, top + 3
            if ticket and self.detail_tab != "Standup" and self.view != "AI":
                summary = self.summary_card(ticket)
                summary = summary[:2] if panel_h < 16 else summary
                detail_top += len(summary) + 1
            lines = wrap(self.detail_rows(ticket), detail_width)
            while lines and not lines[0].text.strip():
                lines = lines[1:]
            detail_rows = max(1, top + panel_h - 1 - detail_top)
        return Viewport(list_rect, preview_rect, max(1, list_rect[2] - 3) if list_rect else 1,
                        summary, lines, detail_rows, detail_width, detail_top)

    def view_key(self):
        """UI state a viewport depends on. Evidence changes clear the cache in drain() and rebuild()."""
        evidence, selected = self.evidence, self.selected()
        self.views.frame = int(time.monotonic() * 8) if self.animating() else 0
        size = self.screen.getmaxyx() if getattr(self, "screen", None) else None
        return (size, self.focus_pane, self.list_fraction, self.view, self.query, self.detail_tab,
                selected.key if selected else None, tuple(self.jobs), tuple(evidence.refresh_errors),
                evidence.environment_error, self.standup_time, int(time.time() // 60), self.views.frame,
                self.views.run_version(self.views.run_paths(PLANS) if self.view == "AI" else
                                       [PLANS / selected.key / "run.json"] if selected else []),
                self.views.live.get(selected.key) if selected else None, self.ai_fold, self.ai_compact,
                self.ai_activity)

    def cached_viewport(self):
        """The viewport for the current state, reused while view_key() is unchanged."""
        key = self.view_key()
        if not self.fitted_cache or self.fitted_cache[0] != key:
            self.fitted_cache = (key, self.viewport())
        return self.fitted_cache[1]

    def fit(self):
        """Keep the selection inside the list page and the detail scroll inside its rows.
        The viewport is kept for the next draw; any new background result discards it."""
        view = self.cached_viewport()
        self.index = max(0, min(self.index, len(self.visible()) - 1))
        if view.list_rect:
            self.offset = min(self.offset, self.index)
            if self.index >= self.offset + view.list_rows:
                self.offset = self.index - view.list_rows + 1
        self.preview_scroll = max(0, min(self.preview_scroll, len(view.detail_lines) - view.detail_rows))

    def style(self, name):
        return self.styles.get(name, 0)

    def setup_colors(self):
        # NO_COLOR (https://no-color.org) wins; glyph shapes and heavy borders still carry meaning.
        if os.environ.get("NO_COLOR") or not curses.has_colors():
            return
        curses.start_color()
        try:
            curses.use_default_colors()
            background = -1
        except curses.error:
            background = curses.COLOR_BLACK
        for i, (name, color) in enumerate((("accent", curses.COLOR_CYAN),
                ("Needs me", curses.COLOR_RED),
                ("Waiting", curses.COLOR_GREEN), ("Clarify", curses.COLOR_MAGENTA),
                ("good", curses.COLOR_GREEN), ("bad", curses.COLOR_RED)), 1):
            curses.init_pair(i, color, background)
            self.styles[name] = curses.color_pair(i)

    def loading_line(self):
        loading = []
        if self.refreshing:
            loading.append((self.refresh_status, self.refresh_started))
        loading += list(self.jobs.values())
        if not loading:
            return ""
        label, started = loading[0]
        spinner = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"[int(time.monotonic() * 10) % 10]
        extra = f" +{len(loading) - 1}" if len(loading) > 1 else ""
        return f"{spinner} {label} · {int(time.monotonic() - started)}s{extra}"

    def source_failed(self, name):
        return self.evidence.failed({"Jira": "jira", "GitHub": "prs"}[name])

    def app_booking_label(self):
        """sqapp's booking when the app is configured, re-read at most every 10 seconds (a tiny local file)."""
        if not app_booking.configured() or self.demo:
            return ""
        if getattr(self, "booking_read_at", None) is None or time.monotonic() - self.booking_read_at > 10:
            self.booking, self.booking_read_at = app_booking.read(), time.monotonic()
        return app_booking.label(self.booking)

    def header_status(self):
        """Right side of the header: what's loading, else the sort and how fresh the data is."""
        loading = self.loading_line()
        if loading:
            return loading, self.style("accent"), False
        sources = (("Jira", self.evidence.jira or self.evidence.fallback), ("GitHub", self.evidence.prs))
        # A source that is not configured is "off", not stale; one whose last refresh failed says so
        # next to the age of the data still shown, instead of reading as freshly refreshed.
        active = [(name, data) for name, data in sources if data.get("enabled") is not False]
        stale = any(not parse_time(data.get("generated_at")) or
                    (now() - parse_time(data.get("generated_at"))).total_seconds() > 3600 for _, data in active)

        def label(name, data):
            if data.get("enabled") is False and not self.source_failed(name):
                return name + " off"
            age = relative(data.get("generated_at"), now()) or "not loaded"
            return f"{name} {'failed, data ' + age if self.source_failed(name) else age}"
        arrow = "↓" if self.sort_descending else "↑"
        booking = self.app_booking_label()
        text = (f"Sort: {self.sort_mode} {arrow}  ·  Refreshed " + " · ".join(label(n, d) for n, d in sources)
                + ("  STALE" if stale else "") + (f"  ·  {booking}" if booking else ""))
        if self.evidence.refresh_errors:
            text = "ERROR · " + text
        return text, curses.A_BOLD if self.evidence.refresh_errors else curses.A_DIM, stale or bool(self.evidence.refresh_errors)

    def tone(self, glyph):
        return self.style(TONE.get(glyph, ""))

    def draw_box(self, y, x, h, w, title, focused, label=""):
        attr = (curses.A_BOLD | self.style("accent")) if focused else curses.A_DIM
        self.put(y, x, border(w, title, focused), attr, w + 1)
        self.put(y + h - 1, x, border(w, title, focused, top=False, label=label), attr, w + 1)
        side = (HEAVY if focused else LIGHT)[3]
        for row in range(y + 1, y + h - 1):
            self.put(row, x, side, attr)
            self.put(row, x + w - 1, side, attr)

    def draw_pipeline(self, top, panel_h, list_w, rows, capacity, list_active, clock):
        """AI mode list: one crew pipeline per ticket, the person's turn first."""
        inner_w, frame = list_w - 2, self.views.frame
        records = {t.key: self.views.run_record(t.key, PLANS) for t in rows}
        active = [r for r in records.values() if r]
        views = {t.key: reconcile.view(t, records[t.key], self.views.branch_states.get(t.key), clock) for t in rows}
        lines = self.ai_lines(rows)
        where = {line[1].key: i for i, line in enumerate(lines) if line[0] == "row"}
        start = where[rows[self.offset].key] if rows and self.offset < len(rows) else 0
        start -= 1 if start and lines[start - 1][0] == "head" else 0
        chosen = where.get(rows[self.index].key) if rows and self.index < len(rows) else None
        if chosen is not None and chosen >= start + capacity:
            start = chosen - capacity + 1
        self.draw_box(top, 0, panel_h, list_w, self.ai_title(self.lane_rows("AI")), list_active,
                      scroll_label(start, capacity, len(lines)))
        self.put(top + 1, 1, "  " + pipeline_header(inner_w - 2, self.ai_compact), curses.A_DIM, inner_w)
        tones = {"waiting": "Needs me", "failed": "Needs me", "ready": "accent", "working": "Waiting", "queued": "Waiting"}
        for y, (kind, item) in enumerate(lines[start:start + capacity], top + 2):
            if kind == "head":
                self.put(y, 2, item, curses.A_BOLD | self.style("accent"), inner_w - 1)
                continue
            record = records[item.key]
            glyph, rest = pipeline_row(item, record, frame, inner_w - 2, clock, self.views.branch_states.get(item.key),
                                       self.ai_compact)
            sel = (curses.A_REVERSE if list_active else curses.A_UNDERLINE) if where[item.key] == chosen else 0
            tone = (curses.A_DIM if not record else self.style("Needs me") if views[item.key].warn
                    else self.style("Waiting") if views[item.key].theirs
                    else self.style(tones.get(record["state"])))
            self.put(y, 1, glyph, (sel or tone) | curses.A_BOLD, 1)
            self.put(y, 2, " " + rest, sel | (0 if record else curses.A_DIM), inner_w - 1)
        if not lines:
            self.put(top + 3, 2, "No tickets. Start workers with: sidequest crew APP-1 APP-2", curses.A_DIM)

    def draw(self, overlay=None):
        """Paint the dashboard; overlay (a menu or prompt) is painted on top before the one refresh."""
        self.screen.erase()
        height, width = self.screen.getmaxyx()
        if height < 12 or width < 64:
            self.put(0, 0, "Resize terminal to at least 64 columns x 12 rows. q: quit")
            if overlay:
                overlay()
            self.screen.refresh()
            return
        bold, accent = curses.A_BOLD, self.style("accent")
        clock = now()

        # Row 0: title, lane tabs with counts, then sort/freshness (or what's loading) on the right.
        parts = [(" Sidequest" + (" · DEMO" if self.demo else "") + "  ", bold | accent)]
        compact = width < 130
        for i, view in enumerate(VIEWS):
            count = self.lane_count(view)
            label = lane_tab(i + 1, view, count, self.view == view, compact)
            parts.append((label, (curses.A_REVERSE | bold) if self.view == view else self.style(view) or 0))
        x = self.put_parts(0, 0, parts, width - 1)
        status, status_attr, stale = self.header_status()
        if stale and not self.loading_line():
            status_attr = self.style("Needs me") or bold
        room = width - x - 3
        if len(status) > room and not self.loading_line():
            status = status.replace("Sort: ", "").replace("  ·  ", " · ").replace("GitHub", "GH")
        if room > 12:
            status = status if len(status) <= room else status[:room - 1] + "…"
            self.put(0, width - len(status) - 2, status, status_attr)

        # Panels: the one your keys control has a heavy, coloured border.
        rows = self.visible()
        ticket = self.selected()
        list_active = self.focus_pane == "list"
        view = self.cached_viewport()
        list_rect, preview_rect = view.list_rect, view.preview_rect
        if list_rect:
            top, _, panel_h, list_w = list_rect
            title = self.list_title(rows)
            inner_w = list_w - 2
            with_when = self.sort_mode in DATE_SORTS
            cols = columns(inner_w, with_when)
            capacity = view.list_rows
            if self.view == "AI":
                self.draw_pipeline(top, panel_h, list_w, rows, capacity, list_active, clock)
                rows = []
            else:
                self.put(top + 1, 1, table_header(cols), curses.A_DIM, inner_w)
                self.draw_box(top, 0, panel_h, list_w, title, list_active, scroll_label(self.offset, capacity, len(rows)))
            ci_x = 1 + cols["glyph"] + pr_glyph_offset(cols)
            for i, item in enumerate(rows[self.offset:self.offset + capacity], self.offset):
                y = top + 2 + (i - self.offset)
                selected = i == self.index
                when = relative(activity_date(item, self.sort_mode, self.evidence.worklog), clock) if with_when else ""
                glyph, rest = table_row(item, cols, when, self.agent_glyph(item))
                # Selection is solid while the list has the keys, underlined while the preview does.
                sel = (curses.A_REVERSE if list_active else curses.A_UNDERLINE) if selected else 0
                self.put(y, 1, glyph, (sel or self.style(item.lane)) | bold, inner_w)
                self.put(y, 1 + len(glyph), rest, sel | (bold if selected else 0), inner_w - len(glyph))
                pr_cell = rest[pr_glyph_offset(cols) - 0:pr_glyph_offset(cols) + cols["pr"]].split(" ")
                if len(pr_cell) > 1 and pr_cell[1] in TONE:
                    self.put(y, ci_x + len(pr_cell[0]) + 1, pr_cell[1],
                             sel | bold | self.tone(pr_cell[1]), 1)
            if not rows and self.view != "AI":
                self.put(top + 3, 2, "No matching tickets. r: refresh  /: search  Esc: clear", curses.A_DIM)
        if preview_rect:
            top, px, panel_h, pw = preview_rect
            title = (f"{ticket.key} · {ticket.title}" if ticket else "No ticket") + (" · agent" if self.view == "AI" else "")
            x, detail_width = px + 2, pw - 4
            def tab_strip(short):
                parts = []
                for key, label, name in TABS:
                    label = label.split()[0] if short else label
                    parts += [(f" {key} {label} ", (curses.A_REVERSE | bold) if self.detail_tab == name else accent)]
                return parts
            tabs = tab_strip(False)
            if sum(len(t) for t, _ in tabs) > detail_width:
                tabs = tab_strip(True)
            if self.view == "AI":
                tabs = [(" ✦ AI mode: this ticket's worker · 1, 3-7 back to the ticket lanes ", accent)]
            self.put_parts(top + 1, x - 1, tabs, x + detail_width)
            summary, y0 = view.summary, top + 3
            for i, line in enumerate(summary):
                attr = (bold | self.style(ticket.lane)) if i == 0 else curses.A_BOLD if line.startswith("→") else 0
                self.put(y0 + i, x, line, attr, detail_width)
                if line.startswith("PR #"):
                    pieces = line.split(" ")
                    if len(pieces) > 2 and pieces[2] in TONE:
                        self.put(y0 + i, x + len(pieces[0]) + len(pieces[1]) + 2, pieces[2],
                                 bold | self.tone(pieces[2]), 1)
            if summary:
                self.put(y0 + len(summary), x, "─" * detail_width, curses.A_DIM, detail_width)
            lines, body_height, y0 = view.detail_lines, view.detail_rows, view.detail_top
            self.draw_box(top, px, panel_h, pw, title, not list_active,
                          scroll_label(self.preview_scroll, body_height, len(lines)))
            styles = {"heading": bold | accent, "day": bold | accent, "current": bold | curses.A_REVERSE,
                      "dim": curses.A_DIM}
            for y, row in enumerate(lines[self.preview_scroll:self.preview_scroll + body_height], y0):
                self.put(y, x, row.text, styles.get(row.style, 0), detail_width)
                if row.style == "event":
                    mark = row.text[EVENT_INDENT - 2:EVENT_INDENT - 1]
                    self.put(y, x + EVENT_INDENT - 2, mark, bold | (self.tone(mark) or accent), 1)

        # Bottom: the keys that work right now, then the message line.
        footer = [(label, [(k, ("scroll" if self.focus_pane == "preview" else d) if k == "j/k" else d, *rest)
                           for k, d, *rest in keys]) for label, keys in FOOTER]
        self.put_parts(height - 2, 1, self.key_parts(footer, width - 3), width - 1)
        self.put(height - 1, 1, self.message)
        if overlay:
            overlay()
        self.screen.refresh()

    def prompt(self, label, initial="", on_change=None):
        """Edit one line at the bottom. on_change(value) runs after each edit, the dashboard is
        redrawn behind the line and its returned text follows the value."""
        value, cursor = initial, len(initial)
        suffix = on_change(value) if on_change else ""
        curses.curs_set(1)
        try:
            while True:
                height, width = self.screen.getmaxyx()
                prefix = label + ": "
                available = max(1, width - len(prefix) - len(suffix) - 2)
                start = max(0, cursor - available + 1)

                def line():
                    self.screen.move(height - 1, 0)
                    self.screen.clrtoeol()
                    self.put(height - 1, 0, prefix + value[start:start + available] + suffix)
                self.draw(line) if on_change else line()
                self.screen.move(height - 1, min(width - 2, len(prefix) + cursor - start))
                self.screen.refresh()
                key = self.screen.get_wch()
                previous = value
                if key in ("\n", "\r"):
                    return value
                if key == "\x1b":
                    return None
                if key in (curses.KEY_BACKSPACE, "\x7f", "\b"):
                    if cursor:
                        value, cursor = value[:cursor - 1] + value[cursor:], cursor - 1
                elif key == curses.KEY_LEFT:
                    cursor = max(0, cursor - 1)
                elif key == curses.KEY_RIGHT:
                    cursor = min(len(value), cursor + 1)
                elif key in (curses.KEY_HOME, "\x01"):
                    cursor = 0
                elif key in (curses.KEY_END, "\x05"):
                    cursor = len(value)
                elif key == "\x15":
                    value, cursor = value[cursor:], 0
                elif isinstance(key, str) and key.isprintable():
                    value = value[:cursor] + key + value[cursor:]
                    cursor += 1
                if on_change and value != previous:
                    suffix = on_change(value)
        finally:
            curses.curs_set(0)

    def open_url(self, ticket, pr=False):
        known_jira = any(issue.get('key') == ticket.key for issue in self.evidence.jira.get('tickets', []))
        url = (ticket.prs[0].get("url") if pr and ticket.prs else
               config.get('jira', 'site').rstrip('/') + f"/browse/{ticket.key}" if not pr and known_jira and is_key(ticket.key) and config.get('jira', 'site') else None)
        from urllib.parse import urlsplit
        allowed = {'github.com', urlsplit(config.get('jira', 'site')).hostname}
        if self.demo or not url or urlsplit(url).scheme != 'https' or urlsplit(url).hostname not in allowed:
            self.message = "No supported link available" if not self.demo else "Demo: external actions disabled"
            return
        self.background("browser", "Opening browser", lambda: terminal.open_browser(run, url, config.get('workspace', 'browser')))

    def jump(self, ticket):
        if self.demo:
            self.message = "Demo: workspace jumps disabled"
            return
        workflow = self.workflow_factory()
        self.background('workspace', 'Finding ' + ticket.key + ' workspace',
                        lambda: workflow.open(ticket.key, ticket.worktree), 'launch')

    def action(self, key):
        if key == "C":
            self.crew_manager()
            return
        if key == "M":
            self.meeting()
            return
        ticket = self.selected()
        if not ticket:
            return
        if key == "j":
            self.open_url(ticket)
        elif key == "o":
            self.open_url(ticket, pr=True)
        elif key == "w":
            self.jump(ticket)
        elif key == "s":
            self.launch_agent(ticket)
        elif key == "n":
            self.start_work(ticket)
        elif key == "c":
            self.crew_worker(ticket)
        elif key == "x":
            self.archive_worker(ticket)
        elif key == "h":
            self.toggle_hidden(ticket)

    def help(self):
        lines = ["Sidequest attention queue / keys", "",
                 "MOVE",
                 "  j/k, arrows   Next / previous ticket (or scroll the preview)   gg / G  First / last",
                 "  Ctrl-f/b      Page the ticket list          Ctrl-d/u  Scroll the preview",
                 "  h / l, Enter  List / preview pane           gl / gL   Next / previous ticket needing you",
                 "  + / -         Grow / shrink ticket section   =       Reset 30/70 split (size is remembered)",
                 "  1, 3..6       All / In Dev / Needs me / Waiting / Clarify",
                 "  2             ✦ AI console: groups (Needs you, Working; z unfolds the rest), live pane below; Enter jump, v cells, L activity, m manager",
                 "                ⚠ rework: Jira or the PR sent the work back while the worker is past implement",
                 "                ⚠ merge conflict: the branch conflicts with main (GitHub, else the last fetched base)",
                 "  7             ⊘ Hidden: tickets you hid with Space h; Space h there shows one again",
                 "  /             Filter while typing (Enter keeps)  Esc  Clear filter, back to list",
                 "",
                 "WAIT starts at the later of Jira status entry or first assignment to you.",
                 "  Comments, commits and PR reviews do not reset WAIT.",
                 "  Mon–Fri 09–17 in your configured timezone; 8h = 1d. Missing history uses labeled observed wait.",
                 "VIEWS (details pane)",
                 "  a Activity (Jira + GitHub events only; opens first)   p Plan (tickets/DEMO-###/plan.md)",
                 "  d Updates (progress and recorded results)   v Overview",
                 "  c Questions (decision record: sidequest-data questions)   m Meetings (meetings.md)",
                 "  i AI: LIVE pane (i again types in, Ctrl-] out; y/n dialog; t tell; A answer; P peek; D diff)   s Work log  f Flow  u Standup",
                 "  The card on top: lane · stage · whose turn · waiting; PR + CI; dates; local branch; → next step.",
                 "  Activity marks: ✓ approved ✗ changes requested ✎ comment • commit → moved ⇄ assigned ↻ updated (a bare",
                 "  'updated' stamp doesn't say what changed).",
                 "",
                 "OPEN  (press Space, then)",
                 "  j Jira   o PR   w worktree shell   s agent workflows / custom prompt",
                 "  n create/reuse the ticket worktree (fix/ for Bugs) and open it: its tmux window, else a shell",
                 "  c start (or restart) the ticket's crew worker; ⚠ rework restarts it at implement   C open the crew manager",
                 "  x clean: archive the ticket's worker record (run.json → run.archived.json); AI mode drops it",
                 "  h hide the ticket from every lane and AI mode (7 Hidden lists them), or unhide it there",
                 "  M meeting: ticket (loads its notes) or general; meeting.command in a pane below; summary in m Meetings",
                 "",
                 "DATA",
                 "  r refresh Jira + GitHub via sidequest-data   e recheck Heroku   o / O choose / reverse sort",
                 "  w / gw  open the worktree through shell, tmux or Herdr",
                 "  ? help   q / Ctrl-q quit",
                 "",
                 "Text fields: Enter saves, Esc cancels, Ctrl-a/e move, Ctrl-u clears to start.",
                 f"Waiting stays one lane; reminders after {self.stale_days} business days, escalation after {self.escalate_days}.",
                 "Limits: assigned Jira inventory is paginated; 100 open PRs is an explicit limit. Only Jira write: Space n moves the ticket when jira.start_status is set;",
                 "Agent command: workspace.agent_command (default claude; configure your preferred CLI).",
                 "Terminal: workspace.terminal or SIDEQUEST_TERMINAL (auto, shell, tmux, herdr).",
]
        self.pager(lines)

    def pager(self, lines, headings=True, bottom=False, title="", styler=None):
        """Full-screen read-only lines: j/k and Ctrl-d/u scroll, any other key returns. headings: style
        upper-case lines; bottom: open at the end (a live pane's newest lines); title leads the bottom bar."""
        top = len(lines) if bottom else 0
        while True:
            height, _ = self.screen.getmaxyx()
            page = max(1, height - 2)
            fits = len(lines) <= page
            top = max(0, min(top, len(lines) - page))
            self.screen.erase()
            for y, line in enumerate(lines[top:top + page]):
                heading = headings and (line and not line.startswith(" ") and line.isupper()
                                        or line.startswith(("VIEWS", "OPEN")))
                styled = self.style(styler(line)) if styler and styler(line) else 0
                self.put(y, 1, line, (curses.A_BOLD | self.style("accent")) if heading or top + y == 0 else styled)
            self.put(height - 1, 1, (title + " · " if title else "")
                     + ("Press any key to return." if fits else "j/k or Ctrl-d/u scroll · any other key returns"
                        + ("  ·  more ↓" if top + page < len(lines) else "")), curses.A_DIM)
            self.screen.refresh()
            key = self.blocking(self.screen.get_wch)
            if key == curses.KEY_RESIZE:
                continue
            step = {"j": 1, curses.KEY_DOWN: 1, "k": -1, curses.KEY_UP: -1,
                    "\x04": page // 2, "\x15": -(page // 2)}.get(key)
            if step is None or fits:
                return
            top += step

    def show_diff(self, ticket):
        """D: the ticket worktree's whole change, read in a background job, then paged (read-only)."""
        if not ticket.worktree:
            self.message = f"No worktree for {ticket.key}; Space n creates one"
            return
        key, path, base = ticket.key, ticket.worktree, config.base_ref()
        self.background("diff", "Reading the diff for " + key, lambda: (key, branch_state.diff_lines(path, base)), "diff")

    def show_pending_page(self):
        """Open a page a background job prepared (the D diff); the loop calls it after drain()."""
        page, self.pending_page = self.pending_page, None
        if page:
            key, lines = page
            self.pager(lines, headings=False, title=f"{key} · DIFF, read-only", styler=diff_style)
            self.dirty = True

    def peek(self):
        """P: the selected worker's last live capture, full screen and read-only."""
        ticket = self.selected()
        live = self.views.live.get(ticket.key) if ticket else None
        if not live or live[0] is None:
            self.message = live[1] if live else "No live view yet; open the i AI tab first"
            return
        self.pager(live[0].splitlines(), headings=False, bottom=True,
                   title=f"{ticket.key} · LIVE, read-only (w opens the pane)")

    @staticmethod
    def worker_role(key, record):
        """The crew pane that runs the record's step: the challenger at challenge, else the worker."""
        return ("crew-challenger:" if record["step"] == "challenge" else "crew-worker:") + key

    def live_target(self):
        """(key, pane role) to read while a worker's LIVE box is on screen, else None."""
        ticket = self.selected()
        if self.demo or not ticket or not (self.view == "AI" or self.detail_tab == "AI"):
            return None
        record = self.views.run_record(ticket.key, PLANS)
        return (ticket.key, self.worker_role(ticket.key, record)) if record else None

    def crew_record(self, ticket):
        """The ticket's worker record for t and A, or None after saying why nothing can be sent."""
        if self.demo:
            self.message = "Demo: sending to crew workers is disabled"
            return None
        record = self.views.run_record(ticket.key, PLANS)
        if not record:
            self.message = f"No crew worker for {ticket.key}; Space c starts one"
        return record

    def pane_closed(self, key, note):
        """Remember a closed pane, so the LIVE box says so and the next t offers to start the worker."""
        self.events.put(("live", (key, None, note, time.time())))

    def ai_shown(self):
        """True while the selected ticket's AI view (the i AI tab or AI mode) is on screen."""
        return self.view == "AI" or self.detail_tab == "AI"

    def input_mode(self, ticket):
        """i in the AI view: every key goes to the worker's pane until Ctrl-]; the LIVE view fills the screen."""
        record = self.crew_record(ticket)
        if not record:
            return
        role, flow = self.worker_role(ticket.key, record), self.workflow_factory()
        self.live_at = 0.0
        try:
            self.screen.timeout(200)
            while True:
                self.drain()
                self.poll_live()
                self.draw_input(ticket.key, role)
                try:
                    key = self.screen.get_wch()
                except curses.error:
                    continue
                if key == LEAVE_INPUT:
                    self.message = f"Left input mode for {ticket.key}"
                    return
                mapped = pane_key(key)
                if mapped is None:
                    continue
                sent, note = flow.send_key(role, *mapped)
                if not sent:
                    self.pane_closed(ticket.key, note)
                    self.message = note
                    return
                self.live_at = 0.0
        finally:
            self.screen.timeout(self.wait_ms())
            self.dirty = True

    def draw_input(self, key, role):
        height, width = self.screen.getmaxyx()
        live = self.views.live.get(key)
        lines = (live[0].splitlines() if live and live[0] is not None else [live[1] if live else "Reading the pane…"])
        self.screen.erase()
        for y, line in enumerate(lines[-max(1, height - 1):]):
            self.put(y, 0, line, 0, width)
        self.put(height - 1, 0, f" INPUT → {key} ({role}) · keys go to the worker · Ctrl-] leaves ".ljust(width),
                 curses.A_REVERSE | curses.A_BOLD, width)
        self.screen.refresh()

    def dialog_key(self, ticket, allow):
        """y / n: answer the permission dialog the LIVE view shows with its own allow or deny key."""
        live = self.views.live.get(ticket.key)
        keys = crew.permission_keys(live[0]) if live and live[0] else None
        if not keys:
            self.message = f"No permission dialog in {ticket.key}'s pane"
            return
        record = self.crew_record(ticket)
        if not record:
            return
        sent, note = self.workflow_factory().send_key(self.worker_role(ticket.key, record), keys[0 if allow else 1], True)
        if not sent:
            self.pane_closed(ticket.key, note)
        self.message = (f"{'Allowed' if allow else 'Denied'} in {ticket.key}'s pane" if sent else note)
        self.live_at = 0.0

    def tell(self, ticket):
        """t: type a line and paste it into the worker's pane; with the pane closed, offer to start the
        worker with it. Only the person's own words are sent."""
        record = self.crew_record(ticket)
        if not record:
            return
        text = (self.prompt(f"Tell {ticket.key}'s worker: ") or "").strip()
        if not text:
            self.message = "Nothing sent"
            return
        key, live = ticket.key, self.views.live.get(ticket.key)
        if live and live[0] is None and live[1].startswith("No open worker pane"):
            if self.choose(f"NO OPEN WORKER PANE FOR {key}", ["Start the worker with this message", "Cancel"],
                           "Runs sidequest crew --again with your words · Enter · Esc cancel") != 0:
                self.message = "Nothing sent"
                return
            self.background("crew", "Starting crew worker for " + key,
                            lambda: run_crew([key, "--again", "--message", text]))
            return
        role, factory = self.worker_role(key, record), self.workflow_factory

        def task():
            sent, note = factory().send(role, text)
            if sent:
                return f"Sent to {key}'s {role.split(':')[0][5:]}"
            self.pane_closed(key, note)
            return f"{note}; press t again to start the worker with your message"
        self.background("tell", "Sending to " + key, task)

    def answer(self, ticket):
        """A: answer an open question. sidequest-data questions records it, then the worker is told; a closed
        pane starts the worker with the answer."""
        record = self.crew_record(ticket)
        if not record:
            return
        items = [q for q in self.views.question_items(ticket, PLANS)[2] if q["status"] != "answered"]
        if not items:
            self.message = f"No open questions for {ticket.key}"
            return
        index = 0
        if len(items) > 1:
            index = self.choose(f"ANSWER A QUESTION FOR {ticket.key}",
                                [f"{q['id']}  {q['text']}" for q in items] + ["Cancel"], "j/k · Enter answer · Esc cancel")
            if index is None or index >= len(items):
                self.message = "Nothing answered"
                return
        qid = items[index]["id"]
        text = (self.prompt(f"Answer {qid}: ") or "").strip()
        if not text:
            self.message = "Nothing answered"
            return
        key, role, factory = ticket.key, self.worker_role(ticket.key, record), self.workflow_factory
        words = f"{qid} is answered and already recorded: {text}. Continue from where you stopped."

        def task():
            error = run_answer(key, qid, text)
            if error:
                return error
            sent, note = factory().send(role, words)
            if sent:
                return f"Answered {qid} and told {key}'s worker"
            self.pane_closed(key, note)
            if note.startswith("No open worker pane"):
                return f"Answered {qid}; " + run_crew([key, "--again", "--message", words])
            return f"Answered {qid} (recorded); {note}"
        self.background("answer", f"Answering {qid} for {key}", task)

    def read_live(self, key, role):
        try:
            text, note = self.workflow_factory().capture(role, LIVE_LINES)
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
            text, note = None, str(exc)
        return key, text, note, time.time()

    def poll_live(self):
        """Read the LIVE pane in its own thread every LIVE_EVERY seconds; never a job, so no loading banner."""
        target = self.live_target()
        if not target or self.live_busy or time.monotonic() - self.live_at < LIVE_EVERY:
            return
        self.live_busy, self.live_at = True, time.monotonic()

        def worker():
            payload = (target[0], None, "Live view failed", time.time())
            try:
                payload = self.read_live(*target)
            finally:
                self.events.put(("live", payload))

        threading.Thread(target=worker, daemon=True).start()

    def loop(self, screen):
        self.screen = screen
        curses.curs_set(0)
        curses.set_escdelay(25)
        self.setup_colors()
        screen.keypad(True)
        wait = self.wait_ms()
        screen.timeout(wait)
        self.fit()
        self.load_worktrees()
        self.refresh_environments(quiet=True)
        last_ranked = time.monotonic()
        last_spinner = -1
        while True:
            self.drain()
            self.poll_live()
            if self.pending_page:
                self.show_pending_page()
            if time.monotonic() - last_ranked >= 60:
                self.rebuild()
                last_ranked = time.monotonic()
            frame = int(time.monotonic() * 8)
            if self.dirty or ((self.refreshing or self.jobs or self.animating()) and frame != last_spinner):
                self.draw()
                self.dirty = False
                last_spinner = frame
            if self.foreground_target:
                action, self.foreground_target = self.foreground_target, None
                self.run_foreground(action)
                continue
            if self.deferred_message and time.monotonic() - self.user_message_at >= 4:
                self.message, self.deferred_message = self.deferred_message, None
                self.dirty = True
            if self.wait_ms() != wait:
                wait = self.wait_ms()
                screen.timeout(wait)
            try:
                key = screen.get_wch()
            except curses.error:
                continue
            if not self.press(key):
                return

    def wait_ms(self):
        """How long the loop waits for a key. Keys end the wait at once; a longer idle wait
        only delays background results, so wake often only while something is changing."""
        busy = self.refreshing or self.jobs or self.deferred_message or self.pending
        return 50 if busy else 125 if self.animating() else 250

    def blocking(self, show):
        """Run a prompt or menu with no key timeout; tests have no screen."""
        screen = getattr(self, "screen", None)
        if screen is None:
            return show()
        screen.timeout(-1)
        try:
            return show()
        finally:
            screen.timeout(self.wait_ms())

    def press(self, key):
        """Apply one key. Returns False when the key quits the dashboard."""
        self.dirty = True
        before = self.message
        try:
            if key == curses.KEY_RESIZE:
                # A resize is not the key a waiting Space or g prefix expects; keep it waiting.
                if getattr(self, "screen", None):
                    self.screen.clear()
            elif self.pending:
                prefix, self.pending = self.pending, ""
                if prefix == " ":
                    # The menu hint only lives while Space is waiting; Esc or any key puts the
                    # bar back to what it said before (an action may then set its own message).
                    if self.message == self.space_hint:
                        self.message = before = self.space_before
                    self.blocking(lambda: self.action(key))
                elif key == "g":
                    self.index, self.preview_scroll = 0, 0
                elif key == "w":
                    ticket = self.selected()
                    if ticket:
                        self.jump(ticket)
                elif key in ("l", "L"):
                    rows = self.visible()
                    direction = 1 if key == "l" else -1
                    wanted = ((lambda t: bool(self.ai_view(t) and self.ai_view(t).needs_person)) if self.view == "AI" else
                              (lambda t: t.lane in ("Needs me", "Clarify") or t.age >= self.stale_days))
                    for step in range(1, len(rows) + 1):
                        i = (self.index + direction * step) % len(rows)
                        if wanted(rows[i]):
                            self.index, self.preview_scroll = i, 0
                            break
            elif key in ("q", "\x11"):
                return False
            elif key in (" ", "g"):
                self.pending = key
                if key == " ":
                    self.space_before = self.message
                    self.space_hint = self.message = "Space → " + "  │  ".join(
                        label + ": " + "  ".join(f"{k} {d}" for k, d in keys) for label, keys in SPACE_MENU)
            elif key in ("j", curses.KEY_DOWN, "k", curses.KEY_UP):
                delta = 1 if key in ("j", curses.KEY_DOWN) else -1
                if self.focus_pane == "preview":
                    self.preview_scroll = max(0, self.preview_scroll + delta)
                else:
                    self.index += delta
                    self.preview_scroll = 0
            elif key in ("\x06", "\x02", "G"):
                self.index = len(self.visible()) - 1 if key == "G" else self.index + (1 if key == "\x06" else -1) * self.viewport().list_rows
                self.preview_scroll = 0
            elif key in ("\x04", "\x15"):
                self.preview_scroll = max(0, self.preview_scroll + (1 if key == "\x04" else -1) * max(1, self.viewport().detail_rows // 2))
            elif key in ("+", "-", "="):
                self.resize_sections({"+": 1, "-": -1, "=": 0}[key])
            elif key in ("\n", "\r") and self.view == "AI" and self.selected():
                self.jump(self.selected())
            elif key in ("z", "v", "L", "m") and self.view == "AI":
                self.console_key(key)
            elif key in ("h", "l", "\n", "\r"):
                self.focus_pane = "list" if key == "h" else "preview"
            elif isinstance(key, str) and len(key) == 1 and key in "1234567":
                self.view, self.index, self.preview_scroll = VIEWS[int(key) - 1], 0, 0
            elif key == "/":
                self.blocking(self.search)
            elif key == "\x1b":
                self.query, self.focus_pane, self.preview_scroll = "", "list", 0
            elif key == "r":
                self.refresh()
            elif key == "e":
                self.refresh_environments()
            elif key == "o":
                self.choose_sort()
            elif key == "O":
                self.set_sort(self.sort_mode, not self.sort_descending)
            elif key == "w":
                ticket = self.selected()
                if ticket:
                    self.jump(ticket)
            elif key == "P":
                self.peek()
            elif key == "D" and self.selected():
                self.show_diff(self.selected())
            elif key == "i" and self.ai_shown() and self.selected():
                self.input_mode(self.selected())
            elif key in ("y", "n") and self.ai_shown() and self.selected():
                self.dialog_key(self.selected(), key == "y")
            elif key in ("t", "A") and self.selected():
                (self.tell if key == "t" else self.answer)(self.selected())
            elif key == "y" and self.detail_tab == "Standup":
                self.copy_standup()
            elif key in TAB_KEYS and self.view != "AI":
                self.detail_tab = TAB_KEYS[key]
                self.preview_scroll = 0
                self.focus_pane = "preview"
            elif key == "?":
                self.help()
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
            self.message = str(exc)
        self.fit()
        if self.message != before:
            self.user_message_at = time.monotonic()
        return True


def main():
    global PLANS
    parser = argparse.ArgumentParser(prog='sidequest', description=__doc__, epilog=SUBCOMMANDS,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--demo", action="store_true", help="Isolated sample data; no external actions")
    parser.add_argument("--refresh", action="store_true", help="Refresh in background on startup")
    parser.add_argument("--list", action="store_true", help="Print the queue without a TUI")
    parser.add_argument("--standup", action="store_true", help="Print a preview of your next standup and exit")
    parser.add_argument("--report", action="store_true",
                        help="Show the newest daily report (or run workspace.report_command) and exit")
    parser.add_argument("--update-report", action="store_true",
                        help="Rewrite the Standup section of today's report with the draft from your commits "
                             "(used by sidequest --update-report; the old file is kept in the snapshot directory/report-backups)")
    parser.add_argument("--standup-time", default=os.environ.get("SIDEQUEST_STANDUP_TIME", "09:00"),
                        help="When your standup starts, HH:MM (default 09:00, or $SIDEQUEST_STANDUP_TIME)")
    parser.add_argument("--snapshots", type=Path, default=config.STATE_DIR / 'snapshots')
    parser.add_argument("--data-dir", type=Path, default=config.DATA_DIR)
    parser.add_argument("--stale-days", type=int, default=2)
    parser.add_argument("--escalate-days", type=int, default=5)
    args = parser.parse_args()
    if args.report:
        raise SystemExit(show_report(args.snapshots, [arg for arg in sys.argv[1:] if arg != '--report']))
    if args.stale_days < 1 or args.escalate_days < args.stale_days:
        parser.error("Require 1 <= stale-days <= escalate-days")
    try:
        standup_time = standup.parse_standup_time(args.standup_time)
    except ValueError:
        parser.error("--standup-time must look like 09:00")
    refresh_error = None
    if args.refresh and not args.demo and (args.list or args.standup or args.update_report):
        try:
            run(['sidequest-data', 'collect', '--json', '--out', str(args.snapshots)], timeout=300)
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            refresh_error = str(exc)  # cached results still print, marked incomplete
    store = Store(":memory:") if args.demo else Store(args.data_dir / "tickets.sqlite3")
    demo_tickets = tempfile.TemporaryDirectory() if args.demo else None
    if demo_tickets:
        PLANS = Path(demo_tickets.name)  # the demo never reads the real ticket folders
    try:
        app = App(store, args.snapshots, args.demo, args.stale_days, args.escalate_days, standup_time)
        if refresh_error:
            app.evidence.refresh_errors = [refresh_error, *app.evidence.refresh_errors]
        if args.update_report and args.demo:
            parser.error("--update-report needs real data, not --demo")
        if (args.standup or args.list or args.update_report) and not args.demo:
            # The git history (which sets the order) normally loads in the background; collect it once here.
            app.evidence.windows = worktrees()
            app.rebuild()
            try:
                app.evidence.worklog = collect_worklog([{"key": t.key, "worktree": t.worktree} for t in app.tickets], ROOT, run)
            except (OSError, RuntimeError, subprocess.TimeoutExpired):
                pass
            app.rebuild()
        if args.update_report:
            # Today's report is for today's standup: draft that meeting even after it started
            # (the refresh only adds new Today items to a standup that's already written).
            data = dict(standup.preview(app.tickets, app.evidence.worklog, now(), app.standup_time, app.escalate_days,
                                        app.stale_days, today=True), written=None)
            jira_time = (app.evidence.jira or app.evidence.fallback).get("generated_at")
            sources = (f"Jira {source_age(jira_time)} · GitHub {source_age(app.evidence.prs.get('generated_at'))} · "
                       f"git {source_age(app.evidence.worklog.get('generated_at'))}")
            clock = now()
            result = standup.update_report(reports_dir(args.snapshots), data, clock, sources,
                                           args.snapshots / "report-backups")
            if result:
                print(f"Standup updated in {result['path']} (for {data['meeting']:%a %d %b %H:%M}).")
                print(f"Previous version: {result['backup']}")
                if refresh_error:
                    print('Written from cached results; refresh incomplete: ' + refresh_error, file=sys.stderr)
                    return 1
            else:
                print(f"No report for {clock:%Y-%m-%d} in {reports_dir(args.snapshots)} yet (reports are supplied by you), "
                      "so nothing was changed. "
                      f"Draft for {data['meeting']:%a %d %b %H:%M}:\n")
                print(standup.as_text(data))
                if refresh_error:
                    print('Draft from cached results; refresh incomplete: ' + refresh_error, file=sys.stderr)
                raise SystemExit(3)
            return
        if args.standup:
            data = app.standup_data()
            print(f"Next standup: {data['meeting']:%a %d %b, %H:%M}\n")
            print(standup.as_text(data))
            return 1 if app.evidence.refresh_errors else 0
        if args.list:
            for ticket in app.visible():
                stamp = last_commit(ticket, app.evidence.worklog)
                when = stamp.astimezone(now().tzinfo).strftime("%d %b %H:%M") if stamp else "no commits"
                print(f"{ticket.key:<12} {when:<12} {ticket.lane:<12} {ticket.wait_label:>6}  {ticket.action} | {ticket.title}")
            if app.evidence.refresh_errors:
                print('Cached results; refresh incomplete: ' + ' | '.join(app.evidence.refresh_errors), file=sys.stderr)
            return 1 if app.evidence.refresh_errors else 0
        if args.refresh:
            app.refresh()
        curses.wrapper(app.loop)
    except KeyboardInterrupt:
        pass
    finally:
        store.close()
        if demo_tickets:
            demo_tickets.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
