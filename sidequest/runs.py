"""Per-ticket crew worker state: <tickets folder>/KEY/run.json.

Written only through `sidequest-data run` (by the worker, and by its Claude Code hooks);
`sidequest crew --status`, the manager and the dashboard read it.

    {"key": "APP-1", "step": "implement", "state": "waiting", "note": "Q2: Which copy?",
     "updated": "2026-11-11T10:05:00+00:00", "history": [{"at", "step", "state", "note"}, ...]}
"""
from datetime import datetime
import json
import os
import re
import tempfile

STEPS = ("start", "implement", "qa-local", "ship-check", "challenge", "qa-review")
# A teammate's PR review keeps its own steps in its own file, so it never enters the ticket's pipeline.
REVIEW_STEPS = ("read", "test-local", "review-app", "report")
REVIEW_FILE = "review-run.json"
STATES = ("queued", "working", "waiting", "ready", "failed", "idle")
LABELS = {"queued": "queued", "working": "working", "waiting": "waiting on you",
          "ready": "ready for you", "failed": "failed", "idle": "idle"}
# Attention order: the person's turn first.
ORDER = {"waiting": 0, "failed": 1, "ready": 2, "idle": 3, "working": 4, "queued": 5}
HISTORY = 50
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
ACTIVE = ("working", "queued", "waiting")
HOOK_NOTES = {"stop": "The worker ended its turn and waits for you",
              "notify": "The worker asks for permission or input",
              "app": "Waiting for the shared app"}
NOTE_LIMIT = 200
QUESTION = re.compile(r"[^.!?]*\?(?=[\s)\"'*_]|$)")
# Punctuation in inline code is swapped for private characters, so it never reads as a question or as markup.
CODE_MARKS = {ord(mark): 0xE000 + ord(mark) for mark in ".!?*_#>-"}
CODE_BACK = {private: mark for mark, private in CODE_MARKS.items()}


def clean(text):
    return " ".join(str(text or "").split())


def steps_for(path):
    return REVIEW_STEPS if path.name == REVIEW_FILE else STEPS


def read(path):
    """The record, or None when there is none. A damaged file raises ValueError."""
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    if not isinstance(data, dict) or data.get("state") not in STATES or data.get("step") not in steps_for(path):
        raise ValueError("Damaged run record " + str(path))
    return data


def _write(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".run-", suffix=".json")
    with os.fdopen(handle, "w") as stream:
        json.dump(record, stream, indent=2)
        stream.write("\n")
    os.replace(temporary, path)


def finished_step(record, step, state, steps=STEPS):
    """The step this update finishes: the same step set ready, or the earlier step the worker moves on from."""
    if state == "ready":
        return step
    earlier = record.get("step")
    if earlier in steps and steps.index(step) > steps.index(earlier) and record.get("state") != "failed":
        return earlier
    return None


def update(path, key, step, state, note, at, version=None, change=None):
    """version fingerprints the worktree's code; with it, a finished step is counted under "finished".
    change fingerprints only the ticket's own diff from its base, so a base update leaves it equal."""
    steps = steps_for(path)
    if step not in steps:
        raise ValueError("Unknown step " + repr(step) + "; known: " + ", ".join(steps))
    if state not in STATES:
        raise ValueError("Unknown state " + repr(state) + "; known: " + ", ".join(STATES))
    record = read(path) or {"key": key.upper(), "history": []}
    done = finished_step(record, step, state, steps) if version else None
    if done:
        finished = record.setdefault("finished", {})
        finished[done] = {"count": finished.get(done, {}).get("count", 0) + 1, "version": version, "at": at}
        if change:
            finished[done]["change"] = change
    entry = {"at": at, "step": step, "state": state, "note": clean(note)}
    record.update(key=key.upper(), step=step, state=state, note=entry["note"], updated=at)
    record["history"] = (record.get("history") or [])[-(HISTORY - 1):] + [entry]
    _write(path, record)
    return record


def archive(path):
    """Move the record aside to run.archived.json (replacing an older archive) so no list shows it.
    Returns the archive path, or None when there is no record."""
    if read(path) is None:
        return None
    target = path.with_name(path.stem + ".archived.json")
    os.replace(path, target)
    return target


def _plain(text):
    return clean(re.sub(r"[*_]{2}|^[#>\-*\s]+", "", text)).translate(CODE_BACK)[:NOTE_LIMIT]


def ended_turn(message):
    """(state, note) for a turn that ended with this last assistant message. A question in its last three
    paragraphs (outside code and quotes) waits for the person with that question; anything else is a status
    report: idle, with its first line. No text: (waiting, the hook's note), as nothing tells them apart."""
    text = re.sub(r"```.*?(```|$)", "", str(message or ""), flags=re.S)
    text = re.sub(r"`([^`\n]*)`", lambda code: code[1].translate(CODE_MARKS), text)
    blocks = [b for b in re.split(r"\n\s*\n", text) if b.strip() and not b.lstrip().startswith(">")]
    if not blocks:
        return "waiting", HOOK_NOTES["stop"]
    asked = QUESTION.findall(" ".join(" ".join(blocks[-3:]).split()))
    if asked:
        return "waiting", _plain(asked[-1])
    lines = [line for block in blocks for line in block.splitlines() if line.strip()]
    return "idle", _plain(next((line for line in lines if not line.lstrip().startswith("#")), lines[0]))


def hook(path, event, at, message=None, app_wait=False):
    """Apply a Claude Code hook event. A turn that ends while working asks the person something (waiting)
    or only reports (idle); message is the hook input's last_assistant_message. app_wait: its `sqapp --wait`
    still runs, so a turn that only reports keeps working. A state the worker
    reported itself (ready, failed, waiting) is kept. A tool that runs after a permission request means the
    person allowed it, so the worker works again. No record: no change."""
    record = read(path)
    if not record:
        return None
    state = record["state"]
    app_note = state == "working" and record.get("note") == HOOK_NOTES["app"]
    if app_note and event in ("prompt", "tool"):
        return update(path, record["key"], record["step"], "working", "", at)
    if event == "prompt" and state != "working":
        return update(path, record["key"], record["step"], "working", "", at)
    if event == "tool" and state == "waiting" and record.get("note") == HOOK_NOTES["notify"]:
        return update(path, record["key"], record["step"], "working", "", at)
    if event == "stop" and state in ("working", "queued"):
        state, note = ended_turn(message)
        if state == "idle" and app_wait:
            state, note = "working", HOOK_NOTES["app"]
        return update(path, record["key"], record["step"], state, note, at)
    if event == "notify" and state in ("working", "queued") and not app_note:
        return update(path, record["key"], record["step"], "waiting", HOOK_NOTES[event], at)
    return record


def glyph(state, frame):
    """Animation frame for a state: working spins, waiting blinks, queued and finished stay still."""
    if state == "working":
        return SPINNER[frame % len(SPINNER)]
    if state == "waiting":
        return "●" if frame // 4 % 2 == 0 else "○"
    return {"queued": "◌", "ready": "✓", "failed": "✗", "idle": "◇"}[state]


def track(step, state, frame, steps=STEPS):
    """'✓ start  ✓ implement  ⠹ qa-local  · ship-check  · qa-review'"""
    current = steps.index(step)
    return "  ".join(("✓" if i < current else glyph(state, frame) if i == current else "·") + " " + name
                     for i, name in enumerate(steps))


def age(updated, clock):
    try:
        seconds = (clock - datetime.fromisoformat(updated)).total_seconds()
    except (TypeError, ValueError):
        return "?"
    minutes = max(0, int(seconds // 60))
    if minutes < 1:
        return "now"
    if minutes < 60:
        return f"{minutes}m"
    if minutes < 48 * 60:
        return f"{minutes // 60}h"
    return f"{minutes // 1440}d"


def summary(record, clock):
    """'implement · waiting on you · 12m · Q1: Copy?'"""
    parts = [record["step"], LABELS[record["state"]], age(record.get("updated"), clock)]
    return " · ".join(parts + ([record["note"]] if record.get("note") else []))


def finished_counts(record):
    """'implement ×1, ship-check ×5' in step order, or '' before any step finished."""
    finished = record.get("finished") or {}
    return ", ".join(f"{step} ×{finished[step]['count']}" for step in STEPS if step in finished)


def ran(record, step, version, change=None):
    """(already finished on this code, message) for `sidequest-data run KEY ran STEP`. qa-review also
    counts as finished when only the base branch moved: the ticket's own change is the same."""
    done = (record or {}).get("finished", {}).get(step)
    if not done:
        return False, f"{step} has not finished yet; run it"
    times = f"{done['count']} time{'s' if done['count'] != 1 else ''}"
    if version and done.get("version") == version:
        return True, f"{step} already finished {times}, last on this same code ({done['at']}); skip it"
    if step == "qa-review" and change and done.get("change") == change:
        return True, (f"{step} already finished {times} ({done['at']}); since then only the base branch "
                      "changed, not this ticket's own change; skip it")
    return False, f"{step} finished {times}, but the code changed since {done['at']}; run it again"


def after_ship(record):
    """With an open PR the person has shipped: every step before qa-review is done. A failed step
    stays where it failed, so the PR does not hide the failure. A ready step whose own change equals the
    last qa-review's (only the base branch moved since) shows qa-review as done."""
    if not record or record["state"] == "failed" or STEPS.index(record["step"]) >= STEPS.index("qa-review"):
        return record
    finished = record.get("finished") or {}
    qa, last = finished.get("qa-review") or {}, finished.get(record["step"]) or {}
    if record["state"] == "ready" and qa.get("change") and last.get("change") == qa["change"]:
        return dict(record, step="qa-review", state="ready",
                    note="qa-review already done; only the base branch changed since")
    state = record["state"] if record["state"] in ("working", "queued") else "waiting"
    return dict(record, step="qa-review", state=state)


def all_records(folder):
    """Every ticket's record, the person's turn first, then the oldest update first."""
    found = []
    for path in sorted(folder.glob("*/run.json")) if folder.is_dir() else []:
        try:
            record = read(path)
        except (OSError, ValueError):
            continue
        if record:
            found.append(record)
    return sorted(found, key=lambda r: (ORDER[r["state"]], r.get("updated") or ""))


def table(records, clock, statuses=None):
    if not records:
        return ["No crew workers yet. Start one with: sidequest crew APP-123"]
    width = max(len(r["key"]) for r in records)
    statuses = statuses or {}
    return [f"{r['key']:<{width}}  {r['step']}  {LABELS[r['state']]}  {age(r.get('updated'), clock)}"
            + (f"  [Jira: {statuses[r['key']]}]" if statuses.get(r["key"]) else "")
            + (f"  {r['note']}" if r.get("note") else "") for r in records]
