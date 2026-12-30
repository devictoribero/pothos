#!/usr/bin/env python3
"""Pick the repository's fast check, the command a session runs after every coherent edit, and run it.

The command lives in the repository; this script finds it, in this order:
  1. a `check:fast` script in the root package.json (run with the repository's package manager);
  2. the contract's `verify.fast`;
  3. a fallback per package: its lint on the changed files, its unit tests (`--findRelatedTests` when the
     runner is jest) and its type-check, all three even after one fails.
A command the repository's CLAUDE.md names wins over all of these; the session reads CLAUDE.md itself.

Usage:
  fast_check.py [DIR]       print the pick as JSON; the SessionStart hook turns it into context
  fast_check.py run [DIR]   run the pick. The fallback runs for each package that holds a changed code file: changed
                            since the last commit or, on a clean tree, since the base branch. One line per step that
                            passed, the end of the output of each that failed.

Exit codes of run: 0 green (or no code file changed), 1 red, 3 the repository has nothing to run.
Standard library only.
"""
import json
import os
import shlex
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import contract  # noqa: E402
import ui_check  # noqa: E402

LOCKFILES = [("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lock", "bun"), ("bun.lockb", "bun"),
             ("package-lock.json", "npm")]
RUNNER = {"npm": "npm run", "pnpm": "pnpm run", "yarn": "yarn", "bun": "bun run"}
FAST_SCRIPT = "check:fast"
LINT = ("lint", "lint:check", "eslint")
UNIT = ("test:unit", "test")
TYPECHECK = ("type-check", "typecheck", "types:check", "check-types", "tsc")
CODE = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts", ".vue", ".svelte")
TAIL_LINES = 60


def read_json(path):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def package_manager(root, pkg):
    for lock, name in LOCKFILES:
        if os.path.exists(os.path.join(root, lock)):
            return name
    declared = (pkg or {}).get("packageManager")
    if isinstance(declared, str) and declared:
        return declared.split("@")[0]
    return "pnpm" if os.path.exists(os.path.join(root, "pnpm-workspace.yaml")) else "npm"


def workspace_globs(root, pkg):
    globs = []
    try:
        with open(os.path.join(root, "pnpm-workspace.yaml"), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        lines = []
    in_packages = False
    for line in lines:
        if line.rstrip() == "packages:":
            in_packages = True
        elif in_packages and line.lstrip().startswith("- "):
            globs.append(line.lstrip()[2:].strip().strip("'\""))
        elif in_packages and line.strip() and not line.startswith(" "):
            in_packages = False
    workspaces = (pkg or {}).get("workspaces")
    if isinstance(workspaces, dict):
        workspaces = workspaces.get("packages")
    globs += [g for g in workspaces or [] if isinstance(g, str)]
    return [g for g in globs if not g.startswith("!")]


def workspace_manifests(root, pkg):
    """(relative folder, package.json) of every workspace package, root first."""
    found = [("", pkg or {})]
    for pattern in workspace_globs(root, pkg):
        pattern = pattern.rstrip("/")
        base = pattern.removesuffix("/*").removesuffix("/**")
        if base == pattern:
            folders = [base]
        elif os.path.isdir(os.path.join(root, base)):
            folders = [os.path.join(base, d) for d in sorted(os.listdir(os.path.join(root, base)))
                       if os.path.isdir(os.path.join(root, base, d))]
        else:
            folders = []
        for rel in folders:
            manifest = read_json(os.path.join(root, rel, "package.json"))
            if manifest and rel not in [r for r, _ in found]:
                found.append((rel, manifest))
    return found


def script_command(pm, rel, name, script):
    """How to run one package's script from the repository root."""
    if not rel:
        return f"{RUNNER.get(pm, 'npm run')} {script}"
    return {"pnpm": f"pnpm --filter {name} {script}", "yarn": f"yarn workspace {name} {script}",
            "bun": f"bun run --filter {name} {script}"}.get(pm, f"npm run {script} --workspace {rel}")


def uses_jest(manifest, script):
    deps = {**(manifest.get("dependencies") or {}), **(manifest.get("devDependencies") or {})}
    return "jest" in (manifest.get("scripts") or {}).get(script, "") or "jest" in deps


def fallback_steps(root, pkg, pm):
    steps = []
    for rel, manifest in workspace_manifests(root, pkg):
        scripts = manifest.get("scripts") or {}
        lint = next((s for s in LINT if s in scripts), None)
        unit = next((s for s in UNIT if s in scripts), None)
        typecheck = next((s for s in TYPECHECK if s in scripts), None)
        if not (lint or unit or typecheck):
            continue
        name = manifest.get("name") or os.path.basename(rel) or "root"
        command = lambda script: script_command(pm, rel, name, script) if script else None
        steps.append({"path": rel or ".", "name": name, "lint": command(lint), "unit": command(unit),
                      "jest": bool(unit and uses_jest(manifest, unit)), "typecheck": command(typecheck),
                      "scripts": [lint, unit, typecheck]})
    return steps


def discover(root, data):
    """The pick: `command` and `why`, or `fallback` steps per package, plus `drift` when the contract disagrees."""
    pkg = read_json(os.path.join(root, "package.json"))
    scripts = (pkg or {}).get("scripts") or {}
    pm = package_manager(root, pkg)
    contract_fast = ((data or {}).get("verify") or {}).get("fast")
    if FAST_SCRIPT in scripts:
        command = f"{RUNNER.get(pm, 'npm run')} {FAST_SCRIPT}"
        return {"command": command, "source": "script", "why": f"the root package.json declares `{FAST_SCRIPT}`",
                "drift": contract_fast if contract_fast and contract_fast != command else None, "fallback": []}
    if contract_fast:
        return {"command": contract_fast, "source": "contract", "why": "the contract's `verify.fast` names it",
                "drift": None, "fallback": []}
    steps = fallback_steps(root, pkg, pm)
    return {"command": None, "source": "fallback" if steps else "none", "why": None, "drift": None, "fallback": steps}


def changed_files(root, data):
    """(what they changed since, the repository-relative code files changed, deleted ones included): since the last commit
    or, when nothing is uncommitted, since the base branch."""
    listed = lambda args: [f for f in (ui_check.git([*args, "-z"], root) or "").split("\0") if f.endswith(CODE)]
    files = listed(["diff", "--name-only", "HEAD"]) + listed(["ls-files", "--others", "--exclude-standard"])
    if files:
        return "the last commit", sorted(set(files))
    base = ui_check.base_ref(root, data, None)
    return "the base branch", listed(["diff", "--name-only", base, "HEAD"]) if base else []


def files_by_package(steps, files):
    """{package path: its files}: each file goes to the deepest package that holds it, with its path inside that package,
    which is the folder a workspace script runs in."""
    owned = {}
    paths = sorted((s["path"] for s in steps), key=lambda p: (p == ".", -len(p)))  # the root last
    for file in files:
        package = next((p for p in paths if p == "." or file.startswith(p + "/")), None)
        if package:
            owned.setdefault(package, []).append(os.path.relpath(file, package))
    return owned


def with_arguments(command, args):
    """The script with arguments. npm needs `--` before them; pnpm, yarn 2 and bun would hand that `--` to the script,
    where jest reads the flags after it as test names."""
    return command + (" -- " if command.startswith("npm ") else " ") + shlex.join(args)


def step_commands(root, step, files):
    """[(script, command)] of one package for its changed files. Deleted files have nothing to lint and no related tests."""
    existing = [f for f in files if os.path.exists(os.path.join(root, step["path"], f))]
    lint, unit, typecheck = step["scripts"]
    commands = []
    if lint and existing:
        commands.append((lint, with_arguments(step["lint"], existing)))
    if unit and step["jest"] and existing:
        commands.append((unit, with_arguments(step["unit"], ["--findRelatedTests", *existing, "--passWithNoTests"])))
    elif unit:
        commands.append((unit, step["unit"]))
    if typecheck:
        commands.append((typecheck, step["typecheck"]))
    return commands


def run_step(root, label, command):
    """Run one command from the repository's root and report it: a line when it passes, the end of its output when not."""
    started = time.monotonic()
    out = subprocess.run(command, shell=True, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, errors="replace")
    took = f"{time.monotonic() - started:.1f}s"
    if out.returncode == 0:
        nothing = " (no test covers these files)" if "No tests found" in out.stdout else ""
        print(f"{label}: passed in {took}{nothing}", flush=True)
        return True
    tail = out.stdout.rstrip().splitlines()[-TAIL_LINES:]
    print("\n".join([f"{label}: FAILED in {took} (exit {out.returncode}): {command}", *("  " + line for line in tail)]), flush=True)
    return False


def run(root, data):
    pick = discover(root, data)
    if pick["command"]:
        return 0 if run_step(root, "fast check", pick["command"]) else 1
    if not pick["fallback"]:
        print("nothing to run: no `check:fast`, no `verify.fast`, no lint, unit test or type-check script")
        return 3
    since, files = changed_files(root, data)
    owned = files_by_package(pick["fallback"], files)
    if not owned:
        print(f"nothing to check: no code file of a package with checks changed since {since}")
        return 0
    print(f"changed since {since}: " + ", ".join(f"{len(own)} in {package}" for package, own in owned.items()), flush=True)
    red = []
    for step in pick["fallback"]:
        for script, command in step_commands(root, step, owned[step["path"]]) if step["path"] in owned else []:
            label = f"{step['path']} {script}"
            if not run_step(root, label, command):
                red.append(label)
    print("fast check: " + (f"red ({', '.join(red)})" if red else "green"))
    return 1 if red else 0


def main(argv):
    running = argv[:1] == ["run"]
    folder = argv[1:] if running else argv
    root = contract.repo_root(folder[0] if folder else os.getcwd())
    path = contract.locate(root)
    data = contract.load(path) if path else {}
    if running:
        return run(root, data)
    print(json.dumps(discover(root, data), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
