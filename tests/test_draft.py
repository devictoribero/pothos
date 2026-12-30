import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN = os.path.join(ROOT, "plugins", "pothos")
SCRIPTS = os.path.join(PLUGIN, "skills", "plant", "scripts")
SCRIPT = os.path.join(SCRIPTS, "draft.py")
sys.path.insert(0, SCRIPTS)
import draft  # noqa: E402


class DraftTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = os.path.join(self.tmp.name, "repo")
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)
        self.env = {**os.environ, "POTHOS_HOME": os.path.join(self.tmp.name, "home")}

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, data=""):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(json.dumps(data) if isinstance(data, dict) else data)

    def ci(self, *commands):
        self.write(".github/workflows/ci.yml", "on: [pull_request]\njobs:\n  a:\n    steps:\n"
                   + "".join(f"      - run: {c}\n" for c in commands))

    def scripts(self, **scripts):
        self.write("package.json", {"name": "shop", "scripts": {k.replace("_", ":"): v for k, v in scripts.items()}})

    def draft(self):
        """The draft, after checking that the contract script would save its contract as it is."""
        out = subprocess.run([sys.executable, SCRIPT, self.repo], capture_output=True, text=True, check=True, env=self.env)
        found = json.loads(out.stdout)
        if "verify.full" not in self.fields(found) or "verify" in found["contract"]:
            saved = subprocess.run([sys.executable, os.path.join(PLUGIN, "shared", "contract.py"), "write", "--repo", self.repo],
                                   input=json.dumps(found["contract"]), capture_output=True, text=True, env=self.env)
            self.assertEqual(saved.returncode, 0, saved.stdout + saved.stderr)
        return found

    def fields(self, found):
        return {entry["field"]: entry for entry in found["open"]}

    def test_the_aggregate_script_that_covers_every_check_is_the_gate(self):
        self.scripts(lint="eslint .", test="jest", **{"type-check": "tsc"}, check="vite build",
                     validate="npm run lint && npm run type-check && npm test")
        self.assertEqual(self.draft()["contract"]["verify"]["full"], "npm run validate")

    def test_without_one_the_gate_is_what_ci_runs_in_its_order(self):
        self.scripts(lint="eslint .", test_unit="jest", **{"type-check": "tsc"}, deploy="x", lint_fix="eslint --fix", e2e="cypress run")
        self.ci("npm ci", "npm run test:unit", "npm run lint", "npm run e2e", "npm run deploy")
        contract = self.draft()["contract"]
        self.assertEqual(contract["verify"], {"full": "npm run test:unit && npm run lint", "fast": "npm run type-check && npm run lint",
                                              "e2e": "npm run e2e"})
        self.assertEqual(contract["run"]["setup"], "npm ci")

    def test_without_ci_it_chains_the_checks_that_exist(self):
        self.scripts(lint="eslint .", test="jest")
        found = self.draft()
        self.assertEqual(found["contract"]["verify"]["full"], "npm run lint && npm run test")
        self.assertIn("no verify.fast", " ".join(found["gaps"]))

    def test_an_aggregate_script_it_cannot_read_is_a_question(self):
        self.scripts(lint="eslint .", validate="sh scripts/all.sh")
        found = self.draft()
        self.assertEqual(found["contract"]["verify"]["full"], "npm run lint")
        self.assertEqual(self.fields(found)["verify.full"]["proposal"], "npm run validate")

    def test_no_check_at_all_is_asked_and_never_invented(self):
        self.scripts(build="vite build")
        found = self.draft()
        self.assertNotIn("verify", found["contract"])
        self.assertIn("ask for the command", self.fields(found)["verify.full"]["question"])

    def test_the_mocked_start_script_wins_and_its_port_is_read(self):
        self.scripts(dev="next dev", dev_mock="MOCK=1 next dev -p 4000", lint="x")
        run = self.draft()["contract"]["run"]
        self.assertEqual((run["dev"], run["mocked"], run["url"]), ("npm run dev:mock", True, "http://localhost:4000"))

    def test_check_fast_wins_over_other_fast_scripts(self):
        self.scripts(lint="x", verify_fast="a", check_fast="b")
        self.assertEqual(self.draft()["contract"]["verify"]["fast"], "npm run check:fast")

    def test_two_backends_are_listed_without_production(self):
        self.scripts(lint="x", local_dev="a", local_demo="b", local_prod="c")
        found = self.draft()
        self.assertEqual([e["name"] for e in found["contract"]["run"]["environments"]], ["dev", "demo"])
        self.assertIn("run.environments", self.fields(found))

    def test_a_monorepo_lists_its_apps_and_leaves_their_ui_open(self):
        self.write("package.json", {"name": "shop", "workspaces": ["apps/*", "packages/*"], "scripts": {"lint": "x"}})
        self.write("apps/web/package.json", {"name": "@acme/web", "scripts": {"dev": "vite --port 5173"}, "dependencies": {"vite": "5"}})
        self.write("packages/util/package.json", {"name": "util", "scripts": {"lint": "x"}})
        self.write("apps/web/src/components/Button.tsx", "x")
        found = self.draft()
        self.assertEqual(found["contract"]["run"]["apps"], [{"name": "web", "path": "apps/web", "mocked": False,
                                                            "dev": "npm run dev --workspace apps/web", "url": "http://localhost:5173"}])
        self.assertEqual(self.fields(found)["ui"]["proposal"]["components"], ["apps/web/src/components"])
        self.assertIn("apps/web: web", self.fields(found)["run.screenshots"]["proposal"])

    def test_the_ui_section_keeps_what_is_clear_and_asks_the_rest(self):
        self.write("package.json", {"name": "shop", "scripts": {"lint": "x"}, "dependencies": {"lucide-react": "1", "react-icons": "1"}})
        self.write("src/components/primitives/Button.tsx", "import { X } from 'lucide-react'")
        self.write("src/features/cart/components/Row.tsx", "import { X } from 'react-icons'")
        self.write("src/theme.css", ":root {}")
        found = self.draft()
        self.assertEqual(found["contract"]["ui"], {"components": ["src/components/primitives"]})
        self.assertEqual(set(self.fields(found)) & {"ui.components", "ui.icons", "ui.tokens"}, {"ui.components", "ui.icons", "ui.tokens"})

    def test_a_ui_fact_without_a_rule_here_is_passed_on(self):
        self.scripts(lint="x")
        report = draft.detect.detect(self.repo)
        report["ui"].update(component_folders=[{"path": "ui", "feature_scoped": False}], screens=["src/pages"])
        d = draft.Draft(report)
        draft.draft_ui(d)
        self.assertIn(("ui.screens", ["src/pages"]), [(e["field"], e.get("proposal")) for e in d.open])

    def test_a_tracker_the_docs_only_mention_is_a_question(self):
        self.scripts(lint="x")
        self.write("CLAUDE.md", "We do not use Jira.")
        found = self.draft()
        self.assertNotIn("tracker", found["contract"])
        self.assertIn("a mention may say it is not used", self.fields(found)["tracker"]["question"])
        os.makedirs(os.path.join(self.repo, ".scratch"))
        self.assertEqual(self.draft()["contract"]["tracker"], {"kind": "local", "path": ".scratch"})

    def test_rules_prints_only_the_sections_asked_for(self):
        out = subprocess.run([sys.executable, SCRIPT, "--rules", "tracker", "verify.full"], capture_output=True, text=True)
        self.assertEqual((out.returncode, out.stdout.count("\n## ") + 1), (0, 2), out.stdout[:200])
        self.assertIn("## tracker", out.stdout)
        self.assertNotIn("## verify.fast", out.stdout)
        self.assertEqual(subprocess.run([sys.executable, SCRIPT, "--rules", "nope"], capture_output=True).returncode, 64)

    def test_every_open_entry_names_a_section_of_the_mapping(self):
        with open(draft.MAPPING, encoding="utf-8") as fh:
            sections = [line[3:].split(" (")[0].strip() for line in fh if line.startswith("## ")]
        with open(SCRIPT, encoding="utf-8") as fh:
            named = set(draft.re.findall(r'd\.ask\(f?"([\w.]+)', fh.read()))
        for field in named - {"verify.full", "verify.mutation"}:
            self.assertIn(field.split(".")[0], sections)


if __name__ == "__main__":
    unittest.main()
