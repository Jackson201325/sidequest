# Sidequest development context

This repository is an independent, account-neutral extraction of the queue UI.
It has its own source, Git history, configuration and runtime namespace. It does
not install into another workflow or import scripts from an adjacent checkout.

Read AGENTS.md, HARDENING.md and ticket-tui/DESIGN.md each iteration. Preserve
existing unrelated work. Use Python 3.9+ and the standard library only.

ARCHITECTURE.md owns module responsibilities and current migration limits.
specs/workspace-integrations.md defines implemented behavior and future Herdr,
startup and deployment acceptance criteria. Its executable specs run in bin/check.
WorkspaceWorkflow in sidequest/application.py is shared by CLI and TUI actions.
It receives GitWorkspace and a terminal adapter; build_workflow captures explicit
settings/environment once per workflow. The dashboard accepts a workflow factory
and schedules actions in background jobs. QueueEvidence (ticket-tui/queue_evidence.py)
owns queue data, retention and failed sources; DetailViews (ticket-tui/detail_views.py)
builds each detail tab as styled rows; App only draws them. App.viewport computes
page sizes from the terminal size, and App.fit keeps selection and scroll in range.
Only App's event loop changes UI state
and performs curses handoffs. Shell/tmux policy no longer lives in App.
GitWorkspace owns read-only preview and live revalidation before apply. A stale
plan is refused; Git still guards concurrent branch/path conflicts. No fetch,
reset or deletion is added. Terminal adapters only open selected directories or
launch argument vectors. The dashboard reaches tmux only through WorkspaceWorkflow
and calls sidequest.environments and sidequest.terminal.open_browser directly. Heroku reading lives in sidequest/environments.py;
headless QA lookup never imports the UI or changes sys.path. Provider-specific
UI cache keys, global configuration in older collection modules and the existing
CLI dispatcher remain; one process serves one project profile, because configuration is process-wide.

Service errors are sidequest.access.AccessFailure (service + cause). Adapters that
know the cause report it (Jira from HTTP status and connection errors, run_tool from
missing programs and timeouts); failure_for guesses from words only for text-only
tool output. str() is the dashboard text; terminal_text is for command-line helpers.
Both come from one advice table (problem, action, whether r can help).
sidequest.access.describe_failure gives one failed command's terminal and dashboard
text. sidequest-data prints the terminal text, which may add the operating system's
own reason for an OSError, and a "sidequest-data-failure: {"text": ...}" line. The
dashboard shows that text only if it is one printable line of at most 300 characters
(describe_failure clips to that); otherwise it shows a generic failure. Dashboard text
comes only from Sidequest's templates and messages; a moved issue's new key is shown
only when it is a valid ticket key.

`bin/sidequest` launches curses or the list/standup modes; with workspace.launch session, a
plain run in a terminal outside tmux/Herdr hands off to `sidequest up --when-due`. The `sessions`
setting (sync.personal_sessions, built by `sidequest up` through tmux.open_layout) adds personal tmux
sessions beside the project's, with workspace.windows-style windows. sidequest/terminal_mode.py picks
tmux or Herdr for those sessions (auto: the terminal this runs in, else tmux) and gives `up`, `start`, the
overview and the launcher one interface; sidequest/herdr_session.py implements it with Herdr workspaces
and tabs over the server socket. Window holds the raw command and `stay`; only tmux wraps it. The bundled `bin/sidequest-data`
supports read-only `collect`, `snapshot` and `ticket` helpers, plus independent
workflow commands for naming, lookup, plans, PR feedback/checks, QA and skills.
TUI refresh calls
the bundled dispatcher by its absolute location, never a global personal command.
`sidequest/credentials.py` resolves secrets by reference (env var, else keychain:/env: from
the `credentials` setting); `sidequest/projects.py` writes (`project init`) and checks (`project check`) profiles.
`sidequest/config.py` picks a project profile (SIDEQUEST_PROJECT or --project via
sidequest/project_flag.py, else the profile whose repository/worktrees folder holds the cwd,
else the only one; terminal_mode.run_tmux drops SIDEQUEST_* so a tmux server never pins one project
for every pane), applies projects/NAME/config.json over the shared config.json, then
SIDEQUEST_<SECTION>_<KEY> environment variables on top (config.KEYS lists every
setting, including qa.browser and qa.email; unknown names fail; config.NOT_SETTINGS lists the
credential variables); SIDEQUEST_DATA_DIR/STATE_DIR move storage; all services are
disabled until configured. Identity defaults contain no account identifiers.
The default timezone is UTC and business hours are Mon–Fri 09:00–17:00.

`bin/sidequest-jira.py` owns Jira HTTP requests, search, history and comments. It rejects
writes, except the POST endpoint Jira uses for read-only searches and, only when
jira.start_status is set, the transition POST of `jira-start`. GitHub uses
the user's gh CLI with an explicit repository, paginated activity and unresolved
threads. Heroku needs an explicit pipeline and uses only GET requests. Credentials
stay in process memory or the user's CLI authentication store.

`sidequest/collector.py` publishes validated source updates through snapshots.py.
Healthy sources advance; failed sources preserve their previous data and source
timestamp. A bounded PR inventory fails explicitly when its limit is reached.
Optional local Git scans use the configured repository and never fetch or mutate it.

Ticket folders hold plan.md, questions.md (written only by `sidequest-data questions`,
sidequest/questions.py) and an optional meetings.md; the dashboard reads them and never
writes them. branch_state.py reads local Git per worktree for the card's Local line.
Confirmed PR/branch ticket links are config (github.pr_tickets, github.branch_tickets)
and live in ticket_keys.linked_ticket, so every key rule stays in one place.
bin/sqapp (sidequest-data app) books an optional shared local app for one worktree at
a time; sidequest/app_booking.py owns its lock format, expiry and label. The project's
own commands (app.switch_command, current_command, running_command) do the switching.

The queue's original sorting, business-hour clocks, ownership rules, stacked panes,
keyboard navigation and saved divider remain. Company ticket-start actions and
company-specific agent assumptions are excluded. Eleven reusable `sidequest-*` skills
are bundled under agents/skills/<name>/SKILL.md. The dashboard's agent menu renders
the selected canonical skill; the optional installer binds absolute helper paths
for Codex/Claude, checks drift and preserves user edits. `agents/RULES.md` supplies
shared workflow rules. workspace.chat (teams or slack) names the project's team chat in the
skill's Project commands block; RULES.md tells agents to search it read-only through the
session's own connector, or else its browser tool, when a requirement is unclear.
The Code reviews lane reads the `reviews` snapshot source: collector.collect_reviews joins other people's open PRs
(github.list_review_prs) with their Jira status through court.ready_for_review. core.reviews_from builds its rows, which
never enter App.tickets, so the lanes, AI mode counts and the standup do not change. `sidequest crew --review KEY`
(crew.dispatch_reviews) starts the reviewer in GitWorkspace.review_worktree, a detached `review-KEY` worktree; its fetch
only writes refs/sidequest/review/N. Its record is review-run.json with runs.REVIEW_STEPS, apart from run.json.
Sidequest has no chat transport and `sidequest up` opens no chat window. An agent that runs
sidequest-chat on request reads the chat since the last read and stores results through `sidequest-data chat` (bin/sidequest-chat.py, sidequest/chat.py): the last
read time in the state folder, moved only by `chat done`, digests in the data folder's chat/, and
ticket notes in the ticket folder's chat.md. Explicit tmux/Claude/browser actions remain optional.
Outside tmux, workspace and agent actions hand the current terminal to a child
shell or the configured agent, then restore the dashboard on exit. tmux is not
required. `workspace.agent_command` selects the agent CLI (default claude).
No scheduler, check-in tool or application/database management is included.

`bin/sidequest-map.py` writes a code map for developers: one self-contained HTML page (default in
the system temporary folder, `--out` to move it; `--json` prints the scan; `--tests` adds test modules; `--open` opens the page in `workspace.browser`
or the OS default). `sidequest map` runs the same command.
sidequest/codemap.py reads the source with `ast` only, never imports or runs it, and lists calls,
imports, file writes, config.KEYS reads, environment variables and external programs per function.
sidequest/codemap_view.py renders it. Its config check flags settings with no direct read; settings
read through loops or helpers also show there.

Use ./bin/check for all checks. It runs both suites with an external test-only
configuration, temporary HOME/XDG folders and no service credentials. Test fixtures
are fictional. CLI portability tests also run without that fixture configuration.
Record new evidence and limits in HARDENING.md. Live service access has not been
certified by offline tests; no publishing or remote service writes are part of them.

The public project is named Sidequest. Its commands are `bin/sidequest` and
`bin/sidequest-data`; the Python package is `sidequest`. Configuration variables
use `SIDEQUEST_`, and configuration, caches and snapshots use the `sidequest`
namespace. Example ticket keys use DEMO or APP; code never assumes a project.
Key rules live in sidequest/ticket_keys.py. The personal workflow is a
separate installation and is never modified when developing or publishing this one.

`workspace` previews local worktree creation; --apply explicitly creates it after
live lookup. --open creates/reuses it and opens the user's shell there. Space n
delegates to the same helper and opens a shell; w opens an existing worktree.
The base ref is configurable with workspace.base_ref. The helper never removes
worktrees, switches an existing checkout, fetches
or copies credentials. `plan-init` never overwrites a plan. Artifact paths are
shared with the dashboard and remain outside repositories. QA login has no default
account; credentials come from environment variables or the `credentials` references
(sidequest/credentials.py).
The browser's actual host is checked before login after redirects. Review-app QA
is restricted to the HTTPS Heroku host discovered for the PR.

The README owns adopter onboarding: demo, direct service connections, credentials,
first refresh, component dependencies, skill installation and supported commands.
Its Minimum requirements section explicitly separates the GitHub/Jira dashboard
from action-specific tools. Personal editor/report aliases, tmux and macOS-only
credential/clipboard setup are not installation requirements. Browser links use
the OS opener or configured browser; screenshots and agent workflows need their
respective tools only when invoked.
Project Docker booking and Jira custom fields are not copied. Attachment download
(`ticket --attachments`), the Jira start move (`jira-start`, jira.start_status) and the removal
of merged worktrees (`sidequest up`, sync.cleanup) exist only as explicit commands or settings. Skills use the target project's commands
and require remote-action authorization from that user.

2026-11-05: Herdr terminal adapter. sidequest/herdr.py implements the existing
launch interface against verified Herdr 0.9.5 CLI responses. Configuration/env
select auto/shell/tmux/herdr; auto preserves active tmux priority. Herdr requires
managed context and confines discovery/controls to the inherited workspace. It
uses private self-removing launch scripts for large agent prompts. No Git policy
or native-session bootstrap is embedded in the dashboard. The offline gate
strips HERDR_* so tests cannot inherit a live control socket. Full startup/sync,
cross-server routing and other deployment providers remain separate work.

2026-11-05: disabled-source retention and zsh. Refresh no longer replaces active
cached Jira/PR data when configuration disappears; it retains the source and its
timestamp, marks the missing setting, and bypasses max-age reuse for that state.
First-use disabled services remain optional without credential access; successful
configured empty results still clear old rows. Herdr requires zsh on PATH and uses
it for foreground shells. Managed tabs follow Herdr's terminal.default_shell; set
that to zsh. Local account/Keychain bridging belongs outside this public repository.

2026-11-05: separate Plan and Updates tabs. ticket-tui/plan_document.py owns the
read-only Markdown section partition and readable rendering. App caches both
views together and rereads them on file edits. p selects planning; d selects
explicit update/progress/result sections and their children; u remains Standup.
Fenced code is not parsed as headings, and unrecognized sections stay in Plan.
Tests exercise rendered views, no document writes, reload behavior and real PTY
keyboard navigation at the approved TUI interface.

terminal_mode.action_mode picks the terminal of one action (shell, tmux or herdr; auto outside tmux and
Herdr is the shell); build_workflow, Space C, Space M and `sidequest meeting` share it, and the tmux session
is workspace.tmux_session, else the project name, else "sidequest", as in `sidequest up`.
`sidequest meeting` (bin/sidequest-meeting.py, sidequest/meeting.py) runs the person's meeting.command with
/bin/sh, in a tmux pane below the caller tagged with the role "meeting" (tmux.open_below), else in place.
It records nothing; after the command exits it prints the newest section of each meetings.md modified
since the start. With a KEY, meeting.context writes the ticket's plan, questions and meetings to a 0600
temporary file (SIDEQUEST_TICKET_CONTEXT), removed afterwards. The command also gets SIDEQUEST_WORKTREES_DIR
and the project's JIRA_URL, JIRA_EMAIL and JIRA_API_TOKEN (credentials.secret). Space M asks ticket or
general meeting, then runs it through run_meeting in a background job, or hands this terminal over.
`sidequest crew` (bin/sidequest-crew.py, sidequest/crew.py) starts the manager (crew.manager_command;
crew.manager_argv gives Claude Code a --session-id saved in the tickets folder's crew-manager.json only when
a new manager starts, and --continue resumes it with --resume)
and one worker per ticket worktree (crew.worker_command) through WorkspaceWorkflow.agent, so tmux and
Herdr placement stay in the terminal adapters. In tmux, worker_launcher passes a role
(crew-worker:KEY or crew-challenger:KEY) to tmux.start_agent, which tags the new pane with
@sidequest_role and later pastes the prompt into that live pane instead of splitting again. Workers chain the bundled skills and stop at human gates.
Steps are runs.STEPS: start, implement, qa-local, ship-check, challenge, qa-review. At ship-check,
crew.worker_prompt makes the worker start a read-only Agent subagent with model "opus" and effort "medium" for the review and
write its findings to review.md; the worker only fixes them. A ready ship-check
(crew.challenge_due) makes crew.first_step return challenge; the worker's second Stop hook,
`sidequest crew KEY --after-stop`, dispatches it at once with the challenger launcher
(crew.challenge_command, default Opus) and crew.challenge_prompt. A ready challenge returns qa-review,
which needs the PR the person opens with sidequest-ship. The worker prompt's step 7 (rework) sends a
qa-review or challenge defect back through implement and a ship-check ready note "Rework: ...", so the
same Stop hook starts the challenger again. The manage skill starts each next step itself (`crew KEY`,
`crew KEY --again`) and stops only at human gates. runs.update counts a finished step under
"finished" with the code fingerprint bin/sidequest-run.py computes (HEAD, `git diff HEAD`, untracked
files; read-only Git); hooks never count. A second fingerprint, "change", is the patch-id of the diff from
the merge-base with workspace.base_ref plus untracked files; runs.ran accepts it for qa-review only, so a
base update alone does not make qa-review due again. runs.after_ship shows qa-review ready when the
record's ready step has the same "change" as the last finished qa-review. runs.after_ship moves the AI-mode row to qa-review when the
ticket has an open PR, except a failed step, which stays where it failed.
sidequest/court.py owns the court rule (infer) and the Jira stage map (ALIASES, REWORK, STAGES, stage);
ticket-tui/core.py and workflow.py import them, so the crew can share one rule (specs/state-sync.md).
It also holds ownership/next_owner and the crew's skip rule (SKIP_STATUSES, waiting_reason).
sidequest/reconcile.py merges run.json with Jira and the PR: view(ticket, record) gives the shown step,
label, quiet glyph state, row reason, rank and needs_person; layout, tui and detail_views use it.
reconcile.rework/sent_back add the backward rule: work sent back while the worker is past implement sets
View.rework (shown at implement, ⚠) and View.conflict (the row reason, the card note, a details line).
reconcile.merge_conflict reads the PR's `mergeable`, else branch_state's merge_conflict (merge-tree into a
temporary object folder) against workspace.base_ref; View.warn draws ⚠. idle_reason covers no worker.
The `i AI` detail tab reuses DetailViews.agent_rows, which adds the SYNC block (sync_lines).
bin/sidequest-crew.py builds the same view with reconcile.from_jira and snapshot_prs (the last snapshot);
crew.dispatch(rework=...) restarts at implement. sidequest/hidden.py reads the dashboard's "@hidden"
keys read-only, so `crew --status` and the manager leave hidden tickets out.
Lane rows draw App.agent_glyph in layout's "agent" column; App.list_title adds the shared "need you" count.
sync.layout(hidden=...) leaves hidden tickets' worktrees out of the windows `sidequest up` opens.
hidden.filter_snapshot gives agents a snapshot without hidden tickets (sidequest-data snapshot/collect output);
run list, crew --status (a count only) and chat ticket (SKIPPED) leave them out too.
App.pager pages the help and the D diff. The dashboard never reads or writes worker panes; it only selects them.
The dashboard never sends to a crew pane: t, A, y/n, m and input mode were removed; w and Enter go to the pane.
AI console: App.ai_group/ai_order/ai_lines/ai_title and draw_pipeline (headers are display lines, the selection
stays a visible() index); App.ai_fold/ai_compact/ai_activity (z/v/L) are part of view_key; App.ask_manager is m.
D: App.show_diff → branch_state.diff_lines in a job → the "diff" event sets App.pending_page → the loop opens
App.pager(styler=diff_style).
tmux.role_place names a crew pane, and WorkspaceWorkflow.focus
(TmuxTerminal.focus → tmux.focus_pane) is what App.jump tries first in the AI views.
sidequest/runs.py owns run.json (written only by `sidequest-data run`); Claude Code workers get
UserPromptSubmit/Stop/Notification/PostToolUse hooks through `--settings`, and a hook always exits 0 and
never overrides a state the worker reported. The Stop hook reads Claude Code's last_assistant_message
(runs.ended_turn): a question in its last three paragraphs, outside code and quotes, is waiting with that
question; anything else is idle with its first line; no message keeps the old waiting note. Inline code stays in the note, but its
punctuation never makes a question. A report while the worktree's `sqapp --wait` runs stays working: sqapp holds a flock in
the state folder's app-waiting/ (app_booking.waiting) that ends with the process. PostToolUse ("hook tool") only clears the waiting state a
permission Notification set, because a tool that runs after it means the person allowed it. The worker
prompt tells the worker that a workflow's Finish reply is not a stop, so start and implement flow into
the next step without the person. dispatch takes alive(key, agent) (tmux.role_pane in tmux, else
None): a working or queued record whose pane is gone starts again; it writes queued before the launch.
The dashboard reads run.json for the card and AI mode (2).
`sidequest-data run KEY archive` (runs.archive) moves run.json to run.archived.json, replacing an older
archive; Space x runs it after a confirm box, so the dashboard still never writes run.json itself.
Space h hides a ticket: App.hidden is saved in the Store under "@hidden" ({"keys": [...]}) and App.lane_rows
drops those keys from every lane and AI mode; the Hidden lane (7) lists only them.
The manager opens in a pane below the caller's pane (tmux.open_below, HerdrTerminal.split_below)
at 40% of its height; tmux tags it with the @sidequest_role pane option, so a second open selects it.
`sidequest-data update-branch` (sidequest/updates.py update_branch) updates one worktree's branch by
update_all's rules and can leave a conflict open (exit 3) for the worker to resolve; it never pushes.

## Future: Notion boards as a ticket source (not built)

Some projects track tickets on a Notion board instead of Jira. Explored 2026-11-09; nothing is built.

- Reading: a read-only Notion source beside bin/sidequest-jira.py, with the same rules as every
  collector (failed sources keep their previous data and timestamps). It needs a Notion API token or
  OAuth connection, which reaches only workspaces where the person is a member, not pages shared
  with them as a guest. Workspace owners can also block member tokens and integrations.
- Changes: Sidequest itself stays read-only. An agent changes the board through a Notion MCP server
  in its own session (for example the official https://mcp.notion.com/mcp, added at user scope),
  guided by the project's skills/WORKFLOW.md: which status means started, shipped or in test, and
  where the PR link goes.
- Keys: board cards may have no key like APP-123. Branch names and `sidequest start` need one, such
  as a Notion unique ID property; the mapping from card to key is still open.
- Not an option: reusing a browser session cookie. It is a secret and an unofficial API.

2026-11-10: dashboard menus and search. ticket-tui/test_menus.py failed first (no menu_box, no App.search).
Menus draw as a box over the dashboard through App.draw(overlay); prompt(on_change=...) redraws the
dashboard after each edit. The PTY test checks the box border and the live "(0 of 1)" count.

2026-11-10: lane tab 5 In Dev. test_keys and test_layout failed first (no view, no ◆ glyph).
