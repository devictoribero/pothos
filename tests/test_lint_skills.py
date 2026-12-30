import importlib.util
import json
import os
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("lint_skills", os.path.join(ROOT, "scripts", "lint_skills.py"))
lint = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lint)


class CheckSkillsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original = lint.PLUGIN
        lint.PLUGIN = self.tmp.name

    def tearDown(self):
        lint.PLUGIN = self.original
        self.tmp.cleanup()

    def plugin(self, skills, vendored=(), description="x"):
        for name, lines in skills.items():
            folder = os.path.join(lint.PLUGIN, "skills", name)
            os.makedirs(folder)
            with open(os.path.join(folder, "SKILL.md"), "w") as fh:
                fh.write(f"---\nname: {name}\ndescription: {description}\n---\n" + "line\n" * lines)
        with open(os.path.join(lint.PLUGIN, "vendor.json"), "w") as fh:
            json.dump({"_comment": "x", **{name: {"local_path": f"skills/{name}"} for name in vendored}}, fh)

    def test_a_long_skill_of_our_own_is_reported(self):
        self.plugin({"ours": 400})
        errors = lint.check_skills()
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("skills/ours/SKILL.md: 405 lines, max 300", errors[0])

    def test_a_description_of_our_own_is_held_shorter_than_a_pinned_one(self):
        self.plugin({"ours": 1, "theirs": 1}, vendored=["theirs"], description="x" * 500)
        errors = lint.check_skills()
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("skills/ours/SKILL.md: description is 500 chars, max 420", errors[0])

    def test_a_long_pinned_copy_passes_and_keeps_its_other_checks(self):
        self.plugin({"ours": 10, "theirs": 400}, vendored=["theirs"])
        self.assertEqual(lint.check_skills(), [])
        with open(os.path.join(lint.PLUGIN, "skills", "theirs", "SKILL.md"), "a") as fh:
            fh.write("See `references/gone.md`.\n")
        self.assertEqual(lint.check_skills(), ["skills/theirs/SKILL.md: references missing file references/gone.md"])

    def test_a_skill_with_few_but_long_lines_is_reported_too(self):
        self.plugin({"ours": 1, "theirs": 1}, vendored=["theirs"])
        for name in ("ours", "theirs"):
            with open(os.path.join(lint.PLUGIN, "skills", name, "SKILL.md"), "a") as fh:
                fh.write("word " * 3000)
        errors = lint.check_skills()
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("skills/ours/SKILL.md: 15", errors[0])
        self.assertIn("characters, max 12000", errors[0])


class CheckHooksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.plugin = self.tmp.name
        os.makedirs(os.path.join(self.plugin, "hooks"))
        os.makedirs(os.path.join(self.plugin, "shared"))
        self.original = lint.PLUGIN
        lint.PLUGIN = self.plugin

    def tearDown(self):
        lint.PLUGIN = self.original
        self.tmp.cleanup()

    def hooks(self, data):
        with open(os.path.join(self.plugin, "hooks", "hooks.json"), "w") as fh:
            fh.write(data if isinstance(data, str) else json.dumps(data))

    def hook(self, script, timeout=5):
        entry = {"type": "command", "command": f'python3 "${{CLAUDE_PLUGIN_ROOT}}/{script}"'}
        if timeout is not None:
            entry["timeout"] = timeout
        return {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [entry]}]}}

    def test_the_real_hooks_file_is_clean(self):
        lint.PLUGIN = self.original
        self.assertEqual(lint.check_hooks(), [])

    def test_no_hooks_file_is_fine(self):
        self.assertEqual(lint.check_hooks(), [])

    def test_a_present_script_with_a_timeout_passes(self):
        open(os.path.join(self.plugin, "shared", "guard.py"), "w").close()
        self.hooks(self.hook("shared/guard.py"))
        self.assertEqual(lint.check_hooks(), [])

    def test_a_missing_script_and_a_missing_timeout_are_reported(self):
        self.hooks(self.hook("shared/missing.py", timeout=None))
        errors = lint.check_hooks()
        self.assertEqual(len(errors), 2, errors)
        self.assertIn("PreToolUse names a missing script shared/missing.py", errors[0])
        self.assertIn("PreToolUse command has no timeout", errors[1])

    def test_invalid_json_is_one_error(self):
        self.hooks("{not json")
        errors = lint.check_hooks()
        self.assertEqual(len(errors), 1)
        self.assertIn("not valid JSON", errors[0])


if __name__ == "__main__":
    unittest.main()
