#!/usr/bin/env python3
"""The frontier of a local tracker: which tickets can start now, and what holds back the rest.

Usage: tickets.py [FOLDER]   FOLDER is a feature's folder or the whole tracker's; without it, the tracker folder of the
                             contract (`.scratch` when it names none) in the main checkout.

A ticket is a markdown file in an `issues/` folder, `<NN>-<slug>.md`, with a `Status:` and a `Blocked by:` line above
its first `## ` section, as issue-tracker-local.md describes. Each one is
  ready     open, unclaimed, and every ticket that blocks it is resolved
  blocked   open, with the blockers that are not resolved yet
  claimed   someone is on it
  person    its status is a triage role that waits for a person (needs-info, ready-for-human, needs-replan, wontfix)
  resolved  done
It also reports what no order can solve: a blocker that does not exist and tickets that block each other.

Exit codes: 0 ok, 1 the graph has a problem (printed last), 3 no tickets there, 64 usage. Standard library only.
"""
import glob
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import contract  # noqa: E402
from session_context import main_checkout  # noqa: E402

STATES = ("ready", "claimed", "blocked", "person", "resolved")
DONE = ("resolved", "done", "closed")
OPEN = ("", "open", "ready-for-agent")
FIELD = re.compile(r"^[-*\s]*(status|blocked by)\s*:[*\s]*(.*?)[*\s]*$", re.I)  # `Status: x` and `**Status:** x`
NUMBER = re.compile(r"(?<![\w-])#?(\d{1,4})(?![\w])")
NOTHING = re.compile(r"^((none|nothing|n/a)\b.*|-?)$", re.I)


def read_ticket(path):
    """Number, slug, title, status and the text of the `Blocked by:` line of one ticket."""
    name = os.path.basename(path).removesuffix(".md")
    number, _, slug = name.partition("-")
    ticket = {"path": path, "number": number, "slug": slug or name, "title": slug or name, "status": "", "blockers": ""}
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if line.startswith("## "):
                break
            field = FIELD.match(line)
            if field:
                key = "status" if field.group(1).lower() == "status" else "blockers"
                ticket[key] = field.group(2).strip("`")
            elif line.startswith("# "):
                ticket["title"] = re.sub(r"^#\s+(\d+\s*[:.-]\s*)?", "", line).strip()
    ticket["status"] = ticket["status"].split("#")[0].strip().lower()
    return ticket


def blockers(ticket, tickets):
    """(the tickets that block this one, the references that name none). By number, else by title or slug."""
    text = ticket["blockers"]
    if NOTHING.match(text):
        return [], []
    by_number = {int(t["number"]): t for t in tickets if t["number"].isdigit()}
    numbers = [int(n) for n in NUMBER.findall(text)]
    if numbers:
        return [by_number[n] for n in numbers if n in by_number], [f"{n:02d}" for n in numbers if n not in by_number]
    named = [t for t in tickets if t is not ticket and (t["title"].lower() in text.lower() or t["slug"] in text)]
    return named, [text] if text and not named else []


def state(ticket, waits_for, missing, ready_role):
    if ticket["status"] in DONE:
        return "resolved"
    if ticket["status"].startswith("claimed"):
        return "claimed"
    if ticket["status"] not in (*OPEN, ready_role):
        return "person"
    return "blocked" if waits_for or missing else "ready"


def cycles(graph):
    """Each group of tickets that block each other, once, in order."""
    found = []
    for first in graph:
        trail, stack = {first: None}, [first]
        while stack:
            node = stack.pop()
            for other in graph.get(node, ()):
                if other == first:
                    loop = [node]
                    while trail[loop[-1]] is not None:
                        loop.append(trail[loop[-1]])
                    if sorted(loop) not in [sorted(l) for l in found]:
                        found.append(loop[::-1])
                elif other not in trail:
                    trail[other] = node
                    stack.append(other)
    return found


def feature_report(tickets, ready_role):
    """(lines, problems) of one feature's tickets."""
    rows, problems, graph = {s: [] for s in STATES}, [], {}
    for ticket in tickets:
        blocking, missing = blockers(ticket, tickets)
        waits_for = [t for t in blocking if t["status"] not in DONE]
        kind = state(ticket, waits_for, missing, ready_role)
        note = {"person": f"  ({ticket['status']})", "blocked": "  waits for " + ", ".join(
            [t["number"] for t in waits_for] + missing)}.get(kind, "")
        rows[kind].append(f"  {kind:<9} {ticket['number']} {ticket['title']}{note}"
                          + (f"\n            {ticket['path']}" if kind == "ready" else ""))
        if kind != "resolved":
            graph[ticket["number"]] = [t["number"] for t in waits_for]
            problems += [f"{ticket['number']} is blocked by {name}, which is no ticket here" for name in missing]
    problems += ["tickets block each other: " + " -> ".join([*loop, loop[0]]) for loop in cycles(graph)]
    return [row for kind in STATES for row in rows[kind]], problems


def issue_folders(folder):
    folder = os.path.abspath(folder)
    if os.path.basename(folder) == "issues":
        return [folder]
    own = os.path.join(folder, "issues")
    return [own] if os.path.isdir(own) else sorted(glob.glob(os.path.join(folder, "*", "issues")))


def main(argv):
    if len(argv) > 1 or argv[:1] in (["-h"], ["--help"]):
        print(__doc__.strip(), file=sys.stderr)
        return 64
    path = contract.locate(os.getcwd())
    tracker = (contract.load(path).get("tracker") or {}) if path else {}
    folder = argv[0] if argv else os.path.join(main_checkout(os.getcwd()), tracker.get("path") or ".scratch")
    ready_role = str((tracker.get("labels") or {}).get("ready-for-agent", "ready-for-agent")).lower()
    problems, seen = [], False
    for issues in issue_folders(folder):
        tickets = [read_ticket(p) for p in sorted(glob.glob(os.path.join(issues, "*.md")))]
        if not tickets:
            continue
        seen = True
        name = os.path.basename(os.path.dirname(issues))
        lines, found = feature_report(tickets, ready_role)
        print("\n".join([f"{name}:", *lines]))
        problems += [f"{name}: {problem}" for problem in found]
    if not seen:
        print(f"no tickets under {folder}", file=sys.stderr)
        return 3
    for problem in problems:
        print(f"problem: {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
