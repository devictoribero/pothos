#!/usr/bin/env python3
"""Draft a repository's contract from the detection report, by the rules of references/mapping.md a script can apply.

Usage:
  draft.py [REPO_DIR]              print {contract, assumptions, open, gaps} as JSON
  draft.py --rules SECTION [...]   print those sections of references/mapping.md (tracker, ui, run, ...)

contract: every field the report settles; it validates as it is unless `open` has `verify.full`.
assumptions: a choice this script made that a person may want another way.
open: what the report cannot settle, each with the question, a proposal when there is one, and the section of
      mapping.md that has the rule.
gaps: what the readiness report (references/report.md) lists, for the ones a script can tell.
It never invents a command: each one is a declared script, a CI step, or those chained with `&&`.
Exit codes: 0 ok, 64 usage. Standard library only.
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import detect  # noqa: E402

MAPPING = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "references", "mapping.md")
KINDS = {"lint": r"lint|biome", "typecheck": r"types?\b|tsc\b|typecheck|type-check", "test": r"test|jest"}
WRITES = re.compile(r"--write\b|--fix\b|:fix\b")
NOT_A_CHECK = re.compile(r"deploy|publish|release|\bdev\b|start|serve|install|generate|codegen|setup|bootstrap")
PORT = re.compile(r"(?:localhost:|--port[ =]|\s-p[ =]?|\bPORT=)(\d{4,5})\b")
PRODUCTION = re.compile(r"^(prod|production|live)$")
STRYKER = ('npx stryker run --incremental --incrementalFile "$POTHOS_MUTATION_CACHE/stryker-incremental.json" '
           "--reporters json --mutate {files} --concurrency %d")

# What detect.py's `ui` report has a rule for in draft_ui. Any other fact it learns to report is passed on as a question.
UI_FACTS = ("component_folders", "token_files", "icon_packages", "storybook_config", "preview_scripts")


class Draft:
    def __init__(self, report):
        self.report, self.contract = report, {"version": 1}
        self.assumptions, self.open, self.gaps = [], [], []
        self.candidates = report["candidates"]
        self.scripts = report["scripts"]
        self.prefix = detect.runner_prefix(report["package_manager"])

    def set(self, dotted, value):
        node = self.contract
        *parents, last = dotted.split(".")
        for part in parents:
            node = node.setdefault(part, {})
        node[last] = value

    def ask(self, field, question, proposal=None, rules=None):
        self.open.append({"field": field, "question": question, **({"proposal": proposal} if proposal else {}),
                          "rules": rules or field.split(".")[0]})

    def names(self, role):
        return [c["script"] for c in self.candidates.get(role, [])]

    def first(self, role):
        return next((c for c in self.candidates.get(role, []) if not WRITES.search(c["body"])), None)

    def chain(self, scripts):
        return " && ".join(f"{self.prefix} {s}" for s in scripts)


def ci_checks(d):
    """The scripts a pull request must pass, from the workflow that runs the most checks, in its order."""
    skip = set(d.names("e2e"))
    runs = [[s for s in ci["scripts_used_in_order"] if s not in skip and not NOT_A_CHECK.search(s)
             and not WRITES.search(d.scripts[s])] for ci in d.report["ci"]]
    checks = {s for role in ("aggregate", "typecheck", "lint", "test", "component") for s in d.names(role)}
    return max((r for r in runs if checks & set(r)), key=len, default=[])


def draft_full(d):
    """verify.full: the aggregate script, else what CI runs, else the checks that exist."""
    existing = [role for role in KINDS if d.first(role)]
    in_ci = ci_checks(d)
    opaque = []
    for candidate in d.candidates.get("aggregate", []):
        covered = [role for role in existing if re.search(KINDS[role], candidate["body"])]
        if covered and covered == existing and not WRITES.search(candidate["body"]):
            d.set("verify.full", candidate["command"])
            missing = [s for s in in_ci if s != candidate["script"] and s not in candidate["body"]]
            if missing:
                d.gaps.append(f"verify.full (`{candidate['command']}`) does not name what CI also runs: {', '.join(missing)}")
            return
        if not covered:
            opaque.append(candidate)
    scripts = in_ci or [d.first(role)["script"] for role in ("typecheck", "lint", "test") if d.first(role)]
    if scripts:
        d.set("verify.full", d.chain(scripts))
        d.assumptions.append("verify.full chains " + ("the checks CI runs, in its order" if in_ci else
                                                      "the type-check, lint and test scripts, since neither one script nor CI runs them all"))
        for candidate in opaque:
            d.ask("verify.full", f"`{candidate['script']}` runs `{candidate['body']}`. Open it: when it covers lint, types and tests, "
                  "use it instead.", candidate["command"], "verify.full")
    else:
        d.ask("verify.full", "No script or CI step checks this repository"
              + (f", and its package.json does not parse ({d.report['package_json_error']})" if d.report.get("package_json_error") else "")
              + ". A contract without a real verify.full is worse than no contract: ask for the command.",
              opaque[0]["command"] if opaque else None, "verify.full")


def draft_verify(d):
    draft_full(d)
    fast = sorted(d.candidates.get("fast", []), key=lambda c: c["script"] != "check:fast")
    pair = [d.first("typecheck"), d.first("lint")]
    if fast:
        d.set("verify.fast", fast[0]["command"])
    elif all(pair) and not any(re.search(r"\bbuild\b", c["body"]) for c in pair):
        d.set("verify.fast", d.chain([c["script"] for c in pair]))
        d.assumptions.append("verify.fast chains the type-check and the lint, since no script is named for a fast check")
    else:
        d.gaps.append("no verify.fast: a root `check:fast` script would give every session its check after each edit")
    e2e = sorted(d.candidates.get("e2e", []), key=lambda c: bool(re.search(r"\bopen\b|--headed|--ui\b", c["body"])))
    if e2e:
        d.set("verify.e2e", e2e[0]["command"])
    else:
        d.gaps.append("no verify.e2e" + (f": {', '.join(d.report['e2e_tools'])} is configured, but no root script runs it"
                                         if d.report["e2e_tools"] else ""))
    if "stryker" in d.report["mutation_tools"]:
        half = max(1, (os.cpu_count() or 2) // 2)
        d.set("verify.mutation", {"command": STRYKER % half, "report": "$POTHOS_MUTATION_OUT/mutation.json"})
        d.ask("verify.mutation", f"Is --concurrency {half} (half this machine's cores) right when two worktrees run at once? Check too that "
              "the Stryker config writes its JSON report to POTHOS_MUTATION_OUT.", rules="verify.mutation")
    else:
        d.gaps.append("no verify.mutation (optional): no mutation tool is configured")
    if d.report["mutation_temp_ignored"] is False:
        d.gaps.append("the mutation tool's temp folder is not in .gitignore: a crashed run leaves the tree dirty")


def url_of(body):
    port = PORT.search(body)
    return f"http://localhost:{port.group(1)}" if port else None


def app_entry(app):
    entry = {"name": os.path.basename(app["path"]), "path": app["path"]}
    if app["dev_scripts"]:
        dev = app["dev_scripts"][0]
        entry.update(dev=dev["command"], mocked=dev["script"] in detect.ROLES["dev_mocked"])
        if url_of(dev["body"]):
            entry["url"] = url_of(dev["body"])
    return entry


def draft_run(d):
    mocked, plain = d.candidates.get("dev_mocked"), d.candidates.get("dev")
    pick = (mocked or plain or [None])[0]
    if pick:
        d.set("run.dev", pick["command"])
        d.set("run.mocked", bool(mocked))
        if url_of(pick["body"]):
            d.set("run.url", url_of(pick["body"]))
        else:
            d.ask("run.url", f"`{pick['script']}` names no port. Set it only when the docs state one.")
    if not mocked:
        d.gaps.append("run.dev may need a real backend or secrets: no script is named for a mocked one" if pick else "no run.dev")
    steps = [s for ci in d.report["ci"] for s in ci["setup_steps"] if not re.search(r"\$\{\{|^[|>]", s)]
    if steps:
        d.set("run.setup", " && ".join(dict.fromkeys(steps)))
        d.assumptions.append("run.setup is what CI runs before its first check; drop a step that touches a real service")
    elif d.report["package_manager"]:
        d.ask("run.setup", "CI shows no install step. What does a fresh worktree need before the checks can run?")
    backends = [v for v in d.report["environment_variants"] if not PRODUCTION.match(v["name"])]
    if len(backends) > 1:
        d.set("run.environments", [{"name": v["name"], "dev": v["command"]} for v in backends])
        d.ask("run.environments", f"Are {', '.join(v['name'] for v in backends)} backends a person works against, and what `note` should "
              "each carry (who works on it)? Drop the ones that are not.")
    apps = [a for a in d.report["apps"] if a["kind"] != "other" or a["dev_scripts"]]
    if apps:
        d.set("run.apps", [app_entry(a) for a in apps])
        d.assumptions.append("run.apps lists the workspace packages that have a start script or a web or mobile framework")
    kinds = {a["path"]: a["kind"] for a in apps} or {"the app": "unknown"}
    d.ask("run.screenshots", "Which screenshots can evidence take of " + ", ".join(kinds) + "? web, ios-simulator, android-emulator or none. "
          "Always ask; leave it out when nobody answers.",
          ", ".join(f"{path}: {'web' if kind == 'web' else 'ask, it is a mobile app' if kind == 'mobile' else 'none'}" for path, kind in kinds.items())
          if apps else None)


def draft_docs(d):
    for key, found in d.report["docs"].items():
        if found:
            d.set(f"docs.{key}", found[0])
    if not d.report["docs"]["glossary"]:
        d.gaps.append("no docs.glossary: agents have no shared domain language")
    if not d.report["docs"]["decisions"]:
        d.gaps.append("no docs.decisions")


def draft_tracker(d):
    hints = d.report["tracker_hints"]
    remote = hints["git_remote"] or ""
    host = next((kind for kind in ("github", "gitlab") if kind in remote), None)
    if hints["local_dir"]:
        d.set("tracker", {"kind": "local", "path": hints["local_dir"]})
        d.assumptions.append(f"the tracker is local, because `{hints['local_dir']}` exists")
        return
    words = f"The docs mention {' and '.join(hints['words_found'])}; a mention may say it is not used. " if hints["words_found"] else ""
    d.ask("tracker", words + "Where does this repository plan its work? Read AGENTS.md or CLAUDE.md first, and docs/agents/ when "
          "it exists.",
          {"kind": host} if host and not hints["words_found"] else {"kind": "local", "path": ".scratch"})


def draft_ui(d):
    ui = d.report["ui"]
    folders = [f["path"] for f in ui["component_folders"] if not f["feature_scoped"]]
    if not any((ui["component_folders"], ui["token_files"], ui["icon_packages"], ui["preview_scripts"])):
        return
    in_apps = [a["path"] for a in d.report["apps"]]
    icons = ui["icon_packages"]
    if d.report["monorepo"]:
        d.ask("ui", "In a monorepo each app takes its own `ui` inside `run.apps`, from the candidates under its path; the top level is for "
              "UI the apps share.", {"components": folders, "tokens": ui["token_files"], "icons": [i["package"] for i in icons], "apps": in_apps})
        return
    nested = [f for f in folders if any(o != f and (o.startswith(f + "/") or f.startswith(o + "/")) for o in folders)]
    if folders:
        d.set("ui.components", [f for f in folders if not any(o.startswith(f + "/") for o in folders)])
        if nested:
            d.ask("ui.components", "One folder holds another. Which would a reader search first? The draft keeps the inner ones.", nested)
    if icons and (len(icons) == 1 or icons[0]["imports"] >= 3 * max(1, icons[1]["imports"])):
        d.set("ui.icons", icons[0]["package"])
    elif icons:
        d.ask("ui.icons", "Two icon packages are in real use. Which one does new code take?", {i["package"]: i["imports"] for i in icons})
    if ui["token_files"]:
        d.ask("ui.tokens", "Open each file and keep the ones that define the shared scale.", ui["token_files"])
    if ui["preview_scripts"]:
        preview = ui["preview_scripts"][0]
        d.set("ui.preview", {"command": preview["command"], **({"url": preview["url"]} if preview["url"] else {})})
    elif ui["storybook_config"]:
        d.gaps.append("Storybook is configured, but no script starts it")
    for name, found in ui.items():
        if name not in UI_FACTS and found:
            d.ask(f"ui.{name}", "Candidates found on disk. Which ones hold?", found)
    if not folders:
        d.gaps.append("a repository with UI but no shared components folder: agents may build a second button")


def draft_pr(d):
    if d.report["default_branch"]:
        d.set("pr.base", d.report["default_branch"])
    else:
        d.ask("pr.base", "The clone does not know the remote's default branch. Which branch do pull requests target?", "main")
    if d.report["pr_template"]:
        d.set("pr.template", d.report["pr_template"])
    else:
        d.gaps.append("no pull request template")


def draft(root):
    d = Draft(detect.detect(root))
    for step in (draft_verify, draft_run, draft_docs, draft_tracker, draft_ui, draft_pr):
        step(d)
    if d.report.get("capture_scripts"):
        d.ask("run.capture", "Open the script: does it render one screen and print image paths?", d.report["capture_scripts"])
    if d.scripts:
        d.gaps.append("no `deps` section (optional): dependency updates have no owner"
                      + (f"; {' and '.join(d.report['dependency_bots'])} already opens some" if d.report["dependency_bots"] else ""))
    return {"existing_contract": d.report["existing_contract"], "contract": d.contract, "assumptions": d.assumptions, "open": d.open,
            "gaps": d.gaps}


def rules(names):
    with open(MAPPING, encoding="utf-8") as fh:
        sections = re.split(r"^(?=## )", fh.read(), flags=re.M)[1:]
    wanted = [s for s in sections if any(re.match(rf"## {re.escape(n)}\b", s) for n in names)]
    print("".join(wanted).rstrip() if wanted else "sections: " + ", ".join(s.splitlines()[0][3:] for s in sections))
    return 0 if wanted else 64


def main(argv):
    if argv[:1] == ["--rules"]:
        return rules(argv[1:])
    target = argv[0] if argv else "."
    if len(argv) > 1 or not os.path.isdir(target):
        print(__doc__.strip(), file=sys.stderr)
        return 64
    print(json.dumps(draft(target), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
