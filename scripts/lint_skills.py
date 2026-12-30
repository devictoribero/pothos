#!/usr/bin/env python3
"""Check every skill in the plugin follows PRINCIPLES.md where a script can tell.

Checks:
- SKILL.md has frontmatter with a name that matches its directory and a description.
- The description fits in 1024 characters, 420 for Pothos's own skills since every session loads all of them, and
  SKILL.md stays under 300 lines (a pinned third-party copy keeps the length its author gave it, since it is never
  edited here).
- Files referenced as references/... or scripts/... from SKILL.md exist.
- The SKILL.md of Pothos's own skills stays under 12000 characters: its paragraphs are single long lines, so the line
  count alone never told how much a session reads.
- hooks/hooks.json parses, and every script a hook command names under ${CLAUDE_PLUGIN_ROOT} exists.
- No file under the plugin matches scripts/forbidden-terms.txt.

Exit 0 when clean, 1 when any check fails. Standard library only.
"""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN = os.path.join(ROOT, "plugins", "pothos")
MAX_SKILL_CHARACTERS = 12000
MAX_SKILL_LINES = 300
MAX_DESCRIPTION = 1024
MAX_OWN_DESCRIPTION = 420
TEXT_EXTENSIONS = (".md", ".json", ".py", ".sh", ".yaml", ".yml", ".txt")


def frontmatter(text):
    match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not match:
        return None
    fields = {}
    for line in match.group(1).splitlines():
        if ":" in line and not line.startswith(" "):
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip().strip('"')
    return fields


def forbidden_patterns():
    with open(os.path.join(ROOT, "scripts", "forbidden-terms.txt"), encoding="utf-8") as fh:
        lines = [l.strip() for l in fh if l.strip() and not l.startswith("#")]
    return [re.compile(l, re.I) for l in lines]


def check_skills():
    errors = []
    skills_dir = os.path.join(PLUGIN, "skills")
    vendored = vendored_paths()
    for name in sorted(os.listdir(skills_dir)):
        skill_dir = os.path.join(skills_dir, name)
        path = os.path.join(skill_dir, "SKILL.md")
        if not os.path.isdir(skill_dir):
            continue
        if not os.path.isfile(path):
            errors.append(f"skills/{name}: missing SKILL.md")
            continue
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        fields = frontmatter(text)
        if fields is None:
            errors.append(f"skills/{name}/SKILL.md: missing frontmatter")
            continue
        if fields.get("name") != name:
            errors.append(f"skills/{name}/SKILL.md: name '{fields.get('name')}' does not match directory")
        description = fields.get("description", "")
        longest = MAX_DESCRIPTION if skill_dir in vendored else MAX_OWN_DESCRIPTION
        if not description:
            errors.append(f"skills/{name}/SKILL.md: missing description")
        elif len(description) > longest:
            errors.append(f"skills/{name}/SKILL.md: description is {len(description)} chars, max {longest}: say what it does "
                          "and when to use it, the rest belongs in the body")
        lines = text.count("\n") + 1
        if lines > MAX_SKILL_LINES and skill_dir not in vendored:
            errors.append(f"skills/{name}/SKILL.md: {lines} lines, max {MAX_SKILL_LINES}; move detail to references/")
        if len(text) > MAX_SKILL_CHARACTERS and skill_dir not in vendored:
            errors.append(f"skills/{name}/SKILL.md: {len(text)} characters, max {MAX_SKILL_CHARACTERS}; move detail to references/")
        local_refs = set()
        for match in re.finditer(r"[^\s`'\"(]*?\b((?:references|scripts)/[\w./-]+\.\w+)", text):
            if "vendor/" not in match.group(0):  # files inside pinned third-party copies are checked by vendor.json
                local_refs.add(match.group(1))
        for ref in sorted(local_refs):
            if not os.path.exists(os.path.join(skill_dir, ref)):
                errors.append(f"skills/{name}/SKILL.md: references missing file {ref}")
    return errors


def check_hooks():
    errors = []
    path = os.path.join(PLUGIN, "hooks", "hooks.json")
    if not os.path.isfile(path):
        return errors
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except ValueError as exc:
        return [f"hooks/hooks.json: not valid JSON ({exc})"]
    for event, groups in (data.get("hooks") or {}).items():
        for group in groups:
            for hook in group.get("hooks") or []:
                command = hook.get("command") or ""
                for match in re.finditer(r"\$\{CLAUDE_PLUGIN_ROOT\}/([^\s\"']+)", command):
                    if not os.path.isfile(os.path.join(PLUGIN, match.group(1))):
                        errors.append(f"hooks/hooks.json: {event} names a missing script {match.group(1)}")
                if hook.get("type") == "command" and not hook.get("timeout"):
                    errors.append(f"hooks/hooks.json: {event} command has no timeout")
    return errors


def vendored_paths():
    with open(os.path.join(PLUGIN, "vendor.json"), encoding="utf-8") as fh:
        data = json.load(fh)
    return [os.path.join(PLUGIN, v["local_path"]) for k, v in data.items() if not k.startswith("_")]


def check_forbidden():
    errors = []
    patterns = forbidden_patterns()
    vendored = vendored_paths()
    for base, _, files in os.walk(PLUGIN):
        if "/evals" in base.replace(PLUGIN, "") or any(base == v or base.startswith(v + os.sep) for v in vendored):
            continue  # eval fixtures and pinned third-party code
        for file in files:
            if not file.endswith(TEXT_EXTENSIONS):
                continue
            path = os.path.join(base, file)
            with open(path, encoding="utf-8", errors="replace") as fh:
                for number, line in enumerate(fh, 1):
                    for pattern in patterns:
                        if pattern.search(line):
                            errors.append(f"{os.path.relpath(path, ROOT)}:{number}: project-specific term /{pattern.pattern}/")
    return errors


def main():
    errors = check_skills() + check_hooks() + check_forbidden()
    for error in errors:
        print(error)
    print("ok" if not errors else f"{len(errors)} problem(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
