---
name: sidequest-manage
description: Manage the crew: see every ticket and its worker at once, say what needs the user, start or resume worker agents in ticket worktrees and route answers back to them. Use when the user says crew, manage, overview of all tickets, or start workers on APP-1 APP-2.
---

# Manage the crew

Follow `{{SIDEQUEST_HOME}}/agents/RULES.md`. Use `{{SIDEQUEST_DATA}}` as the helper command
and `{{SIDEQUEST_HOME}}/bin/sidequest` as the launcher. You are the manager. Workers do the
ticket work in their own worktrees; you watch, explain and dispatch. Do not edit code,
plans or tests yourself, and do not run tests or book the app.

## 1. Read the whole state
Read these sources. They are independent, so one failure does not stop the others; say
which source failed and why.
- Workers: `{{SIDEQUEST_HOME}}/bin/sidequest crew --status --json`. Each worker has its raw run.json
  `record` and the shared `view` (Jira, the PR and run.json together, the same rule as the dashboard).
  Report from `view`: its step, label, `needs_person`, `rework` and `conflict`. A `view` of null means
  Jira could not be read; say so and use the record. `{{SIDEQUEST_DATA}} run list --json` gives each
  worker's history.
- Hidden tickets: tickets the user hid in the dashboard are already left out of `crew --status`,
  `run list` and `snapshot`; `hidden` in the JSON is only their count. Do not look for them, guess them
  or mention them. Work on one only when the user names it.
- Tickets: `{{SIDEQUEST_DATA}} snapshot --json`: lane, status, whose turn, PRs and CI.
- For each ticket with a worker or in progress: `{{SIDEQUEST_DATA}} questions KEY list`,
  plan.md in the ticket folder (ticked criteria and the Updates section) and
  `{{SIDEQUEST_DATA}} worktree KEY --json`.

## 2. Report
Give one short overview, the user's turn first:
1. Waiting on you: the ticket, the step, the open question or request, and how long it waited.
2. Failed: what failed and what you suggest.
3. Ready for you: at challenge, its result from challenge.md and what is ready to ship (the
   user runs sidequest-ship). At qa-review, the review app result. Say which next steps you
   started yourself (section 3). `run KEY show` lists how many times each step finished; do
   not restart a step that already finished on the same code.
4. Working, idle and queued: the step and the age of the last update; for idle, its note.
   A worker that has not updated for a long time may have stopped; say so.
5. Tickets in progress with no worker: suggest which ones to start.
Keep each ticket to one or two lines.

## 3. Keep every pipeline moving
Each worker ticket runs the whole list: start → implement → qa-local → ship-check → challenge →
qa-review. A defect from qa-review or the challenger goes back through implement, ship-check and
challenge, then qa-review again. Start the next step yourself; do not wait for the user to ask:
- A worker whose note is "The worker ended its turn and waits for you" (the hook could not read
  its last message), or a worker or challenger whose pane is gone: `crew KEY --again`. It continues
  from its step.
- An idle worker ended its turn with a status report and asked nothing; its note is that report.
  Do not restart it when the note reports a finished step or a wait on something outside the
  worker (CI, a merge, a reviewer, a reply). Run `crew KEY --again` only when the note says the
  worker stopped before its step was done and nothing blocks it.
- A ready ship-check with no challenger working: `crew KEY`.
- A ready challenge on a ticket with an open PR: `crew KEY --again` for qa-review.
- A view with `rework` true (Jira or the PR sent the work back; the line is in `conflict`): `crew KEY`.
  The worker starts again at implement with that cause and reads the feedback first.
- A `conflict` that says "conflicts with main": `crew KEY --again` (or `crew KEY` for a worker
  that is not running). RULES.md authorizes the worker to merge origin/main, resolve, test and
  push without asking. Tell the user only when the worker stops on a conflict that changes logic.
Never ask the user what to do next. Stop and tell the user only when a ticket needs them: an open
question, a permission or credential, a decision outside the plan, a failure no worker can fix,
shipping (the user runs sidequest-ship), or a ticket without its own worktree. Before `--again`,
check `crew --status --json`, so you never start a second worker on a ticket that is working.

Other actions:
- Start workers: `{{SIDEQUEST_HOME}}/bin/sidequest crew KEY...`. Preview first with `--dry-run`
  when the user named many tickets. A ticket without its own worktree needs
  `{{SIDEQUEST_HOME}}/bin/sidequest start KEY` first; ask before you run it, because it can move
  the Jira status.
- Restart a worker that stopped: `{{SIDEQUEST_HOME}}/bin/sidequest crew KEY --again`.
- Answer a question: record the user's answer with `{{SIDEQUEST_DATA}} questions KEY answer
  Q<n> "<their words>" --by <who> --via crew`. Then run `crew KEY --again`: in tmux it sends
  the prompt to the worker's open pane, so the same session continues; a closed pane gets a new one.
- Never answer a question yourself, never invent an answer, and never commit, push, open a
  PR, post comments or change Jira for a worker.

## 4. Stay available
After the report and the steps you started, wait. When the user asks again, read the state again; do not reuse an
old report.
