"""One rule for what a crew worker shows once Jira and the PR are known; the dashboard and the crew share it."""
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sidequest import court, reconcile, runs


def ticket(status="In Dev", court="me", assignee="Me", assigned_me=True, prs=()):
    return SimpleNamespace(status=status, court=court, assignee=assignee, assigned_me=assigned_me, prs=list(prs))


def record(step="implement", state="waiting", note=""):
    return {"key": "DEMO-1", "step": step, "state": state, "note": note, "updated": "2026-11-18T09:00:00+00:00"}


class ViewTests(unittest.TestCase):
    def test_no_record_has_no_view(self):
        self.assertIsNone(reconcile.view(ticket(), None))

    def test_an_open_pr_shows_qa_review_and_says_why(self):
        shown = reconcile.view(ticket(prs=[{"number": 1}]), record("challenge", "ready"))
        self.assertEqual((shown.shown["step"], shown.shown["state"]), ("qa-review", "waiting"))
        self.assertEqual(shown.label, "waiting on you")
        self.assertEqual(shown.reason, "PR open; qa-review has not run")
        self.assertTrue(shown.needs_person)
        self.assertEqual(shown.rank, runs.ORDER["waiting"])

    def test_a_failure_stays_where_it_failed_with_a_pr(self):
        shown = reconcile.view(ticket(prs=[{"number": 1}]), record("ship-check", "failed", "tests fail"))
        self.assertEqual(shown.shown["step"], "ship-check")
        self.assertEqual(shown.reason, "tests fail")

    def test_a_ticket_with_someone_else_is_quiet_and_not_the_persons_turn(self):
        note = runs.HOOK_NOTES["stop"]
        shown = reconcile.view(ticket("In Code Review", "them", "Ana", False), record(note=note))
        self.assertEqual(shown.label, "with Ana")
        self.assertEqual(shown.drawn["state"], "queued")
        self.assertFalse(shown.needs_person)
        self.assertEqual(shown.rank, len(runs.ORDER))
        self.assertIsNone(shown.reason)

    def test_a_ready_row_gives_no_reason(self):
        shown = reconcile.view(ticket(), record("ship-check", "ready", "All criteria pass"))
        self.assertIsNone(shown.reason)
        self.assertEqual(shown.label, "ready for you")

    def test_an_idle_worker_is_not_the_persons_turn_and_shows_its_status(self):
        shown = reconcile.view(ticket(), record("implement", "idle", "Fix pushed; RSpec still running"))
        self.assertEqual(shown.label, "idle")
        self.assertFalse(shown.needs_person)
        self.assertEqual(shown.reason, "Fix pushed; RSpec still running")
        self.assertGreater(shown.rank, runs.ORDER["ready"])

    def test_working_shows_no_reason_and_keeps_its_state(self):
        shown = reconcile.view(ticket(), record(state="working"))
        self.assertIsNone(shown.reason)
        self.assertEqual(shown.drawn["state"], "working")
        self.assertFalse(shown.needs_person)



class ReworkTests(unittest.TestCase):
    """Rule 3 of specs/state-sync.md: work sent back by Jira or the PR moves a past-implement worker back."""

    def test_qa_failed_moves_a_worker_past_implement_back(self):
        shown = reconcile.view(ticket("QA Failed", prs=[{"number": 1}]), record("qa-review", "ready", "QA passed"))
        self.assertEqual((shown.shown["step"], shown.label), ("implement", "rework"))
        self.assertTrue(shown.rework)
        self.assertTrue(shown.needs_person)
        self.assertEqual(shown.rank, runs.ORDER["waiting"])
        self.assertEqual(shown.conflict, "Jira: QA Failed · worker at qa-review")
        self.assertEqual(shown.reason, shown.conflict)

    def test_changes_requested_with_threads_is_rework(self):
        prs = [{"number": 1, "review_decision": "CHANGES_REQUESTED", "unresolved_count": 2}]
        shown = reconcile.view(ticket("In Code Review", prs=prs), record("challenge", "waiting"))
        self.assertEqual(shown.conflict, "PR: changes requested · worker at challenge")
        self.assertEqual(shown.shown["step"], "implement")

    def test_threads_alone_follow_the_jira_stage(self):
        prs = [{"number": 1, "unresolved_count": 1}]
        in_dev = reconcile.view(ticket("In Dev", prs=prs), record("ship-check", "ready"))
        self.assertEqual(in_dev.conflict, "PR: unresolved threads · worker at ship-check")
        for status in ("Ready for Code Review", "Waiting On Vendor"):
            with self.subTest(status=status):
                shown = reconcile.view(ticket(status, prs=prs), record("ship-check", "ready"))
                self.assertFalse(shown.rework)
                self.assertIsNone(shown.conflict)

    def test_a_busy_worker_keeps_its_state_but_shows_the_conflict(self):
        shown = reconcile.view(ticket("Reopened"), record("qa-review", "working"))
        self.assertEqual((shown.shown["step"], shown.shown["state"]), ("qa-review", "working"))
        self.assertFalse(shown.needs_person)
        self.assertEqual(shown.conflict, "Jira: Reopened · worker at qa-review")
        self.assertEqual(shown.reason, shown.conflict)

    def test_no_rework_at_implement_when_failed_or_not_the_persons_turn(self):
        cases = [(ticket("QA Failed"), record("implement", "waiting")),
                 (ticket("QA Failed"), record("ship-check", "failed", "lint")),
                 (ticket("QA Failed", "them", "Ana", False), record("qa-review", "ready")),
                 (ticket("QA Failed", assigned_me=False, assignee="Ana"), record("qa-review", "ready"))]
        for facts, run in cases:
            with self.subTest(step=run["step"], state=run["state"], court=facts.court):
                shown = reconcile.view(facts, run)
                self.assertFalse(shown.rework)
                self.assertIsNone(shown.conflict)



class MergeConflictTests(unittest.TestCase):
    """Rule 4 of specs/state-sync.md: a branch that conflicts with main, GitHub first, local Git as fallback."""
    clock = datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)
    local = {"conflict": True, "base": "origin/main", "fetched_at": "2026-11-16T12:00:00+00:00"}

    def test_github_conflicting_shows_the_line_and_needs_the_person(self):
        prs = [{"number": 1, "mergeable": "CONFLICTING"}]
        shown = reconcile.view(ticket(prs=prs), record("challenge", "working"), clock=self.clock)
        self.assertEqual(shown.conflict, "conflicts with main (GitHub)")
        self.assertEqual(shown.shown["state"], "working")
        self.assertFalse(shown.needs_person)
        waiting = reconcile.view(ticket(prs=prs), record("implement", "waiting"), clock=self.clock)
        self.assertEqual((waiting.label, waiting.warn, waiting.needs_person), ("merge conflict", True, True))

    def test_github_answer_beats_the_local_check(self):
        prs = [{"number": 1, "mergeable": "MERGEABLE"}]
        shown = reconcile.view(ticket(prs=prs), record("implement", "waiting"), self.local, self.clock)
        self.assertIsNone(shown.conflict)

    def test_without_a_github_answer_the_local_check_names_the_base_and_fetch_age(self):
        for prs in ([], [{"number": 1, "mergeable": "UNKNOWN"}]):
            with self.subTest(prs=prs):
                shown = reconcile.view(ticket(prs=prs), record("implement", "ready"), self.local, self.clock)
                self.assertEqual(shown.conflict, "conflicts with origin/main, fetched 2d ago")
        clean = reconcile.view(ticket(), record("implement", "ready"), dict(self.local, conflict=False), self.clock)
        self.assertIsNone(clean.conflict)

    def test_rework_wins_and_adds_the_merge_conflict(self):
        shown = reconcile.view(ticket("QA Failed"), record("qa-review", "ready"), self.local, self.clock)
        self.assertEqual(shown.label, "rework")
        self.assertEqual(shown.conflict, "Jira: QA Failed · worker at qa-review · conflicts with main")

    def test_someone_elses_turn_shows_the_line_but_does_not_need_the_person(self):
        shown = reconcile.view(ticket("In Code Review", "them", "Ana", False), record("implement", "waiting"),
                               self.local, self.clock)
        self.assertEqual(shown.label, "with Ana")
        self.assertFalse(shown.needs_person)
        self.assertTrue(shown.conflict.startswith("conflicts with origin/main"))

    def test_done_and_failed_show_no_merge_conflict(self):
        done = reconcile.view(ticket("Done", "done"), record("implement", "waiting"), self.local, self.clock)
        failed = reconcile.view(ticket(), record("ship-check", "failed", "lint"), self.local, self.clock)
        self.assertIsNone(done.conflict)
        self.assertIsNone(failed.conflict)



class DoneTests(unittest.TestCase):
    """Rule 1: Jira done while the worker still runs is a conflict; a stopped worker is just done."""

    def test_a_running_worker_on_a_done_ticket_shows_the_conflict(self):
        for state in ("working", "queued"):
            with self.subTest(state=state):
                shown = reconcile.view(ticket("Done", "done"), record("implement", state))
                self.assertEqual(shown.conflict, "Jira is done; the worker still runs")
                self.assertEqual(shown.reason, shown.conflict)
                self.assertEqual(shown.shown["state"], state)
                self.assertFalse(shown.needs_person)

    def test_a_stopped_worker_on_a_done_ticket_is_quiet(self):
        shown = reconcile.view(ticket("Done", "done"), record("implement", "waiting"))
        self.assertIsNone(shown.conflict)
        self.assertEqual(shown.label, "done in Jira")


class SharedRuleTests(unittest.TestCase):
    def test_dashboard_uses_the_package_rules(self):
        sys.path.insert(0, str(ROOT / "ticket-tui"))
        import layout
        import workflow
        self.assertIs(layout.handed_off, reconcile.handed_off)
        self.assertIs(layout.crew_label, reconcile.crew_label)
        self.assertIs(workflow.next_owner, court.next_owner)
        self.assertIs(workflow.ownership, court.ownership)

    def test_default_skip_statuses_are_every_mapped_stage_from_review_plus_blocked(self):
        names = {s.casefold() for s in court.SKIP_STATUSES.split(",")}
        self.assertEqual(names, {n for n, s in court.ALIASES.items() if s >= 2} | {"blocked"})

    def test_waiting_reason_lives_in_the_package(self):
        mine = {"assignee": "Me", "assignee_ok": True}
        self.assertIsNone(court.waiting_reason({**mine, "status": "In Dev"}, court.SKIP_STATUSES))
        self.assertIn("Jira status is Blocked", court.waiting_reason({**mine, "status": "Blocked"}, court.SKIP_STATUSES))


if __name__ == "__main__":
    unittest.main()
