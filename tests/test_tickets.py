import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "plugins", "pothos", "shared", "tickets.py")


class TicketsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = os.path.join(self.tmp.name, "repo")
        self.home = os.path.join(self.tmp.name, "home")
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)
        subprocess.run(["git", "-C", self.repo, "remote", "add", "origin", "https://github.com/acme/shop.git"], check=True)

    def tearDown(self):
        self.tmp.cleanup()

    def ticket(self, name, status="ready-for-agent", blocked="", feature="refunds", tracker=".scratch", bold=False):
        folder = os.path.join(self.repo, tracker, feature, "issues")
        os.makedirs(folder, exist_ok=True)
        label = (lambda text: f"**{text}:**") if bold else (lambda text: f"{text}:")
        with open(os.path.join(folder, name + ".md"), "w") as fh:
            fh.write(f"# {name[:2]}: {name[3:].replace('-', ' ').capitalize()}\n\n{label('Blocked by')} {blocked}\n"
                     f"{label('Status')} {status}\n\n## Comments\n\nStatus: resolved\n")

    def run_script(self, *args, cwd=None):
        return subprocess.run([sys.executable, SCRIPT, *args], cwd=cwd or self.repo, capture_output=True, text=True,
                              env={**os.environ, "POTHOS_HOME": self.home})

    def states(self, *args):
        """{ticket number: its state} and the whole output."""
        out = self.run_script(*args).stdout
        rows = [line.split() for line in out.splitlines() if line.startswith("  ") and not line.startswith("   ")]
        return {row[1]: row[0] for row in rows}, out

    def test_each_ticket_gets_its_state_ready_first(self):
        self.ticket("01-total", "resolved", "None (can start immediately)")
        self.ticket("02-receipt", "claimed", "01")
        self.ticket("03-email", blocked="01, 02")
        self.ticket("04-admin", blocked="01")
        self.ticket("05-copy", "needs-info")
        states, out = self.states()
        self.assertEqual(states, {"01": "resolved", "02": "claimed", "03": "blocked", "04": "ready", "05": "person"})
        self.assertEqual(out.splitlines()[:2], ["refunds:", "  ready     04 Admin"])
        self.assertIn(os.path.join("refunds", "issues", "04-admin.md"), out)
        self.assertIn("03 Email  waits for 02", out)
        self.assertIn("05 Copy  (needs-info)", out)

    def test_reads_the_bold_lines_to_tickets_writes_and_blockers_by_title(self):
        self.ticket("01-show-the-total", blocked="None", bold=True)
        self.ticket("02-receipt", blocked="Show the total", bold=True)
        self.assertEqual(self.states()[0], {"01": "ready", "02": "blocked"})

    def test_a_ticket_without_the_two_lines_can_start(self):
        self.ticket("01-total", "", "")
        self.assertEqual(self.states()[0], {"01": "ready"})

    def test_a_missing_blocker_and_a_loop_are_problems(self):
        self.ticket("01-a", blocked="02")
        self.ticket("02-b", blocked="03")
        self.ticket("03-c", blocked="01")
        self.ticket("04-d", blocked="09")
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("problem: refunds: 04 is blocked by 09, which is no ticket here", result.stdout)
        self.assertEqual(result.stdout.count("tickets block each other"), 1, result.stdout)
        self.assertIn("01 -> 02 -> 03 -> 01", result.stdout)

    def test_the_contract_names_the_folder_and_the_ready_label(self):
        path = os.path.join(self.home, "contracts", "github.com", "acme", "shop.json")
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as fh:
            json.dump({"version": 1, "verify": {"full": "true"},
                       "tracker": {"kind": "local", "path": "work", "labels": {"ready-for-agent": "Go"}}}, fh)
        self.ticket("01-total", "go", tracker="work")
        self.ticket("01-other", tracker="work", feature="search")
        states, out = self.states()
        self.assertEqual(states, {"01": "ready"})
        self.assertIn("refunds:", out)
        self.assertIn("search:", out)

    def test_a_folder_can_be_the_feature_or_its_issues(self):
        self.ticket("01-total")
        self.ticket("01-other", feature="search")
        for folder in (".scratch/search", ".scratch/search/issues"):
            self.assertNotIn("refunds", self.states(folder)[1])

    def test_a_worktree_reads_the_main_checkout(self):
        self.ticket("01-total")
        git = ["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "first"], check=True)
        worktree = os.path.join(self.tmp.name, "wt")
        subprocess.run([*git, "worktree", "add", "-q", worktree, "-b", "x"], check=True)
        self.assertIn("ready     01 Total", self.run_script(cwd=worktree).stdout)

    def test_no_tickets_exits_3(self):
        self.assertEqual(self.run_script().returncode, 3)


if __name__ == "__main__":
    unittest.main()
