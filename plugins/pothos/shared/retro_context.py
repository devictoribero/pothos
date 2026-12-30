#!/usr/bin/env python3
"""SessionStart adapter: tell every session where this repository's retro findings go, how many are open and
which of them keeps coming back.

A retro finding is written when friction shows up, not when a skill asks, so every session in a git repository
needs the folder, with or without a contract. `retro` itself stays as upstream wrote it. This is a hook of its
own, not a section of session_context.py: Claude Code moves a hook's additionalContext to a file above about
10,000 characters, and the contract's context already sits near that limit.

Usage: retro_context.py [DIR]   (DIR defaults to the cwd in the hook's stdin event, then the process cwd)
Prints a SessionStart hook JSON object, or nothing outside a git repository or on any error.
"""
import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import contract  # noqa: E402
from session_context import hook_cwd  # noqa: E402

FORMAT = os.path.join(HERE, "retro-findings.md")


SEVERITIES = ("low", "medium", "high")
OCCURRENCES = re.compile(r"^## Occurrences[ \t]*\n(.*?)(?=^## |\Z)", re.M | re.S)


def read_finding(path):
    """A finding's frontmatter fields, plus its `slug`, `title` and how many `occurrences` it lists."""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    head, body = re.match(r"(?:---[ \t]*\n(.*?)^---[ \t]*\n)?(.*)", text, re.M | re.S).groups()
    pairs = (line.partition(":") for line in (head or "").splitlines())
    fields = {key.strip(): value.split("#")[0].strip() for key, _, value in pairs}
    title = re.search(r"^# (.+)$", body, re.M)
    section = OCCURRENCES.search(body)
    return {**fields, "slug": os.path.basename(path).removesuffix(".md"), "title": title.group(1).strip() if title else "",
            "occurrences": len(re.findall(r"^- ", section.group(1), re.M)) if section else 0}


def recurring_line(findings):
    """The open finding seen most often, once it came back at least once: the one to fix next. Ties go to the severest."""
    severity = lambda f: SEVERITIES.index(f["severity"]) if f.get("severity") in SEVERITIES else -1
    top = max(findings, key=lambda f: (f["occurrences"], severity(f)), default=None)
    if not top or top["occurrences"] < 2:
        return ""
    return (f" Seen most, {top['occurrences']} times: `{top['slug']}.md`, \"{top['title']}\". When this session meets it again or "
            "works where its fix lands, tell the user and offer to fix it.")


def build(start):
    if not contract.git(["rev-parse", "--git-dir"], start):
        return None
    home = os.path.join(contract.pothos_home(), "retros")
    folder = os.path.join(home, contract.key_for(start, "retros"))
    found = [read_finding(path) for path in sorted(glob.glob(os.path.join(folder, "*.md")))]
    pending = [f for f in found if f.get("status") == "open"]
    return ("## Retro findings\n\n"
            "A change to the agent's environment worth making later (from `/pothos:retro`, or friction in this session) "
            f"is a retro finding: one file per finding, under `{folder}` when the fix lands in this repository, under the "
            f"same `<host>/<owner>/<repo>` key in `{home}` when it lands in another. Before writing one, look for a file on "
            f"the same finding and add an occurrence to it instead. Format and statuses: `{FORMAT}`. "
            f"Open findings for this repository: {len(pending)}." + recurring_line(pending))


def main(argv):
    start = argv[0] if argv else (hook_cwd() or os.getcwd())
    try:
        text = build(start)
    except Exception:  # the hook must never break a session, and this context is optional
        return 0
    if text:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
