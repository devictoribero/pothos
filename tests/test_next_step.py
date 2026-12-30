import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "plugins", "pothos", "shared", "next_step.py")


class NextStepTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = os.path.join(self.tmp.name, "repo")
        self.home = os.path.join(self.tmp.name, "pothos-home")
        self.env = {**os.environ, "POTHOS_HOME": self.home}
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        self.git("remote", "add", "origin", "https://github.com/acme/shop.git")
        self.write("README.md", "x")
        self.commit()
        self.contract({"version": 1, "verify": {"full": "true"}, "pr": {"base": "main"}})
        self.git("switch", "-q", "-c", "feat/cart")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo, *args], check=True, capture_output=True, text=True).stdout.strip()

    def write(self, rel, text):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")

    def contract(self, data):
        self.keep("contracts/github.com/acme/shop.json", data)

    def keep(self, rel, data):
        path = os.path.join(self.home, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(data if isinstance(data, str) else json.dumps(data))

    def receipt(self, name, **fields):
        self.keep(f"receipts/github.com/acme/shop/{self.git('rev-parse', 'HEAD')}/{name}.json", fields)

    def change(self, rel="src/cart.py"):
        self.write(rel, "x")
        self.commit()

    def line(self):
        out = subprocess.run([sys.executable, SCRIPT, self.repo], capture_output=True, text=True, env=self.env, check=True)
        return out.stdout.strip()

    def test_a_branch_with_nothing_on_it_has_nothing_to_pick_up(self):
        self.assertEqual(self.line(), "nothing in progress")

    def test_the_base_branch_is_silent_even_with_changes(self):
        self.git("switch", "-q", "main")
        self.write("a.py", "x")
        self.assertEqual(self.line(), "nothing in progress")

    def test_uncommitted_work_comes_first_and_the_local_tracker_does_not_count(self):
        self.write(".scratch/cart/issues/01.md", "x")
        self.assertEqual(self.line(), "nothing in progress")
        for name in "abcd":
            self.write(f"src/{name}.py", "x")
        self.git("add", "src")
        text = self.line()
        self.assertIn("uncommitted changes in `src/a.py`, `src/b.py`, `src/c.py` and 1 more", text)
        self.assertIn("commit", text)

    def test_a_commit_without_a_receipt_is_verified_next(self):
        self.change()
        self.assertIn("has 1 commit of its own; no full receipt on", self.line())
        self.assertIn("Next: `/pothos:verify`", self.line())

    def test_a_failed_check_is_fixed_first(self):
        self.change()
        self.receipt("full", status="failed")
        self.assertIn("full failed on", self.line())
        self.assertIn("fix the failure", self.line())

    def test_a_run_still_going_is_waited_for(self):
        self.change()
        self.receipt("run", pid=os.getpid(), level="all")
        self.assertIn("`all` verify run is still going", self.line())
        self.assertIn("verify.py\" wait", self.line())

    def test_a_configured_end_to_end_run_is_part_of_the_gate(self):
        self.contract({"version": 1, "verify": {"full": "true", "e2e": "true"}})
        self.change()
        self.receipt("full", status="passed")
        self.assertIn("no e2e receipt", self.line())

    def test_verified_ui_needs_evidence_and_then_the_pull_request(self):
        self.contract({"version": 1, "verify": {"full": "true"}, "ui": {"components": ["src/components"]}})
        self.change("src/components/Button.tsx")
        self.receipt("full", status="passed")
        self.assertIn("Next: `/pothos:evidence`", self.line())
        self.keep("evidence/github.com/acme/shop/feat-cart/evidence.md", "# proof")
        self.assertIn("was never pushed. Next: `/pothos:pr`", self.line())

    def test_a_pushed_branch_is_tended(self):
        self.change()
        self.receipt("full", status="passed")
        self.git("update-ref", "refs/remotes/origin/feat/cart", "HEAD")
        self.assertIn("`/pothos:tend`", self.line())
        self.change("src/more.py")
        self.receipt("full", status="passed")
        self.assertIn("has commits to push", self.line())

    def test_the_hook_prints_context_or_nothing_at_all(self):
        def hook():
            return subprocess.run([sys.executable, SCRIPT, "--hook"], input=json.dumps({"cwd": self.repo}), capture_output=True,
                                  text=True, env=self.env, check=True).stdout
        self.assertEqual(hook(), "")
        self.change()
        payload = json.loads(hook())["hookSpecificOutput"]
        self.assertEqual(payload["hookEventName"], "SessionStart")
        self.assertIn("no full receipt", payload["additionalContext"])
        self.contract({"version": 1, "workflow": "repo", "verify": {"full": "true"}})
        self.assertEqual(hook(), "")
        self.keep("contracts/github.com/acme/shop.json", "{ not json")
        self.assertEqual(hook(), "")


if __name__ == "__main__":
    unittest.main()
