"""What a ticket's crew worker shows once Jira and the PR are known. Pure: no I/O.

run.json only knows the worker's own steps; review, QA and other assignees live in the ticket. A ticket
is any object with status, court (sidequest.court.infer), assignee, assigned_me and prs. The dashboard's
AI mode, card and details use these rules; specs/state-sync.md plans the crew's use of them.
"""
from dataclasses import dataclass
from types import SimpleNamespace
from datetime import datetime, timezone

from sidequest import court, runs


def handed_off(ticket, record):
    """Who has a "waiting" or "ready" ticket when Jira or the PR says it is not the person's turn, else None.
    The worker's run.json only knows its own steps; review, QA and other assignees live in the ticket."""
    if not record or record["state"] not in ("waiting", "ready") or ticket.court == "me":
        return None
    if ticket.court == "done":
        return "done in Jira"
    if ticket.court == "them":
        return "with " + court.next_owner(ticket)
    if court.stage(ticket.status) in (2, 3, 4):
        return "Jira: " + ticket.status
    return None


def crew_label(ticket, record):
    return handed_off(ticket, record) or runs.LABELS[record["state"]]


def shown_record(ticket, record):
    """The record AI mode shows: past ship-check with an open PR; a handed-off wait does not blink."""
    return quiet(ticket, runs.after_ship(record) if ticket.prs else record)


def quiet(ticket, record):
    if record and record["state"] == "waiting" and handed_off(ticket, record):
        return dict(record, state="queued", handed_off=True)
    return record


def stop_reason(record, shipped=False, theirs=False):
    """Why the worker's pipeline is not moving, or None while it works or waits in the queue.
    shipped: an open PR moves the shown pipeline to qa-review (runs.after_ship).
    theirs: the ticket is with someone else (handed_off), so only the worker's own note is a reason;
    the hook's "waits for you" and the hint to open the worker would be wrong."""
    if not record:
        return None
    shown = runs.after_ship(record) if shipped else record
    if shown["state"] in ("working", "queued"):
        return None
    if shown["step"] != record["step"]:
        return "PR open; qa-review has not run"
    note = record.get("note")
    if theirs:
        return note if note and note not in runs.HOOK_NOTES.values() else None
    return note or f"{shown['state']} without a note; open the worker (w)"


def needs_person(ticket, shown):
    """The worker waits for the person: waiting, failed or ready, and the ticket is the person's turn."""
    return bool(shown) and shown["state"] in ("waiting", "failed", "ready") and not handed_off(ticket, shown)


def rework(ticket):
    """Why Jira or the PR sent the work back to implementation, or None. Unresolved threads without
    requested changes count only while Jira is at stage 0-1; later, Jira decides and they may need a reply."""
    if ticket.court != "me":
        return None
    if court.normalise(ticket.status) in court.REWORK and ticket.assigned_me is True:
        return "Jira: " + ticket.status
    threads = any(p.get("unresolved_count", 0) for p in ticket.prs)
    if threads and any(p.get("review_decision") == "CHANGES_REQUESTED" for p in ticket.prs):
        return "PR: changes requested"
    if threads and court.stage(ticket.status) in (0, 1):
        return "PR: unresolved threads"
    return None


def sent_back(ticket, record):
    """The conflict line when the work came back but the worker is past implement, else None.
    A failed worker keeps its failure (rule 2 comes first)."""
    if record["state"] == "failed" or runs.STEPS.index(record["step"]) <= runs.STEPS.index("implement"):
        return None
    cause = rework(ticket)
    return f"{cause} · worker at {record['step']}" if cause else None


def from_jira(ticket, prs):
    """Facts for the crew CLI: `sidequest-data ticket --json` plus the ticket's open PRs from the last
    snapshot, with the court inferred. None when Jira could not be read."""
    if not ticket:
        return None
    facts = SimpleNamespace(status=ticket.get("status") or "", assignee=ticket.get("assignee") or "Unknown",
                            assigned_me=ticket.get("assignee_ok"), prs=list(prs or []))
    facts.court = court.infer(facts)[0]
    return facts


def idle_reason(ticket):
    """The row reason for a ticket without a worker: in implementation (Jira stage 1), say how to start one."""
    return "start (Space c)" if court.stage(ticket.status) == 1 else None


def merge_conflict(ticket, local=None, clock=None):
    """The line when the branch conflicts with main, else None. GitHub's answer for an open PR comes first;
    without one, local is branch_state's check against the last fetched base (refresh never fetches)."""
    answers = {p.get("mergeable") for p in ticket.prs} & {"MERGEABLE", "CONFLICTING"}
    if answers:
        return "conflicts with main (GitHub)" if "CONFLICTING" in answers else None
    if not local or local.get("conflict") is not True:
        return None
    line = "conflicts with " + (local.get("base") or "main")
    if local.get("fetched_at"):
        age = runs.age(local["fetched_at"], clock or datetime.now(timezone.utc))
        line += ", fetched just now" if age == "now" else f", fetched {age} ago"
    return line


@dataclass(frozen=True)
class View:
    record: dict        # run.json as written
    shown: dict         # after an open PR (runs.after_ship)
    drawn: dict         # shown, with a handed-off wait drawn still (quiet)
    theirs: object      # handed_off label ("with Ana", "done in Jira", "Jira: QA") or None
    label: str
    needs_person: bool
    reason: object      # the row's stop reason, or None
    rank: int           # attention order; a handed-off worker sorts after busy ones
    conflict: object = None  # one line when Jira, the PR or main disagrees with the worker, else None
    rework: bool = False     # the work came back: shown at implement
    warn: bool = False       # drawn with ⚠: rework, or a merge conflict that is the person's turn


def view(ticket, record, local=None, clock=None):
    """The shared view of a ticket's worker, or None without a record. local: branch_state's result."""
    if not record:
        return None
    if ticket.court == "done" and record["state"] in ("working", "queued"):
        conflict = "Jira is done; the worker still runs"
        return View(record, record, record, None, runs.LABELS[record["state"]], False, conflict,
                    runs.ORDER[record["state"]], conflict)
    merge = None if ticket.court == "done" or record["state"] == "failed" else merge_conflict(ticket, local, clock)
    back = sent_back(ticket, record)
    if back:
        conflict = back + (" · conflicts with main" if merge else "")
        if record["state"] in ("working", "queued"):
            return View(record, record, record, None, runs.LABELS[record["state"]], False, conflict,
                        runs.ORDER[record["state"]], conflict)
        shown = dict(record, step="implement", state="waiting", rework=True, warn=True)
        return View(record, shown, shown, None, "rework", True, conflict, runs.ORDER["waiting"], conflict, True, True)
    shown = runs.after_ship(record) if ticket.prs else record
    theirs = handed_off(ticket, shown)
    rank = len(runs.ORDER) if theirs else runs.ORDER[shown["state"]]
    if merge:
        mine = not theirs and shown["state"] not in ("working", "queued")
        drawn = dict(quiet(ticket, shown), warn=True) if mine else quiet(ticket, shown)
        return View(record, shown, drawn, theirs, "merge conflict" if mine else theirs or runs.LABELS[shown["state"]],
                    mine, merge, runs.ORDER["waiting"] if mine else rank, merge, False, mine)
    reason = None if shown["state"] == "ready" else stop_reason(record, bool(ticket.prs), bool(theirs))
    return View(record, shown, quiet(ticket, shown), theirs, theirs or runs.LABELS[shown["state"]],
                needs_person(ticket, shown), reason, rank)
