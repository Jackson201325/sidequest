# Ticket and worker state sync

Status: implemented 2026-11-18 (migration steps 1-7). Open: a merged PR while Jira still says review
(decided: counts as shipped; not built), and the wider `may_start` rule (not adopted).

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

## Contract (as built)

`sidequest/court.py`: the Jira stage map (`STAGES`, `REWORK`, `ALIASES`, `normalise`, `stage`,
`stage_index`), the court rule `infer(ticket)`, `ownership`/`next_owner`, and the crew's skip rule
(`SKIP_STATUSES`, `waiting_reason`).

`sidequest/reconcile.py`: pure, no I/O. A ticket is any object with `status`, `court`, `assignee`,
`assigned_me` and `prs` (the dashboard's `Ticket`, or `from_jira(ticket_json, prs)` for the crew CLI).

```python
@dataclass(frozen=True)
class View:
    record: dict          # run.json as written
    shown: dict           # the step and state shown (after an open PR, rework or a hand-off)
    drawn: dict           # shown, with a handed-off wait drawn still; "warn" marks ⚠
    theirs: str | None    # "with Ana", "done in Jira", "Jira: QA" when it is not the person's turn
    label: str            # "waiting on you", "with Ana", "rework", "merge conflict", ...
    needs_person: bool    # the "need you" count, gl/gL and the manager use it
    reason: str | None    # the row's reason column
    rank: int             # attention order in AI mode
    conflict: str | None = None  # one line only for a real conflict (see "Conflict")
    rework: bool = False  # the work came back: shown at implement
    warn: bool = False    # drawn with ⚠

def view(ticket, record, local=None, clock=None) -> View | None   # local: branch_state's result
```

Helpers: `handed_off`, `quiet`, `shown_record`, `stop_reason`, `crew_label`, `needs_person`,
`rework`, `sent_back`, `merge_conflict`, `idle_reason`, `from_jira`. `sidequest/hidden.py` reads
the dashboard's hidden keys read-only. A `next` field and the wider `may_start` rule were not built:
the next action is in the help and the manager skill, and today's skip list stays (rework is the one
exception).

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
   `merge conflict` (the 18-column AGENT cell cuts a longer one), glyph ⚠, `needs_person` true unless court is `them`. next: `update the branch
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
     `UNKNOWN` or no answer (GitHub still computes it) → the local check decides (implemented choice).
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

## UI (as built)

- AI row: ⚠ glyph with `rework` or `merge conflict`; the reason column shows the conflict line.
- `i AI` detail tab in every lane: the pipeline, the ⚠ line, the note, a SYNC block
  (`Jira    QA Failed (Build, your turn)` / `Worker  qa-review · ready for you · 2h` /
  `Shown   implement · rework`) and the history. AI mode's details are the same rows.
- Lane rows: a 2-wide agent column before KEY (⚠, spinner, ●/○, ✓, ✗, ◌ or blank), at every width.
- The tickets box title: `✦ N need you` from `View.needs_person` over the AI lane's rows (hidden
  tickets never count). AI mode's title and gl/gL use the same rule.

## Agents (as built)

- `sidequest crew --status` adds `[shown: <step> · <label>]` and `⚠ <conflict>` after the raw state,
  leaves hidden tickets out and counts them in a last line (never their keys).
- `sidequest crew --status --json`: `{"workers": [{key, record, view}], "hidden": <count>}`; `view` is
  null when Jira could not be read. The sidequest-manage skill reports from `view`, runs `crew KEY` on
  rework and leaves hidden tickets out of everything.

## Migration

1. Move the pure court rule (`core.infer`) and `workflow.ALIASES`/`REWORK` into `sidequest/` so the
   package does not import from `ticket-tui/`. `ticket-tui` imports them back; behaviour is unchanged.
   Existing tests in test_core.py, test_handoff.py and test_crew_tab.py must pass without edits.
2. Add `reconcile` with rules 1, 2, 5, 6, 7 (today's behaviour). Point layout, tui and crew at it.
   Done 2026-11-18 as `reconcile.view(ticket, record)`. It takes the ticket object (court already
   inferred), not a `Facts` record. `court.ownership`/`next_owner`, the derived `court.SKIP_STATUSES`
   (every stage 2–5 alias plus blocked) and `court.waiting_reason` moved too. `may_start` is deferred:
   its rule would change who is skipped (Approved or Blocked and assigned to you are skipped today), so it
   comes with rule 3 and its own failing tests.
3. Add rule 3 with failing tests first: QA Failed after qa-review; changes requested with threads after
   challenge; unresolved threads alone with Jira In Dev (rework) and with Jira Ready for Code Review (no
   rework, no conflict line); working record keeps its spinner but shows the conflict.
   Done 2026-11-18: `reconcile.rework`, `reconcile.sent_back` and `View.conflict`/`View.rework`; the row,
   card, details panel and row colour show it. Space c still restarts at the recorded step until step 5,
   and `may_start` still waits for step 5, because the crew CLI has no PR data to see rework.
4. Add rule 4: `mergeable` in the PR collector and `local_conflict` in branch_state, with failing tests
   that use a temporary Git repository with a real conflict against a fake base ref.
   Done 2026-11-18: `github.enrich_pr` keeps `mergeable`; `branch_state.merge_conflict` runs merge-tree
   with GIT_OBJECT_DIRECTORY set to a temporary folder (the real objects are an alternate), so the
   repository gets no new objects; `branch_state.fetched_at` reads FETCH_HEAD's time.
   `reconcile.view(ticket, record, local, clock)` applies rule 4; `View.warn` draws ⚠.
5. Add the restart-at-implement prompt and `crew --status --json`.
   Done 2026-11-18. The crew CLI reads open PRs from the last published snapshot (no GitHub call) and
   builds facts with `reconcile.from_jira`; `dispatch(rework=...)` starts at implement with the cause
   and ignores the waiting skip (rework never skips). `--status` adds `[shown: ...]` and the ⚠ line;
   `--status --json` is `{"workers": [{key, record, view}], "hidden": <count>}`. Tickets hidden in the
   dashboard (`sidequest/hidden.py`, read-only) stay out of the status and the manager's context.
   The CLI has no local merge-tree check; its view uses GitHub's `mergeable` only. The wider
   `may_start` rule is still not adopted: today's skip list stays, plus the rework exception.
6. Add the UI glyph column and the SYNC block.
   Done 2026-11-18. Lane rows have a 2-wide agent column before KEY (taken from the title; the other
   columns keep their place): ⚠, the state's glyph (spinner, ●/○, ✓, ✗, ◌ for a handed-off wait) or
   blank. The tickets box title adds `✦ N need you` from `View.needs_person` over the AI lane's rows,
   so hidden tickets never count; AI mode's title, gl/gL and this count share that rule. Spinners
   move in every lane. The SYNC block is the `i AI` detail tab's.
7. Update help, README, DEVELOPMENT.md, HARDENING.md, DESIGN.md and the sidequest-manage skill together.
   Done 2026-11-18, with rule 1's conflict line (`Jira is done; the worker still runs`), which was
   missing until this pass.

## Out of scope

- Writing Jira or GitHub from refresh, reconcile or tests.
- Automatic worker restarts. The person presses Space c; the manager asks first.
- Changing run.json's format. `reconcile` reads it; only workers and `sidequest-data run` write it.

## Open questions

Decided 2026-11-18: unresolved threads alone follow the Jira status (rule 3). The conflict line shows
only for a real conflict, and a merge conflict with main counts, remote first (see "Conflict").

Decided 2026-11-18: Jira at stage 1 (In Dev, rework) with no worker shows the reason `start (Space c)`
(`reconcile.idle_reason`, implemented). A merged PR while Jira still says review counts as shipped by
default, not as a conflict; the person may change this later. Not implemented yet: open-PR data has no
merged PRs, so it needs the merged list (`github.list_merged_prs`) joined to tickets first.

1. AI panel: done as the `i AI` detail tab (see below).

## AI detail tab (done 2026-11-18)

The person asked for the pipeline as a tab in the details panel, beside Activity and Plan, in every lane.
`i AI` shows the selected ticket's worker story (the same rows AI mode shows) plus a SYNC block:
`Jira    QA Failed (Build, your turn)` / `Worker  qa-review · ready for you · 2h` / `Shown   implement ·
rework`. The AI lane stays as the overview of every worker. Both read only `reconcile.view`.

## Hidden tickets in agent context (2026-11-18)

No agent context includes a ticket hidden in the dashboard: `sidequest-data snapshot`/`collect` output
(`hidden.filter_snapshot`: tickets and their open and merged PRs left out, only `hidden_left_out` as a
count; the stored snapshot is unchanged), `sidequest-data run list`, `sidequest crew --status` (a count,
never keys) and `sidequest-data chat ticket` (prints SKIPPED, saves nothing). `sidequest up` opens no
window for a hidden ticket. A command the person runs for one named ticket (`ticket KEY`, `crew KEY`,
Space s) still works.
