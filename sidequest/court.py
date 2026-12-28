"""Whose turn a ticket is, from Jira status, assignment and PR evidence. Pure: no I/O.

The queue lanes and the crew share this rule. A ticket is any object with status, assigned_me,
assignee and prs (dicts with unresolved_count, review_decision, ci, wip, requested_reviewers).
"""

STAGES = ("Backlog", "Build", "Review", "QA", "Approved", "Done")
REWORK = ("qa failed", "reopened", "fixing revisions")
ALIASES = {
    **dict.fromkeys(REWORK, 1),
    "backlog": 0, "to do": 0, "open": 0, "ready for development": 0,
    "in progress": 1, "development": 1, "in development": 1,
    "ready for code review": 2, "code review": 2, "in review": 2, "in code review": 2,
    "qa": 3, "in qa": 3, "ready for qa": 3, "testing": 3, "in testing": 3,
    "approved": 4, "ready for production": 4, "ready to deploy": 4,
    "done": 5, "closed": 5, "resolved": 5,
    # The DEMO board's own status names (Backlog → In Design → Ready for Dev → In Dev → …).
    "in design": 0, "ready for dev": 0,
    "in dev": 1,
    "ready for stakeholder review": 4, "in stakeholder review": 4,
    "archived": 5,
}


# A teammate's PR is ready for review in these statuses; "In Code Review" means that a reviewer took it.
READY_FOR_REVIEW = ("ready for code review", "code review", "in review")


def normalise(status):
    return " ".join(str(status or "").casefold().replace("_", " ").split())


def stage(status):
    """The workflow stage index 0-5 of a Jira status, or None when the status is not mapped."""
    return ALIASES.get(normalise(status))


def stage_index(ticket):
    """The stage from the Jira status, else from PR evidence (a draft PR: Build, another PR: Review)."""
    index = stage(ticket.status)
    if index is None and ticket.prs:
        return 1 if any(p.get("wip") for p in ticket.prs) else 2
    return index


def ready_for_review(status, assigned_me):
    """Whether the person can review this ticket's PR: nobody took it yet, or the person did."""
    return normalise(status) in READY_FOR_REVIEW or (stage(status) == 2 and assigned_me is True)


def infer(ticket):
    status = ticket.status.casefold()
    prs = ticket.prs
    if status in ("done", "closed", "cancelled", "canceled", "archived", "resolved"):
        return "done", "No action", "Jira reports a completed status"
    # Open review threads outrank the Jira handoff; once all are resolved, Jira decides again.
    # GitHub keeps CHANGES_REQUESTED until a re-review, so the decision alone does not override Jira.
    if any(p.get("unresolved_count", 0) for p in prs):
        if any(p.get("review_decision") == "CHANGES_REQUESTED" for p in prs):
            return "me", "Address requested changes", f"A PR review requests changes with unresolved threads (Jira: {ticket.status})"
        return "me", "Triage unresolved review threads", f"Unresolved threads may need a fix or a reply (Jira: {ticket.status})"
    # One status map with the Flow view: "QA Failed" is rework, not QA still testing.
    normalised = normalise(status)
    stage = ALIASES.get(normalised)
    review = stage == 2
    if normalised in REWORK and ticket.assigned_me is True:
        return "me", "Address returned work", f"Jira status {ticket.status} returns this to implementation"
    if stage == 3 or (stage is None and ("qa" in status or "testing" in status)):
        if ticket.assigned_me is True:
            return "unknown", "Check whether QA returned work to you", "QA status and your assignment need clarification"
        return "them", "Waiting for QA result", f"Jira status: {ticket.status}; confirm the QA owner"
    if status in ("approved", "ready for production", "ready to deploy", "ready for stakeholder review", "in stakeholder review"):
        if ticket.assigned_me is False and ticket.assignee not in ("Unknown", "Unassigned", ""):
            return "them", "Awaiting merge/release handoff", f"Jira says {ticket.status} and assigns this to {ticket.assignee}; next ownership is inferred from the assignment"
        if ticket.assigned_me is True:
            return "me", "Confirm the merge/release handoff", f"Jira says {ticket.status} and assigns this to you"
        return "unknown", "Clarify the release or closure handoff", f"Jira says {ticket.status}; this does not establish the next owner"
    if review:
        if ticket.assigned_me is False and ticket.assignee not in ("Unknown", "Unassigned", ""):
            return "them", "Waiting for review", f"Jira hands review to {ticket.assignee} ({ticket.status})"
        if ticket.assigned_me is True:
            return "unknown", "Confirm the review handoff", "Jira says review but still assigns this to you"
        reviewers = sorted({r for p in prs for r in p.get("requested_reviewers", [])})
        if reviewers:
            return "them", "Waiting for review", "Requested reviewers (inferred): " + ", ".join(reviewers)
        return "unknown", "Clarify the review owner", "Jira says review; no owner is established"
    if ticket.assigned_me is False and ticket.assignee not in ("Unknown", "Unassigned", ""):
        return "them", "Waiting for Jira assignee", f"Jira assigns this to {ticket.assignee} ({ticket.status})"
    if any(p.get("review_decision") == "CHANGES_REQUESTED" for p in prs):
        return "me", "Address requested changes", "A PR review requests changes"
    if any(p.get("ci") == "failing" for p in prs):
        return "me", "Investigate failed checks", "A PR has failing CI"
    if any(p.get("wip") for p in prs):
        return "me", "Finish draft work", "An authored PR is a draft"
    if prs and all(p.get("review_decision") == "APPROVED" for p in prs):
        return "unknown", "Check the next QA or merge handoff", "PRs are approved; approval alone does not identify the next owner"
    if prs:
        reviewers = sorted({r for p in prs for r in p.get("requested_reviewers", [])})
        if reviewers:
            return "them", "Waiting for review", "Requested reviewers: " + ", ".join(reviewers)
        return "me", "Arrange a reviewer", "Open PR with no requested reviewer"
    if ticket.assigned_me is True:
        return "me", "Continue implementation", f"Jira assigns this ticket to you ({ticket.status})"
    return "unknown", "Clarify who has the next action", "Missing assignment or handoff evidence"


def next_owner(ticket):
    return ownership(ticket)[0]


def ownership(ticket):
    if ticket.court == "me":
        return "You", "Jira assignment or actionable PR feedback"
    if ticket.court == "unknown":
        return "Needs clarification", "Next owner is not established"
    if ticket.court == "done":
        return "No next owner", "Ticket is complete in Jira"
    if ticket.assignee not in ("Unknown", "Unassigned", "") and ticket.assigned_me is not True:
        return ticket.assignee, "Jira assignee; next ownership inferred"
    if ticket.assigned_me is True or stage_index(ticket) == 2:
        reviewers = sorted({r for p in ticket.prs for r in p.get("requested_reviewers", [])})
        if reviewers:
            return ", ".join(reviewers), "GitHub reviewer request"
    return "Someone else (name unknown)", "Next owner is not confirmed"


# Statuses where the ticket is with reviewers, QA or a blocker, not the person; crew.skip_statuses overrides.
SKIP_STATUSES = ",".join(sorted(name for name, index in ALIASES.items() if index >= 2) + ["blocked"])


def waiting_reason(ticket, skip_statuses):
    """Why the crew must not start a worker without --again, or None. ticket is `sidequest-data ticket --json`."""
    if not ticket:
        return "could not read the ticket from Jira"
    if ticket.get('assignee_ok') is False and ticket.get('assignee') != 'Unassigned':
        return f"assigned to {ticket.get('assignee') or 'someone else'} in Jira"
    status = ticket.get('status') or ''
    if status.casefold() in {s.strip().casefold() for s in skip_statuses.split(',') if s.strip()}:
        return f"Jira status is {status}; it is with someone else"
    return None
