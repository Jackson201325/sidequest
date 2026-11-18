"""Local branch state per worktree: unpushed and uncommitted work, distance from the base, QA evidence.

Local git only, no remote calls. "behind main" and the merge-conflict check use the last fetched base ref
(workspace.base_ref).
"""

from datetime import datetime, timezone
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sidequest import config, qa  # noqa: E402


def _git(path, *args):
    p = subprocess.run(["git", *args], cwd=path, capture_output=True, text=True, timeout=20)
    return p.returncode, p.stdout


def _count(path, spec):
    code, out = _git(path, "rev-list", "--count", spec)
    return int(out.strip()) if code == 0 and out.strip().isdigit() else None


def merge_conflict(path, base):
    """True when HEAD does not merge cleanly into base, False when it does, None when Git cannot tell.
    merge-tree writes the merged trees; they go to a temporary object folder, so the repository is unchanged."""
    code, objects = _git(path, "rev-parse", "--path-format=absolute", "--git-path", "objects")
    if code != 0:
        return None
    with tempfile.TemporaryDirectory() as scratch:
        env = dict(os.environ, GIT_OBJECT_DIRECTORY=scratch, GIT_ALTERNATE_OBJECT_DIRECTORIES=objects.strip())
        p = subprocess.run(["git", "merge-tree", "--write-tree", "HEAD", base], cwd=path, env=env,
                           capture_output=True, text=True, timeout=20)
    return {0: False, 1: True}.get(p.returncode)


def fetched_at(path):
    """When the repository last fetched (FETCH_HEAD's time), or None."""
    code, out = _git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    try:
        stamp = (Path(out.strip()) / "FETCH_HEAD").stat().st_mtime if code == 0 else None
    except OSError:
        return None
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat() if stamp else None


def branch_state(path, key, base=None):
    base = base or config.base_ref()
    if not Path(path).is_dir():
        return {"error": "worktree folder not found"}
    try:
        code, dirty = _git(path, "status", "--porcelain", "--untracked-files=all")
        if code != 0:
            return {"error": "not a git worktree"}
        upstream = _git(path, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")[0] == 0
        unpushed = _count(path, "@{upstream}..HEAD" if upstream else base + "..HEAD")
        behind = _count(path, "HEAD.." + base)
        _, changed = _git(path, "diff", "--name-only", base + "...HEAD")
        dirty_paths = [line[3:].split(" -> ")[-1] for line in dirty.splitlines() if len(line) > 3]
        ui = qa.ui_files(set(changed.split()) | set(dirty_paths))
        evidence = qa.status(key, ui, cwd=path)
        conflict = merge_conflict(path, base)
    except (OSError, subprocess.SubprocessError):
        return {"error": "git failed"}
    return {"uncommitted": len(dirty_paths), "unpushed": unpushed, "upstream": upstream, "behind": behind,
            "ui_files": ui, "qa": evidence["status"], "qa_reason": evidence.get("reason", ""),
            "conflict": conflict, "base": base, "fetched_at": fetched_at(path)}


def diff_lines(path, base=None, limit=4000):
    """The worktree's whole change since its merge-base with base, committed and uncommitted, then the
    untracked files: read-only (GIT_OPTIONAL_LOCKS=0 keeps git diff from refreshing the index)."""
    base = base or config.base_ref()
    if not Path(path).is_dir():
        return ["No diff: the worktree folder was not found"]
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")

    def git(*args):
        done = subprocess.run(["git", *args], cwd=path, capture_output=True, text=True, timeout=30, env=env)
        return done.returncode, done.stdout

    try:
        code, merge_base = git("merge-base", "HEAD", base)
        since = merge_base.strip() if code == 0 and merge_base.strip() else base
        _, stat = git("diff", "--no-color", "--no-ext-diff", "--stat", since)
        _, untracked = git("ls-files", "--others", "--exclude-standard")
        _, patch = git("diff", "--no-color", "--no-ext-diff", since)
    except (OSError, subprocess.SubprocessError):
        return ["No diff: git failed"]
    lines = [f"Changes since {base} (merge-base {since[:8]}), committed and uncommitted"] + stat.splitlines()
    if untracked.strip():
        lines += ["", "Untracked:"] + ["  " + name for name in untracked.splitlines()]
    lines += [""] + patch.splitlines()
    return lines[:limit] + [f"… cut at {limit} lines; run git diff {since[:8]} in the worktree for the rest"] \
        if len(lines) > limit else lines


def collect(worktrees):
    """{key: state} for {key: path}. Runs in a background thread."""
    return {key: branch_state(path, key) for key, path in worktrees.items() if path}


def summary(state):
    if not state or state.get("error"):
        return "Local state unavailable"
    parts = []
    if state.get("unpushed"):
        n = state["unpushed"]
        parts.append(f"{n} commit{'s' if n != 1 else ''} " + ("unpushed" if state.get("upstream") else "not pushed"))
    if state.get("uncommitted"):
        parts.append(f"{state['uncommitted']} uncommitted")
    if state.get("behind"):
        parts.append(f"{state['behind']} behind main")
    if state.get("qa") in ("missing", "stale", "current"):
        parts.append(f"QA shots {state['qa']}")
    if not parts:
        return "Local clean · up to date with main"
    return "Local " + " · ".join(parts)


def qa_hint(ticket, state):
    """A next step for my own tickets whose UI changes lack current QA screenshots."""
    if not state or ticket.lane != "Needs me" or state.get("qa") not in ("missing", "stale"):
        return ""
    return f"QA shots {state['qa']}: Space s → QA locally"
