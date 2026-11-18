"""Crew: one worker agent per ticket worktree that runs the Sidequest steps until it needs the person,
and a manager agent that watches every ticket. Workers report through run.json (sidequest.runs).
No Git, Jira or terminal policy lives here; callers pass the launcher and worktree lookup."""
import json
import re
import shlex
import uuid
from pathlib import Path

from sidequest import runs

DEFAULT_MANAGER = "claude --model claude-opus-5-5"
DEFAULT_WORKER = "claude --model claude-sonnet-5-5"
DEFAULT_CHALLENGER = "claude --model claude-opus-5-5"


def hook_settings(key, data, sidequest=None):
    """Claude Code settings: each prompt marks the worker working; a finished turn or a permission
    request marks it waiting, unless the worker reported ready or failed itself; a tool that runs after
    a permission request marks it working again. With sidequest, a stop after a ready ship-check
    starts the challenger (`sidequest crew KEY --after-stop`)."""
    def entry(event):
        return [{"hooks": [{"type": "command", "command": f"{data} run {key} hook {event}"}]}]
    stop = entry("stop")
    if sidequest:
        stop[0]["hooks"].append({"type": "command", "command": f"{sidequest} crew {key} --after-stop"})
    return json.dumps({"hooks": {"UserPromptSubmit": entry("prompt"), "Stop": stop,
                                 "Notification": entry("notify"), "PostToolUse": entry("tool")}})


def claude_code(argv):
    """True when the command's program is Claude Code, also behind `env` and NAME=value words."""
    for word in argv:
        if Path(word).name == "env" or word.startswith("-") or re.match(r"[A-Za-z_]\w*=", word):
            continue
        return Path(word).name == "claude"
    return False


def worker_command(command, key, data, sidequest=None):
    """The worker's command line; Claude Code also gets the reporting hooks."""
    if claude_code(shlex.split(command)):
        return command + " --settings " + shlex.quote(hook_settings(key, data, sidequest))
    return command


def permission_keys(text, tail=12):
    """(allow, deny): the option keys of a Claude Code permission dialog in a pane's last lines, or None.
    A dialog that scrolled out of those lines was answered already."""
    lines = (text or "").splitlines()[-tail:]
    allow = deny = None
    for line in lines:
        option = re.search(r"\b(\d)\.\s+(Yes|No)\b", line)
        if option and option[2] == "Yes" and allow is None:
            allow = option[1]
        elif option and option[2] == "No":
            deny = option[1]
    asked = any("Do you want" in line for line in lines)
    return (allow, deny) if asked and allow and deny else None


def challenge_due(record):
    """A ready ship-check goes to the challenger without the person."""
    return bool(record) and record.get("step") == "ship-check" and record.get("state") == "ready"


def first_step(record, has_plan, rework=None):
    """The step a worker starts at. rework (reconcile.sent_back's line): the work came back, so implement."""
    if rework:
        return "implement"
    if record and record.get("step") in runs.STEPS:
        if record.get("state") == "ready" and record["step"] in ("ship-check", "challenge"):
            return runs.STEPS[runs.STEPS.index(record["step"]) + 1]
        return record["step"]
    return "implement" if has_plan else "start"


def challenge_prompt(key, record, data):
    """The challenger (a stronger model) reviews the worker's finished ship-check before the person ships."""
    report = f"{data} run {key} set"
    note = f" The worker's note: {record['note']}." if record and record.get("note") else ""
    return "\n".join([
        f"You are the Sidequest crew challenger for {key}. Work only in this worktree.{note}",
        "Another agent implemented this ticket and says it is ready to ship. Assume every part of its work "
        "is wrong until you prove it right: the criteria it claims, the code, the tests and the QA evidence.",
        f"1. Run `{data} run {key} ran challenge`. Exit 0 means you already challenged this same code: "
        "say so and stop.",
        f"2. Run `{report} challenge working`.",
        f"3. Read the Jira ticket (`{data} ticket {key} --json`), plan.md, the questions and the plan's Updates. "
        "Write each acceptance criterion again in your own words. Do not trust the worker's summary.",
        "4. Read the full branch diff against its base and the uncommitted changes. For each criterion, find "
        "the code and the test that prove it. Look for missed cases, wrong assumptions, dead code, scope "
        "creep, security and data risks, and tests that pass without checking the behaviour.",
        f"5. Book the shared app and run the tests for the changed code. When the diff touches shared files "
        f"(layouts, routes, shared controllers, helpers, models or config), also run the tests for the other "
        f"places that use them. Do not run the whole suite. Release the app after, also after a failure. "
        f"For each failure, run it on the base code too: "
        f"the branch causes it, or it is pre-existing. Put every failure in challenge.md. Then run "
        f"`{data} ship-check` and try to break the change with the cases you found.",
        "6. Fix every defect you find, with a test that failed before the fix. Do not stop to ask first; "
        "write each fix that changes product behaviour or the plan in challenge.md so the person sees it.",
        f"7. Write the ticket folder's challenge.md: each claim you checked, proved or wrong, the evidence, "
        "and what you fixed.",
        f"Then run `{report} challenge ready --note \"<n> wrong, <m> fixed, <k> open\"`, give a short summary "
        "and stop. Open items that need the person: report waiting with them instead.",
        f"Questions and permissions: run `{report} challenge waiting --note \"<what you need>\"`, then ask.",
        "Never commit, push, open a PR, post comments or change Jira. The person ships with sidequest-ship.",
    ])


def worker_prompt(key, record, data, has_plan=False, rework=None, message=None):
    step = first_step(record, has_plan, rework)
    if step == "challenge":
        return challenge_prompt(key, record, data) + (f"\n\nThe person says: {message}" if message else "")
    report = f"{data} run {key} set"
    lines = [
        f"You are the Sidequest crew worker for {key}. Work only in this worktree.",
        "Run these steps in order. Each step is a Sidequest workflow. Before each step, run "
        f"`{data} run {key} ran <step>`: exit 0 means the step already finished on this same code, so skip it "
        "and say so; otherwise run it.",
        "The list is start → implement → qa-local → ship-check → challenge → qa-review. When a step finishes, "
        "always go on to the next one. Never stop to ask what to do next or whether to continue.",
        "A workflow's Finish reply is not a stop: write its summary, then go on to the next step in the same "
        "turn. Ignore a workflow's offer to ask whether to continue. Stop only in the cases listed below.",
        f"1. start: run `{report} start working`, then `{data} skill start` and follow it. "
        "Skip this step when the ticket's plan.md exists.",
        f"2. implement: run `{report} implement working`, then `{data} skill implement` and follow it.",
        f"3. qa-local: run `{report} qa-local working`, then `{data} skill qa-local` and follow it. "
        f"Finish it with the screenshots from `{data} qa-shot {key}` and the ticket's qa/report.md. "
        "Skip this step only when the change has no UI part, and say so in the step's note.",
        f"4. ship-check: run `{report} ship-check working`, then bring the branch up to date with "
        f"`{data} update-branch --keep-conflicts`. Exit 3 means conflicts are open: resolve each listed file so "
        "both the base's change and this ticket's change survive, run the focused and full checks, then finish "
        "with the command it prints. When a conflict needs a product decision, run the abort command it prints, "
        f"then `{report} ship-check waiting --note \"Conflict in <files>: <the decision>\"` and ask. Exit 1 or 2: "
        f"report it as waiting with its message. Then run `{data} ship-check`. Do not review the diff yourself: "
        "start one review subagent with the Agent tool and model \"opus\" (Claude Opus 5.5). It knows nothing "
        "of this session, so its prompt must hold everything it needs: the worktree path, the ticket key, the "
        "base branch, the ticket folder path, the full ship-check report, and your list of each acceptance "
        "criterion with the files and tests you say prove it. Tell it to read by itself, not from your "
        f"summary: `{data} ticket {key} --json`, plan.md and its Updates, `{data} questions {key}`, the "
        "project's AGENTS.md or CLAUDE.md, `git diff <base>...HEAD`, `git diff HEAD` and the changed files in "
        "full. Tell it to check each criterion against the code and its test, then look for correctness, "
        "security, permission, data and regression risks, missed cases, scope creep and tests that pass "
        "without checking the behaviour. Tell it that it must not edit, commit or push anything, and that it "
        "must return each finding with file:line, severity (must-fix, should-fix, nit), the evidence and a "
        "suggested fix. Write its findings to the ticket folder's review.md. Fix each must-fix and should-fix "
        "finding that is in scope, with a test that failed before the fix, and run the checks again. Write in "
        "review.md what you fixed and why you left each other finding. Do not run the ship workflow.",
        "5. challenge: a separate challenger agent reviews your work. Never run it yourself.",
        f"6. qa-review: only after the person shipped (an open PR). Run `{report} qa-review working`, then "
        f"`{data} review-app {key} --json`. With no open PR or no review app yet, run `{report} qa-review "
        "waiting --note \"Ship first: open the PR with sidequest-ship\"` and stop. Otherwise run "
        f"`{data} skill qa-review-app` and follow it. When the review login is not set, report waiting with "
        "the variables to set; never ask for a password in chat. Never update the PR screenshots yourself. "
        f"A qa-review that already finished is not always due again: `{data} run {key} ran qa-review` exits 0 "
        "when only the base branch moved since; then run `"
        f"{report} qa-review ready --note \"Already done: <its message>\"` so the pipeline shows it done. Also skip it when the code changed since the last qa-review "
        "(read the diff since then) in only tests, docs or comments, or formatting with no behaviour change. "
        f"To skip, run `{report} qa-review ready --note \"Skipped: <why>\"`. Any change to app code, templates, "
        "styles, config, migrations or data needs it again. When unsure, run it.",
        f"7. rework: when qa-review or the challenger's open items show a defect, go back to implement: run "
        f"`{report} implement working` and fix it with a test that failed before the fix. Then run ship-check "
        f"(step 4) again and end with `{report} ship-check ready --note \"Rework: <the defect>\"` instead of the "
        "usual note; the challenger reviews the fix again, and qa-review runs again after the person ships it.",
        "",
        "Stop and wait for the person when you need them:",
        f"- A question blocks a criterion: log it with `{data} questions {key} add \"<question>\" --source crew "
        f"--context \"<why>\"`, run `{report} <step> waiting --note \"Q<n>: <short question>\"`, then ask it. "
        "Keep building the criteria it does not block before you ask.",
        f"- You need a permission, a credential or a decision outside the plan: run `{report} <step> waiting "
        "--note \"<what you need>\"`, then ask.",
        f"- A check fails and you cannot fix it inside the ticket's scope: run `{report} <step> failed "
        "--note \"<what failed>\"`, then explain.",
        f"When an answer comes, record it with `{data} questions {key} answer Q<n> \"<answer>\" --by <who>`, "
        "then continue from the same step.",
        "",
        f"When ship-check is clean, run `{report} ship-check ready --note \"<one line: what is ready>\"`, "
        "give a short summary (criteria, tests, checks, QA evidence, files) and stop: your Stop hook starts "
        "the challenger. Do not start qa-review in the same run.",
        f"When qa-review is done, run `{report} qa-review ready --note \"<one line: review app result>\"`, "
        "present the evidence and stop.",
        "Never commit, push, open a PR, post comments or change Jira. One exception: finishing the rebase or "
        "merge that update-branch started. Skip the start workflow's Jira move: leave the ticket's status "
        "as it is, even when that workflow says to move it. Never push or "
        "force-push. The person ships with sidequest-ship.",
    ]
    if record and rework:
        lines += ["", f"The work came back: {rework}. The run is at step {record['step']}, state {record['state']}. "
                  f"Read `{data} run {key} show`, the plan's Updates, the questions and `git status` first. "
                  "Then run the sidequest-feedback workflow to read every review thread, PR comment and Jira "
                  "comment that sent the work back; draft replies for the person, never post them. "
                  f"An open PR does not move you to qa-review this time, and do not skip implement when "
                  f"`{data} run {key} ran implement` exits 0: the feedback is new. Fix it with a failing test "
                  "first, then go through the rest of the list again. Continue from implement."]
    elif record:
        note = f" Its note: {record['note']}." if record.get("note") else ""
        lines += ["", f"This ticket already has a run: step {record['step']}, state {record['state']}.{note} "
                  f"Read `{data} run {key} show`, the plan's Updates, the questions and `git status` first. "
                  f"When `{data} review-app {key} --json` shows an open PR, the person already shipped: "
                  "continue from qa-review. "
                  f"Continue from {step}."]
    else:
        lines += ["", f"Begin at {step}."]
    if message:
        lines += ["", f"The person says: {message}"]
    return "\n".join(lines)


AGAIN_HINT = "use --again to start it anyway"


def dispatch(keys, find_worktree, tickets, launch, data, at, again=False, dry_run=False, waiting=None,
             challenger=None, alive=None, rework=None, message=None):
    """Start a worker for each ticket that has its own worktree. Returns (lines, any skipped).
    waiting(key) gives a reason the ticket is with someone else (review, QA, another assignee), or None.
    challenger(key, path, prompt) starts the challenge step; without it, launch does. A launcher returns
    True when it sent the prompt to an agent that was already open. alive(key, agent) says whether the
    agent's pane is open (None: unknown); a working or queued record whose pane is gone starts again.
    rework(key, record) gives the line when Jira or the PR sent the work back (reconcile.sent_back): the
    worker then starts at implement, and the waiting skip does not apply. message: the person's words,
    added to each prompt (the dashboard's t and A when the pane is closed)."""
    lines, skipped = [], False
    for key in keys:
        found = find_worktree(key) or {"state": "none"}
        path = tickets / key / "run.json"
        if found.get("state") != "worktree":
            reason = ("its branch is in the main checkout; give it its own worktree" if found.get("state") == "main-checkout"
                      else f"no worktree yet; run sidequest start {key} first")
            lines.append(f"skip {key}: {reason}")
            skipped = True
            continue
        try:
            record = runs.read(path)
        except ValueError as exc:
            lines.append(f"skip {key}: {exc}")
            skipped = True
            continue
        gone = False
        if record and record["state"] in ("working", "queued") and not again:
            gone = alive is not None and alive(key, "challenger" if record["step"] == "challenge" else "worker") is False
        if record and record["state"] in ("working", "queued") and not again and not gone:
            lines.append(f"skip {key}: a worker is already {record['state']} at {record['step']}; "
                         "use --again if it stopped")
            skipped = True
            continue
        cause = rework(key, record) if rework and record else None
        reason = waiting(key) if waiting and not again and not cause else None
        if reason:
            lines.append(f"skip {key}: {reason}; {AGAIN_HINT}")
            skipped = True
            continue
        has_plan = (tickets / key / "plan.md").is_file()
        prompt = worker_prompt(key, record, data, has_plan, cause, message)
        step = first_step(record, has_plan, cause)
        why = f" (rework: {cause})" if cause else ""
        if dry_run:
            lines.append(f"would start {key} in {found['path']} at {step}{why}")
            continue
        agent = "challenger" if step == "challenge" and challenger else "worker"
        runs.update(path, key, step, "queued", "Dispatched by sidequest crew", at)
        try:
            reused = (challenger if agent == "challenger" else launch)(key, found["path"], prompt) is True
        except RuntimeError as exc:
            runs.update(path, key, step, "failed", f"Could not start the {agent}: {exc}", at)
            raise
        lines.append((f"{key}: the {agent} pane was gone; " if gone else f"{key}: ")
                     + (f"prompt sent to the open {agent} pane at {step}" if reused else f"{agent} started at {step}")
                     + why)
    return lines, skipped


MANAGER_SESSION = "crew-manager.json"
RESUME_PROMPT = "I am back. Read the whole state again and give me a new report."


def last_manager_session(folder):
    """The Claude session id of the last manager chat opened in folder, or None."""
    try:
        session = json.loads((Path(folder) / MANAGER_SESSION).read_text()).get("session_id")
    except (OSError, ValueError, AttributeError):
        return None
    return session if isinstance(session, str) and session else None


def manager_argv(command, prompt, folder, resume=False, new_id=uuid.uuid4, message=None):
    """The manager's argv and the new session id to save (None when nothing new). Claude Code
    continues the saved chat when resume is set; any other agent, or no saved chat, starts new.
    message: the person's words (the dashboard's m), sent instead of the resume prompt or after the prompt."""
    prompt = prompt + (f"\n\nThe person says: {message}" if message else "")
    argv = shlex.split(command)
    if not claude_code(argv):
        return argv + [prompt], None
    last = last_manager_session(folder)
    if resume and last:
        return argv + ["--resume", last, message or RESUME_PROMPT], None
    session = str(new_id())
    return argv + ["--session-id", session, prompt], session


def save_manager_session(folder, session):
    (Path(folder) / MANAGER_SESSION).write_text(json.dumps({"session_id": session}) + "\n")


def manager_prompt(data, sidequest):
    return (f"You are the Sidequest crew manager. Run `{data} skill manage` and follow the instructions it "
            f"prints. Start workers with `{sidequest} crew KEY...`; see every worker with "
            f"`{sidequest} crew --status --json`. Make each ticket's crew finish its whole pipeline; wait for me only "
            f"when a ticket needs me.")
