import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "check.py")
spec = importlib.util.spec_from_file_location("check", SCRIPT)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

PASSING = "import unittest\nclass T(unittest.TestCase):\n" + "".join(f"    def test_{i}(self): pass\n" for i in range(9))
FAILING = "import unittest\nclass T(unittest.TestCase):\n    def test_red(self): self.fail('this is why')\n"


class RunTestsTest(unittest.TestCase):
    """The runner on a tests folder of its own, as a process, since it loads the modules it runs."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.makedirs(os.path.join(self.tmp.name, "tests"))

    def run_check(self, *args, **files):
        for name, text in files.items():
            with open(os.path.join(self.tmp.name, "tests", name + ".py"), "w") as fh:
                fh.write(text)
        code = (f"import importlib.util, sys; s = importlib.util.spec_from_file_location('check', {SCRIPT!r}); "
                f"m = importlib.util.module_from_spec(s); s.loader.exec_module(m); m.TESTS = {self.tmp.name + '/tests'!r}; "
                "sys.exit(m.main(sys.argv[1:]))")
        return subprocess.run([sys.executable, "-c", code, *args], capture_output=True, text=True, timeout=60)

    def test_every_test_runs_and_a_named_module_leaves_the_rest_out(self):
        out = self.run_check("one", test_one=PASSING, test_two=FAILING)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("tests: 9 in", out.stdout)

    def test_a_failure_fails_the_run_and_shows_its_output(self):
        out = self.run_check("one", "test_two", test_one=PASSING, test_two=FAILING)
        self.assertEqual(out.returncode, 1)
        self.assertIn("this is why", out.stdout)
        self.assertIn("1 group(s) failed", out.stdout)

    def test_a_module_that_does_not_import_fails_the_run(self):
        out = self.run_check("one", test_one="import nothing_by_this_name\n")
        self.assertEqual(out.returncode, 1)
        self.assertIn("nothing_by_this_name", out.stdout)

    def test_an_unknown_name_is_a_usage_error(self):
        out = self.run_check("nope", test_one=PASSING)
        self.assertEqual(out.returncode, 64)
        self.assertIn("test_nope", out.stderr)


class ManifestsTest(unittest.TestCase):
    def manifests(self, listed, plugin="1.0.0"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        contents = [{"plugins": [{"name": "p", "version": listed}]}, {"name": "p", "version": plugin}, {}, {}]
        for rel, data in zip(check.MANIFESTS, contents):
            os.makedirs(os.path.dirname(os.path.join(tmp.name, rel)), exist_ok=True)
            with open(os.path.join(tmp.name, rel), "w") as fh:
                json.dump(data, fh)
        return tmp.name

    def test_matching_versions_pass(self):
        self.assertEqual(check.manifest_errors(self.manifests("1.0.0")), [])

    def test_versions_that_differ_are_reported(self):
        self.assertEqual(check.manifest_errors(self.manifests("0.9.0")), ["marketplace says 0.9.0, plugin.json says 1.0.0"])

    def test_a_broken_manifest_is_named(self):
        root = self.manifests("1.0.0")
        with open(os.path.join(root, check.MANIFESTS[3]), "w") as fh:
            fh.write("{")
        self.assertIn("hooks.json", check.manifest_errors(root)[0])


if __name__ == "__main__":
    unittest.main()
