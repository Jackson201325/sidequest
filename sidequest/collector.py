"""Collect configured services once and retain each failed source atomically."""
import fcntl
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from sidequest import config, court, github, identity
from sidequest.access import failure_for
from sidequest.jira import client
from sidequest.snapshots import SnapshotStore, stamp
from sidequest.ticket_keys import pr_ticket

DEFAULT_OUT = config.STATE_DIR / 'snapshots'


def collect_prs():
    if not identity.GITHUB_REPO:
        return {'enabled': False, 'open_prs': []}
    rows = github.list_open_prs(include_activity=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        prs = list(pool.map(lambda row: github.enrich_pr(row, include_threads=True, include_activity=True), rows))
    return {'enabled': True, 'repo': identity.GITHUB_REPO, 'open_prs': prs}


def collect_jira(prs=()):
    if not config.get('jira', 'site'):
        return {'enabled': False, 'jira_available': True, 'tickets': []}
    account = identity.JIRA_ACCOUNT_ID or client.jira('GET', '/rest/api/3/myself').get('accountId')
    if not account:
        raise client.JiraError('Jira account could not be identified')
    projects = config.get('jira', 'projects', [])
    jql = 'assignee = currentUser() AND statusCategory != Done'
    if projects:
        jql += ' AND project IN (' + ','.join('"' + key + '"' for key in projects) + ')'
    issues = client.search(jql + ' ORDER BY created ASC', ['summary'], None)
    assigned = list(dict.fromkeys(row['key'] for row in issues))
    # Same rule and known prefixes as the queue (core.tickets_from), so both agree on a PR's ticket.
    # A missing, hidden or moved PR-derived key drops out instead of failing all of Jira.
    known = set(projects) | {key.rsplit('-', 1)[0] for key in assigned}
    extra = [key for key in dict.fromkeys(filter(None, (pr_ticket(pr, known) for pr in prs)))
             if key not in assigned]

    def fetch(key):
        try:
            return client.fetch_one(key, include_activity=True, account_id=account)
        except client.JiraError as exc:
            if key in extra and getattr(exc, 'status', None) in (301, 403, 404):
                return None
            raise
    with ThreadPoolExecutor(max_workers=4) as pool:
        tickets = [ticket for ticket in pool.map(fetch, assigned + extra) if ticket is not None]
    return {'enabled': True, 'jira_available': True, 'tickets': tickets}


def find_issues(keys):
    """Jira issues for keys that came from PRs. Jira refuses a whole search that names one unknown key,
    so a refused search is split until only the unknown keys drop out."""
    if not keys:
        return []
    try:
        return client.search('key in (' + ','.join('"' + key + '"' for key in keys) + ')',
                             ['summary', 'status', 'assignee', 'priority', 'issuetype', 'updated'], None)
    except client.JiraError as exc:
        if exc.status != 400:
            raise
        half = len(keys) // 2
        return find_issues(keys[:half]) + find_issues(keys[half:]) if half else []


def collect_reviews():
    """Other people's open PRs that wait for a review: not a draft, not approved yet, and with a ticket
    that Jira says is ready (court.ready_for_review). GitHub keeps "changes requested" after the author
    fixed the PR, so Jira decides there."""
    account = identity.JIRA_ACCOUNT_ID or client.jira('GET', '/rest/api/3/myself').get('accountId')
    if not account:
        raise client.JiraError('Jira account could not be identified')
    prs = []
    for row in github.list_review_prs():
        pr = dict(github.enrich_pr(row, include_threads=False), author=(row.get('author') or {}).get('login') or '?')
        if pr['ticket'] and not pr['wip'] and pr['review_decision'] != 'APPROVED':
            prs.append(pr)
    tickets = {}
    for issue in find_issues(list(dict.fromkeys(pr['ticket'] for pr in prs))):
        fields = issue.get('fields') or {}
        assignee = fields.get('assignee') or {}
        tickets[issue.get('key')] = {
            'summary': fields.get('summary') or '', 'status': client.name(fields.get('status')) or 'Unknown',
            'priority': client.name(fields.get('priority')), 'issue_type': client.name(fields.get('issuetype')),
            'assignee': client.name(assignee) or 'Unassigned', 'assignee_ok': assignee.get('accountId') == account,
            'updated': fields.get('updated')}
    ready = [dict(pr, jira=tickets[pr['ticket']]) for pr in prs if pr['ticket'] in tickets
             and court.ready_for_review(tickets[pr['ticket']]['status'], tickets[pr['ticket']]['assignee_ok'])]
    return {'enabled': True, 'repo': identity.GITHUB_REPO, 'prs': ready}


def sync_jql():
    """sync.tickets_jql, else your unfinished tickets in the configured projects."""
    configured = config.get('sync', 'tickets_jql')
    if configured:
        return configured
    projects = config.get('jira', 'projects', [])
    jql = 'assignee = currentUser() AND statusCategory != Done'
    return jql + (' AND project IN (' + ','.join('"' + key + '"' for key in projects) + ')' if projects else '')


def collect_sync_tickets():
    """The tickets `sidequest up` prepares a worktree for (read-only search)."""
    if not config.get('jira', 'site'):
        return {'enabled': False, 'tickets': []}
    issues = client.search(sync_jql() + ' ORDER BY created ASC', ['summary', 'issuetype', 'status'], None)
    tickets = [{'key': row['key'], 'summary': (row.get('fields') or {}).get('summary') or '',
                'issue_type': ((row.get('fields') or {}).get('issuetype') or {}).get('name') or '',
                'status': ((row.get('fields') or {}).get('status') or {}).get('name') or ''} for row in issues]
    return {'enabled': True, 'jql': sync_jql(), 'tickets': tickets}


def collect_merged_prs():
    if not identity.GITHUB_REPO:
        return {'enabled': False, 'prs': []}
    return {'enabled': True, 'repo': identity.GITHUB_REPO, 'prs': github.list_merged_prs()}


def collect(directory=DEFAULT_OUT, max_age=0, sync=False):
    """Refresh Jira and PRs; with sync=True (only `sidequest up`) also the sync tickets and merged PRs."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / '.collect.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        store = SnapshotStore(directory)
        previous = store.read()
        disabled = {name for name, enabled in (('jira', bool(config.get('jira', 'site'))),
                                               ('prs', bool(identity.GITHUB_REPO))) if not enabled}
        retained_disabled = {name for name in disabled if name in previous['sources']
                             and previous['sources'][name].get('enabled') is not False}
        # A run without sync does not collect the sync sources, so it must not forget that they failed:
        # `sidequest up --offline` would then plan from their old data without saying so.
        kept = {} if sync else {name: message for name, message in (previous.get('failures') or {}).items()
                                if name in ('sync_tickets', 'merged_prs')}
        if (max_age and not sync and not retained_disabled and not set(previous.get('failures') or {}) - set(kept)
                and {'jira', 'prs'} <= set(previous['sources'])):
            dates = [datetime.fromisoformat(previous['sources'][name]['generated_at']) for name in ('jira', 'prs')]
            if all(0 <= (datetime.now(identity.TZ) - date).total_seconds() < max_age for date in dates):
                return previous
        updates, failures = {}, dict(kept)
        def retain_or_update(name, source):
            if source.get('enabled') is False and name in retained_disabled:
                label, setting = ('Jira', 'jira.site') if name == 'jira' else ('GitHub', 'github.repository')
                failures[name] = label + ' is not configured; configure ' + setting + '. Previous data retained.'
            else:
                updates[name] = dict(source, generated_at=stamp())
        try:
            retain_or_update('prs', collect_prs())
        except (OSError, RuntimeError, ValueError, SystemExit) as exc:
            failures['prs'] = str(failure_for('GitHub', exc))
        prs = updates.get('prs', previous['sources'].get('prs', {}))
        try:
            retain_or_update('jira', collect_jira(prs.get('open_prs', [])))
        except (OSError, RuntimeError, ValueError, SystemExit, KeyError) as exc:
            failures['jira'] = str(failure_for('Jira', exc))
        if identity.GITHUB_REPO and config.get('jira', 'site'):
            try:
                updates['reviews'] = dict(collect_reviews(), generated_at=stamp())
            except (OSError, RuntimeError, ValueError, SystemExit, KeyError) as exc:
                failures['reviews'] = str(failure_for(getattr(exc, 'service', 'GitHub'), exc))
        if sync:
            for name, label, collect_source in (('sync_tickets', 'Jira', collect_sync_tickets),
                                                ('merged_prs', 'GitHub', collect_merged_prs)):
                try:
                    updates[name] = dict(collect_source(), generated_at=stamp())
                except (OSError, RuntimeError, ValueError, SystemExit, KeyError) as exc:
                    failures[name] = str(failure_for(label, exc))
        return store.publish(updates, failures)
