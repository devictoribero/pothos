import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("vendor_sync", os.path.join(ROOT, "scripts", "vendor_sync.py"))
vendor_sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vendor_sync)


class OverridesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "SKILL.md")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, text):
        with open(self.path, "w") as fh:
            fh.write(text)

    def read(self):
        with open(self.path) as fh:
            return fh.read()

    def test_model_invocable_drops_the_flag_and_keeps_the_body(self):
        self.write('---\nname: x\ndescription: "Build it."\ndisable-model-invocation: true\n---\n\nBody stays.\n')
        vendor_sync.apply_overrides(self.path, {"model_invocable": True, "triggers": "Use when asked to build."})
        self.assertEqual(self.read(), '---\nname: x\ndescription: "Build it. Use when asked to build."\n---\n\nBody stays.\n')

    def test_unquoted_descriptions_get_the_triggers_appended(self):
        self.write("---\nname: x\ndescription: Interview the user.\n---\nBody\n")
        vendor_sync.apply_overrides(self.path, {"triggers": "Use for new ideas."})
        self.assertIn("description: Interview the user. Use for new ideas.\n", self.read())

    def test_applying_twice_changes_nothing(self):
        self.write('---\nname: x\ndescription: "Build it."\ndisable-model-invocation: true\n---\nBody\n')
        entry = {"model_invocable": True, "triggers": "Use when asked to build."}
        vendor_sync.apply_overrides(self.path, entry)
        once = self.read()
        vendor_sync.apply_overrides(self.path, entry)
        self.assertEqual(self.read(), once)

    def test_entries_without_overrides_are_left_alone(self):
        self.write("---\nname: x\ndisable-model-invocation: true\n---\nBody\n")
        self.assertFalse(vendor_sync.apply_overrides(self.path, {}))
        self.assertIn("disable-model-invocation: true", self.read())


CHANGES = """how: 2 upstream commit(s) touch skills/how since b1ef42969ea7
  - 0123456789ab Fix #12, thanks @someone
  https://github.com/poteto/how/compare/b1ef42969ea7...0123456789ab
"""

# gh as the script uses it: state.json holds what is open and what GitHub refuses, and every write is logged.
GH = r'''#!%s
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
state = json.load(open(os.path.join(here, "state.json")))
kind, verb = sys.argv[1:3]
if verb == "list":
    print(json.dumps(state[kind]))
    sys.exit()
if f"{kind} {verb}" in state["refused"]:
    sys.exit("GitHub Actions is not permitted to create or approve pull requests")
open(os.path.join(here, "log.jsonl"), "a").write(json.dumps({"call": f"{kind} {verb}", "args": sys.argv[3:], "body": sys.stdin.read()}) + "\n")
if verb == "create":
    state[kind].append({"number": 7, "title": sys.argv[sys.argv.index("--title") + 1]})
    json.dump(state, open(os.path.join(here, "state.json"), "w"))
print(f"https://github.com/acme/pothos/{kind}/7")
''' % sys.executable


class ProposeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.remote, self.repo, self.bin = (os.path.join(self.tmp.name, name) for name in ("remote.git", "repo", "bin"))
        subprocess.run(["git", "init", "-q", "--bare", self.remote], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)
        self.git("remote", "add", "origin", self.remote)
        os.makedirs(os.path.join(self.repo, "plugins", "pothos"))
        self.update("one")
        self.git("add", ".")
        self.git(*vendor_sync.BOT, "commit", "-q", "-m", "first")
        self.git("push", "-q", "origin", "main")
        os.makedirs(self.bin)
        with open(os.path.join(self.bin, "gh"), "w") as fh:
            fh.write(GH)
        os.chmod(os.path.join(self.bin, "gh"), 0o755)
        env = {"PATH": self.bin + os.pathsep + os.environ["PATH"], "GITHUB_REPOSITORY": "acme/pothos", "GITHUB_REF_NAME": "main"}
        for patch in (mock.patch.object(vendor_sync, "ROOT", self.repo), mock.patch.dict(os.environ, env)):
            patch.start()
            self.addCleanup(patch.stop)

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo, *args], check=True, capture_output=True, text=True).stdout.strip()

    def update(self, text):
        with open(os.path.join(self.repo, "plugins", "pothos", "SKILL.md"), "w") as fh:
            fh.write(text)

    def state(self, *refused):
        with open(os.path.join(self.bin, "state.json"), "w") as fh:
            json.dump({"pr": [], "issue": [{"number": 3, "title": "Another issue"}], "refused": refused}, fh)

    def weekly(self, text):
        """One run of the workflow, from a clean main. Returns its exit code and what it wrote to GitHub."""
        log = os.path.join(self.bin, "log.jsonl")
        if os.path.exists(log):
            os.remove(log)
        self.git("checkout", "-q", "-f", "--detach", "origin/main")
        self.update(text)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = vendor_sync.propose(CHANGES, "tests: ok", "success")
        calls = []
        if os.path.exists(log):
            with open(log) as fh:
                calls = [json.loads(line) for line in fh]
        return code, calls

    def pushed(self):
        return self.git("ls-remote", "origin", "refs/heads/vendor-sync").split("\t")[0]

    def test_an_issue_brings_the_link_where_actions_may_not_open_a_pull_request(self):
        self.state("pr create")
        code, calls = self.weekly("two")
        self.assertEqual((code, [c["call"] for c in calls]), (0, ["issue create", "issue edit"]))
        self.assertEqual(calls[1]["args"][0], "7")
        self.assertIn("(https://github.com/acme/pothos/compare/main...vendor-sync?expand=1&title=chore%28vendor%29", calls[1]["body"])
        self.assertIn("body=Closes+%237)", calls[1]["body"])
        first = self.pushed()
        self.assertEqual(self.git("show", first + ":plugins/pothos/SKILL.md"), "two")
        # The week after with nothing new: the same issue and the same commit.
        code, calls = self.weekly("two")
        self.assertEqual((code, [c["call"] for c in calls], self.pushed()), (0, ["issue edit"], first))
        self.weekly("three")
        self.assertEqual(self.git("show", self.pushed() + ":plugins/pothos/SKILL.md"), "three")

    def test_a_pull_request_is_opened_once_and_then_kept_up_to_date(self):
        self.state()
        code, calls = self.weekly("two")
        self.assertEqual((code, [c["call"] for c in calls]), (0, ["pr create"]))
        code, calls = self.weekly("three")
        self.assertEqual((code, [c["call"] for c in calls]), (0, ["pr edit"]))

    def test_it_fails_when_nothing_could_be_proposed(self):
        self.state("pr create", "issue create")
        self.assertEqual(self.weekly("two"), (1, []))
        self.git("remote", "set-url", "--push", "origin", os.path.join(self.tmp.name, "nowhere"))
        with self.assertRaisesRegex(SystemExit, "git push failed: .*nowhere"):
            self.weekly("three")

    def test_the_text_says_when_the_checks_fail_and_mentions_nobody(self):
        text = vendor_sync.report(CHANGES, "x\n" * 500 + "~~~~\nFAIL: test_one\n", "failure")
        self.assertIn("fails with it", text)
        self.assertIn("FAIL: test_one", text)
        self.assertLess(text.count("x\n"), 61)
        self.assertIn("- https://github.com/poteto/how/compare/b1ef42969ea7...0123456789ab", text)
        outside, fence = [], None
        for line in text.splitlines():
            if fence is None and line.startswith("~~~"):
                fence = line.removesuffix("text")
            elif line == fence:
                fence = None
            elif fence is None:
                outside.append(line)
        self.assertIsNone(fence)
        self.assertNotRegex("\n".join(outside), "@|#12|FAIL")
        self.assertIn("passes with it", vendor_sync.report(CHANGES, "", "success"))


if __name__ == "__main__":
    unittest.main()
