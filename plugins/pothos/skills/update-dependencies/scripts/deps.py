#!/usr/bin/env python3
"""The deterministic half of update-dependencies: inventory, registry facts, drivers, targets, radius, policy,
reconciliation and the run record. The model adds only judgement on top: evidence for a bug or feature driver,
the changelog read against the symbols the repository imports, and the migration itself.

Usage:
  deps.py plan     [--only PKG ...] [--repo DIR] [--today YYYY-MM-DD]
                                        inventory every direct dependency, classify it and write the run record;
                                        prints the record path and one line per entry
  deps.py impact   PKG [--repo DIR]     the files that import PKG (anchored), the names they take from it and the test
                                        files that import them
  deps.py update   RECORD ID --status STATUS [--note TEXT] [--pr URL] [--set KEY=VALUE ...]
                                        record what happened to one entry (applied, in-progress, verified,
                                        failed, pr-opened, reported, superseded)
  deps.py summary  RECORD               one line per entry, with the imported names, tests and gates of what is still in
                                        progress, the install command of every candidate, holds and decisions once
  deps.py unlock   [--repo DIR]         remove a stale lock left by a run that died

Facts come from the npm registry (`npm view`), the package manager's audit (`npm audit --json` or
`pnpm audit --json`), the repository's open pull requests with the contract's label (`gh pr list`) and the
policy file the contract names (`deps.policy`). Every external fact carries its provenance in the record, and
a package whose registry data is missing fails explicitly instead of being classified with a gap. The record
lives at $POTHOS_HOME/deps/<host>/<owner>/<repo>/<date>.json, never in the repository, and `latest` next to it
points at the newest one. Only one run at a time per repository: a second `plan` sees the first one's lock and
stops.

Stand-ins for tests and evals: POTHOS_NPM, POTHOS_PNPM and POTHOS_GH name the binaries to call instead of
npm, pnpm and gh. Only the npm registry is known; other ecosystems need an adapter.

Exit codes: 0 ok, 1 at least one entry failed or the run could not classify (the record says what),
2 no contract, 3 nothing to do (no package.json, or every package excluded), 4 another run holds the lock,
64 usage. Standard library only.
"""
import contextlib
import datetime
import fcntl
import fnmatch
import functools
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

SHARED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "shared")
sys.path.insert(0, os.path.realpath(SHARED))
import contract  # noqa: E402

OK, FAILED, NO_CONTRACT, NOTHING, LOCKED, USAGE = 0, 1, 2, 3, 4, 64

DEFAULTS = {"cooling_off_days": 14, "dead_line_months": 12, "review_budget": 3, "label": "dependency-update"}
DRIVERS = ("security", "eol", "drift-exposed", "unblocks", "bug", "feature", "drift-safe")
ENTRY_STATUSES = ("candidate", "skipped", "failed", "applied", "in-progress", "verified", "pr-opened", "reported", "superseded")
LOCKFILES = (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lock", "bun"), ("bun.lockb", "bun"), ("package-lock.json", "npm"))
SOURCE_EXTENSIONS = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte", ".astro")
SKIP_DIRS = {"node_modules", ".git", "dist", "build", "out", ".next", "coverage", ".turbo", ".cache"}
TEST_MARKERS = (".test.", ".spec.", "/__tests__/", "/test/", "/tests/")
# A tool configured by a file and imported by nobody has the whole repository as its radius.
CONFIG_SURFACE = {
    "typescript": ["tsconfig*.json"], "eslint": ["eslint.config.*", ".eslintrc*"], "prettier": [".prettierrc*", "prettier.config.*"],
    "postcss": ["postcss.config.*"], "autoprefixer": ["postcss.config.*"], "vite": ["vite.config.*"], "vitest": ["vitest.config.*"],
    "jest": ["jest.config.*"], "babel": ["babel.config.*", ".babelrc*"], "@babel/core": ["babel.config.*", ".babelrc*"],
    "tailwindcss": ["tailwind.config.*"], "webpack": ["webpack.config.*"], "rollup": ["rollup.config.*"], "tsup": ["tsup.config.*"],
    "next": ["next.config.*"], "playwright": ["playwright.config.*"], "@playwright/test": ["playwright.config.*"],
    "cypress": ["cypress.config.*"], "knip": ["knip.json", "knip.config.*"], "stylelint": [".stylelintrc*", "stylelint.config.*"],
    "husky": [".husky"], "lint-staged": [".lintstagedrc*", "lint-staged.config.*"],
}
RADIUS = {0: "none", 1: "narrow", 2: "narrow", 3: "narrow"}
HOLD = re.compile(r"^- (?P<pkg>\S+) stays on (?P<major>\d+) until (?P<date>\d{4}-\d{2}-\d{2})(?::\s*(?P<why>.*))?$")
DECISION = re.compile(r"^- (?P<pkg>\S+): not before (?P<date>\d{4}-\d{2}-\d{2})(?::\s*(?P<why>.*))?$")
METADATA = re.compile(r"^Dependency-(Root|Target|Driver|Entry-Id):\s*(\S+)", re.M)
PRERELEASE_TAGS = ("alpha", "beta", "rc", "next", "canary", "dev", "nightly", "pre")


# ---------- small semver ----------

def parse(version):
    """(major, minor, patch, prerelease) or None. Build metadata is ignored."""
    match = re.match(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$", version.strip())
    if not match:
        return None
    pre = match.group(4)
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)), tuple(pre.split(".")) if pre else None)


def is_prerelease(version):
    parsed = parse(version)
    return bool(parsed and parsed[3])


def key(version):
    """Sort key: a prerelease sorts before its release."""
    major, minor, patch, pre = parse(version)
    parts = tuple((0, int(p)) if p.isdigit() else (1, p) for p in pre) if pre else None
    return (major, minor, patch, 1 if pre is None else 0, parts or ())


def compare(a, b):
    ka, kb = key(a), key(b)
    return (ka > kb) - (ka < kb)


def _partial(text):
    """A possibly partial version (`18`, `1.2`, `1.x`) as (major, minor, patch) with None for the missing parts."""
    parts = [p for p in text.lstrip("v").split(".")]
    out = []
    for part in parts[:3]:
        if part in ("x", "X", "*", ""):
            break
        out.append(int(re.match(r"\d+", part).group(0)))
    while len(out) < 3:
        out.append(None)
    return tuple(out)


def _bounds(comparator):
    """A single npm comparator as (lower (inclusive), upper (exclusive)) version tuples, None for open ends."""
    text = comparator.strip()
    if text in ("", "*", "x", "X", "latest"):
        return None, None
    match = re.match(r"^(\^|~|>=|<=|>|<|=)?\s*v?([\dxX*][\w.*-]*)$", text)
    if not match:
        return None, None
    op, rest = match.group(1) or "", match.group(2)
    major, minor, patch = _partial(rest)
    low = (major or 0, minor or 0, patch or 0)
    if op == "^":
        if major:
            high = (major + 1, 0, 0)
        elif minor:
            high = (0, minor + 1, 0)
        else:
            high = (0, 0, (patch or 0) + 1)
        return low, high
    if op == "~":
        return low, (major, (minor or 0) + 1, 0) if minor is not None else (major + 1, 0, 0)
    if op in ("", "="):
        if minor is None:
            return low, (major + 1, 0, 0)
        if patch is None:
            return low, (major, minor + 1, 0)
        return low, (major, minor, patch + 1)
    if op == ">=":
        return low, None
    if op == ">":
        if patch is None:
            return ((major + 1, 0, 0) if minor is None else (major, minor + 1, 0)), None
        return (major, minor, patch + 1), None
    if op == "<":
        return None, low
    if op == "<=":
        if minor is None:
            return None, (major + 1, 0, 0)
        if patch is None:
            return None, (major, minor + 1, 0)
        return None, (major, minor, patch + 1)
    return None, None


def comparators(alternative):
    """One side of a `||` split in its comparators. npm allows a space after the operator (`>= 16.8.0`)."""
    return re.sub(r"(\^|~|>=|<=|>|<|=)\s+", r"\1", alternative).split()


def satisfies(version, range_text):
    """Does a version satisfy an npm range? Covers ^, ~, x, *, comparators, hyphen ranges and ||.
    Prereleases satisfy only an exact comparator that names them."""
    parsed = parse(version)
    if not parsed:
        return False
    triple = parsed[:3]
    for alternative in str(range_text).split("||"):
        alternative = alternative.strip()
        hyphen = re.match(r"^(\S+)\s+-\s+(\S+)$", alternative)
        if hyphen:
            lows, highs = [_bounds(">=" + hyphen.group(1))[0]], [_bounds("<=" + hyphen.group(2))[1]]
        else:
            if alternative.strip() in ("", "*"):
                return True
            if parsed[3] and alternative.lstrip("=") == version:
                return True
            pairs = [_bounds(c) for c in comparators(alternative)]
            lows, highs = [p[0] for p in pairs], [p[1] for p in pairs]
        if parsed[3]:
            continue
        ok = all(triple >= low for low in lows if low) and all(triple < high for high in highs if high)
        if ok:
            return True
    return False


def affected(version, range_text):
    """Does an advisory's range cover an installed version? A prerelease counts by its place in the order, the way npm
    audit counts it (15.0.0-canary.5 is below 15.2.3), where satisfies leaves every prerelease out of a range."""
    if not is_prerelease(version):
        return satisfies(version, range_text)

    def holds(comparator):
        op, bound = re.match(r"^(>=|<=|>|<|=)?(.*)$", comparator).groups()
        if parse(bound):
            order = compare(version, bound)
            return {">=": order >= 0, "<=": order <= 0, ">": order > 0, "<": order < 0}.get(op, order == 0)
        low, high = _bounds(comparator)
        return (not low or parse(version)[:3] >= low) and (not high or parse(version)[:3] < high)

    return any(all(holds(c) for c in comparators(alternative)) for alternative in range_text.split("||"))


# ---------- repository ----------

def read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def package_manager(root):
    return next((pm for lock, pm in LOCKFILES if os.path.exists(os.path.join(root, lock))), None)


def pnpm_patterns(path):
    """The `packages` list of pnpm-workspace.yaml: block items, indented or not, with or without a comment, or one line
    in brackets. Only that list is read, so no YAML parser is needed."""
    patterns, inside = [], False
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = re.sub(r"(^|\s)#.*", "", line).rstrip()
            opened = re.match(r"^packages\s*:\s*(?:\[(.*)\])?$", line)
            item = re.match(r"^\s*-\s*(.+)$", line)
            if opened:
                inside = opened.group(1) is None
                patterns += (opened.group(1) or "").split(",")
            elif inside and item:
                patterns.append(item.group(1))
            elif line and not line.startswith((" ", "\t")):
                inside = False
    return [p.strip(" '\"") for p in patterns if p.strip(" '\"")]


def workspace_regex(pattern):
    """A workspace pattern over folder paths: `*` stays in one folder, `**` crosses any number of them."""
    escaped = re.escape(pattern.removeprefix("./").rstrip("/"))
    for glob_text, regex in ((r"\*\*/", "(?:.*/)?"), (r"/\*\*", "(?:/.*)?"), (r"\*\*", ".*"), (r"\*", "[^/]*")):
        escaped = escaped.replace(glob_text, regex)
    return re.compile(f"^{escaped}$")


def package_folders(root):
    """Every folder with a package.json that is not an installed dependency."""
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d != "node_modules" and not d.startswith("."))
        if "package.json" in files:
            yield os.path.relpath(base, root)


def workspace_dirs(root, pkg):
    """The root and every workspace package folder, as repository-relative paths."""
    patterns = []
    workspaces = (pkg or {}).get("workspaces") or []
    if isinstance(workspaces, dict):
        workspaces = workspaces.get("packages") or []
    patterns += [w for w in workspaces if isinstance(w, str)]
    yaml = os.path.join(root, "pnpm-workspace.yaml")
    if os.path.isfile(yaml):
        patterns += pnpm_patterns(yaml)
    out = [workspace_regex(p[1:]) for p in patterns if p.startswith("!")]
    folders = []
    for pattern in (p for p in patterns if not p.startswith("!")):
        if "**" in pattern:
            matches = [f for f in package_folders(root) if workspace_regex(pattern).match(f)]
        else:
            matches = [os.path.relpath(m, root) for m in sorted(glob.glob(os.path.join(root, pattern)))
                       if os.path.isfile(os.path.join(m, "package.json"))]
        folders += [m for m in matches if not any(regex.match(m) for regex in out)]
    return list(dict.fromkeys([".", *folders]))


def installed_version(root, folder, name):
    """The version under the nearest node_modules, walking up from the package folder."""
    current = os.path.realpath(os.path.join(root, folder))
    top = os.path.realpath(root)
    while True:
        meta = read_json(os.path.join(current, "node_modules", name, "package.json"))
        if meta and meta.get("version"):
            return meta["version"], os.path.relpath(os.path.join(current, "node_modules", name), root)
        if current == top or not current.startswith(top):
            return None, None
        current = os.path.dirname(current)


def inventory(root, only=None, exclude=None):
    """Every direct dependency of every package in the repository, with its declared range and installed version.
    Packages outside `only` or matching `exclude` stay in the inventory, marked, so a candidate's peer range can be
    checked against what they will keep installed; they are never classified."""
    pkg = read_json(os.path.join(root, "package.json"))
    if pkg is None:
        return None
    entries = {}
    for folder in workspace_dirs(root, pkg):
        data = pkg if folder == "." else read_json(os.path.join(root, folder, "package.json"))
        if not data:
            continue
        for section in ("dependencies", "devDependencies", "optionalDependencies"):
            for name, spec in sorted((data.get(section) or {}).items()):
                if not isinstance(spec, str) or spec.startswith(("workspace:", "file:", "link:", "git", "http", "github:", "npm:")):
                    continue  # npm: is an alias: the registry and the install line would answer for another package
                version, where = installed_version(root, folder, name)
                entry = entries.setdefault(name, {"name": name, "declared": [], "installed": version, "installed_at": where,
                                                   "runtime": False, "selected": not only or name in only,
                                                   "excluded": any(fnmatch.fnmatch(name, p) for p in (exclude or [])) and not (only and name in only)})
                entry["declared"].append({"package": folder, "section": section, "range": spec, "installed": version, "installed_at": where})
                entry["runtime"] = entry["runtime"] or section == "dependencies"
                if entry["installed"] is None and version:
                    entry["installed"], entry["installed_at"] = version, where
    return entries


def settle_installed(entries, audit):
    """Workspaces can install different versions of one package. Judge it by the lowest one an advisory covers, else by
    the lowest: the first one found would hide a vulnerable copy behind an up-to-date one."""
    for name, entry in entries.items():
        rows = sorted((d for d in entry["declared"] if parse(d["installed"] or "")), key=lambda d: key(d["installed"]))
        advisories_here = ((audit or {}).get(name) or {}).get("advisories") or []
        covered = [d for d in rows if any(a["range"] and satisfies(d["installed"], a["range"]) for a in advisories_here)]
        for row in (covered or rows)[:1]:
            entry["installed"], entry["installed_at"] = row["installed"], row["installed_at"]


def lockfile_in_sync(root, pkg):
    """npm's lockfile records the root's declared ranges; a mismatch means someone edited package.json without
    installing, and a bump on top of that would mix two changes. Other lockfiles are not checked."""
    lock = read_json(os.path.join(root, "package-lock.json"))
    if not lock or "packages" not in lock:
        return True, None
    recorded = lock["packages"].get("", {})
    for section in ("dependencies", "devDependencies"):
        declared = pkg.get(section) or {}
        if declared != (recorded.get(section) or {}):
            return False, f"package-lock.json {section} differ from package.json; run the install first"
    return True, None


# ---------- external facts ----------

def binary(name):
    return os.environ.get("POTHOS_" + name.upper()) or name


def npm_failure(done, error, fallback):
    """Why an npm call failed. With --json npm explains itself on stdout; the last line of stderr is only the path of
    its debug log."""
    if done is None:
        return error
    try:
        said = json.loads(done.stdout)["error"]
        if said.get("summary"):
            return f"{said.get('code')}: {said['summary']}"
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    lines = [line for line in done.stderr.splitlines() if line.strip() and "A complete log of this run" not in line]
    return lines[-1] if lines else fallback


def run(args, cwd, timeout=120):
    try:
        done = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, str(exc)
    return done, None


@functools.lru_cache(maxsize=None)
def registry(name, root):
    """Published versions with dates, the deprecation message and the peer ranges of the latest version."""
    done, error = run([binary("npm"), "view", name, "time", "versions", "deprecated", "dist-tags.latest", "--json"], root)
    if done is None or done.returncode != 0:
        return None, npm_failure(done, error, f"npm view {name} failed")
    try:
        data = json.loads(done.stdout or "{}")
    except ValueError:
        return None, f"npm view {name}: not JSON"
    times = data.get("time") if isinstance(data, dict) else None
    if not isinstance(times, dict):
        return None, f"npm view {name}: no publish dates"
    # `time` keeps the date of every version npm removed, hijacked ones among them; `versions` lists what can be installed.
    available = data.get("versions") or []
    versions = {v: t for v, t in times.items() if v in ([available] if isinstance(available, str) else available) and parse(v)}
    if not versions:
        return None, f"npm view {name}: no parseable versions"
    return {"versions": versions, "deprecated": data.get("deprecated") or None, "latest": data.get("dist-tags.latest")}, None


@functools.lru_cache(maxsize=None)
def peers(name, version, root):
    done, error = run([binary("npm"), "view", f"{name}@{version}", "peerDependencies", "--json"], root)
    if done is None or done.returncode != 0:
        return None
    try:
        data = json.loads(done.stdout or "{}")
    except ValueError:
        return None
    return data if isinstance(data, dict) else {}


def advisories(root, pm):
    """Advisories per direct package, from the package manager's audit. npm's format (vulnerabilities) and the
    older one pnpm and yarn print (advisories) are both read."""
    if pm not in ("npm", "pnpm"):
        return None, f"advisories need npm or pnpm audit; {pm or 'no lockfile'} is not read"
    done, error = run([binary(pm), "audit", "--json"], root, timeout=300)
    if done is None:
        return None, error
    try:
        data = json.loads(done.stdout or "{}")
    except ValueError:
        return None, (done.stderr.strip() or "audit printed no JSON").splitlines()[-1]
    if not isinstance(data, dict) or not ("vulnerabilities" in data or "advisories" in data):
        # A failed audit is JSON too ({"message": ..., "error": {...}}), and the exit code does not tell it apart: npm
        # exits 1 when it found vulnerabilities. Only an answer with one of the two lists says what is vulnerable.
        problem = data if isinstance(data, dict) else {}
        detail = problem.get("error") if isinstance(problem.get("error"), dict) else {}
        said = problem.get("message") or detail.get("summary") or detail.get("message") or done.stderr.strip()
        return None, (said or f"{pm} audit exited {done.returncode} without an answer").splitlines()[-1]
    found = {}
    for name, item in (data.get("vulnerabilities") or {}).items():
        ids = []
        for via in item.get("via") or []:
            if isinstance(via, dict):
                ids.append({"id": via.get("url") or via.get("source") or via.get("name"), "severity": via.get("severity"),
                            "title": via.get("title"), "range": via.get("range")})
        found[name] = {"severity": item.get("severity"), "range": item.get("range"), "direct": bool(item.get("isDirect")),
                       "advisories": ids, "fix": item.get("fixAvailable"), "through": [v for v in item.get("via") or [] if isinstance(v, str)]}
    for _, adv in (data.get("advisories") or {}).items():
        name = adv.get("module_name")
        if not name:
            continue
        entry = found.setdefault(name, {"severity": adv.get("severity"), "range": adv.get("vulnerable_versions"), "direct": False,
                                        "advisories": [], "fix": None})
        entry["advisories"].append({"id": adv.get("url") or adv.get("github_advisory_id") or str(adv.get("id")),
                                    "severity": adv.get("severity"), "title": adv.get("title"), "range": adv.get("vulnerable_versions")})
        entry["direct"] = entry["direct"] or any(len(f.get("paths") or []) and ">" not in f["paths"][0] for f in adv.get("findings") or [])
    return found, None


def transitive_fix(name, installed, audit):
    """The version of a direct package that npm audit names to drop the vulnerable packages it brings in, or None.
    npm sometimes proposes an older version; going back is not an update."""
    item = audit[name]
    fix = item["fix"] if item.get("through") and isinstance(item.get("fix"), dict) else {}
    version = fix.get("version") or ""
    if fix.get("name") != name or not parse(version) or not parse(installed) or compare(version, installed) <= 0:
        return None
    return version


def brought_in(name, audit):
    """The vulnerable packages a package brings in, at any depth."""
    found, queue = [], list(audit[name]["through"])
    while queue:
        current = queue.pop(0)
        if current != name and current in audit and current not in found:
            found.append(current)
            queue += audit[current].get("through") or []
    return found


def unfixed_transitives(audit, entries):
    """One line on the vulnerable packages this repository does not declare and no bump drops, so they are not lost."""
    dropped = {d for e in entries.values() if e["status"] == "candidate" or e["reason"] == "existing-pr"
               for d in (e.get("evidence") or {}).get("drops") or []}
    left = [name for name, item in sorted((audit or {}).items()) if item["advisories"] and name not in entries and name not in dropped]
    return f"advisories in packages not declared here, which no bump above fixes: {', '.join(left)}" if left else None


def open_pull_requests(root, label):
    """Every package an open pull request updates, one item each: a batch gives several with the same number."""
    done, error = run([binary("gh"), "pr", "list", "--state", "open", "--label", label, "--json",
                       "number,title,body,headRefName,author,isDraft", "--limit", "100"], root)
    if done is None or done.returncode != 0:
        return None, (error or done.stderr.strip() or "gh pr list failed").splitlines()[-1]
    try:
        items = json.loads(done.stdout or "[]")
    except ValueError:
        return None, "gh pr list: not JSON"
    out = []
    for item in items:
        for meta in footers(item.get("body")) or [{}]:
            out.append({"number": item.get("number"), "title": item.get("title"), "branch": item.get("headRefName"),
                        "author": ((item.get("author") or {}).get("login")), "draft": item.get("isDraft"),
                        "root": meta.get("root"), "target": meta.get("target"), "driver": meta.get("driver")})
    return out, None


def footers(body):
    """The packages a pull request body declares: one block of `Dependency-` lines each, opened by its Root."""
    blocks = []
    for field, value in METADATA.findall(body or ""):
        if field == "Root":
            blocks.append({})
        if blocks:
            blocks[-1][field.lower()] = value
    return blocks


def policy(root, path):
    """Holds (`- react stays on 18 until 2027-01-01: why`) and decisions (`- zod: not before 2026-12-01: why`)."""
    holds, decisions = [], []
    if not path:
        return holds, decisions, None
    full = os.path.join(root, path)
    if not os.path.isfile(full):
        return holds, decisions, f"policy file {path} does not exist; the run record is the only memory"
    with open(full, encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip()
            hold = HOLD.match(line)
            if hold:
                holds.append({"package": hold["pkg"], "major": int(hold["major"]), "until": hold["date"], "why": (hold["why"] or "").strip()})
                continue
            decision = DECISION.match(line)
            if decision:
                decisions.append({"package": decision["pkg"], "until": decision["date"], "why": (decision["why"] or "").strip()})
    return holds, decisions, None


# ---------- classification ----------

def iso(date):
    return date.strftime("%Y-%m-%d")


def published(stamp):
    try:
        return datetime.datetime.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S").date()
    except (TypeError, ValueError):
        return None


def releases(reg):
    """(version, date) for every stable release, newest first."""
    out = [(v, published(t)) for v, t in reg["versions"].items() if not is_prerelease(v) and published(t)]
    return sorted(out, key=lambda item: key(item[0]), reverse=True)


def line_status(installed, reg, today, dead_after_days):
    """current: the installed major is the latest. backported: behind, but the installed line had a release within the
    window. dead: behind and the installed line has been silent longer than the window."""
    stable = releases(reg)
    if not stable or not parse(installed):
        return None, {}
    latest = stable[0][0]
    major = parse(installed)[0]
    if parse(latest)[0] <= major:
        return "current", {"latest": latest}
    on_line = [(v, d) for v, d in stable if parse(v)[0] == major]
    if not on_line:
        return "dead", {"latest": latest, "last_on_line": None, "silent_days": None}
    last_version, last_date = on_line[0]
    silent = (today - last_date).days
    return ("dead" if silent > dead_after_days else "backported"), {"latest": latest, "last_on_line": last_version,
                                                                    "last_on_line_date": iso(last_date), "silent_days": silent}


def matured_target(installed, reg, today, cooling_days):
    """The newest stable version that has been published at least cooling_days, if newer than the installed one."""
    for version, date in releases(reg):
        if (today - date).days >= cooling_days:
            if parse(installed) and compare(version, installed) <= 0:
                return None, "the newest matured version is already installed"
            return version, f"newest version published {cooling_days}+ days ago ({iso(date)})"
    return None, "no version has matured yet"


def patched_target(installed, reg, ranges):
    """The smallest version above the installed one that no advisory range covers."""
    for version, _ in sorted(releases(reg), key=lambda item: key(item[0])):
        if compare(version, installed) <= 0:
            continue
        if not any(satisfies(version, r) for r in ranges if r):
            return version
    return None


def erratic(reg, today):
    recent = {parse(v)[0] for v, d in releases(reg) if (today - d).days <= 30}
    return len(recent) > 1


def config_surface(root, name, scripts):
    for pattern in CONFIG_SURFACE.get(name, []):
        if glob.glob(os.path.join(root, pattern)):
            return f"configured by {pattern}"
    for script_name, body in scripts.items():
        if re.search(r"(^|[\s&|;])" + re.escape(name.split("/")[-1]) + r"(\s|$)", body or ""):
            return f"used by the `{script_name}` script"
    return None


def source_files(root):
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for file in files:
            if file.endswith(SOURCE_EXTENSIONS):
                yield os.path.join(base, file)


def imported_names(name, text):
    """The names a file takes from a package, to look for in its changelog. `{ a as b }` gives a. A default or namespace
    import gives the members read from it (`_.debounce` gives debounce), or `default` when there are none. A deep import
    gives its path inside the package."""
    text = re.sub(r"/\*.*?\*/|//[^\n'\"`]*$", "", text, flags=re.S | re.M)
    spec = r"""['"]""" + re.escape(name) + r"""(/[^'"]+)?['"]"""
    found = {deep.strip("/") for deep in re.findall(r"(?:\bfrom\s*|\bimport\s*|\brequire\(\s*|\bimport\(\s*)" + spec, text) if deep}
    clauses = re.findall(r"\b(?:import|export)\b\s*((?:(?!\b(?:import|export)\b)[\w\s{},*$])*?)\s*\bfrom\s*" + spec, text)
    clauses += re.findall(r"\b(?:const|let|var)\s+([\w\s{},:$]+?)\s*=\s*(?:await\s+)?(?:require|import)\(\s*" + spec, text)
    for clause, deep in clauses:
        braces = "".join(re.findall(r"\{(.*?)\}", clause, re.S))
        named = [re.split(r"\s+as\s+|\s*:\s*", re.sub(r"^type\s+", "", part.strip()))[0] for part in braces.split(",")]
        found |= {n for n in named if n}
        for part in re.sub(r"\{.*?\}", "", clause, flags=re.S).split(","):
            binding = part.split()[-1] if part.split() else "type"
            if binding == "type":
                continue
            members = set(re.findall(r"(?<![\w$.])" + re.escape(binding) + r"\.([A-Za-z_$][\w$]*)", text))
            found |= members or ({"default"} if not deep else set())
    return found


def impact(root, name, scripts=None):
    """Files importing the package through an anchored specifier, the names they take from it, the test files among them
    or importing them, and the radius bucket. Tooling configured by a file is wide whatever imports say."""
    pattern = re.compile(r"""(?:from\s*|import\s*|require\(\s*|import\(\s*)['"]""" + re.escape(name) + r"""(?:['"]|/)""")
    importers, tests, symbols = [], set(), set()
    for path in source_files(root):
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        if pattern.search(text):
            rel = os.path.relpath(path, root)
            importers.append(rel)
            symbols |= imported_names(name, text)
            if any(marker in "/" + rel for marker in TEST_MARKERS):
                tests.add(rel)
    stems = {os.path.splitext(os.path.basename(p))[0] for p in importers}
    if stems:
        relative = re.compile(r"""from\s*['"]\.{1,2}/[^'"]*?/?(""" + "|".join(re.escape(s) for s in stems) + r""")(?:\.\w+)?['"]""")
        for path in source_files(root):
            rel = os.path.relpath(path, root)
            if not any(marker in "/" + rel for marker in TEST_MARKERS) or rel in tests:
                continue
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    if relative.search(fh.read()):
                        tests.add(rel)
            except OSError:
                continue
    surface = config_surface(root, name, scripts or {})
    count = len([p for p in importers if p not in tests])
    bucket = "wide" if surface or count >= 4 else RADIUS[count]
    return {"importers": sorted(importers), "tests": sorted(tests), "symbols": sorted(symbols), "count": count, "radius": bucket,
            "why": surface or f"{count} importing file(s)"}


def classify(entry, reg, audit, today, settings):
    """Driver, evidence, line status and target for one package. Returns the fields to merge into the entry."""
    out = {"driver": None, "evidence": None, "line": None, "line_facts": {}, "target": None, "target_why": None,
           "erratic": erratic(reg, today), "deprecated": reg.get("deprecated")}
    installed = entry["installed"]
    out["line"], out["line_facts"] = line_status(installed, reg, today, settings["dead_line_months"] * 30)
    vulnerable = audit.get(entry["name"]) if audit else None
    if vulnerable and vulnerable["advisories"] and any(affected(installed, a["range"] or vulnerable["range"] or "") for a in vulnerable["advisories"]):
        ranges = [a["range"] or vulnerable["range"] for a in vulnerable["advisories"]]
        out["driver"] = "security"
        out["evidence"] = {"advisories": vulnerable["advisories"], "severity": vulnerable["severity"],
                           "reaches": "runtime" if entry["runtime"] else "dev-only"}
        out["target"] = patched_target(installed, reg, ranges)
        out["target_why"] = "minimum version outside every advisory range, whatever its age" if out["target"] else None
        lift = transitive_fix(entry["name"], installed, audit)
        if out["target"] and lift:
            out["evidence"]["drops"] = brought_in(entry["name"], audit)
            if compare(lift, out["target"]) > 0:
                out["target"], out["target_why"] = lift, "the version npm audit names to drop its vulnerable dependencies too"
        if not out["target"]:
            out["failure"] = "no published version escapes the advisory ranges"
        return out
    lift = transitive_fix(entry["name"], installed, audit) if vulnerable else None
    if lift:
        drops = brought_in(entry["name"], audit)
        out.update(driver="security", target=lift, target_why="the version npm audit names to drop its vulnerable dependencies")
        out["evidence"] = {"advisories": [a for d in drops for a in audit[d]["advisories"]], "severity": vulnerable["severity"],
                           "drops": drops, "reaches": "runtime" if entry["runtime"] else "dev-only"}
        return out
    if reg.get("deprecated"):
        out["driver"], out["evidence"] = "eol", {"deprecated": reg["deprecated"]}
    elif out["line"] == "dead":
        out["driver"], out["evidence"] = "drift-exposed", dict(out["line_facts"])
    else:
        out["driver"], out["evidence"] = "drift-safe", None
    out["target"], out["target_why"] = matured_target(installed, reg, today, settings["cooling_off_days"])
    return out


def apply_policy(entry, holds, decisions, today, peer_ranges):
    """A hold blocks a package only when its target's peer range cannot keep the held major; a live decision
    silences everything but security and eol."""
    name, target = entry["name"], entry.get("target")
    for hold in holds:
        if hold["until"] < iso(today):
            continue
        if hold["package"] == name and target and parse(target) and parse(target)[0] != hold["major"]:
            return "held", f"{name} stays on {hold['major']} until {hold['until']}" + (f": {hold['why']}" if hold["why"] else "")
        if hold["package"] != name and peer_ranges and hold["package"] in peer_ranges:
            wanted = peer_ranges[hold["package"]]
            if not any(satisfies(f"{hold['major']}.{m}.0", wanted) for m in range(0, 50)):
                return "held", (f"{name}@{target} needs {hold['package']} {wanted}, and {hold['package']} stays on "
                                f"{hold['major']} until {hold['until']}")
    if entry.get("driver") not in ("security", "eol"):
        for decision in decisions:
            if decision["package"] == name and decision["until"] >= iso(today):
                return "decided", f"not before {decision['until']}" + (f": {decision['why']}" if decision["why"] else "")
    return None, None


def reconcile(entry, pulls):
    """An open pull request for the same target means skip; an older target means supersede after the new one exists;
    a person's pull request without metadata is never touched."""
    for pr in pulls or []:
        if pr.get("root") == entry["name"]:
            if pr.get("target") == entry.get("target"):
                return "existing-pr", pr["number"]
            return "supersede", pr["number"]
    # The whole name: `react` is not in "Bump react-dropzone" nor in "Bump @types/react".
    whole = re.compile(r"(?<![\w@/.-])" + re.escape(entry["name"]) + r"(?![\w/-]|\.\w)")
    for pr in pulls or []:
        if not pr.get("root") and whole.search(pr.get("title") or ""):
            return "overlaps-person", pr["number"]
    return None, None


def keep_batches_whole(entries):
    """A batch pull request about to be superseded closes with every package in it, so the ones already at their target
    there are candidates again: the new pull request has to carry them too."""
    closing = {e["related_pr"] for e in entries.values() if e["status"] == "candidate" and e.get("reconciliation") == "supersede"}
    for entry in entries.values():
        if entry["reason"] == "existing-pr" and entry["related_pr"] in closing:
            entry.update(status="candidate", reason=None, reconciliation="supersede")


def peer_conflicts(entries):
    """A candidate whose target needs a peer at a version the run will not have (the peer's own target, or its installed
    version when it is not moving) fails with the conflict, never a blind resolution. Peers outside the inventory are
    transitive and left to the install."""
    failed = False
    for entry in entries.values():
        if entry["status"] != "candidate" or not entry.get("peers"):
            continue
        for peer, wanted in entry["peers"].items():
            other = entries.get(peer)
            if other is None:
                continue
            will_be = other["target"] if other["status"] == "candidate" and other.get("target") else other["installed"]
            if will_be and not satisfies(will_be, wanted):
                moving = "its target" if will_be == other.get("target") and other["status"] == "candidate" else "installed"
                entry.update(status="failed", reason=f"peer conflict: needs {peer} {wanted}, {peer} will be {will_be} ({moving})")
                failed = True
                break
    return failed


# ---------- the run record ----------

def deps_dir(root):
    return os.path.join(contract.pothos_home(), "deps", contract.key_for(root, "deps"))


def lock_path(root):
    return os.path.join(deps_dir(root), ".lock")


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def take_lock(root):
    path = lock_path(root)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                pid = int(fh.read().strip() or 0)
        except (OSError, ValueError):
            pid = 0
        if pid and alive(pid):
            return False, pid
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(str(os.getpid()))
    return True, None


def release_lock(root):
    try:
        os.remove(lock_path(root))
    except OSError:
        pass


def record_path(root, today):
    folder = deps_dir(root)
    os.makedirs(folder, exist_ok=True)
    base = os.path.join(folder, iso(today))
    path, n = base + ".json", 1
    while os.path.exists(path):
        n += 1
        path = f"{base}-{n}.json"
    return path


def environment(root, pm):
    env = {"package_manager": pm}
    for tool in ("node", pm or "npm"):
        done, _ = run([binary(tool) if tool != "node" else "node", "--version"], root, timeout=30)
        env[tool] = done.stdout.strip() if done and done.returncode == 0 else None
    for lock, name in LOCKFILES:
        path = os.path.join(root, lock)
        if os.path.exists(path):
            with open(path, "rb") as fh:
                env["lockfile"] = {"file": lock, "sha1": hashlib.sha1(fh.read()).hexdigest()}
            break
    return env


@contextlib.contextmanager
def one_writer(path):
    """Hold the record's folder while one entry changes: attempts run in parallel, and two updates that read the same
    record would leave only the second one's entry. The system drops the hold when the process ends."""
    folder = os.open(os.path.dirname(path), os.O_RDONLY)
    try:
        fcntl.flock(folder, fcntl.LOCK_EX)
        yield
    finally:
        os.close(folder)


def save(path, record):
    """Write the record atomically and point `latest` (next to it) at it, so evals and the next run find it by name."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(record, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)
    latest = os.path.join(os.path.dirname(path), "latest")
    try:
        if os.path.islink(latest) or os.path.exists(latest):
            os.remove(latest)
        os.symlink(os.path.basename(path), latest)
    except OSError:
        pass


def settings_from(data):
    deps = data.get("deps") or {}
    return {**DEFAULTS, **{k: v for k, v in deps.items() if k in DEFAULTS}, "exclude": deps.get("exclude") or [],
            "policy": deps.get("policy"), "gates": deps.get("gates") or {}}


def gates_for(name, gates):
    return [command for pattern, command in gates.items() if re.search(pattern, name)]


def plan(root, data, only, today):
    pkg = read_json(os.path.join(root, "package.json"))
    if pkg is None:
        print("no package.json at the repository root; only npm-style repositories are known", file=sys.stderr)
        return NOTHING
    settings = settings_from(data)
    entries = inventory(root, only, settings["exclude"])
    if not entries or not any(e["selected"] and not e["excluded"] for e in entries.values()):
        print("nothing to do: no direct dependency matches", file=sys.stderr)
        return NOTHING
    ok, pid = take_lock(root)
    if not ok:
        print(f"another update-dependencies run holds the lock (pid {pid}); wait for it or run deps.py unlock", file=sys.stderr)
        return LOCKED
    try:
        return _plan(root, data, pkg, entries, settings, today)
    finally:
        release_lock(root)


def fetch_ahead(entries, audit, today, settings, root):
    """Ask npm about every package at once. A call takes about half a second, two per package, and one after another they
    are nearly all the time a plan takes. The answers stay cached, so the loop that classifies reads them in order."""
    def ask(entry):
        reg, _ = registry(entry["name"], root)
        target = classify(entry, reg, audit, today, settings)["target"] if reg else None
        if target:
            peers(entry["name"], target, root)

    wanted = [e for e in entries.values() if e["selected"] and not e["excluded"] and e["installed"]]
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(ask, wanted))


def _plan(root, data, pkg, entries, settings, today):
    pm = package_manager(root)
    record = {"date": iso(today), "repository": contract.key_for(root, "deps"), "settings": settings, "environment": environment(root, pm),
              "sources": {}, "holds": [], "decisions": [], "open_pull_requests": [], "entries": {}, "status": "planned"}
    path = record_path(root, today)
    in_sync, why = lockfile_in_sync(root, pkg)
    if not in_sync:
        record["status"], record["failure"] = "failed", why
        save(path, record)
        print(path)
        print(f"run failed before any bump: {why}")
        return FAILED
    holds, decisions, note = policy(root, settings["policy"])
    record["holds"], record["decisions"] = holds, decisions
    record["sources"]["policy"] = {"path": settings["policy"], "note": note}
    audit, audit_error = advisories(root, pm)
    record["sources"]["audit"] = {"command": f"{pm} audit --json" if pm else None, "error": audit_error, "packages": sorted(audit or {})}
    settle_installed(entries, audit)
    pulls, gh_error = open_pull_requests(root, settings["label"])
    record["sources"]["pull_requests"] = {"label": settings["label"], "error": gh_error, "count": len({p["number"] for p in pulls or []})}
    record["open_pull_requests"] = pulls or []
    scripts = pkg.get("scripts") or {}
    if audit is not None:
        fetch_ahead(entries, audit, today, settings, root)
    failed = False
    for name, entry in entries.items():
        entry.update({"status": "candidate", "reason": None, "gates": gates_for(name, settings["gates"]), "peers": None,
                      "related_pr": None, "provenance": {"registry": f"npm view {name} time versions deprecated dist-tags.latest --json",
                                                          "audit": record["sources"]["audit"]["command"], "today": iso(today)}})
        if entry["excluded"]:
            entry.update(status="skipped", reason="excluded")
            continue
        if not entry["selected"]:
            entry.update(status="skipped", reason="not-selected")
            continue
        if entry["installed"] is None:
            entry.update(status="failed", reason="installed version unknown: not under node_modules")
            failed = True
            continue
        if audit is None:
            entry.update(status="failed", reason=f"advisories unknown: {audit_error}")
            failed = True
            continue
        reg, error = registry(name, root)
        if reg is None:
            entry.update(status="failed", reason=f"registry data missing: {error}")
            failed = True
            continue
        entry.update(classify(entry, reg, audit, today, settings))
        if entry.get("failure"):
            entry.update(status="failed", reason=entry.pop("failure"))
            failed = True
            continue
        if entry["target"] is None and entry["driver"] == "eol":
            entry.update(status="skipped", reason="deprecated", note=f"no newer version to move to; {entry['deprecated']}")
            continue
        if entry["target"] is None:
            entry.update(status="skipped", reason="up-to-date" if entry["line"] == "current" or "already installed" in (entry["target_why"] or "")
                         else "no-safe-target", note=entry["target_why"])
            continue
        if is_prerelease(entry["target"]) and not is_prerelease(entry["installed"]):
            entry.update(status="skipped", reason="prerelease")
            continue
        entry["peers"] = peers(name, entry["target"], root)
        if entry["peers"] is None:
            entry.update(status="failed", reason=f"registry data missing: no answer on the peer ranges of {name}@{entry['target']}")
            failed = True
            continue
        entry["impact"] = impact(root, name, scripts)
        skip, note = apply_policy(entry, holds, decisions, today, entry["peers"])
        if skip:
            entry.update(status="skipped", reason=skip, note=note)
            continue
        relation, number = reconcile(entry, pulls)
        if relation == "existing-pr":
            entry.update(status="skipped", reason="existing-pr", related_pr=number)
            continue
        if relation:
            entry["related_pr"], entry["reconciliation"] = number, relation
        entry["hint"] = ("hygiene batch, wide radius: read the changelog against the imported symbols before applying"
                         if entry["driver"] == "drift-safe" and entry["impact"]["radius"] == "wide" else None)
    keep_batches_whole(entries)
    failed = peer_conflicts(entries) or failed
    record["entries"] = entries
    record["sources"]["audit"]["note"] = unfixed_transitives(audit, entries)
    record["status"] = "planned" if not failed else "planned-with-failures"
    save(path, record)
    print(path)
    print(summary_text(record))
    return FAILED if failed else OK


# ---------- reporting ----------

def entry_line(entry):
    name = entry["name"]
    if entry["status"] == "failed":
        return f"{name}: failed, {entry.get('note') or entry['reason']}"
    if entry["status"] == "skipped":
        extra = f" ({entry['note']})" if entry.get("note") and entry["reason"] not in ("held", "decided") else ""
        if entry["reason"] == "existing-pr":
            extra = f" (#{entry['related_pr']})"
        return f"{name}: skipped, {entry['reason']}{extra}"
    reach = "" if entry.get("driver") != "security" else f" ({entry['evidence']['reaches']})"
    line = f" line {entry['line']}" if entry.get("line") else ""
    radius = f", radius {entry['impact']['radius']}" if entry.get("impact") else ""
    target = f" {entry['installed']} -> {entry['target']}" if entry.get("target") else ""
    flags = "".join([", erratic versioning" if entry.get("erratic") else "", f", supersedes #{entry['related_pr']}" if entry.get("reconciliation") == "supersede" else "",
                     f", overlaps a person's #{entry['related_pr']}" if entry.get("reconciliation") == "overlaps-person" else ""])
    pr = f" {entry['pr']}" if entry.get("pr") else ""
    note = f": {entry['note']}" if entry.get("note") else ""
    return f"{name}: {entry['status']}{pr}, {entry.get('driver')}{reach}{line}{target}{radius}{flags}{note}"


def working_lines(entry):
    """What the steps after the plan need about one entry: the names to look for in the changelog, the tests to run
    first and the contract's gates."""
    found = entry.get("impact") or {}
    out = []
    for label, values in (("imports", found.get("symbols")), ("tests", found.get("tests")), ("gates", entry.get("gates"))):
        if values:
            more = f" and {len(values) - 12} more (deps.py impact {entry['name']})" if len(values) > 12 else ""
            out.append(f"  {label}: {', '.join(values[:12])}{more}")
    return out


def install_lines(record):
    """One command per workspace that installs every remaining candidate at its target. npm and pnpm keep each package
    in the section that declares it. No scripts: a gate that misses a binary says which package needs them."""
    folders = {}
    for entry in sorted(record["entries"].values(), key=lambda e: e["name"]):
        if entry["status"] == "candidate" and entry.get("target"):
            for folder in sorted({d["package"] for d in entry["declared"]}):
                folders.setdefault(folder, []).append(f"{entry['name']}@{entry['target']}")
    pm, lines = (record.get("environment") or {}).get("package_manager"), []
    for folder, packages in sorted(folders.items()):
        where = "" if folder == "." else f" --filter ./{folder}" if pm == "pnpm" else f" -w {folder}"
        verb = f"pnpm{where} add --ignore-workspace-root-check" if pm == "pnpm" else f"npm install{where}"
        lines.append(f"install: {verb} --ignore-scripts {' '.join(packages)}")
    return lines


def summary_text(record):
    lines = []
    if record.get("failure"):
        lines.append(f"run failed: {record['failure']}")
    order = {d: i for i, d in enumerate(DRIVERS)}
    entries = sorted(record["entries"].values(), key=lambda e: (e["status"] in ("skipped", "failed"), order.get(e.get("driver"), 9), e["name"]))
    held = [e for e in entries if e["status"] == "skipped" and e["reason"] == "held"]
    decided = [e for e in entries if e["status"] == "skipped" and e["reason"] == "decided"]
    excluded = [e["name"] for e in entries if e["status"] == "skipped" and e["reason"] == "excluded"]
    quiet = ("held", "decided", "excluded", "not-selected")
    for entry in (e for e in entries if not (e["status"] == "skipped" and e["reason"] in quiet)):
        lines += [entry_line(entry)] + (working_lines(entry) if entry["status"] in ("candidate", "applied", "in-progress") else [])
    lines += install_lines(record)
    if excluded:
        lines.append(f"{len(excluded)} excluded by deps.exclude: " + ", ".join(excluded))
    for hold in record.get("holds") or []:
        frozen = [e["name"] for e in held if hold["package"] in (e.get("note") or "")]
        if frozen:
            exposed = [f"{e['name']} ({e['evidence']['severity']})" for e in held if e["name"] in frozen and e.get("driver") == "security"]
            lines.append(f"hold {hold['package']} stays on {hold['major']} until {hold['until']}: keeps {', '.join(frozen)} back"
                         + (f", with an open advisory on {', '.join(exposed)}" if exposed else ""))
    if decided:
        lines.append(f"{len(decided)} silenced by decisions until their review date: " + ", ".join(f"{e['name']} ({e['note']})" for e in decided))
    for source, facts in (record.get("sources") or {}).items():
        if facts.get("error") or facts.get("note"):
            lines.append(f"{source}: {facts.get('error') or facts.get('note')}")
    return "\n".join(lines)


def update(path, entry_id, status, note, pr, sets):
    path = os.path.realpath(path)  # `latest` is a link: saving under its name would replace it and lose the update
    if read_json(path) is None:
        print(f"no record at {path}", file=sys.stderr)
        return USAGE
    with one_writer(path):
        return change_entry(path, entry_id, status, note, pr, sets)


def change_entry(path, entry_id, status, note, pr, sets):
    record = read_json(path)
    entry = record["entries"].get(entry_id)
    if entry is None:
        print(f"no entry {entry_id} in {path}", file=sys.stderr)
        return USAGE
    if status not in ENTRY_STATUSES:
        print(f"status must be one of {', '.join(ENTRY_STATUSES)}", file=sys.stderr)
        return USAGE
    if status == "verified" and str(sets.get("verify_exit", "0")) != "0":
        print("verified needs verify_exit=0: exit 4 means the run is still going, record it as in-progress", file=sys.stderr)
        return USAGE
    entry["status"] = status
    if note is not None:
        entry["note"] = note
    if pr:
        entry["pr"] = pr
    for k, v in sets.items():
        entry[k] = v
    entry.setdefault("history", []).append({"at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                            "status": status, "note": note})
    save(path, record)
    print(entry_line(entry))
    return OK


def take(args, flag, many=False):
    values = []
    while flag in args:
        i = args.index(flag)
        if i + 1 >= len(args):
            raise ValueError(f"{flag} needs a value")
        values.append(args[i + 1])
        del args[i:i + 2]
        if not many:
            break
    return values if many else (values[0] if values else None)


def main(argv):
    args = list(argv)
    if not args or args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return OK if args else USAGE
    command = args.pop(0)
    try:
        repo = os.path.abspath(take(args, "--repo") or os.getcwd())
        today_text = take(args, "--today")
        today = datetime.date.fromisoformat(today_text) if today_text else datetime.date.today()
        if command == "plan":
            only = set(take(args, "--only", many=True))
            only |= {a for a in args if not a.startswith("--")}
            root = contract.repo_root(repo)
            path = contract.locate(root)
            if not path:
                print(f"no pothos contract for this repository; run /pothos:plant (expected at {contract.contract_path(root)} "
                      f"or, committed, at {contract.repo_contract_path(root)})", file=sys.stderr)
                return NO_CONTRACT
            return plan(root, contract.load(path), only or None, today)
        if command == "impact":
            if len(args) != 1:
                print("usage: deps.py impact PKG [--repo DIR]", file=sys.stderr)
                return USAGE
            root = contract.repo_root(repo)
            scripts = (read_json(os.path.join(root, "package.json")) or {}).get("scripts") or {}
            print(json.dumps(impact(root, args[0], scripts), indent=2))
            return OK
        if command == "update":
            status, note, pr = take(args, "--status"), take(args, "--note"), take(args, "--pr")
            sets = dict(s.split("=", 1) for s in take(args, "--set", many=True) if "=" in s)
            if len(args) != 2 or not status:
                print("usage: deps.py update RECORD ID --status STATUS [--note TEXT] [--pr URL] [--set KEY=VALUE ...]", file=sys.stderr)
                return USAGE
            return update(args[0], args[1], status, note, pr, sets)
        if command == "summary":
            if len(args) != 1:
                print("usage: deps.py summary RECORD", file=sys.stderr)
                return USAGE
            record = read_json(args[0])
            if record is None:
                print(f"no record at {args[0]}", file=sys.stderr)
                return USAGE
            print(summary_text(record))
            return OK
        if command == "unlock":
            release_lock(contract.repo_root(repo))
            print("lock removed")
            return OK
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return USAGE
    print(f"unknown command '{command}'", file=sys.stderr)
    return USAGE


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
