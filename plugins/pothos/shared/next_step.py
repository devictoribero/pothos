#!/usr/bin/env python3
"""Where the current branch is in the Pothos cycle, and the one command that comes next.

Usage:
  next_step.py [DIR]   print one line for a person or an agent, or `nothing in progress`
  next_step.py --hook  SessionStart hook: the same line as context, or nothing

A new, resumed or compacted session starts without knowing what an earlier one left half done. Everything here is
read from disk: git, the receipts verify keeps and the folder evidence keeps. Nothing asks the network, so what only
GitHub knows (whether the pull request is open, its checks, its threads) stays with `tend`.
Silent on the base branch, without a contract, under `workflow: repo`, and on a branch with nothing on it yet.
Exit code 0. Standard library only.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import contract  # noqa: E402
import paths  # noqa: E402
import ui_check  # noqa: E402
from session_context import hook_cwd  # noqa: E402

VERIFY = os.path.join(os.path.dirname(HERE), "skills", "verify", "scripts", "verify.py")


def read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def uncommitted(root, data):
    """Changed and new files, without the local tracker: tickets change while code is written."""
    tracker = data.get("tracker") or {}
    ignored = (tracker.get("path") or ".scratch").rstrip("/") if tracker.get("kind", "none") in ("none", "local") else None
    out = contract.git(["-c", "core.quotepath=off", "status", "--porcelain", "--untracked-files=normal"], root) or ""
    found = [line.strip().split(" ", 1)[1].strip().rstrip("/") for line in out.splitlines() if line.strip()]
    return [p for p in found if not (ignored and (p == ignored or p.startswith(ignored + "/")))]


def running(folder):
    """The level of the verify run still going for this commit, or None."""
    marker = read_json(os.path.join(folder, "run.json"))
    try:
        os.kill(marker["pid"], 0)
    except (KeyError, TypeError, ProcessLookupError):
        return None
    except PermissionError:
        pass
    return marker.get("level")


def gate(folder, data):
    """What the merge gate lacks on this commit: (what happened, whether a check failed), or None when it passed."""
    environments = (data.get("run") or {}).get("environments") or []
    e2e = (data.get("verify") or {}).get("e2e") or any(e.get("e2e") for e in environments)
    for level in ["full"] + (["e2e"] if e2e else []):
        receipt = read_json(os.path.join(folder, f"{level}.json"))
        if not receipt:
            return f"no {level} receipt", False
        if receipt.get("status") != "passed":
            return f"{level} {receipt.get('status')}", True
        if receipt.get("dirty"):
            return f"{level} ran on uncommitted changes", False
    return None


def shows_ui(data, changed):
    """Whether the change touches a component or a screen the contract names, tests aside."""
    scopes = [data] + ((data.get("run") or {}).get("apps") or [])
    patterns = [p for scope in scopes for key in ("components", "screens") for p in (scope.get("ui") or {}).get(key) or []]
    return any(paths.matches_any(path, patterns) and not paths.is_test_file(path) for path in changed)


def next_step(start):
    """(where the branch is, what comes next), or None when there is nothing to pick up."""
    root = contract.repo_root(start)
    path = contract.locate(start)
    data = contract.load(path) if path else {}
    if not (data.get("verify") or {}).get("full") or data.get("workflow") == "repo":
        return None
    branch = contract.git(["symbolic-ref", "--short", "-q", "HEAD"], root)
    head = contract.git(["rev-parse", "-q", "--verify", "HEAD"], root)
    if not branch or not head or branch == ((data.get("pr") or {}).get("base") or "main"):
        return None
    base = ui_check.base_ref(root, data, None)
    commits = int(contract.git(["rev-list", "--count", f"{base}..HEAD"], root) or 0) if base else 0
    files = uncommitted(root, data)
    at = f"`{branch}` has {commits} commit{'' if commits == 1 else 's'} of its own"
    if files:
        some = ", ".join(f"`{f}`" for f in files[:3]) + (f" and {len(files) - 3} more" if len(files) > 3 else "")
        return f"{at} and uncommitted changes in {some}", "finish or drop them, run the fast check and commit"
    if not commits:
        return None
    folder = paths.receipt_dir(root, head)
    level = running(folder)
    if level:
        return f"{at}; a `{level}` verify run is still going", f"`python3 \"{VERIFY}\" wait`"
    missing = gate(folder, data)
    if missing:
        what, failed = missing
        return f"{at}; {what} on `{head[:12]}`", ("fix the failure `verify.py show` records, commit and run " if failed else "") + "`/pothos:verify`"
    at += f"; `{head[:12]}` is verified"
    changed = (contract.git(["-c", "core.quotepath=off", "diff", "--name-only", base, "HEAD"], root) or "").splitlines()
    if shows_ui(data, changed) and not os.path.isfile(os.path.join(paths.evidence_dir(root), "evidence.md")):
        return f"{at}; it changes UI and has no evidence", "`/pothos:evidence`"
    remote = contract.git(["rev-parse", "-q", "--verify", f"refs/remotes/origin/{branch}"], root)
    if remote != head:
        return f"{at} and {'has commits to push' if remote else 'was never pushed'}", "`/pothos:pr`, which asks before it publishes"
    return f"{at} and pushed", "`/pothos:tend` when its pull request is open, `/pothos:pr` when there is none"


def main(argv):
    hook = argv[:1] == ["--hook"]
    try:
        found = next_step((hook_cwd() if hook else next(iter(argv), None)) or os.getcwd())
    except Exception as exc:  # the hook must never break a session, and this line is optional
        if not hook:
            print(f"could not tell: {type(exc).__name__}: {exc}")
        return 0
    if not hook:
        print("{}. Next: {}.".format(*found) if found else "nothing in progress")
    elif found:
        text = ("## Where this branch is\n\n{}. Next in the cycle: {}. This is a fact about the branch, not a request: do what the user "
                "asks, and offer this step when they ask what is next or to continue. `python3 \"{}\"` prints it again.")
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                                 "additionalContext": text.format(*found, os.path.abspath(__file__))}}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
