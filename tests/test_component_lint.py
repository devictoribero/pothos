import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LINT = os.path.join(ROOT, "plugins", "pothos", "skills", "component-design", "scripts", "lint.py")
BAD = "import {\n  Job,\n  Status,\n} from '@/features/jobs/model';\nexport const a = 1;\n"


class LintTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = os.path.join(self.tmp.name, "repo")
        self.home = os.path.join(self.tmp.name, "home")
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        subprocess.run(["git", "-C", self.repo, "remote", "add", "origin", "https://github.com/acme/shop.git"], check=True)
        self.write("package.json", "{}")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text, base=None):
        path = os.path.join(base or self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)

    def lint(self, rel, *args):
        out = subprocess.run([sys.executable, LINT, os.path.join(self.repo, rel), *args], capture_output=True, text=True,
                             env={**os.environ, "POTHOS_HOME": self.home})
        return out.returncode, out.stdout + out.stderr

    def test_an_import_spread_over_lines_is_read_wherever_the_lint_starts(self):
        self.write("src/ui/Card/Card.tsx", BAD)
        for rel in ("src", "src/ui", "src/ui/Card", "src/ui/Card/Card.tsx"):
            code, out = self.lint(rel)
            self.assertEqual(code, 1, rel + "\n" + out)
            self.assertIn("ui/Card/Card.tsx:4: primitive imports business code '@/features/jobs/model'", out)

    def test_a_reason_silences_the_line_that_names_the_module(self):
        self.write("src/ui/Card.tsx", BAD.replace("model';", "model'; // lint-ok: moving out in #12"))
        self.assertEqual(self.lint("src")[0], 0)

    def test_the_contract_says_where_the_shared_components_are(self):
        self.write("src/components/Card.tsx", BAD)
        self.write("src/features/jobs/components/Row.tsx", "import { Job } from '@/features/jobs/model';\n")
        code, out = self.lint("src")
        self.assertEqual(code, 0)
        self.assertIn("0 finding(s) in 2 file(s), 0 of them primitives: name their folders", out)
        self.write("contracts/github.com/acme/shop.json",
                   json.dumps({"version": 1, "verify": {"full": "true"}, "ui": {"components": ["src/components"]}}), self.home)
        for rel in ("src", "src/components"):
            code, out = self.lint(rel)
            self.assertEqual(code, 1, out)
            self.assertIn("1 of them primitives", out)
            self.assertNotIn("Row.tsx", out)

    def test_nothing_to_read_is_not_a_pass(self):
        self.write("docs/a.md", "x")
        self.assertEqual(self.lint("nowhere")[0], 2)
        code, out = self.lint("docs")
        self.assertEqual(code, 2)
        self.assertIn("nothing to check", out)


if __name__ == "__main__":
    unittest.main()
