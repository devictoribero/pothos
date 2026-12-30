import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "plugins", "pothos", "shared"))
import fast_check  # noqa: E402

SCRIPT = os.path.join(ROOT, "plugins", "pothos", "shared", "fast_check.py")


class Repo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, data):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(json.dumps(data) if isinstance(data, dict) else data)


class FastCheckTest(Repo):
    def test_a_root_check_fast_script_wins_and_names_the_contract_drift(self):
        self.write("package.json", {"scripts": {"check:fast": "turbo run lint type-check"}})
        self.write("pnpm-lock.yaml", "")
        pick = fast_check.discover(self.repo, {"verify": {"fast": "pnpm run type-check", "full": "pnpm run validate"}})
        self.assertEqual(pick["command"], "pnpm run check:fast")
        self.assertEqual(pick["source"], "script")
        self.assertIn("declares `check:fast`", pick["why"])
        self.assertEqual(pick["drift"], "pnpm run type-check")

    def test_a_matching_contract_fast_is_not_drift(self):
        self.write("package.json", {"scripts": {"check:fast": "x"}, "packageManager": "yarn@4.1.0"})
        pick = fast_check.discover(self.repo, {"verify": {"fast": "yarn check:fast", "full": "yarn validate"}})
        self.assertEqual(pick["command"], "yarn check:fast")
        self.assertIsNone(pick["drift"])

    def test_the_contract_fast_comes_second(self):
        self.write("package.json", {"scripts": {"lint": "eslint ."}})
        pick = fast_check.discover(self.repo, {"verify": {"fast": "npm run lint", "full": "npm test"}})
        self.assertEqual(pick["command"], "npm run lint")
        self.assertEqual(pick["source"], "contract")
        self.assertEqual(pick["fallback"], [])

    def test_fallback_lists_each_workspace_with_its_own_scripts(self):
        self.write("package.json", {"name": "shop", "private": True, "workspaces": ["apps/*"],
                                    "scripts": {"validate": "turbo run lint test type-check"}})
        self.write("pnpm-lock.yaml", "")
        self.write("apps/api/package.json", {"name": "@acme/api", "scripts": {"lint": "eslint .", "test:unit": "jest",
                                                                             "type-check": "tsc --noEmit"}})
        self.write("apps/web/package.json", {"name": "@acme/web", "devDependencies": {"vitest": "1"},
                                             "scripts": {"lint": "eslint .", "test": "vitest run", "typecheck": "tsc"}})
        self.write("apps/docs/package.json", {"name": "docs", "scripts": {"build": "astro build"}})
        pick = fast_check.discover(self.repo, {"verify": {"full": "pnpm run validate"}})
        self.assertIsNone(pick["command"])
        self.assertEqual(pick["source"], "fallback")
        self.assertEqual([s["path"] for s in pick["fallback"]], ["apps/api", "apps/web"])
        api, web = pick["fallback"]
        self.assertEqual(api["lint"], "pnpm --filter @acme/api lint")
        self.assertEqual(api["unit"], "pnpm --filter @acme/api test:unit")
        self.assertTrue(api["jest"])
        self.assertEqual(api["typecheck"], "pnpm --filter @acme/api type-check")
        self.assertFalse(web["jest"])
        self.assertEqual(web["typecheck"], "pnpm --filter @acme/web typecheck")

    def test_pnpm_workspace_yaml_is_read(self):
        self.write("package.json", {"name": "shop"})
        self.write("pnpm-workspace.yaml", "packages:\n  - 'packages/*'\n  - apps/mobile\n")
        self.write("packages/core/package.json", {"name": "core", "scripts": {"test": "jest"}})
        self.write("apps/mobile/package.json", {"name": "mobile", "scripts": {"lint": "eslint ."}})
        pick = fast_check.discover(self.repo, {"verify": {"full": "pnpm test"}})
        self.assertEqual([s["path"] for s in pick["fallback"]], ["packages/core", "apps/mobile"])
        self.assertEqual(pick["fallback"][0]["unit"], "pnpm --filter core test")

    def test_a_single_package_falls_back_to_its_root_scripts(self):
        self.write("package.json", {"name": "ledger", "scripts": {"lint": "eslint .", "test:unit": "jest", "type-check": "tsc"}})
        self.write("package-lock.json", "{}")
        pick = fast_check.discover(self.repo, {"verify": {"full": "npm run validate"}})
        self.assertEqual(pick["fallback"], [{"path": ".", "name": "ledger", "lint": "npm run lint", "unit": "npm run test:unit",
                                             "jest": True, "typecheck": "npm run type-check",
                                             "scripts": ["lint", "test:unit", "type-check"]}])

    def test_nothing_to_run_is_reported_as_none(self):
        self.write("package.json", {"name": "site", "scripts": {"build": "astro build"}})
        pick = fast_check.discover(self.repo, {"verify": {"full": "npm run build"}})
        self.assertEqual(pick["source"], "none")
        self.assertEqual(pick["fallback"], [])
        self.assertEqual(fast_check.discover(self.repo, {})["source"], "none")  # no package.json at all

    def test_cli_prints_the_pick(self):
        self.write("package.json", {"scripts": {"check:fast": "x"}})
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        out = subprocess.run([sys.executable, SCRIPT, self.repo], capture_output=True, text=True, check=True,
                             env={**os.environ, "POTHOS_HOME": os.path.join(self.repo, ".home")})
        self.assertEqual(json.loads(out.stdout)["command"], "npm run check:fast")


# Stands in for every package manager: logs how it was called and fails when the call names a script in $FAIL.
FAKE_PM = """#!/bin/sh
echo "$(basename "$0") $*" >> "$LOG"
case "$*" in *"$FAIL"*) echo "boom: $FAIL"; exit 1;; esac
echo "$OUTPUT"
"""


class RunTest(Repo):
    def setUp(self):
        super().setUp()
        self.outside = tempfile.TemporaryDirectory()
        for pm in ("npm", "pnpm", "yarn"):
            path = os.path.join(self.outside.name, pm)
            with open(path, "w") as fh:
                fh.write(FAKE_PM)
            os.chmod(path, 0o755)
        self.log = os.path.join(self.outside.name, "log")
        self.write("package.json", {"name": "shop", "workspaces": ["apps/*"], "scripts": {"lint": "eslint ."}})
        self.write("apps/api/package.json", {"name": "@acme/api", "scripts": {"lint": "eslint", "test:unit": "jest", "type-check": "tsc"}})
        self.write("apps/web/package.json", {"name": "web", "scripts": {"test": "vitest run"}})
        for file in ("apps/api/src/a.ts", "apps/api/src/old.ts", "apps/web/b.tsx", "scripts/c.js"):
            self.write(file, "1")
        self.git("init", "-q", "-b", "main")
        self.commit()

    def tearDown(self):
        self.outside.cleanup()
        super().tearDown()

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=self.repo, check=True)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "change")

    def run_check(self, fail="none", output="ok"):
        """(exit code, output, the package manager calls it made)."""
        open(self.log, "w").close()
        out = subprocess.run([sys.executable, SCRIPT, "run", self.repo], capture_output=True, text=True, env={
            **os.environ, "POTHOS_HOME": self.outside.name, "LOG": self.log, "FAIL": fail, "OUTPUT": output,
            "PATH": self.outside.name + os.pathsep + os.environ["PATH"]})
        with open(self.log) as fh:
            return out.returncode, out.stdout + out.stderr, fh.read().splitlines()

    def test_only_packages_with_a_changed_code_file_run_with_paths_inside_the_package(self):
        self.write("apps/api/src/a.ts", "2")
        self.write("apps/web/README.md", "docs")
        code, out, calls = self.run_check()
        self.assertEqual((code, calls), (0, [
            "npm run lint --workspace apps/api -- src/a.ts",
            "npm run test:unit --workspace apps/api -- --findRelatedTests src/a.ts --passWithNoTests",
            "npm run type-check --workspace apps/api"]), out)
        self.assertIn("changed since the last commit: 1 in apps/api", out)
        self.assertTrue(out.rstrip().endswith("fast check: green"), out)

    def test_pnpm_gets_no_separator_since_jest_would_read_the_flags_after_it_as_test_names(self):
        self.write("pnpm-lock.yaml", "")
        self.write("apps/api/src/a.ts", "2")
        self.assertIn("pnpm --filter @acme/api test:unit --findRelatedTests src/a.ts --passWithNoTests", self.run_check()[2])

    def test_every_step_runs_after_one_fails_and_the_failure_shows_its_output(self):
        self.write("apps/api/src/a.ts", "2")
        self.write("apps/web/b.tsx", "2")
        self.write("scripts/new file.js", "2")
        code, out, calls = self.run_check(fail="test:unit")
        self.assertEqual((code, len(calls)), (1, 5), out)
        self.assertIn("npm run lint -- scripts/new file.js", calls)
        self.assertIn("npm run test --workspace apps/web", calls)
        self.assertIn("  boom: test:unit", out)
        self.assertTrue(out.rstrip().endswith("fast check: red (apps/api test:unit)"), out)

    def test_a_deleted_file_still_runs_the_tests_and_the_type_check(self):
        os.remove(os.path.join(self.repo, "apps/api/src/old.ts"))
        self.assertEqual(self.run_check()[2], ["npm run test:unit --workspace apps/api", "npm run type-check --workspace apps/api"])

    def test_a_clean_tree_checks_what_the_branch_changed(self):
        self.assertIn("nothing to check", self.run_check()[1])
        self.git("checkout", "-q", "-b", "feature")
        self.write("apps/web/b.tsx", "2")
        self.commit()
        code, out, calls = self.run_check()
        self.assertEqual((code, calls), (0, ["npm run test --workspace apps/web"]))
        self.assertIn("changed since the base branch: 1 in apps/web", out)

    def test_a_green_run_without_related_tests_says_so(self):
        self.write("apps/api/src/a.ts", "2")
        self.assertIn("no test covers these files", self.run_check(output="No tests found, exiting with code 0")[1])

    def test_a_command_the_repository_names_runs_as_it_is(self):
        self.write("package.json", {"scripts": {"check:fast": "x"}})
        self.assertEqual(self.run_check()[2], ["npm run check:fast"])
        self.assertEqual(self.run_check(fail="check:fast")[0], 1)

    def test_nothing_to_run_exits_3(self):
        self.write("package.json", {"name": "site"})
        self.assertEqual(self.run_check()[0], 3)


if __name__ == "__main__":
    unittest.main()
