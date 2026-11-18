# Ticket and worker state sync

Status: proposed (2026-11-18). Migration step 1 is implemented (sidequest/court.py); the rest is not.

## Problem

Sidequest keeps two independent states for one ticket:

| Source | Written by | Shape | Shown in |
| --- | --- | --- | --- |
| Jira status, assignee, PR evidence | Jira, GitHub (collected read-only) | court `me`/`them`/`unknown`/`done`, stage 0–5 | All, Needs me, Waiting, Clarify, In Dev |
| `<tickets>/KEY/run.json` | the worker, its hooks, `sidequest-data run` | step × state | AI mode, the card's Agent line, `sidequest crew --status` |

Three separate rule sets combine them today:

1. `ticket-tui/core.py` `infer` gives the court and the lane.
2. `ticket-tui/layout.py` `handed_off`, `shown_record`, `stop_reason` and `runs.after_ship` change the
   AI row at draw time only.
3. `bin/sidequest-crew.py` `SKIP_STATUSES` and `waiting_reason` decide if a worker may start.

Defects that follow:

- **Forward only.** An open PR moves the shown pipeline to qa-review. Nothing moves it back. When Jira
  goes to QA Failed, Reopened or Fixing Revisions, or a review requests changes with unresolved threads,
  the All tab says "Needs me: Address requested changes" while the AI row still says qa-review. The
  worker does not learn about the rework.
- **Display only.** The TUI's merge never reaches the manager or the workers. `crew --status` prints raw
  run.json plus `[Jira: <status>]`, so the manager agent must apply the rules again and can disagree
  with the TUI.
- **Silent conflicts.** When the sources disagree, the row changes its label and shows nothing else.
  The person cannot see that a conflict exists or which source wins.
- **Two status lists.** `SKIP_STATUSES` repeats `workflow.ALIASES` stages 2–5 by hand. A test already
  fails when they drift, but a new board status still needs two edits.
- **No merge-conflict fact.** Nothing shows that a ticket branch conflicts with main. The worker learns
  it only when ship-check or update-branch runs.

## Goal

One pure function decides the shared view of a ticket. The TUI rows, the card, the details panel,
`sidequest crew --status`, `crew --status --json` and the dispatch skip rule all call it. Refresh stays
read-only: it never writes Jira, GitHub or run.json.

## Contract

New module `sidequest/reconcile.py` (`sidequest/sync.py` already holds `sidequest up`). Python 3.9
needs `from __future__ import annotations` for the `X | None` hints below.

```python
@dataclass(frozen=True)
class Facts:            # what the collectors already know; no I/O inside reconcile
    status: str         # Jira status as shown
    assigned_me: bool | None
    assignee: str
    prs: tuple          # dicts with unresolved_count, review_decision, ci, wip, requested_reviewers,
                        # mergeable (new: GitHub MERGEABLE | CONFLICTING | UNKNOWN)
    local_conflict: bool | None  # merge-tree of HEAD against workspace.base_ref; None = not checked

@dataclass(frozen=True)
class View:
    court: str          # me | them | unknown | done          (today: core.infer)
    stage: int | None   # 0–5 workflow stage                   (today: workflow.ALIASES)
    step: str | None    # pipeline step to show, None without a record
    state: str | None   # state to show (queued for a quiet hand-off)
    label: str          # "waiting on you", "with Ana", "rework", "Jira: QA", ...
    needs_person: bool  # counts in "need you", gl/gL stop here
    conflict: str | None  # one line only for a real conflict (see "Conflict"), else None
    reason: str | None  # row reason (today: stop_reason)
    next: str           # next action, e.g. "Space c restarts the worker at implement"
    may_start: str | None  # None, or why dispatch skips without --again

def reconcile(facts: Facts, record: dict | None) -> View
```

`reconcile` takes facts, never a curses `Ticket`, so `bin/sidequest-crew.py` can call it with the
`sidequest-data ticket --json` output.

## Rules, in priority order

1. **Done.** Jira done → court `done`, label "done in Jira", `needs_person` false. A working worker
   keeps its spinner; the conflict line says "Jira is done; the worker still runs".
2. **Failed.** A failed record stays at its step (as today). `needs_person` true unless court is `them`.
3. **Rework (new).** Court `me` with a rework cause, and the record's step is past implement:
   - rework causes: Jira status in `workflow.REWORK` assigned to me; `CHANGES_REQUESTED` with
     unresolved threads.
   - Unresolved threads without `CHANGES_REQUESTED` are not a cause by themselves. The Jira status
     decides (decided 2026-11-18): stage 0–1 (Ready for Dev, In Dev, rework statuses) → rework;
     stage 2 or later (Ready for Code Review, QA, ...) → follow Jira, no rework, no conflict line. The
     details panel lists the open threads; they may need only a reply. An unmapped status → no rework.
   - shown step `implement`, label `rework`, glyph ⚠, `needs_person` true.
   - conflict: `Jira: QA Failed · worker at qa-review` (or `PR: changes requested · worker at ...`).
   - next: `Space c restarts the worker at implement with the feedback`.
   - A working or queued record is not changed; the conflict line still shows.
4. **Conflicts with main (new).** The branch conflicts with main (see "Conflict"). Step stays; label
   `conflicts with main`, glyph ⚠, `needs_person` true unless court is `them`. next: `update the branch
   (bin/sidequest-update-branch.py)`. Rework (rule 3) wins when both apply; its line adds `· conflicts with
   main`.
5. **Shipped.** Open PR, no rework and no conflict → `after_ship` as today (qa-review).
6. **Handed off.** Waiting or ready record and court `them`/`done`/review–QA stage → today's
   `handed_off` label and quiet glyph, `needs_person` false.
7. **Otherwise** the raw record, with today's labels.

`may_start` replaces `SKIP_STATUSES`: skip when court is `them` or `done`, or stage is 2–5 and court is
not `me`. `crew.skip_statuses` stays as an explicit override list. Rework (rule 3) never skips.

## Conflict

The conflict line shows only for a real conflict. A label change alone (rule 6) is not a conflict.
Real conflicts:

1. **Rework against the worker.** Rule 3: Jira or the PR sent the work back, and the worker is past
   implement.
2. **Merge conflict with main.** Remote first, local as fallback:
   - Remote (preferred): GitHub's `mergeable` for the open PR, compared with the PR's base on GitHub.
     `CONFLICTING` → conflict. The PR collector adds `mergeable` to its read-only `gh pr list` fields.
     `UNKNOWN` (GitHub still computes it) → no conflict yet; keep the previous value.
   - Local (no open PR, or GitHub failed): `git merge-tree --write-tree HEAD <workspace.base_ref>` in the
     ticket worktree, in the branch-state background job. Exit 1 → conflict. It compares with
     origin/main as last fetched; refresh never fetches. `sidequest up` and ship-check `--fetch` update
     origin/main. merge-tree writes only unreferenced tree objects; it changes no ref, index or file.
     Git 2.38 or later; an older Git gives `local_conflict = None`.
   - The line names the source and its age: `conflicts with main (GitHub)` or `conflicts with
     origin/main, fetched 2d ago`.
3. **Done against a running worker.** Rule 1.

## Restart at implement

`crew.first_step` gets the view. When `view.step == "implement"` and the record is past it, the worker
starts at implement and its prompt adds the rework cause: the Jira status, the unresolved thread count
and the instruction to read the PR feedback first (the sidequest-feedback skill). The worker then
writes `implement working` through `sidequest-data run`, so run.json follows the person's decision, not
refresh. Later steps run again because `ran` sees new code.

## UI

- AI row: ⚠ glyph and `rework` label; the reason column shows the conflict line first.
- Details panel: a SYNC block with both sources side by side and which one wins:
  `Jira  QA Failed (stage Build, court me)` / `Worker  qa-review · waiting · 2h` / `Shown  implement ·
  rework — Jira wins: work came back`.
- All, Needs me, Waiting, Clarify rows: a one-character agent glyph before the key (spinner, ●, ✓, ✗,
  ⚠, blank without a worker), so a conflict shows without a tab switch. Below 100 columns the glyph
  stays; it takes the key's left padding.
- Header: the "need you" count uses `view.needs_person` in every lane.

## Agents

- `sidequest crew --status` prints the shown step, label and conflict line after the raw state.
- New `sidequest crew --status --json`: one object per ticket with `record` (raw) and `view`
  (reconciled). The sidequest-manage skill reads `view` and acts on `conflict` and `next`; it no longer
  compares Jira statuses itself.

## Migration

1. Move the pure court rule (`core.infer`) and `workflow.ALIASES`/`REWORK` into `sidequest/` so the
   package does not import from `ticket-tui/`. `ticket-tui` imports them back; behaviour is unchanged.
   Existing tests in test_core.py, test_handoff.py and test_crew_tab.py must pass without edits.
2. Add `reconcile` with rules 1, 2, 5, 6, 7 (today's behaviour). Point layout, tui and crew at it.
   Delete `SKIP_STATUSES` in favour of `may_start`.
3. Add rule 3 with failing tests first: QA Failed after qa-review; changes requested with threads after
   challenge; unresolved threads alone with Jira In Dev (rework) and with Jira Ready for Code Review (no
   rework, no conflict line); working record keeps its spinner but shows the conflict.
4. Add rule 4: `mergeable` in the PR collector and `local_conflict` in branch_state, with failing tests
   that use a temporary Git repository with a real conflict against a fake base ref.
5. Add the restart-at-implement prompt and `crew --status --json`.
6. Add the UI glyph column and the SYNC block.
7. Update help, README, DEVELOPMENT.md, HARDENING.md, DESIGN.md and the sidequest-manage skill together.

## Out of scope

- Writing Jira or GitHub from refresh, reconcile or tests.
- Automatic worker restarts. The person presses Space c; the manager asks first.
- Changing run.json's format. `reconcile` reads it; only workers and `sidequest-data run` write it.

## Open questions

Decided 2026-11-18: unresolved threads alone follow the Jira status (rule 3). The conflict line shows
only for a real conflict, and a merge conflict with main counts, remote first (see "Conflict").

1. Should Jira "In Dev" with no worker show `no worker · start (Space c)` as a reason in AI mode?
2. Does a merged PR with Jira still in review count as shipped, or as a conflict to clarify?
