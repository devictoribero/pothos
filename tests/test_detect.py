import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "plugins", "pothos", "skills", "plant", "scripts", "detect.py")


def detect(repo, *flags):
    out = subprocess.run([sys.executable, SCRIPT, repo, *flags], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


class DetectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = os.path.join(self.tmp.name, "repo")
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)

    def tearDown(self):
        os.environ.pop("POTHOS_HOME", None)
        self.tmp.cleanup()

    def write(self, rel, content):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(content)

    def test_empty_repo(self):
        report = detect(self.repo)
        self.assertIsNone(report["package_manager"])
        self.assertEqual(report["candidates"], {})
        self.assertIsNone(report["existing_contract"])
        self.assertEqual(report["default_branch"], "main")

    def test_pnpm_scripts_become_candidates_with_the_right_runner(self):
        self.write("pnpm-lock.yaml", "")
        self.write("package.json", json.dumps({"scripts": {"validate": "x", "lint": "y", "dev": "z", "dev:mock": "m"}}))
        report = detect(self.repo)
        self.assertEqual(report["package_manager"], "pnpm")
        self.assertEqual(report["candidates"]["aggregate"][0]["command"], "pnpm run validate")
        self.assertEqual(report["candidates"]["dev_mocked"][0]["script"], "dev:mock")

    def test_environment_variants(self):
        self.write("yarn.lock", "")
        self.write("package.json", json.dumps({"scripts": {"local:dev": "a", "local:demo": "b", "local:mock": "c", "dev": "d"}}))
        variants = detect(self.repo)["environment_variants"]
        self.assertEqual([v["name"] for v in variants], ["dev", "demo"])
        self.assertEqual(variants[1]["command"], "yarn local:demo")

    def test_npm_test_shorthand_in_ci(self):
        self.write("package.json", json.dumps({"scripts": {"lint": "l", "test": "t", "build": "b"}}))
        self.write(".github/workflows/ci.yml", "steps:\n  - run: npm run lint\n  - run: npm test\n  - run: npm run build\n")
        self.assertEqual(detect(self.repo)["ci"][0]["scripts_used_in_order"], ["lint", "test", "build"])

    def test_default_branch_is_not_the_current_feature_branch(self):
        subprocess.run(["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"], check=True)
        subprocess.run(["git", "-C", self.repo, "checkout", "-q", "-b", "feature/x"], check=True)
        self.assertEqual(detect(self.repo)["default_branch"], "main")
        subprocess.run(["git", "-C", self.repo, "branch", "-q", "-m", "main", "trunk"], check=True)
        self.assertIsNone(detect(self.repo)["default_branch"])

    def test_broken_package_json_is_reported_not_fatal(self):
        self.write("package.json", '{"scripts": {"test": "t",}}')
        report = detect(self.repo)
        self.assertIn("package_json_error", report)
        bom = os.path.join(self.repo, "package.json")
        with open(bom, "w", encoding="utf-8-sig") as fh:
            fh.write(json.dumps({"scripts": {"test": "t"}}))
        self.assertIn("test", detect(self.repo)["candidates"])

    def test_e2e_config_in_a_monorepo_app(self):
        self.write("apps/web/playwright.config.ts", "")
        self.write("node_modules/x/cypress.config.js", "")
        report = detect(self.repo)
        self.assertEqual(report["e2e_tools"], ["playwright"])
        self.assertEqual(report["e2e_config_paths"], ["apps/web/playwright.config.ts"])

    def test_monorepo_apps_with_start_commands_and_kind(self):
        self.write("pnpm-lock.yaml", "")
        self.write("pnpm-workspace.yaml", "packages:\n  - 'apps/*'\n")
        self.write("package.json", '{"scripts": {}}')
        self.write("apps/web/package.json", '{"name": "@acme/web", "scripts": {"dev": "next dev"}, "dependencies": {"next": "1"}}')
        self.write("apps/mobile/package.json", '{"name": "@acme/mobile", "scripts": {"start": "expo start"}, "dependencies": {"expo": "1"}}')
        self.write("apps/api/package.json", '{"name": "@acme/api", "scripts": {"dev": "nest start"}}')
        apps = {a["path"]: a for a in detect(self.repo)["apps"]}
        self.assertEqual(apps["apps/web"]["kind"], "web")
        self.assertEqual(apps["apps/mobile"]["kind"], "mobile")
        self.assertEqual(apps["apps/api"]["kind"], "other")
        self.assertEqual(apps["apps/web"]["dev_scripts"][0]["command"], "pnpm --filter @acme/web dev")

    def test_single_package_repo_has_no_apps(self):
        self.write("package.json", '{"scripts": {"dev": "vite"}}')
        self.assertEqual(detect(self.repo)["apps"], [])

    def test_yarn_runner_has_no_run_keyword(self):
        self.write("yarn.lock", "")
        self.write("package.json", json.dumps({"scripts": {"test": "vitest"}}))
        self.assertEqual(detect(self.repo)["candidates"]["test"][0]["command"], "yarn test")

    def test_ci_scripts_keep_workflow_order(self):
        self.write("package.json", json.dumps({"scripts": {"a-test": "t", "b-lint": "l"}}))
        self.write(".github/workflows/ci.yml", "steps:\n  - run: npm run b-lint\n  - run: npm run a-test\n")
        ci = detect(self.repo)["ci"][0]
        self.assertEqual(ci["scripts_used_in_order"], ["b-lint", "a-test"])

    def test_ci_setup_steps_before_the_first_check(self):
        self.write("package.json", json.dumps({"scripts": {"validate": "v", "db:generate": "g"}}))
        self.write(".github/workflows/ci.yml", "steps:\n  - uses: actions/checkout@v4\n  - run: pnpm install --frozen-lockfile\n"
                   "  - run: pnpm --filter api db:generate\n  - run: echo hello\n  - run: pnpm run validate\n  - run: pnpm run generate:after\n")
        ci = detect(self.repo)["ci"][0]
        self.assertEqual(ci["setup_steps"], ["pnpm install --frozen-lockfile", "pnpm --filter api db:generate"])
        self.assertEqual(detect(self.repo)["candidates"]["setup"][0]["script"], "db:generate")

    def test_ui_facts_list_candidates_without_choosing(self):
        self.write("pnpm-lock.yaml", "")
        self.write("package.json", json.dumps({"scripts": {"storybook": "storybook dev -p 6006"},
                                               "dependencies": {"lucide-react": "1", "react-icons": "1"}}))
        self.write("src/components/ui/Button.tsx", "import { Plus } from 'lucide-react'\n")
        self.write("src/components/ui/Dialog.tsx", "import { X } from 'lucide-react'\nimport { FaX } from 'react-icons/fa'\n")
        self.write("src/features/cart/components/CartLine.tsx", "")
        self.write("src/__tests__/components/Fake.tsx", "")
        self.write("src/styles/tokens.css", ":root { --a: 1; }")
        self.write("src/styles/app.css", "@import 'tailwindcss';\n@theme { --color-brand: red; }")
        self.write("src/styles/reset.css", "body { margin: 0; }")
        self.write(".storybook/main.ts", "")
        self.write("src/theme/colors.ts", "export const brand = '#123456'\n")
        ui = detect(self.repo)["ui"]
        folders = [(f["path"], f["feature_scoped"]) for f in ui["component_folders"]]
        self.assertEqual(folders[:2], [("src/components", False), ("src/components/ui", False)])
        self.assertIn(("src/features/cart/components", True), folders)
        self.assertNotIn("src/__tests__/components", [f for f, _ in folders])
        self.assertEqual(ui["token_files"], ["src/styles/app.css", "src/styles/tokens.css", "src/theme"])
        self.assertEqual([(i["package"], i["imports"]) for i in ui["icon_packages"]], [("lucide-react", 2), ("react-icons", 1)])
        self.assertEqual(ui["storybook_config"], [".storybook"])
        self.assertEqual(ui["preview_scripts"][0]["command"], "pnpm run storybook")
        self.assertEqual(ui["preview_scripts"][0]["url"], "http://localhost:6006")

    def test_ui_facts_are_empty_without_ui(self):
        self.assertEqual(detect(self.repo)["ui"], {"component_folders": [], "token_files": [], "icon_packages": [],
                                                   "storybook_config": [], "preview_scripts": [], "screens": [], "locales": []})
        self.assertEqual(detect(self.repo)["capture_scripts"], [])

    def test_a_mobile_app_gets_candidates_for_screens_copy_and_capture(self):
        self.write("pnpm-lock.yaml", "")
        self.write("pnpm-workspace.yaml", "packages:\n  - 'apps/*'\n")
        self.write("package.json", '{"scripts": {}}')
        self.write("apps/mobile/package.json", json.dumps({"name": "@acme/mobile", "scripts": {"screenshot": "node scripts/capture.js"},
                                                           "dependencies": {"expo": "1", "expo-router": "1"}}))
        for path in ("features/pet/screens/PetScreen.tsx", "features/home/screens/HomeScreen.tsx", "app/_layout.tsx",
                     "app/(tabs)/_layout.tsx", "i18n/locales/es.ts", "i18n/locales/ca.ts", "i18n/locales/index.ts"):
            self.write(f"apps/mobile/{path}", "")
        report = detect(self.repo)
        self.assertEqual(report["ui"]["screens"], ["apps/mobile/features/*/screens", "apps/mobile/app/**/_layout.tsx"])
        self.assertEqual(report["ui"]["locales"], [{"path": "apps/mobile/i18n/locales", "languages": ["ca", "es"]}])
        self.assertEqual(report["capture_scripts"], [{"command": "pnpm --silent --filter @acme/mobile screenshot", "body": "node scripts/capture.js",
                                                      "declared_in": "apps/mobile"}])

    def test_screens_are_folders_that_hold_components(self):
        self.write("package.json", "{}")
        self.write("src/pages/Home.tsx", "")
        self.write("src/pages/admin/pages/Users.tsx", "")  # inside another candidate
        self.write("cypress/pages/login.ts", "")  # page objects
        self.write("src/__tests__/screens/Fake.tsx", "")
        self.write("legacy/screens/Old.js", "")
        self.write("app/_layout.tsx", "")  # not an Expo Router app
        self.assertEqual(detect(self.repo)["ui"]["screens"], ["legacy/screens", "src/pages"])

    def test_copy_is_a_folder_named_by_language_and_nothing_else(self):
        self.write("src/db/ui.ts", "")
        self.write("src/db/es.ts", "")  # one code among other names
        self.write("src/one/en.json", "")  # one language
        self.write("src/messages/pt-BR.json", "")
        self.write("src/messages/en.json", "")
        self.write("src/messages/en.test.ts", "")
        self.write("public/locales/en/common.json", "")
        self.write("public/locales/fr/common.json", "")
        self.assertEqual(detect(self.repo)["ui"]["locales"], [{"path": "public/locales/{lang}/*.json", "languages": ["en", "fr"]},
                                                              {"path": "src/messages", "languages": ["en", "pt-BR"]}])

    def test_a_capture_command_keeps_the_package_managers_header_out_of_its_output(self):
        root = {"workspaces": ["apps/*"], "scripts": {"screenshots": "node shots.js", "screenshot:ci": "x"}}
        self.write("package.json", json.dumps(root))
        self.write("apps/web/package.json", json.dumps({"name": "web", "scripts": {"screenshot": "node shots.js"}}))
        commands = lambda: [c["command"] for c in detect(self.repo)["capture_scripts"]]
        self.assertEqual(commands(), ["npm run --silent screenshots --", "npm run --silent screenshot --workspace apps/web --"])
        for lockfile, expected in (("bun.lock", ["bun run --silent screenshots", "bun run --silent --cwd apps/web screenshot"]),
                                   ("yarn.lock", ["yarn --silent screenshots", "yarn --silent --cwd apps/web screenshot"]),
                                   ("pnpm-lock.yaml", ["pnpm --silent run screenshots", "pnpm --silent --filter web screenshot"])):
            with self.subTest(lockfile=lockfile):
                self.write(lockfile, "")
                self.assertEqual(commands(), expected)
        os.remove(os.path.join(self.repo, "pnpm-lock.yaml"))
        self.write("package.json", json.dumps({**root, "packageManager": "yarn@4.1.0"}))
        self.assertEqual(commands(), ["yarn screenshots", "yarn workspace web screenshot"])

    def test_a_committed_contract_counts_as_existing(self):
        os.environ["POTHOS_HOME"] = os.path.join(self.tmp.name, "pothos-home")
        self.addCleanup(os.environ.pop, "POTHOS_HOME", None)
        committed = os.path.join(self.repo, ".pothos", "contract.json")
        os.makedirs(os.path.dirname(committed))
        with open(committed, "w") as fh:
            fh.write('{"version": 1, "verify": {"full": "npm test"}}')
        self.assertEqual(os.path.realpath(detect(self.repo)["existing_contract"]), os.path.realpath(committed))

    def contract(self, data, private=True):
        """Save the repository's contract, private or committed, as text or as JSON."""
        home = os.path.join(self.tmp.name, "pothos-home")
        os.environ["POTHOS_HOME"] = home
        subprocess.run(["git", "-C", self.repo, "remote", "add", "origin", "https://github.com/acme/pets.git"], capture_output=True)
        path = os.path.join(home, "contracts", "github.com", "acme", "pets.json") if private else os.path.join(self.repo, ".pothos", "contract.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(data if isinstance(data, str) else json.dumps(data))

    def test_a_verify_fast_that_is_not_the_check_fast_script_is_drift(self):
        self.write("pnpm-lock.yaml", "")
        self.write("package.json", json.dumps({"scripts": {"verify:fast": "v", "check:fast": "c", "lint": "l"}}))
        self.contract({"version": 1, "verify": {"fast": "pnpm run lint", "full": "pnpm test"}})
        drift = detect(self.repo)["contract_drift"]
        self.assertEqual([(d["field"], d["contract"], d["proposed"]) for d in drift], [("verify.fast", "pnpm run lint", "pnpm run check:fast")])
        self.assertIn("names another command", drift[0]["why"])

    def test_a_contract_without_verify_fast_is_drift_while_the_script_exists(self):
        self.write("package.json", json.dumps({"scripts": {"check:fast": "c"}}))
        self.contract({"version": 1, "verify": {"full": "npm test"}})
        drift = detect(self.repo)["contract_drift"]
        self.assertEqual([(d["field"], d["contract"], d["proposed"]) for d in drift], [("verify.fast", None, "npm run check:fast")])
        self.assertIn("has no `verify.fast`", drift[0]["why"])

    def test_no_fast_drift_when_they_agree_or_there_is_nothing_to_compare(self):
        self.assertEqual(detect(self.repo)["contract_drift"], [])  # no contract
        self.write("package.json", json.dumps({"scripts": {"check:fast": "c", "lint": "l"}}))
        for data in ({"version": 1, "verify": {"fast": "npm run check:fast", "full": "npm test"}},
                     {"version": 1, "workflow": "repo"}, "{not json", "[]"):
            with self.subTest(contract=data):
                self.contract(data)
                self.assertEqual(detect(self.repo)["contract_drift"], [])
        self.write("package.json", json.dumps({"scripts": {"lint": "l"}}))
        for verify in ({"fast": "npm run lint", "full": "npm test"}, {"full": "npm test"}):
            with self.subTest(verify=verify):
                self.contract({"version": 1, "verify": verify})
                self.assertEqual(detect(self.repo)["contract_drift"], [])

    def test_a_screen_or_copy_pattern_that_matches_nothing_is_drift(self):
        self.write("apps/mobile/features/pet/screens/PetScreen.tsx", "")
        self.write("apps/mobile/android/res/values-es/strings.xml", "")
        ui = {"screens": ["apps/mobile/features/*/screens", "apps/mobile/features/*/pages"],
              "locales": ["apps/mobile/android/res/values-{lang}/strings.xml", "apps/mobile/i18n/{lang}/*.json", "gone"]}
        self.contract({"version": 1, "verify": {"full": "x"}, "ui": {"screens": ["src/*/screens"]},
                       "run": {"apps": [{"name": "mobile", "path": "apps/mobile", "ui": ui}]}})
        drift = detect(self.repo)["contract_drift"]
        self.assertEqual([(d["field"], d["contract"], d["proposed"]) for d in drift],
                         [("ui.screens[0]", "src/*/screens", None), ("run.apps[0].ui.screens[1]", "apps/mobile/features/*/pages", None),
                          ("run.apps[0].ui.locales[1]", "apps/mobile/i18n/{lang}/*.json", None)])

    def test_in_repo_compares_the_committed_contract_behind_a_private_one(self):
        self.write("package.json", json.dumps({"scripts": {"check:fast": "c"}}))
        self.contract({"version": 1, "verify": {"fast": "npm run check:fast", "full": "npm test"}})
        self.contract({"version": 1, "verify": {"fast": "npm run old", "full": "npm test"}}, private=False)
        self.assertEqual(detect(self.repo)["contract_drift"], [])
        report = detect(self.repo, "--in-repo")
        self.assertEqual([d["contract"] for d in report["contract_drift"]], ["npm run old"])
        self.assertTrue(report["existing_contract"].endswith(os.path.join(".pothos", "contract.json")))

    def test_docs_agent_files_and_existing_contract(self):
        self.write("CONTEXT.md", "# Terms")
        self.write("docs/decisions/0001.md", "x")
        self.write("AGENTS.md", "We track work in Jira, e.g. ABC-12.")
        os.symlink("AGENTS.md", os.path.join(self.repo, "CLAUDE.md"))
        home = os.path.join(self.tmp.name, "pothos-home")
        os.environ["POTHOS_HOME"] = home
        subprocess.run(["git", "-C", self.repo, "remote", "add", "origin", "https://github.com/acme/pets.git"], check=True)
        contract = os.path.join(home, "contracts", "github.com", "acme", "pets.json")
        os.makedirs(os.path.dirname(contract))
        with open(contract, "w") as fh:
            fh.write("{}")
        report = detect(self.repo)
        self.assertEqual(report["docs"]["glossary"], ["CONTEXT.md"])
        self.assertEqual(report["docs"]["decisions"], ["docs/decisions"])
        self.assertEqual(report["agent_files"]["CLAUDE.md"]["symlink_to"], "AGENTS.md")
        self.assertEqual(report["tracker_hints"]["words_found"], ["jira"])
        self.assertEqual(report["tracker_hints"]["issue_keys"], ["ABC"])
        self.assertEqual(report["existing_contract"], contract)

    def test_no_mutation_tool_means_an_empty_list_and_no_ignore_verdict(self):
        report = detect(self.repo)
        self.assertEqual(report["mutation_tools"], [])
        self.assertIsNone(report["mutation_temp_ignored"])

    def test_stryker_config_or_core_package_reports_stryker(self):
        self.write("stryker.config.mjs", "export default {}")
        self.assertEqual(detect(self.repo)["mutation_tools"], ["stryker"])
        os.remove(os.path.join(self.repo, "stryker.config.mjs"))
        self.write("package.json", json.dumps({"devDependencies": {"@stryker-mutator/core": "8.0.0"}}))
        self.assertEqual(detect(self.repo)["mutation_tools"], ["stryker"])

    def test_temp_folder_ignored_only_when_the_ignore_file_names_the_tools_folder(self):
        self.write("stryker.config.json", "{}")
        self.assertFalse(detect(self.repo)["mutation_temp_ignored"])
        self.write(".gitignore", "node_modules\n# stryker leaves a sandbox behind on a crash\n.stryker-tmp/\n")
        self.assertTrue(detect(self.repo)["mutation_temp_ignored"])
        self.write(".gitignore", "/.stryker-tmp\n")
        self.assertTrue(detect(self.repo)["mutation_temp_ignored"])
        self.write(".gitignore", "node_modules\n")
        self.assertFalse(detect(self.repo)["mutation_temp_ignored"])

if __name__ == "__main__":
    unittest.main()
