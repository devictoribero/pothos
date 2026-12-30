#!/usr/bin/env python3
"""Everything CI checks, in one command: the script tests, the skill lint and the manifests.

Usage:
  check.py [NAME ...] [--jobs N]   NAME keeps only the test modules it names (verify or test_verify), without the
                                   lint and the manifests; no NAME runs everything

The tests run in parallel: each class is cut into chunks of a few tests, and every chunk is a `python3 -m unittest`
process of its own. Most of them wait on a child process, so there are more processes than cores. Tests already
own their world (temporary folders, their own POTHOS_HOME), which is what makes this safe.

Exit 0 when everything passes, 1 when anything fails, 64 for an unknown NAME. Standard library only.
"""
import argparse
import concurrent.futures
import json
import os
import subprocess
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(ROOT, "tests")
CHUNK = 4
MANIFESTS = (".claude-plugin/marketplace.json", "plugins/pothos/.claude-plugin/plugin.json",
             "plugins/pothos/shared/contract.schema.json", "plugins/pothos/hooks/hooks.json")


def modules(names):
    """The test modules to run; ValueError for a name that is none of them."""
    found = sorted(f[:-3] for f in os.listdir(TESTS) if f.startswith("test_") and f.endswith(".py"))
    wanted = [n if n.startswith("test_") else f"test_{n}" for n in (os.path.basename(n).removesuffix(".py") for n in names)]
    unknown = [n for n in wanted if n not in found]
    if unknown:
        raise ValueError(f"no such test module: {', '.join(unknown)}")
    return wanted or found


def test_ids(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from test_ids(item)
        else:
            yield item.id()


def chunks(names):
    """Lists of at most CHUNK test ids of one class. A module that does not import gives one chunk that fails."""
    found = []
    for module in names:
        by_class = {}
        for test in test_ids(unittest.defaultTestLoader.loadTestsFromName(module)):
            if test.startswith("unittest.loader._FailedTest"):
                by_class = {module: [module]}
                break
            by_class.setdefault(test.rsplit(".", 1)[0], []).append(test)
        for tests in by_class.values():
            found += [tests[i:i + CHUNK] for i in range(0, len(tests), CHUNK)]
    return found


def run_chunk(tests):
    done = subprocess.run([sys.executable, "-m", "unittest", *tests], cwd=TESTS, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL)
    return tests, done.returncode, done.stderr


def run_tests(names, jobs):
    """Print the output of every chunk that fails, and return how many did."""
    started, work, failed = time.monotonic(), chunks(names), 0
    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        for tests, code, output in pool.map(run_chunk, work):
            if code:
                failed += 1
                print(output)
    count = sum(len(tests) for tests in work)
    print(f"tests: {count} in {time.monotonic() - started:.0f}s with {jobs} processes, "
          + (f"{failed} group(s) failed" if failed else "ok"))
    return failed


def manifest_errors(root=ROOT):
    errors, loaded = [], {}
    for rel in MANIFESTS:
        try:
            with open(os.path.join(root, rel), encoding="utf-8") as fh:
                loaded[rel] = json.load(fh)
        except (OSError, ValueError) as exc:
            errors.append(f"{rel}: {exc}")
    if errors:
        return errors
    market, plugin = loaded[MANIFESTS[0]], loaded[MANIFESTS[1]]
    listed = next((p.get("version") for p in market["plugins"] if p["name"] == plugin["name"]), None)
    if listed != plugin["version"]:
        errors.append(f"marketplace says {listed}, plugin.json says {plugin['version']}")
    return errors


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("names", nargs="*")
    parser.add_argument("--jobs", type=int, default=2 * (os.cpu_count() or 2))
    args = parser.parse_args(argv)
    sys.path.insert(0, TESTS)
    try:
        names = modules(args.names)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 64
    failed = run_tests(names, max(1, args.jobs))
    if not args.names:
        lint = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "lint_skills.py")], capture_output=True, text=True)
        print("skill lint: " + (lint.stdout + lint.stderr).strip())
        errors = manifest_errors()
        print("manifests: " + ("; ".join(errors) or "ok"))
        failed += bool(lint.returncode) + bool(errors)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
