#!/usr/bin/env python3
"""Inspect a repository and print what plant needs to draft a contract, as JSON.

Usage: detect.py [REPO_DIR] [--in-repo]

--in-repo compares the contract the repository commits, even when a private one replaces it here.

Only reports facts found on disk, plus one bounded call to the origin remote for its default
branch when the clone does not know it. It never guesses a command that is not declared
somewhere, so the model drafting the contract cannot invent one either.
Standard library only.
"""
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "shared"))
import contract  # noqa: E402
import fast_check  # noqa: E402
import ui_check  # noqa: E402
from contract import PR_TEMPLATES  # noqa: E402
from paths import matches_any  # noqa: E402

LOCKFILES = [
    ("pnpm-lock.yaml", "pnpm"),
    ("yarn.lock", "yarn"),
    ("bun.lock", "bun"),
    ("bun.lockb", "bun"),
    ("package-lock.json", "npm"),
]

# Script names grouped by role, most specific first. Matching is exact on the script name.
ROLES = {
    "aggregate": ["verify", "validate", "check", "ci", "precommit", "pre-commit"],
    "fast": ["verify:fast", "check:fast", "type-check:fast", "typecheck:fast"],
    "typecheck": ["type-check", "typecheck", "types:check", "check-types", "tsc", "types"],
    "lint": ["lint", "lint:check", "eslint"],
    "format": ["format:check", "pretty", "prettier:check", "format"],
    "test": ["test", "test:unit", "unit", "vitest", "jest"],
    "component": ["test:component", "test:components"],
    "e2e": ["e2e", "test:e2e", "e2e:smoke", "test:e2e:smoke", "cypress:run", "playwright"],
    "dev": ["dev", "start", "local:dev", "serve", "develop"],
    "dev_mocked": ["dev:mock", "dev:mocked", "local:mock", "dev:seeded", "mock"],
    "setup": ["setup", "bootstrap", "postinstall", "generate", "codegen", "db:generate", "prisma:generate"],
}

DOC_CANDIDATES = {
    "glossary": ["GLOSSARY.md", "docs/GLOSSARY.md", "docs/glossary.md", "CONTEXT.md", "docs/CONTEXT.md"],
    "decisions": ["docs/decisions", "docs/adr", "docs/adrs", "docs/architecture/decisions", "adr"],
    "specs": ["docs/specs", "specs"],
    "prd": ["docs/prd", "docs/prds", "prd"],
}


E2E_CONFIGS = {
    "cypress": ["cypress.config.ts", "cypress.config.js", "cypress.config.mjs", "cypress.json"],
    "playwright": ["playwright.config.ts", "playwright.config.js", "playwright.config.mjs"],
    "maestro": [".maestro"],
    "detox": [".detoxrc.js", ".detoxrc.json", "detox.config.js"],
}

# Mutation tools, by the config file that declares them, at the root or in a monorepo app. Stryker is the only one
# Pothos knows; another tool is set by hand in the contract.
MUTATION_CONFIGS = {
    "stryker": ["stryker.config.js", "stryker.config.mjs", "stryker.config.cjs", "stryker.config.json",
                "stryker.conf.js", "stryker.conf.json"],
}
# The folder each tool leaves inside the repository, which the ignore file should name.
MUTATION_TEMP_FOLDERS = {"stryker": ".stryker-tmp"}
STRYKER_PACKAGE = "@stryker-mutator/core"

TRACKER_PATTERNS = {
    "jira": re.compile(r"atlassian\.net|\bjira\b", re.I),
    "linear": re.compile(r"linear\.app|\blinear\b", re.I),
}
JIRA_KEY = re.compile(r"\b([A-Z][A-Z0-9]{1,9})-\d+\b")


def run(cmd, cwd):
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None


def run_remote(cmd, cwd):
    """The one command that leaves the disk: bounded, and never waiting for credentials at a terminal."""
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=True, timeout=5,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}).stdout.strip()
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError):
        return None


def read(path):
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as fh:
            return fh.read()
    except OSError:
        return None


def find_upwards_of_depth(root, names, depth=2):
    """Relative paths of files or folders named in `names`, at most `depth` folders deep, skipping dependencies."""
    found = []
    for base, dirs, files in os.walk(root):
        rel = os.path.relpath(base, root)
        level = 0 if rel == "." else rel.count(os.sep) + 1
        dirs[:] = [d for d in dirs if d not in ("node_modules", ".git") and level < depth]
        for name in set(names) & (set(files) | set(dirs)):
            found.append(name if rel == "." else os.path.join(rel, name))
    return sorted(found)


def workspace_globs(root, pkg):
    globs = []
    text = read(os.path.join(root, "pnpm-workspace.yaml")) or ""
    in_packages = False
    for line in text.splitlines():
        if re.match(r"^packages:\s*$", line):
            in_packages = True
        elif in_packages and re.match(r"^\s*-\s*", line):
            globs.append(re.sub(r"^\s*-\s*", "", line).strip().strip("'\""))
        elif in_packages and line.strip() and not line.startswith(" "):
            in_packages = False
    workspaces = (pkg or {}).get("workspaces")
    if isinstance(workspaces, dict):
        workspaces = workspaces.get("packages")
    globs += [g for g in workspaces or [] if isinstance(g, str)]
    return [g for g in globs if not g.startswith("!")]


def app_kind(manifest):
    """A hint for the screenshots question, from the app's dependencies. The user decides."""
    deps = {**(manifest.get("dependencies") or {}), **(manifest.get("devDependencies") or {})}
    if deps.keys() & {"expo", "react-native"}:
        return "mobile"
    if deps.keys() & {"next", "vite", "react-dom", "astro", "@remix-run/react", "nuxt", "@sveltejs/kit", "@angular/core"}:
        return "web"
    return "other"


def workspace_command(pm, name, rel, script):
    """A command run from the repository root that starts one workspace package's script."""
    return {"pnpm": f"pnpm --filter {name} {script}", "yarn": f"yarn workspace {name} {script}",
            "bun": f"bun run --filter {name} {script}"}.get(pm, f"npm run {script} --workspace {rel}")


def workspace_manifests(root, pkg):
    """(folder, package.json) of every workspace package."""
    found = []
    for pattern in workspace_globs(root, pkg):
        base = pattern.rstrip("/").removesuffix("/*").removesuffix("/**")
        folders = [base] if base == pattern.rstrip("/") else [
            os.path.join(base, d) for d in sorted(os.listdir(os.path.join(root, base))) if os.path.isdir(os.path.join(root, base, d))
        ] if os.path.isdir(os.path.join(root, base)) else []
        for rel in folders:
            text = read(os.path.join(root, rel, "package.json"))
            try:
                manifest = json.loads(text) if text else None
            except ValueError:
                manifest = None
            if isinstance(manifest, dict):
                found.append((rel, manifest))
    return found


def workspace_apps(root, pkg, pm):
    """Every workspace package with a package.json: its folder, name, start scripts and kind."""
    apps = []
    for rel, manifest in workspace_manifests(root, pkg):
        name = manifest.get("name") or os.path.basename(rel)
        scripts = manifest.get("scripts") or {}
        dev = [n for n in ROLES["dev_mocked"] + ROLES["dev"] if n in scripts]
        apps.append({"path": rel, "package": name, "kind": app_kind(manifest),
                     "dev_scripts": [{"script": n, "command": workspace_command(pm, name, rel, n), "body": scripts[n]} for n in dev]})
    return apps


SKIP_DIRS = {"__tests__", "__mocks__", "test-utils", "node_modules", ".git", "dist", "build", ".next", ".expo", "coverage", "storybook-static", "ios", "android", "vendor"}
COMPONENT_DIR_NAMES = {"components", "ui", "primitives", "design-system", "designsystem", "common"}
COMPONENT_EXTS = (".tsx", ".jsx", ".vue", ".svelte", ".astro")
TOKEN_FILE = re.compile(r"^(tokens?|design-tokens|theme|themes|variables|colors|palette)(\.[\w-]+)*\.(css|scss|ts|tsx|js|mjs|json)$|"
                        r"^tailwind\.config\.(js|cjs|mjs|ts)$|\.tokens\.json$", re.I)
ICON_PACKAGES = ui_check.ICON_PACKAGES
TOKEN_DIR_NAMES = {"tokens", "design-tokens", "theme", "themes"}
# A components folder below one of these belongs to one feature or route, not to the shared UI.
FEATURE_SCOPE = re.compile(r"(^|/)(features?|modules|domains|pages|routes|screens|views)/[^/]+/", re.I)
CUSTOM_PROPERTY = re.compile(r"^\s*--[\w-]+\s*:", re.M)


def declares_tokens(path):
    """A stylesheet that defines the theme: a Tailwind @theme block or at least ten custom properties."""
    text = read(path) or ""
    return "@theme" in text or len(CUSTOM_PROPERTY.findall(text)) >= 10


STORYBOOK_SCRIPTS = ["storybook", "storybook:dev", "dev:storybook", "sb"]
SOURCE_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".vue", ".svelte")


def walk(root, depth):
    """(relative folder, dirs, files) up to `depth` folders deep, skipping dependencies and build output."""
    for base, dirs, files in os.walk(root):
        rel = os.path.relpath(base, root)
        level = 0 if rel == "." else rel.count(os.sep) + 1
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith(".") or d == ".storybook")
        if level >= depth:
            dirs[:] = []
        yield ("" if rel == "." else rel), dirs, files


SCREEN_DIR_NAMES = {"screens", "pages"}
EXPO_LAYOUT = re.compile(r"^_layout\.(tsx|jsx|ts|js)$")
CAPTURE_SCRIPTS = ["screenshot", "screenshots"]
COPY_EXTS = (".ts", ".js", ".mjs", ".json", ".json5", ".yml", ".yaml", ".po", ".properties", ".arb")
# ISO 639-1, so that a folder of short names such as db.ts and ui.ts is not taken for copy.
LANGUAGE_CODES = set("""aa ab ae af ak am an ar as av ay az ba be bg bh bi bm bn bo br bs ca ce ch co cr cs cu cv cy da de dv dz ee
el en eo es et eu fa ff fi fj fo fr fy ga gd gl gn gu gv ha he hi ho hr ht hu hy hz ia id ie ig ii ik io is it iu ja jv ka kg ki kj
kk kl km kn ko kr ks ku kv kw ky la lb lg li ln lo lt lu lv mg mh mi mk ml mn mr ms mt my na nb nd ne ng nl nn no nr nv ny oc oj om
or os pa pi pl ps pt qu rm rn ro ru rw sa sc sd se sg si sk sl sm sn so sq sr ss st su sv sw ta te tg th ti tk tl tn to tr ts tt tw
ty ug uk ur uz ve vi vo wa wo xh yi yo za zh zu""".split())


def is_language(name):
    """A language code, with or without a region or script: es, pt-BR, zh_Hans."""
    match = re.match(r"^([a-z]{2})(?:[-_][A-Za-z0-9]{2,8})?$", name)
    return bool(match) and match.group(1) in LANGUAGE_CODES


def screen_patterns(folders):
    """Folders of screens as the contract would name them: siblings such as features/cart/screens and
    features/home/screens become one glob, features/*/screens, and a folder inside another is left out."""
    outer = [f for f in folders if not any(f.startswith(other + "/") for other in folders)]
    groups = {}
    for folder in outer:
        parent, name = os.path.split(folder)
        above = os.path.dirname(parent)
        groups.setdefault(f"{above}/*/{name}" if above else folder, []).append(folder)
    return sorted(pattern if len(members) > 1 else members[0] for pattern, members in groups.items())


def screen_facts(root, manifests):
    """Candidates for ui.screens: folders named screens or pages that hold components, and the layouts of an Expo
    Router app, whose routes live under app/ or src/app/."""
    folders = []
    for rel, _, _ in walk(root, 6):
        name = os.path.basename(rel).lower()
        extensions = COMPONENT_EXTS + ((".js",) if name == "screens" else ())
        if name in SCREEN_DIR_NAMES and any(f.endswith(extensions) for _, _, fs in walk(os.path.join(root, rel), 3) for f in fs):
            folders.append(rel)
    layouts = set()
    for rel, manifest in manifests:
        if "expo-router" not in {**(manifest.get("dependencies") or {}), **(manifest.get("devDependencies") or {})}:
            continue
        for routes in ("app", "src/app"):
            base = os.path.join(rel, routes) if rel else routes
            found = [f for _, _, fs in walk(os.path.join(root, base), 6) for f in fs if EXPO_LAYOUT.match(f)]
            layouts |= {f"{base}/**/{name}" for name in found}
    return screen_patterns(folders) + sorted(layouts)


def locale_facts(root):
    """Candidates for ui.locales and ui.languages: a folder with one file per language (es.ts, ca.json), or with one folder
    per language (es/common.json), which the contract writes with `{lang}`. At least two languages, and nothing else in
    the folder but an index, types and tests. The codes are sorted: which one comes first is the person's answer."""
    found = []
    for rel, dirs, files in walk(root, 6):
        stems = {f.split(".")[0] for f in files if f.endswith(COPY_EXTS) and not re.search(r"\.(d|test|spec)\.[^.]+$", f)} - {"index", "types"}
        if len(stems) > 1 and all(map(is_language, stems)):
            found.append({"path": rel or ".", "languages": sorted(stems)})
        elif rel and len(dirs) > 1 and all(map(is_language, dirs)):
            extensions = sorted({os.path.splitext(f)[1] for d in dirs for f in os.listdir(os.path.join(root, rel, d)) if f.endswith(COPY_EXTS)})
            found += [{"path": f"{rel}/{{lang}}/*{ext}", "languages": sorted(dirs)} for ext in extensions]
    return found


def quiet_command(root, pkg, pm, rel, name, script):
    """A script run from the repository root whose stdout is the script's alone. evidence reads every line a capture
    command prints as an image path, and package managers print a header there unless told not to. npm also needs `--`
    before the arguments evidence adds, or it takes `--lang` and `--out` for its own."""
    if pm == "pnpm":
        return f"pnpm --silent --filter {name} {script}" if rel else f"pnpm --silent run {script}"
    if pm == "yarn":
        modern = os.path.exists(os.path.join(root, ".yarnrc.yml")) or re.match(r"yarn@([2-9]|\d\d)", str((pkg or {}).get("packageManager", "")))
        if modern:  # prints no header, and has no --silent
            return f"yarn workspace {name} {script}" if rel else f"yarn {script}"
        return f"yarn --silent --cwd {rel} {script}" if rel else f"yarn --silent {script}"
    if pm == "bun":
        return f"bun run --silent --cwd {rel} {script}" if rel else f"bun run --silent {script}"
    return f"npm run --silent {script}" + (f" --workspace {rel}" if rel else "") + " --"


def capture_facts(root, pkg, pm):
    """Candidates for run.capture, or an app's capture: a declared script named screenshot or screenshots."""
    found = []
    for rel, manifest in all_manifests(root, pkg):
        scripts = manifest.get("scripts") or {}
        script = next((name for name in CAPTURE_SCRIPTS if name in scripts), None)
        if script:
            name = manifest.get("name") or os.path.basename(rel)
            found.append({"command": quiet_command(root, pkg, pm, rel, name, script), "body": scripts[script], "declared_in": rel or "."})
    return found


def all_manifests(root, pkg):
    """(folder, package.json) of the root, as "", and of every workspace package."""
    return [("", pkg or {})] + (workspace_manifests(root, pkg) if pkg else [])


def ui_facts(root, pkg, pm):
    """Facts plant needs for the contract's ui section. Candidates only: the model and the user choose."""
    manifests = all_manifests(root, pkg)
    folders, tokens, storybook_dirs, sources = [], [], [], []
    for rel, dirs, files in walk(root, 6):
        name = os.path.basename(rel).lower()
        if rel and name in COMPONENT_DIR_NAMES:
            count = sum(1 for _, _, fs in walk(os.path.join(root, rel), 3) for f in fs if f.endswith(COMPONENT_EXTS))
            if count:
                scoped = bool(FEATURE_SCOPE.search(rel))
                folders.append({"path": rel, "component_files": count, "feature_scoped": scoped})
        if rel and name in TOKEN_DIR_NAMES and any(f.endswith(SOURCE_EXTS + (".css", ".scss", ".json")) for _, _, fs in walk(os.path.join(root, rel), 2) for f in fs):
            tokens.append(rel)
        if os.path.basename(rel) == ".storybook":
            storybook_dirs.append(rel)
        for f in files:
            path = os.path.join(rel, f) if rel else f
            if TOKEN_FILE.search(f) or (f.endswith((".css", ".scss")) and declares_tokens(os.path.join(root, path))):
                tokens.append(path)
            if f.endswith(SOURCE_EXTS) and len(sources) < 5000:
                sources.append(path)
    declared = {}
    for rel, manifest in manifests:
        deps = {**(manifest.get("dependencies") or {}), **(manifest.get("devDependencies") or {})}
        for package in ICON_PACKAGES:
            if package in deps:
                declared.setdefault(package, []).append(rel or ".")
    imports = {package: 0 for package in declared}
    for path in sources:
        text = read(os.path.join(root, path)) or ""
        for package in declared:
            imports[package] += len(re.findall(r"""from\s+['"]""" + re.escape(package) + r"""(?:/[^'"]*)?['"]|require\(['"]""" + re.escape(package), text))
    preview = []
    for rel, manifest in manifests:
        scripts = manifest.get("scripts") or {}
        for script in STORYBOOK_SCRIPTS:
            if script in scripts:
                command = f"{runner_prefix(pm)} {script}" if not rel else workspace_command(pm, manifest.get("name") or os.path.basename(rel), rel, script)
                port = re.search(r"(?:-p|--port)[ =](\d+)", scripts[script])
                preview.append({"command": command, "body": scripts[script], "url": f"http://localhost:{port.group(1)}" if port else None})
                break
    return {
        "component_folders": sorted(folders, key=lambda f: (f["feature_scoped"], -f["component_files"])),
        "token_files": sorted(t for t in tokens if not any(t.startswith(other + "/") for other in tokens)),
        "icon_packages": [{"package": p, "declared_in": declared[p], "imports": imports[p]} for p in sorted(declared, key=lambda p: -imports[p])],
        "storybook_config": storybook_dirs,
        "preview_scripts": preview,
        "screens": screen_facts(root, manifests),
        "locales": locale_facts(root),
    }


# Bots that already open dependency pull requests, by their config file. update-dependencies reads their pull
# requests and leaves to them what they do.
DEPENDENCY_BOTS = {
    "renovate": ["renovate.json", "renovate.json5", ".renovaterc", ".renovaterc.json", ".github/renovate.json", ".github/renovate.json5"],
    "dependabot": [".github/dependabot.yml", ".github/dependabot.yaml"],
}
DEPENDENCY_POLICY = ["docs/dependencies.md", "docs/DEPENDENCIES.md", "DEPENDENCIES.md"]


def dependency_bots(root):
    return sorted(bot for bot, paths in DEPENDENCY_BOTS.items() if any(os.path.exists(os.path.join(root, p)) for p in paths))


def mutation_tools(root, pkg):
    """Mutation tools declared on disk, sorted. Only what a config file or manifest says; never a guess."""
    tools = {tool for tool, files in MUTATION_CONFIGS.items() if find_upwards_of_depth(root, files)}
    deps = {**((pkg or {}).get("dependencies") or {}), **((pkg or {}).get("devDependencies") or {})}
    if STRYKER_PACKAGE in deps:
        tools.add("stryker")
    return sorted(tools)


def mutation_temp_ignored(root, tools):
    """Whether .gitignore names the temp folder of every detected tool, or a parent of it. None without a tool."""
    if not tools:
        return None
    lines = [line.strip() for line in (read(os.path.join(root, ".gitignore")) or "").splitlines()]
    ignored = {re.sub(r"^(\*\*/|/)|/$", "", line) for line in lines if line and not line.startswith("#")}

    def covered(folder):
        parts = folder.split("/")
        return any("/".join(parts[:n]) in ignored for n in range(1, len(parts) + 1))

    return all(covered(MUTATION_TEMP_FOLDERS[tool]) for tool in tools)


def default_branch(root):
    head = run(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], root)
    if head and "/" in head:
        return head.split("/", 1)[1]
    symref = run_remote(["git", "ls-remote", "--symref", "origin", "HEAD"], root)
    match = re.search(r"ref: refs/heads/(\S+)\s+HEAD", symref or "")
    if match:
        return match.group(1)
    for name in ("main", "master"):
        if run(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"], root) is not None:
            return name
    current = run(["git", "symbolic-ref", "--short", "HEAD"], root)  # unborn branch in a repo with no commits
    return current if current in ("main", "master") else None


def runner_prefix(pm):
    return {"npm": "npm run", "pnpm": "pnpm run", "yarn": "yarn", "bun": "bun run"}.get(pm, "npm run")


def fast_drift(root, data):
    """The contract's verify.fast against the root `check:fast` script, picked by the code the session context uses, so
    the two agree. Only when the script exists: without it verify.fast is the repository's choice."""
    pick = fast_check.discover(root, data)
    named = (data.get("verify") or {}).get("fast")
    if pick["source"] != "script" or named == pick["command"]:
        return []
    return [{"field": "verify.fast", "contract": named, "proposed": pick["command"],
             "why": pick["why"] + (", and the contract names another command" if named else ", and the contract has no `verify.fast`")}]


def pattern_drift(root, data):
    """The globs and `{lang}` patterns of ui.screens and ui.locales that match no file any more. `contract.py validate
    --strict` only looks at the folder before the first wildcard, and at plain paths, which it reports itself."""
    run_section = data.get("run") if isinstance(data.get("run"), dict) else {}
    apps = run_section.get("apps") if isinstance(run_section.get("apps"), list) else []
    sections = [("ui", data.get("ui"))] + [(f"run.apps[{i}].ui", app.get("ui")) for i, app in enumerate(apps) if isinstance(app, dict)]
    patterns = [(f"{where}.{key}[{i}]", pattern) for where, ui in sections if isinstance(ui, dict) for key in ("screens", "locales")
                for i, pattern in enumerate(ui.get(key) if isinstance(ui.get(key), list) else [])
                if isinstance(pattern, str) and re.search(r"[*?]|\{lang\}", pattern)]
    if not patterns:
        return []
    files = []
    for base, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in ("node_modules", ".git")]
        files += [os.path.relpath(os.path.join(base, name), root) for name in names]
    return [{"field": field, "contract": pattern, "proposed": None, "why": "no file in the repository matches it"}
            for field, pattern in patterns if not any(matches_any(f, [pattern]) for f in files)]


def contract_drift(root, path):
    """Where the contract in use no longer agrees with the repository, each with the value that fixes it when
    there is only one. Only what this script can settle by itself; plant's audit mode compares the rest. Empty without a
    contract, with one that cannot be read (`contract.py validate` says why), and under `workflow: repo`, which reads no
    fast check."""
    try:
        data = contract.load(path) if path else None
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict) or data.get("workflow") == "repo" or not isinstance(data.get("verify") or {}, dict):
        return []
    return fast_drift(root, data) + pattern_drift(root, data)


def detect(root, in_repo=False):
    root = os.path.abspath(root)
    exists = lambda rel: os.path.exists(os.path.join(root, rel))
    report = {"root": root}

    pm = next((name for lock, name in LOCKFILES if exists(lock)), None)
    pkg_text = read(os.path.join(root, "package.json"))
    pkg = None
    if pkg_text:
        try:
            pkg = json.loads(pkg_text)
        except ValueError as exc:
            report["package_json_error"] = str(exc)
    if pkg and not pm:
        declared = str(pkg.get("packageManager", ""))
        pm = declared.split("@")[0] or "npm"
    report["package_manager"] = pm
    report["monorepo"] = bool(exists("pnpm-workspace.yaml") or (pkg and pkg.get("workspaces")))

    scripts = (pkg or {}).get("scripts", {})
    report["scripts"] = scripts
    prefix = runner_prefix(pm)
    candidates = {}
    for role, names in ROLES.items():
        found = [n for n in names if n in scripts]
        if found:
            candidates[role] = [{"script": n, "command": f"{prefix} {n}", "body": scripts[n]} for n in found]
    report["candidates"] = candidates
    # Same app started against different backends: local:dev, local:demo, start:staging...
    env_scripts = [n for n in scripts if re.match(r"^(local|dev|start|serve):[a-z][\w-]*$", n) and not re.search(r"mock|seed", n)]
    report["apps"] = workspace_apps(root, pkg, pm) if report["monorepo"] else []
    report["environment_variants"] = [{"script": n, "name": n.split(":", 1)[1], "command": f"{prefix} {n}"} for n in env_scripts]
    report["other_build_files"] = [f for f in ["Makefile", "justfile", "Taskfile.yml", "pyproject.toml", "go.mod", "Cargo.toml"] if exists(f)]

    report["agent_files"] = {
        name: {"exists": exists(name), "symlink_to": os.readlink(os.path.join(root, name)) if os.path.islink(os.path.join(root, name)) else None}
        for name in ["AGENTS.md", "CLAUDE.md"]
    }
    report["docs"] = {key: [p for p in paths if exists(p)] for key, paths in DOC_CANDIDATES.items()}
    report["pr_template"] = next((p for p in PR_TEMPLATES if exists(p)), None)
    e2e_found = {tool: find_upwards_of_depth(root, files) for tool, files in E2E_CONFIGS.items()}
    report["e2e_tools"] = [tool for tool, paths in e2e_found.items() if paths]
    report["e2e_config_paths"] = sorted(p for paths in e2e_found.values() for p in paths)
    report["mutation_tools"] = mutation_tools(root, pkg)
    report["mutation_temp_ignored"] = mutation_temp_ignored(root, report["mutation_tools"])
    report["dependency_bots"] = dependency_bots(root)
    report["dependency_policy"] = next((p for p in DEPENDENCY_POLICY if exists(p)), None)

    workflows_dir = os.path.join(root, ".github", "workflows")
    ci = []
    if os.path.isdir(workflows_dir):
        for name in sorted(os.listdir(workflows_dir)):
            if name.endswith((".yml", ".yaml")):
                text = read(os.path.join(workflows_dir, name)) or ""
                positions = {}
                for script in scripts:
                    if script in ("test", "start"):  # npm test / npm start need no "run"
                        pattern = rf"(?:\brun:|&&|;)?\s*(?:npm(?:\s+run)?|pnpm(?:\s+run)?|yarn|bun\s+run)\s+{script}(\s|$|\")"
                    else:
                        pattern = rf"(?:npm\s+run|pnpm(?:\s+run)?|yarn|bun\s+run)\s+{re.escape(script)}(\s|$|\")"
                    match = re.search(pattern, text)
                    if match:
                        positions[script] = match.start()
                used = sorted(positions, key=positions.get)
                first_check = min(positions.values()) if positions else len(text)
                # Steps CI runs before its first check: installs and code generation a fresh checkout needs.
                setup = [m.group(1).strip() for m in re.finditer(r"^\s*-?\s*run:\s*(.+)$", text[:first_check], re.M)
                         if re.search(r"install|\bci\b|generate|codegen|prisma|build:types", m.group(1))]
                ci.append({"file": f".github/workflows/{name}", "scripts_used_in_order": used, "setup_steps": setup})
    report["ci"] = ci

    # Word hits only: "we do not use Jira" also matches. The model reads the files to decide.
    hint_text = "\n".join(filter(None, [read(os.path.join(root, f)) for f in ["AGENTS.md", "CLAUDE.md", "README.md"]]))
    trackers = [kind for kind, pattern in TRACKER_PATTERNS.items() if pattern.search(hint_text)]
    report["tracker_hints"] = {
        "words_found": trackers,
        "issue_keys": sorted({m for m in JIRA_KEY.findall(hint_text) if m not in {"UTF", "ISO", "RFC", "HTTP", "SHA"}})[:5],
        "git_remote": run(["git", "remote", "get-url", "origin"], root),
        "local_dir": next((d for d in [".scratch", "docs/plans"] if exists(d)), None),
    }
    report["ui"] = ui_facts(root, pkg, pm)
    report["capture_scripts"] = capture_facts(root, pkg, pm)
    report["default_branch"] = default_branch(root)

    contract_script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "shared", "contract.py")
    which = ["--repo", root] + (["--in-repo"] if in_repo else [])
    path = run([sys.executable, contract_script, "path", *which], root)
    report["contract_path"] = path
    report["existing_contract"] = run([sys.executable, contract_script, "locate", *which], root)
    report["contract_drift"] = contract_drift(root, report["existing_contract"])
    return report


if __name__ == "__main__":
    arguments = [a for a in sys.argv[1:] if a != "--in-repo"]
    target = arguments[0] if arguments else "."
    if not os.path.isdir(target):
        print(f"not a directory: {target}", file=sys.stderr)
        sys.exit(64)
    print(json.dumps(detect(target, in_repo="--in-repo" in sys.argv[1:]), indent=2))
