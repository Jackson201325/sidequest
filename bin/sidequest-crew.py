#!/usr/bin/env python3
"""sidequest crew: a manager agent for every ticket, and one worker agent per ticket worktree.

  sidequest crew                    open the manager (crew.manager_command) in a pane below this
                                    one (40% of its height) in tmux or Herdr, else in this terminal;
                                    an open manager pane is selected instead
  sidequest crew --continue         continue the last manager chat (Claude Code); --new starts a
                                    new one; with neither, a terminal is asked when a last chat exists
  sidequest crew APP-1 APP-2        start a worker (crew.worker_command) in each ticket's worktree
                                    window; it runs start, implement, qa-local and ship-check (its
                                    review runs in an Opus 5.6 subagent, written to review.md) and
                                    stops when it needs you or is ready; after a ready ship-check it
                                    starts the challenger (crew.challenge_command, default Opus),
                                    which assumes the work is wrong and checks it before you ship
  sidequest crew --review APP-1     review a teammate's PR from the dashboard's Code reviews lane (8): a reviewer
                                    starts in a detached worktree (review-APP-1), checks the PR locally and on its
                                    review app, and drafts comments for you; without a key, prints that list
  sidequest crew --status           every worker's step and state, the ones waiting on you first, with
                                    what the dashboard shows ([shown: ...]) and any ⚠ conflict line;
                                    tickets hidden in the dashboard (Space h) are left out and counted
  sidequest crew --status --json    the same as JSON: {"workers": [{key, record, view}], "hidden": <count>}
  sidequest crew APP-1 --after-stop the worker's Stop hook: starts the challenger only when ship-check
                                    is ready; always exits 0

A worker or challenger recorded as working or queued whose tmux pane is gone starts again without --again.

In tmux a ticket keeps one worker pane and one challenger pane; a later request for that ticket is
pasted into the open pane's agent session instead of a new split ("prompt sent to the open worker pane").
Workers report through `sidequest-data run`; the dashboard shows it on the card and in AI mode (2).
Tickets assigned to someone else, in a crew.skip_statuses Jira status (review, QA, Approved, Blocked, Done),
or whose Jira lookup failed are skipped unless --again; unassigned tickets start. When Jira or the PR (from
the last snapshot; no GitHub call) sent the work back and the worker is past implement, it starts again at
implement with the cause, also in a skipped status. Workers never commit, push, open PRs or post. Exit 0: done; 1: a ticket was skipped; 2: usage or settings.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sidequest.project_flag import take

take(sys.argv)
try:
    from sidequest import config, court, crew, hidden, reconcile, runs
except ValueError as exc:
    raise SystemExit('sidequest crew: ' + str(exc))
from sidequest.qa import tickets_dir
from sidequest.skills import DATA
from sidequest.snapshots import SnapshotStore
from sidequest.ticket_keys import pr_ticket

SIDEQUEST = shlex.quote(str(ROOT / 'bin' / 'sidequest'))
MANAGER_WINDOW = 'Crew'
SKIP_STATUSES = court.SKIP_STATUSES
SNAPSHOTS = config.STATE_DIR / 'snapshots'  # collector.DEFAULT_OUT
HIDDEN_DB = hidden.DATABASE


def jira_ticket(key):
    """Status and assignee from Jira (read-only), or None when the lookup fails."""
    try:
        out = subprocess.run([str(ROOT / 'bin' / 'sidequest-data'), 'ticket', key, '--json'],
                             capture_output=True, text=True, timeout=30, check=True).stdout
        return json.loads(out)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


waiting_reason = court.waiting_reason


def jira_tickets(keys):
    if not keys:
        return {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        return dict(zip(keys, pool.map(jira_ticket, keys)))


def snapshot_prs(keys):
    """{key: open PRs} from the last published snapshot: read-only, no GitHub call; {} without one."""
    try:
        prs = SnapshotStore(SNAPSHOTS).read()['sources'].get('prs', {}).get('open_prs', [])
    except (OSError, ValueError, AttributeError):
        return {}
    known = {key.rsplit('-', 1)[0].upper() for key in keys} | {p.upper() for p in config.get('jira', 'projects', [])}
    found = {}
    for pr in prs if isinstance(prs, list) else []:
        key = pr_ticket(pr, known) if isinstance(pr, dict) else None
        if key in keys:
            found.setdefault(key, []).append(pr)
    return found


def snapshot_reviews():
    """{key: listed PRs} of the Code reviews lane, from the last published snapshot."""
    try:
        prs = SnapshotStore(SNAPSHOTS).read()['sources'].get('reviews', {}).get('prs', [])
    except (OSError, ValueError, AttributeError):
        return {}
    found, left_out = {}, hidden.keys(HIDDEN_DB)
    for pr in prs:
        if pr.get('ticket') not in left_out:
            found.setdefault(pr.get('ticket'), []).append(pr)
    return found


def review_lines(prs, clock):
    lines = []
    for key, listed in prs.items():
        try:
            record = runs.read(tickets_dir() / key / runs.REVIEW_FILE)
        except (OSError, ValueError):
            record = None
        lines += [f"{key}  #{pr['number']}  {pr.get('author') or '?'}  {pr.get('title') or ''}"
                  + (f"  [{runs.summary(record, clock)}]" if record else '') for pr in listed]
    return lines or ['No teammate PR is ready for a review in the last snapshot']


def shared_view(record, tickets, prs):
    facts = reconcile.from_jira(tickets.get(record['key']), prs.get(record['key']))
    return facts, (reconcile.view(facts, record) if facts else None)


def status_lines(records, clock, tickets, prs):
    """runs.table plus what the dashboard shows when Jira or the PR changes it, and the conflict line."""
    statuses = {key: t.get('status') for key, t in tickets.items() if t and t.get('status')}
    lines = runs.table(records, clock, statuses)
    out = []
    for line, record in zip(lines, records):
        _, shown = shared_view(record, tickets, prs)
        if shown and (shown.shown['step'], shown.label) != (record['step'], runs.LABELS[record['state']]):
            line += f"  [shown: {shown.shown['step']} · {shown.label}]"
        if shown and shown.conflict:
            line += "  ⚠ " + shown.conflict
        out.append(line)
    return out or lines


def status_json(records, tickets, prs, hidden_count=0):
    """Workers: the raw run.json record and the shared view (None when Jira failed) for each one.
    hidden: how many tickets hidden in the dashboard were left out; their keys never reach an agent."""
    result = []
    for record in records:
        facts, shown = shared_view(record, tickets, prs)
        result.append({'key': record['key'], 'record': record, 'view': None if not shown else {
            'step': shown.shown['step'], 'state': shown.shown['state'], 'label': shown.label,
            'needs_person': shown.needs_person, 'conflict': shown.conflict, 'rework': shown.rework,
            'jira_status': facts.status, 'court': facts.court}})
    return json.dumps({'workers': result, 'hidden': hidden_count}, ensure_ascii=False, indent=2)


def rework_line(tickets, prs):
    def line(key, record):
        facts = reconcile.from_jira(tickets.get(key), prs.get(key))
        return reconcile.sent_back(facts, record) if facts else None
    return line


def read_quietly(key):
    try:
        return runs.read(tickets_dir() / key / 'run.json')
    except (OSError, ValueError):
        return None


def find_worktree(key):
    from sidequest.worktrees import lookup
    repository = config.workspace_repository()
    if not repository:
        return {'state': 'none'}

    def git(*args):
        return subprocess.run(['git', '-C', repository, *args], capture_output=True, text=True, check=True).stdout
    try:
        names = git('for-each-ref', '--format=%(refname:lstrip=2)', 'refs/heads')
        return lookup(key, git('worktree', 'list', '--porcelain'), names.splitlines())
    except (OSError, subprocess.CalledProcessError):
        return {'state': 'none'}


def workflow():
    from sidequest.application import build_workflow
    from sidequest.terminal import ShellTerminal
    flow = build_workflow(config.SETTINGS, os.environ)
    return flow, isinstance(flow.terminal, ShellTerminal)


def worker_launcher(flow, worker, data, agent='worker'):
    """Workers start in the background: the person stays in the window they are in. In tmux each
    ticket keeps one pane per agent: a later request goes to the open pane's session, and launch
    returns True so dispatch reports the prompt as sent, not a new start."""
    from sidequest import tmux
    from sidequest.terminal import TmuxTerminal, agent_argv, agent_display_name

    def launch(key, path, prompt):
        review = agent == 'review'
        flow.agent_command = crew.worker_command(worker, key, data, None if review else SIDEQUEST, review)
        title = 'review-' + key if review else key
        terminal = getattr(flow, 'terminal', None)
        if isinstance(terminal, TmuxTerminal):
            argv, role = agent_argv(prompt, flow.agent_command), f'crew-{agent}:{key}'
            reused = tmux.role_pane(terminal.run, terminal.session, role) is not None
            tmux.start_agent(terminal.run, title, path, argv, True, terminal.session,
                             agent_display_name(argv), focus=False, role=role)
            return reused
        return flow.agent(title, path, prompt, focus=False).message
    return launch


def pane_alive(flow):
    """alive(key, agent) for dispatch: tmux knows whether a crew pane is open; other terminals do not."""
    from sidequest import tmux
    from sidequest.terminal import TmuxTerminal
    terminal = getattr(flow, 'terminal', None)
    if not isinstance(terminal, TmuxTerminal):
        return None
    return lambda key, agent: tmux.role_pane(terminal.run, terminal.session, f'crew-{agent}:{key}') is not None


def ask_resume(chosen, ask=input, interactive=None):
    """--continue or --new decide; else a terminal is asked when a last manager chat exists."""
    if chosen is not None:
        return chosen
    if not (sys.stdin.isatty() if interactive is None else interactive):
        return False
    if not crew.last_manager_session(tickets_dir()):
        return False
    try:
        answer = ask('Continue the last crew manager chat? [Y/n] ').strip().lower()
    except EOFError:
        return False
    return answer in ('', 'y', 'yes')


def open_manager(flow, in_shell, environ=os.environ, resume=False):
    """The manager opens in a pane below the caller's pane (40% of its height) inside tmux or Herdr;
    a tmux pane that is already open is selected instead. With resume, Claude Code continues the
    last manager chat; a new chat's session id is saved only when a new manager starts."""
    from sidequest import tmux
    from sidequest.terminal import TmuxTerminal, run_request
    folder = tickets_dir()
    folder.mkdir(parents=True, exist_ok=True)
    command = config.get('crew', 'manager_command') or crew.DEFAULT_MANAGER
    if config.PROJECT:
        command = 'env SIDEQUEST_PROJECT=' + shlex.quote(config.PROJECT) + ' ' + command
    argv, new_session = crew.manager_argv(command, crew.manager_prompt(DATA, SIDEQUEST), folder, resume)
    flow.agent_command = shlex.join(argv[:-1])

    def started():
        if new_session:
            crew.save_manager_session(folder, new_session)
    if isinstance(flow.terminal, TmuxTerminal) and environ.get('TMUX_PANE'):
        message = tmux.open_below(flow.terminal.run, environ['TMUX_PANE'], str(folder), argv, 'crew')
        if not message.startswith('Switched'):
            started()
        print(message)
        return 0
    if hasattr(flow.terminal, 'split_below'):
        message = flow.terminal.split_below(str(folder), argv).message
        started()
        print(message)
        return 0
    session = getattr(flow.terminal, 'session', None)
    if session:
        for line in tmux.list_panes(flow.terminal.run).splitlines():
            parts = line.split('\t')
            if len(parts) == 4 and parts[0] == session and parts[2] == MANAGER_WINDOW:
                flow.terminal.run(['tmux', 'select-window', '-t', parts[1]], timeout=5)
                print('Switched to the ' + MANAGER_WINDOW + ' window')
                return 0
    result = flow.agent(MANAGER_WINDOW, str(folder), argv[-1])
    started()
    if in_shell and result.foreground:
        return run_request(result.foreground)
    print(result.message)
    return 0


def main():
    parser = argparse.ArgumentParser(prog='sidequest crew', description=__doc__.split('\n')[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    parser.add_argument('keys', nargs='*', help='ticket keys such as APP-123, or only their numbers')
    parser.add_argument('--status', action='store_true', help='print every worker and exit')
    parser.add_argument('--json', action='store_true',
                        help='with --status: print each worker\'s run.json record and the shared view as JSON')
    parser.add_argument('--review', action='store_true',
                        help="review teammates' PRs for these tickets; without keys, print the ones that are ready")
    parser.add_argument('--again', action='store_true',
                        help='start a worker even when one is recorded as running, or the ticket is with someone else')
    parser.add_argument('--dry-run', action='store_true',
                        help='show what would start (workers, or the manager without keys); launch nothing')
    parser.add_argument('--after-stop', action='store_true',
                        help="worker Stop hook: start the challenger only after a ready ship-check; always exits 0")
    chat = parser.add_mutually_exclusive_group()
    chat.add_argument('--continue', dest='resume', action='store_true', default=None,
                      help='manager only: continue the last manager chat (Claude Code)')
    chat.add_argument('--new', dest='resume', action='store_false', help='manager only: start a new manager chat')
    args = parser.parse_args()
    clock = datetime.now(timezone.utc)
    if args.status:
        left_out = hidden.keys(HIDDEN_DB)
        records = [r for r in runs.all_records(tickets_dir()) if r['key'] not in left_out]
        keys = [r['key'] for r in records]
        found, prs = jira_tickets(keys), snapshot_prs(keys)
        if args.json:
            print(status_json(records, found, prs, len(left_out)))
        else:
            lines = status_lines(records, clock, found, prs)
            count = len(left_out)
            print('\n'.join(lines + ([f"{count} hidden ticket{'s' if count != 1 else ''} left out (lane 7 Hidden in the "
                                      "dashboard lists them)"] if count else [])))
        return 0
    from sidequest.start import full_key
    try:
        keys = [full_key(key, config.get('jira', 'projects', [])) for key in args.keys]
        if args.after_stop and not (keys and all(crew.challenge_due(read_quietly(key)) for key in keys)):
            return 0
        if args.review and not keys:
            print('\n'.join(review_lines(snapshot_reviews(), clock)))
            return 0
        flow, in_shell = (None, False) if args.dry_run else workflow()
    except (RuntimeError, ValueError) as exc:
        print('sidequest crew: ' + str(exc), file=sys.stderr)
        return 0 if args.after_stop else 2
    if not keys:
        if args.dry_run:
            print('would open the crew manager: ' + (config.get('crew', 'manager_command') or crew.DEFAULT_MANAGER))
            return 0
        try:
            return open_manager(flow, in_shell, resume=ask_resume(args.resume))
        except RuntimeError as exc:
            print('sidequest crew: ' + str(exc), file=sys.stderr)
            return 1
    if in_shell:
        print('sidequest crew: workers need their own windows; run this inside tmux or Herdr (sidequest up)',
              file=sys.stderr)
        return 0 if args.after_stop else 2
    if args.review:
        reviewer = worker_launcher(flow, config.get('crew', 'worker_command') or crew.DEFAULT_WORKER, DATA, 'review')
        alive = pane_alive(flow)
        try:
            lines, skipped = crew.dispatch_reviews(
                keys, snapshot_reviews(), lambda key, number: flow.workspace.review_worktree(key, number), tickets_dir(),
                reviewer, DATA, clock.isoformat(timespec='seconds'), args.again, args.dry_run,
                alive=alive and (lambda key: alive(key, 'review')))
        except RuntimeError as exc:
            print('sidequest crew: ' + str(exc), file=sys.stderr)
            return 1
        print('\n'.join(lines))
        return 1 if skipped else 0
    launch = worker_launcher(flow, config.get('crew', 'worker_command') or crew.DEFAULT_WORKER, DATA)
    challenger = worker_launcher(flow, config.get('crew', 'challenge_command') or crew.DEFAULT_CHALLENGER, DATA,
                                 'challenger')
    skip = config.get('crew', 'skip_statuses') or SKIP_STATUSES
    found, prs = jira_tickets(keys), snapshot_prs(keys)
    try:
        lines, skipped = crew.dispatch(keys, find_worktree, tickets_dir(), launch, DATA,
                                       clock.isoformat(timespec='seconds'), args.again, args.dry_run,
                                       waiting=lambda key: waiting_reason(found.get(key), skip),
                                       challenger=challenger, alive=pane_alive(flow), rework=rework_line(found, prs))
    except RuntimeError as exc:
        print('sidequest crew: ' + str(exc), file=sys.stderr)
        return 0 if args.after_stop else 1
    print('\n'.join(lines))
    return 1 if skipped and not args.after_stop else 0


if __name__ == '__main__':
    raise SystemExit(main())
