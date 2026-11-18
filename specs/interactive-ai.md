# Interactive AI: steer a worker from its tab, run the crew from AI mode

Status: agreed (2026-11-18). Phases 1-5 were implemented; on 2026-11-18 the person removed every way to
send to a worker (input mode, t, A, y/n, m, `sidequest crew --message`). Later the same day the LIVE
preview and P peek were removed too. What stays: D diff, the AI-mode console and the activity feed; w and
Enter go to the worker's pane. Builds on specs/state-sync.md
(`reconcile.view` is the only source of what a worker's state is).

## Problem

The `i AI` detail tab and AI mode (lane 2) only show state. To answer a question, approve a permission,
correct a worker or look at what it is doing, the person must leave the dashboard and find the worker's
tmux pane (`w`). With several workers this is slow, and the person loses the overview.

## What other agent managers do

| Tool | Pattern we take |
|---|---|
| workmux dashboard | A live preview of the selected agent's terminal under the list; `i` input mode forwards keys to the agent and `Esc` leaves it; `p` peeks without leaving; `Enter` jumps; a priority sort (waiting, done, working, stale) |
| Agent Manager (tmux TUI) | A quick prompt bar: a reply goes straight into a waiting agent's pane without attaching; a header with per-status counts; Claude Code status from its hooks |
| Agent Deck, CCManager | One glyph per state (running, waiting, idle, error) that reads at a glance |
| Claude Squad | Tab switches the preview between the agent's output and its diff; agents keep running when the TUI closes |

Sidequest already has the hook-driven status (run.json), the role-tagged worker panes
(`crew-worker:KEY`, `crew-challenger:KEY`) and `tmux.send_prompt`. What is missing is reading a pane
and sending to it from the dashboard.

## Part A: the `i AI` tab becomes the worker's cockpit (every lane)

```
 a Activity  i AI  p Plan  d Updates  c Questions ...
 PIPELINE  ✓ start  ✓ implement  ● qa-local  · ship-check  · challenge  · qa-review
 ● waiting on you · 12m · Q2: Which copy for the empty state?
 ⚠ PR: changes requested · worker at challenge
 LIVE  crew-worker:APP-12 · 2s ago ─────────────────────────────────────────
 │ I need the empty-state copy before I finish criterion 3.
 │ Q2: Which copy should the empty state use?
 │ >
 QUESTIONS
 › Q2  Which copy for the empty state?                       a answers it
 SYNC
 Jira    In Dev (Build, your turn)
 Worker  qa-local · waiting on you · 12m
 Shown   qa-local · waiting on you
 t tell  A answer  y/n dialog  P peek  w open pane  Space c restart  Space x archive
```

- **LIVE**: the last lines of the worker's pane (`tmux capture-pane -p`, read-only), refreshed about
  every 2 s in a background job while the tab is on screen. No pane: "No open worker pane · Space c starts
  one". Herdr or no multiplexer: "Live view needs tmux".
- **`t` tell** (`r` is refresh): a prompt line opens at the bottom. Enter pastes the text into the worker's pane and
  submits it (`tmux.send_prompt`). With no open pane, the box offers "Start the worker with this
  message" (`sidequest crew KEY --again`, the message added to the prompt).
- **`A` answer** (Shift-a; `a` is Activity): answers the selected open question (a chooser when there are several): it records it
  with `sidequest-data questions KEY answer Qn "<text>" --by <identity> --via dashboard`, then sends
  "Q2 is answered: <text>. Continue." to the pane (or restarts the worker when the pane is gone).
- **`i` input mode**: removed 2026-11-18 after a real try: typing key by key through tmux lagged. Use
  `w` to work in the worker's pane, `t` for a line, `y`/`n` for a permission dialog.
- **`P` peek** (Shift-p; `p` is the Plan tab): the LIVE view full screen, scrollable (j/k, Ctrl-d/u),
  read-only; any other key returns.
- The existing `w`, Space c and Space x keep their meaning.

## Part B: AI mode (lane 2) becomes the manager's console

```
┏ ✦ AI · 9 workers · ● 2 need you · ⠹ 3 working · ⚠ 1 · ◌ 2 with others ━━━━━━━━━━━━━━━━━━━━━━┓
┃ NEEDS YOU                                                                                  ┃
┃ ● APP-12  qa-local    waiting 12m   Q2: Which copy for the empty state?   Totals page      ┃
┃ ⚠ APP-31  implement   rework        Jira: QA Failed · worker at qa-review Login fix        ┃
┃ WORKING                                                                                    ┃
┃ ⠹ APP-40  ship-check  working 3m                                          Export CSV       ┃
┃ WITH OTHERS · NO WORKER  (z shows them)                                                     ┃
┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛
┏ APP-12 · LIVE ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ Q2: Which copy should the empty state use?                                                 ┃
┃ >                                                                                          ┃
┃ › reply to APP-12: _                                                                       ┃
┗ t tell  A answer  y/n dialog  P peek  Enter jump  Space c start  m ask the manager  L activity  v pipeline ┛
```

- **Groups** in attention order, from `View`: NEEDS YOU (`needs_person`, ⚠ first), WORKING (working,
  queued), WITH OTHERS (`theirs`) and NO WORKER. The last two fold by default; `z` unfolds them.
- **Compact rows** by default: glyph, key, step, label and age, reason, title. `v` switches to today's
  six pipeline cells.
- **The bottom panel** is the selected worker's LIVE view and the reply line (Part A's keys work here
  too), so the person can go down the NEEDS YOU list and answer each worker without leaving.
- **`m` ask the manager**: the reply line goes to the manager's pane (`crew-manager`), or opens it
  with `sidequest crew --continue` and the message.
- **`L` activity log**: the bottom panel shows one feed of every worker's run.json history, newest first
  (`10:05 APP-12 qa-local → waiting · Q2: Which copy?`), the manager's timeline of the crew.
- **`Enter`** jumps to the worker's pane (today's `w`).
- Hidden tickets never appear (lane_rows), as everywhere.

## Boundaries

- Read-only toward Jira and GitHub. Writes stay local and person-started: a paste or keys into a pane
  the crew opened, and `sidequest-data questions ... answer`. Refresh never sends anything to a pane.
- The UI reaches tmux only through the terminal adapters: `TmuxTerminal.capture(role)`,
  `send_text(role, text)` and `send_keys(role, keys)`, used through WorkspaceWorkflow, like `w` today.
  Captures run in background jobs; input never waits on tmux.
- Rendering (layout functions for the console, LIVE box and prompt line), the state (`reconcile.view`)
  and transport (adapters) stay separate. Captured text is shown as plain text: control sequences are
  stripped, nothing in it is run.
- Demo mode shows a fake LIVE view and disables every send.

## Phases (each ships with failing tests first)

1. LIVE view: `capture` in the tmux adapter, the LIVE box in `i AI`, `P` peek.
   Done 2026-11-18: `tmux.capture` (capture-pane -p -J, escape codes stripped), `TmuxTerminal.capture`,
   `WorkspaceWorkflow.capture` ((text, note); "Live view needs tmux" for other terminals). The dashboard
   reads the selected worker's pane (`crew-worker:KEY`, `crew-challenger:KEY` at challenge) every 2 s in
   its own thread while the AI tab or AI mode shows it; the LIVE box shows the last 12 lines and `P`
   pages the last 200 from the bottom. Demo mode reads nothing.
2. `t` tell and `A` answer, with the prompt line and the restart fallback.
   Done 2026-11-18: `TmuxTerminal.send_text` and `WorkspaceWorkflow.send` paste into the role pane
   (`tmux.send_prompt`); `sidequest crew --message` adds the person's words to the prompt. `t` offers
   "Start the worker with this message" when the LIVE box knows the pane is closed; a failed send marks
   it closed. `A` records with `sidequest-data questions KEY answer ... --via dashboard` first, then sends
   "Qn is answered and already recorded: ..." or starts the worker with it. Both work in every lane.
3. `i` input mode with `Ctrl-]` to leave, and the `y`/`n` dialog shortcuts. (Input mode removed 2026-11-18.)
   Done 2026-11-18. The first `i` opens the AI tab; `i` while the AI tab or AI mode shows enters input
   mode (`tmux send-keys`, one key at a time; `pane_key` maps curses keys to tmux names). The live pane
   fills the screen and is read again after each key. A closed pane ends input mode. `crew.permission_keys`
   finds a dialog ("Do you want" with numbered Yes/No options) in the pane's last 12 lines; the LIVE box
   then says `y allows · n denies`, and y/n send the dialog's own option keys.
4. AI mode console: groups, compact rows with `v`, the bottom LIVE panel, `m` and `L`.
   Done 2026-11-18. App.ai_group/ai_order sort by View (needs you, ⚠ first; working; with others; no
   worker); `z` folds the last two into one line (on by default, so `visible()` leaves them out).
   pipeline_row/pipeline_header take `compact`. AI mode's details are `agent_rows(live_first=True)`
   (20 LIVE lines first); `L` shows `crew_activity_rows`, hidden tickets left out. `Enter` jumps;
   `m` sends to the manager's pane (role `crew`) or runs `sidequest crew --continue|--new --message`.
5. `D` diff peek (the worktree's `git diff --stat` and files, read-only).
   Done 2026-11-18: `branch_state.diff_lines` runs `git merge-base`, `git diff --stat`, `git ls-files
   --others` and `git diff` with GIT_OPTIONAL_LOCKS=0 in a background job (never a fetch, no index
   write; cut at 4000 lines); `D` pages it with + and − coloured, in every lane. Review comments sent
   back to the worker (as in Agent Manager) are not built; `t` covers them for now.

## Decisions (2026-11-18)

1. Approvals: `y`/`n` only, since input mode was removed. (Was: `i` input mode forwards every key, and `y`/`n` shortcuts
   appear only while the LIVE view shows a permission dialog. `y` and `n` send the dialog's own keys
   (Claude Code: `1` allow, `3` deny); a dialog the pattern does not recognise shows no shortcut.
2. `Ctrl-]` leaves input mode; Esc goes to the worker. (Moot: input mode was removed.)
3. AI mode rows are compact by default; `v` switches to the six pipeline cells.

## Pane names and jumps (2026-11-18)

After a real try, LIVE and `w` showed different panes: `w` selected the ticket's window, which could land on
the person's shell or a window zoomed on nvim, while LIVE read the worker's own Claude pane beside it. Now the
LIVE heading, `P` and the capture name the pane (`tierrewards:6 TRD-725 · pane %24`, `tmux.role_place`), and
in the AI tab or AI mode `w` and `Enter` go to that pane (`WorkspaceWorkflow.focus`: select-window, then
select-pane, which un-zooms a window zoomed on another pane). Without a worker pane they open the window as
before; in the ticket lanes `w` is unchanged.

## Sending removed (2026-11-18)

After trying it, the person removed every way the dashboard sends to a crew pane: input mode (laggy), `t`
tell, `A` answer, `y`/`n` dialog keys, `m` ask the manager and `sidequest crew --message`. They use `w` to work
in the worker's own pane. The dashboard now only reads panes (`capture-pane`) and selects them (`w`, `Enter`).

## Live preview removed (2026-11-18)

The person removed the LIVE preview as well: the box in the AI tab and AI mode, the 2-second pane reads,
`P` peek, and `capture` in tmux, the terminal adapter and the workflow. Dead code they left was swept:
`App.ai_record`/`ai_rank`, `reconcile.shown_record`, unused re-exports in layout and the pager's `bottom`.
Kept: `tmux.role_place` and `WorkspaceWorkflow.focus`, which `w` and `Enter` use to go to the worker's pane.
