import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "plugins", "pothos", "skills", "evidence", "scripts", "evidence.py")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class EvidenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = os.path.join(self.tmp.name, "repo")
        self.home = os.path.join(self.tmp.name, "home")
        subprocess.run(["git", "init", "-q", "-b", "feature/login", self.repo], check=True)
        subprocess.run(["git", "-C", self.repo, "remote", "add", "origin", "https://github.com/acme/shop.git"], check=True)
        self.env = {**os.environ, "POTHOS_HOME": self.home}

    def tearDown(self):
        self.tmp.cleanup()

    def contract(self, data):
        path = os.path.join(self.home, "contracts", "github.com", "acme", "shop.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            json.dump({"version": 1, "verify": {"full": "true"}, **data}, fh)

    def run_script(self, *args, timeout=60):
        return subprocess.run([sys.executable, SCRIPT, *args], cwd=self.repo, env=self.env,
                              capture_output=True, text=True, timeout=timeout)

    def test_dir_is_per_branch_outside_the_repo(self):
        out = self.run_script("dir").stdout.strip()
        self.assertEqual(out, os.path.join(self.home, "evidence", "github.com", "acme", "shop", "feature-login"))
        self.assertTrue(os.path.isdir(out))
        self.assertFalse(out.startswith(self.repo))

    def test_serve_without_contract_exits_2(self):
        self.assertEqual(self.run_script("serve").returncode, 2)

    def test_serve_without_dev_command_exits_3(self):
        self.contract({})
        self.assertEqual(self.run_script("serve").returncode, 3)

    def test_serve_unknown_environment_exits_3(self):
        self.contract({"run": {"dev": "true", "url": "http://127.0.0.1:1", "environments": [{"name": "dev", "dev": "true"}]}})
        self.assertEqual(self.run_script("serve", "--env", "prod").returncode, 3)

    def test_serve_waits_for_the_url_then_stop_kills_it(self):
        port = free_port()
        self.contract({"run": {"dev": f"sleep 1 && {sys.executable} -m http.server {port} --bind 127.0.0.1",
                               "url": f"http://127.0.0.1:{port}/"}})
        result = self.run_script("serve", "--timeout", "30")
        self.assertEqual(result.returncode, 0, result.stderr)
        pid = result.stdout.split("pid=")[1].split()[0]
        self.assertEqual(self.run_script("serve").stdout.split()[0], "already-running")
        self.assertEqual(self.run_script("stop", pid).returncode, 0)

    def test_serve_refuses_the_server_of_another_checkout_until_it_is_stopped(self):
        self.commit("README.md")
        base = os.path.join(self.tmp.name, "base")
        subprocess.run(["git", "-C", self.repo, "worktree", "add", "-q", "--detach", base], check=True)
        port = free_port()
        server = f"{sys.executable} -m http.server {port} --bind 127.0.0.1"
        self.contract({"run": {"dev": server, "url": f"http://127.0.0.1:{port}/",
                               "environments": [{"name": "prod", "dev": f"BACKEND=prod {server}"}]}})
        pid = self.run_script("serve").stdout.split("pid=")[1].split()[0]
        other = subprocess.run([sys.executable, SCRIPT, "serve"], cwd=base, env=self.env, capture_output=True, text=True)
        for refused in (other, self.run_script("serve", "--env", "prod")):
            self.assertEqual((refused.returncode, refused.stdout), (1, ""))
            self.assertIn(f"evidence.py stop {pid}", refused.stderr)
        self.assertEqual(self.run_script("stop", pid).returncode, 0)
        again = subprocess.run([sys.executable, SCRIPT, "serve"], cwd=base, env=self.env, capture_output=True, text=True)
        self.assertTrue(again.stdout.startswith("pid="), again.stderr)
        self.run_script("stop", again.stdout.split("pid=")[1].split()[0])

    def test_serve_says_when_it_did_not_start_the_server(self):
        port = free_port()
        server = subprocess.Popen([sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(server.wait)
        self.addCleanup(server.kill)
        self.contract({"run": {"dev": "exit 1", "url": f"http://127.0.0.1:{port}/"}})
        for _ in range(100):
            result = self.run_script("serve")
            if result.returncode == 0:
                break
        self.assertEqual(result.stdout, f"already-running url=http://127.0.0.1:{port}/\n")
        self.assertIn("did not start this server", result.stderr)

    def test_serve_reads_the_timeout_before_it_starts_anything(self):
        self.contract({"run": {"dev": "touch started", "url": f"http://127.0.0.1:{free_port()}/"}})
        self.assertEqual(self.run_script("serve", "--timeout", "3m").returncode, 64)
        self.assertFalse(os.path.exists(os.path.join(self.repo, "started")))

    def test_stop_fails_when_the_server_left_the_dev_commands_processes(self):
        port = free_port()
        daemon = (f"import subprocess; p = subprocess.Popen(['{sys.executable}', '-m', 'http.server', '{port}', '--bind', '127.0.0.1'], "
                  "start_new_session=True); open('daemon.pid', 'w').write(str(p.pid))")
        self.contract({"run": {"dev": f'{sys.executable} -c "{daemon}"', "url": f"http://127.0.0.1:{port}/"}})
        pid = self.run_script("serve").stdout.split("pid=")[1].split()[0]
        result = self.run_script("stop", pid)
        with open(os.path.join(self.repo, "daemon.pid")) as fh:
            os.kill(int(fh.read()), signal.SIGKILL)
        self.assertEqual(result.returncode, 1)
        self.assertIn("still answers", result.stderr)

    def test_a_capture_on_a_detached_head_says_so(self):
        self.commit("README.md")
        subprocess.run(["git", "-C", self.repo, "checkout", "-q", "--detach"], check=True)
        self.fake_tool("adb", "printf '\\211PNG'")
        self.assertIn("HEAD is detached", self.run_script("emu", "home").stderr)

    def test_serve_reports_a_dev_command_that_dies(self):
        self.contract({"run": {"dev": "echo cannot-start; exit 4", "url": f"http://127.0.0.1:{free_port()}/"}})
        result = self.run_script("serve", "--timeout", "20")
        self.assertEqual(result.returncode, 1)
        self.assertIn("exited with 4", result.stderr)

    def commit(self, rel):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "w").close()
        git = ["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", rel], check=True)

    def test_plan_lists_only_the_apps_the_branch_touches(self):
        self.commit("README.md")
        subprocess.run(["git", "-C", self.repo, "branch", "main"], check=True)
        self.commit("apps/mobile/screen.tsx")
        self.contract({"run": {"apps": [{"name": "web", "path": "apps/web", "screenshots": "web"},
                                        {"name": "mobile", "path": "apps/mobile", "screenshots": "none"}]},
                       "pr": {"base": "main"}})
        out = self.run_script("plan").stdout
        self.assertIn("app=mobile screenshots=none", out)
        self.assertNotIn("app=web", out)

    def write_file(self, rel, text):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)

    def mobile_contract(self, capture=True):
        app = {"name": "mobile", "path": "apps/mobile", "screenshots": "android-emulator",
               "ui": {"components": ["apps/mobile/components"], "tokens": ["apps/mobile/shared/theme"],
                      "screens": ["apps/mobile/features/*/screens", "apps/mobile/app/**/_layout.tsx"],
                      "locales": ["apps/mobile/shared/i18n/locales"], "languages": ["es", "ca"]}}
        if capture:
            app["capture"] = {"command": f"{sys.executable} capture.py"}
        self.contract({"run": {"apps": [app]}, "pr": {"base": "main"}})

    def test_screens_names_the_screens_the_branch_touches_and_the_importers_of_a_component(self):
        self.write_file("apps/mobile/features/pet/screens/PetScreen.tsx", "import { Button } from '@/primitives/Button/Button';\n")
        self.write_file("apps/mobile/features/home/screens/HomeScreen.tsx", "import { Card } from '@/primitives/Card/Card';\n")
        self.write_file("apps/mobile/components/primitives/Button/Button.tsx", "export const Button = 1;\n")
        self.write_file("apps/mobile/shared/i18n/locales/ca.ts", "export const ca = {};\n")
        self.commit("README.md")
        subprocess.run(["git", "-C", self.repo, "branch", "main"], check=True)
        self.write_file("apps/mobile/components/primitives/Button/Button.tsx", "export const Button = 2;\n")
        self.write_file("apps/mobile/components/primitives/Button/Button.spec.tsx", "test\n")
        self.write_file("apps/mobile/shared/i18n/locales/ca.ts", "export const ca = { a: 1 };\n")
        self.write_file("apps/mobile/app/(tabs)/_layout.tsx", "layout\n")
        self.commit("apps/mobile/features/pet/screens/other.txt")
        self.mobile_contract()
        result = self.run_script("screens")
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout
        self.assertIn("screen apps/mobile/app/(tabs)/_layout.tsx", out)
        self.assertIn("via apps/mobile/components/primitives/Button/Button.tsx: apps/mobile/features/pet/screens/PetScreen.tsx", out)
        self.assertNotIn("HomeScreen", out.split("via")[1].split("\n")[0])
        self.assertNotIn("Button.spec", out)
        self.assertIn("copy ca", out)
        self.assertIn("languages es,ca", out)
        self.assertIn(f"capture {sys.executable} capture.py (app mobile)", out)

    def shared_package_contract(self):
        def app(name, languages, **more):
            return {"name": name, "path": f"apps/{name}", "screenshots": "none", **more,
                    "ui": {"screens": [f"apps/{name}/screens"], "components": ["packages/ui"],
                           "locales": [f"apps/{name}/locales"], "languages": languages}}
        self.contract({"run": {"apps": [app("web", ["en", "fr"]), app("mobile", ["es", "ca"], capture={"command": "shoot"}),
                                        {"name": "api", "path": "apps/api"}]}, "pr": {"base": "main"}})

    def test_a_package_two_apps_list_in_their_ui_reaches_both(self):
        self.write_file("apps/web/screens/Pay.tsx", "import { Card } from '@acme/ui/Card';\n")
        self.write_file("apps/mobile/screens/Home.tsx", "import { Card } from '@acme/ui/Card';\n")
        self.commit("README.md")
        subprocess.run(["git", "-C", self.repo, "branch", "main"], check=True)
        self.write_file("apps/mobile/locales/ca.json", "{}\n")
        self.commit("packages/ui/Card.tsx")
        self.shared_package_contract()
        self.assertEqual([line.split()[0] for line in self.run_script("plan").stdout.splitlines()], ["app=web", "app=mobile"])
        self.assertEqual(self.run_script("screens").stdout.splitlines(), [
            "via packages/ui/Card.tsx: apps/mobile/screens/Home.tsx, apps/web/screens/Pay.tsx",
            "copy ca",
            "languages es,ca (es always; the rest because copy changed) (app mobile)",
            "capture shoot (app mobile)",
            "languages en (en always) (app web)",
            "capture none (app web): no capture command in the contract; use the device, or list the screens to check by hand"])

    def test_screens_matches_an_import_by_the_whole_module_name(self):
        for name, text in (("Whole", "import { Card } from './card'"), ("Longer", "import { JobCard } from './job-card'"),
                           ("Lazy", "const Card = lazy(() => import('@/ui/card'))"), ("Esm", "import { Card } from './card.js'"),
                           ("Part", "import { styles } from './card.styles'"), ("Folder", "import { Tabs } from '@/ui/tabs'"),
                           ("Inside", "import { Tab } from '@/ui/tabs/tab'"), ("Style", "import '../ui/theme.css'")):
            self.write_file(f"src/screens/{name}.tsx", text + ";\n")
        self.commit("README.md")
        subprocess.run(["git", "-C", self.repo, "branch", "main"], check=True)
        self.write_file("src/ui/tabs/index.tsx", "x\n")
        self.write_file("src/ui/theme.css", "x\n")
        self.commit("src/ui/card.tsx")
        self.contract({"ui": {"screens": ["src/screens"], "components": ["src/ui"]}, "pr": {"base": "main"}})
        lines = self.run_script("screens").stdout.splitlines()
        self.assertEqual(lines[:3], [
            "via src/ui/card.tsx: src/screens/Esm.tsx, src/screens/Lazy.tsx, src/screens/Whole.tsx",
            "via src/ui/tabs/index.tsx: src/screens/Folder.tsx",
            "via src/ui/theme.css: src/screens/Style.tsx"])

    def test_screens_captures_only_the_first_language_when_no_copy_changed(self):
        self.commit("README.md")
        subprocess.run(["git", "-C", self.repo, "branch", "main"], check=True)
        self.commit("apps/mobile/features/pet/screens/PetScreen.tsx")
        self.mobile_contract(capture=False)
        out = self.run_script("screens").stdout
        self.assertIn("screen apps/mobile/features/pet/screens/PetScreen.tsx", out)
        self.assertIn("languages es (es always)", out)
        self.assertIn("capture none", out)

    def test_screens_says_none_when_the_branch_reaches_no_screen(self):
        self.commit("README.md")
        subprocess.run(["git", "-C", self.repo, "branch", "main"], check=True)
        self.commit("apps/mobile/features/pet/api/pet.ts")
        self.mobile_contract()
        out = self.run_script("screens").stdout
        self.assertTrue(out.startswith("none:"), out)

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo, *args], capture_output=True, text=True, check=True).stdout.strip()

    def test_screens_leaves_out_what_the_base_gained_when_the_local_base_is_behind(self):
        self.commit("README.md")
        self.git("branch", "main")
        self.commit("apps/mobile/features/pet/screens/MergedByOthers.tsx")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit("apps/mobile/features/home/screens/HomeScreen.tsx")
        self.mobile_contract()
        out = self.run_script("screens").stdout
        self.assertIn("screen apps/mobile/features/home/screens/HomeScreen.tsx", out)
        self.assertNotIn("MergedByOthers", out)

    def test_screens_and_plan_fail_when_the_base_is_unknown(self):
        self.commit("apps/mobile/features/home/screens/HomeScreen.tsx")
        self.mobile_contract()
        for command in ("screens", "plan"):
            result = self.run_script(command, "--base", "develop")
            self.assertEqual((result.returncode, result.stdout), (1, ""), command)
            self.assertIn("no commit in common with develop", result.stderr)

    def test_screens_sees_names_with_spaces_and_accents(self):
        self.commit("README.md")
        self.git("branch", "main")
        self.commit("apps/mobile/features/home/screens/Información.tsx")
        self.write_file("apps/mobile/features/home/screens/Order details.tsx", "x\n")
        self.mobile_contract()
        out = self.run_script("screens").stdout
        self.assertIn("screen apps/mobile/features/home/screens/Información.tsx", out)
        self.assertIn("screen apps/mobile/features/home/screens/Order details.tsx", out)

    def test_screens_looks_for_importers_only_in_files_of_the_repository(self):
        screen = "import { Button } from '@/ui/Button';\n"
        self.write_file(".gitignore", "worktrees/\n")
        self.write_file("src/pet/screens/PetScreen.tsx", screen)
        self.write_file("worktrees/other/src/pet/screens/PetScreen.tsx", screen)
        self.commit("README.md")
        self.git("branch", "main")
        self.commit("src/ui/Button.tsx")
        self.contract({"ui": {"screens": ["**/screens/*.tsx"], "components": ["src/ui"]}, "pr": {"base": "main"}})
        self.assertIn("via src/ui/Button.tsx: src/pet/screens/PetScreen.tsx\n", self.run_script("screens").stdout)

    CAPTURE_STUB = "\n".join([
        "import os, sys",
        "args = sys.argv[1:]",
        "out = args[args.index('--out') + 1]",
        "langs = args[args.index('--lang') + 1].split(',') if '--lang' in args else ['es']",
        "names = [a for i, a in enumerate(args) if not a.startswith('--') and (i == 0 or args[i-1] not in ('--out', '--lang'))]",
        "assert '--base' not in args, 'the command never sees --base'",
        "version = open('version.txt').read().strip() + ('+setup' if os.path.exists('setup-ran') else '')",
        "os.makedirs(out, exist_ok=True)",
        "for n in names:",
        "    for l in langs:",
        "        p = os.path.join(out, f'{n}-{l}.png')",
        "        open(p, 'w').write(version)",
        "        print(p)",
    ]) + "\n"

    def test_capture_runs_the_contract_command_and_keeps_the_after_images(self):
        self.write_file("capture.py", self.CAPTURE_STUB)
        self.write_file("version.txt", "new\n")
        self.mobile_contract()
        result = self.run_script("capture", "home", "--lang", "es,ca")
        self.assertEqual(result.returncode, 0, result.stderr)
        folder = self.run_script("dir").stdout.strip()
        names = sorted(os.path.basename(p) for p in result.stdout.split())
        self.assertEqual(names, ["after-home-ca.png", "after-home-es.png"])
        for name in names:
            self.assertEqual(open(os.path.join(folder, name)).read(), "new")

    def test_capture_with_base_pairs_the_images_from_a_worktree_of_the_base_after_run_setup(self):
        self.write_file("capture.py", self.CAPTURE_STUB)
        self.write_file("version.txt", "old\n")
        self.commit("README.md")
        subprocess.run(["git", "-C", self.repo, "branch", "main"], check=True)
        self.write_file("version.txt", "new\n")
        self.commit("apps/mobile/features/home/screens/HomeScreen.tsx")
        app = {"name": "mobile", "path": "apps/mobile", "capture": {"command": f"{sys.executable} capture.py"},
               "ui": {"screens": ["apps/mobile/features/*/screens"], "languages": ["es"]}}
        self.contract({"run": {"setup": f"{sys.executable} -c \"open('setup-ran', 'w').close()\"", "apps": [app]}, "pr": {"base": "main"}})
        result = self.run_script("capture", "home", "--base", "main", timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        folder = self.run_script("dir").stdout.strip()
        names = sorted(os.path.basename(p) for p in result.stdout.split())
        self.assertEqual(names, ["after-home-es.png", "before-home-es.png"])
        self.assertEqual(open(os.path.join(folder, "after-home-es.png")).read(), "new")
        self.assertEqual(open(os.path.join(folder, "before-home-es.png")).read(), "old+setup")
        self.assertFalse(os.path.exists(os.path.join(self.repo, "setup-ran")), "run.setup ran in the worktree, not here")
        worktrees = subprocess.run(["git", "-C", self.repo, "worktree", "list"], capture_output=True, text=True).stdout
        self.assertEqual(len(worktrees.strip().splitlines()), 1, worktrees)

    def test_capture_takes_the_before_images_where_the_branch_started(self):
        self.write_file("capture.py", self.CAPTURE_STUB)
        self.write_file("version.txt", "weeks old\n")
        self.commit("README.md")
        self.git("branch", "main")
        self.write_file("version.txt", "current\n")
        self.commit("docs.md")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.write_file("version.txt", "new\n")
        self.commit("apps/mobile/features/home/screens/HomeScreen.tsx")
        self.mobile_contract()
        result = self.run_script("capture", "home", "--base", "main", timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        with open(os.path.join(self.run_script("dir").stdout.strip(), "before-home-es.png")) as fh:
            self.assertEqual(fh.read(), "current")

    def test_capture_keeps_the_after_images_and_says_why_when_the_base_cannot_be_captured(self):
        self.commit("README.md")
        subprocess.run(["git", "-C", self.repo, "branch", "main"], check=True)
        self.write_file("capture.py", self.CAPTURE_STUB)
        self.write_file("version.txt", "new\n")
        self.commit("apps/mobile/features/home/screens/HomeScreen.tsx")
        self.mobile_contract()
        result = self.run_script("capture", "home", "--base", "main", timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([os.path.basename(p) for p in result.stdout.split()], ["after-home-es.png"])
        self.assertIn("before: on main, the capture command exited", result.stderr)
        self.assertIn("captured the new state only", result.stderr)
        result = self.run_script("capture", "home", "--base", "no-such-branch")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no ref named no-such-branch", result.stderr)

    def test_screens_reads_the_language_from_the_lang_segment_of_a_locales_pattern(self):
        self.commit("README.md")
        subprocess.run(["git", "-C", self.repo, "branch", "main"], check=True)
        self.write_file("apps/mobile/i18n/ca/common.json", "{}\n")
        self.write_file("android/app/src/main/res/values-en/strings.xml", "<resources/>\n")
        self.commit("apps/mobile/i18n/ca/pet.json")
        app = {"name": "mobile", "path": "apps/mobile",
               "ui": {"screens": ["apps/mobile/features/*/screens"], "languages": ["es", "ca", "en"],
                      "locales": ["apps/mobile/i18n/{lang}/*.json"]}}
        self.contract({"run": {"apps": [app]},
                       "ui": {"screens": ["android/app/src/main/java/**/*Screen.kt"], "locales": ["android/app/src/main/res/values-{lang}/strings.xml"],
                              "languages": ["es", "en"]},
                       "pr": {"base": "main"}})
        result = self.run_script("screens")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("copy ca, en", result.stdout)
        self.assertNotIn("common", result.stdout)

    def test_capture_reads_the_images_from_what_a_package_manager_prints(self):
        self.write_file("capture.py", "import os\nos.makedirs('shots', exist_ok=True)\nopen('shots/home-es.png', 'w').close()\n"
                                      "print('\\n> app@1.0.0 capture\\n> python capture.py home\\n')\nprint('shots/home-es.png')\n")
        self.mobile_contract()
        result = self.run_script("capture", "home")
        self.assertEqual((result.returncode, os.path.basename(result.stdout.strip())), (0, "after-home-es.png"), result.stderr)
        self.write_file("capture.py", "print('shots/missing.png')\n")
        result = self.run_script("capture", "home")
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not exist", result.stderr)

    def test_capture_passes_each_screen_as_one_argument(self):
        self.write_file("capture.py", self.CAPTURE_STUB.replace("        open(p", "        os.makedirs(os.path.dirname(p), exist_ok=True)\n        open(p"))
        self.write_file("version.txt", "new\n")
        self.mobile_contract()
        result = self.run_script("capture", "(tabs)/index", "(auth)/index", "Order details")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([os.path.basename(p) for p in result.stdout.splitlines()],
                         ["after-(tabs)-index-es.png", "after-(auth)-index-es.png", "after-Order details-es.png"])

    def test_capture_without_a_capture_command_exits_3(self):
        self.mobile_contract(capture=False)
        result = self.run_script("capture", "home")
        self.assertEqual(result.returncode, 3)
        self.assertIn("no capture command", result.stderr)

    def test_capture_reports_a_command_that_fails(self):
        self.write_file("capture.py", "import sys; sys.exit(7)\n")
        self.mobile_contract()
        result = self.run_script("capture", "home")
        self.assertEqual(result.returncode, 1)
        self.assertIn("exited 7", result.stderr)

    def test_plan_without_apps_reports_the_repository_and_flags_unknown(self):
        self.contract({"run": {"dev": "true"}})
        out = self.run_script("plan").stdout
        self.assertIn("app=(repository) screenshots=unknown", out)
        self.assertIn("plant audit", out)

    def test_serve_unknown_app_exits_3(self):
        self.contract({"run": {"apps": [{"name": "web", "path": "apps/web"}]}})
        self.assertEqual(self.run_script("serve", "--app", "admin").returncode, 3)

    def test_a_dev_command_that_backgrounds_the_server_and_exits_0_is_waited_for(self):
        port = free_port()
        self.contract({"run": {"dev": f"(sleep 1; exec {sys.executable} -m http.server {port} --bind 127.0.0.1) & exit 0",
                               "url": f"http://127.0.0.1:{port}/"}})
        result = self.run_script("serve", "--timeout", "20")
        self.assertEqual(result.returncode, 0, result.stderr)
        pid = result.stdout.split("pid=")[1].split()[0]
        self.assertEqual(self.run_script("stop", pid).returncode, 0)

    def test_stop_never_signals_the_callers_process_group(self):
        for pid in ("0", "1"):
            self.assertEqual(self.run_script("stop", pid).returncode, 64, pid)

    def test_each_app_keeps_its_own_server_log(self):
        self.contract({"run": {"apps": [{"name": "web", "path": "apps/web", "dev": "false", "url": "http://127.0.0.1:9/"},
                                        {"name": "admin", "path": "apps/admin", "dev": "false", "url": "http://127.0.0.1:9/"}]}})
        self.run_script("serve", "--app", "web", "--timeout", "3")
        self.run_script("serve", "--app", "admin", "--timeout", "3")
        folder = self.run_script("dir").stdout.strip()
        self.assertEqual(sorted(f for f in os.listdir(folder) if f.startswith("server-")), ["server-admin.log", "server-web.log"])

    def test_an_unreadable_contract_exits_2(self):
        path = os.path.join(self.home, "contracts", "github.com", "acme", "shop.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write("{not json")
        result = self.run_script("plan")
        self.assertEqual(result.returncode, 2)
        self.assertIn("not valid JSON", result.stderr)

    def fake_tool(self, name, body):
        """A stand-in for gh or adb on PATH that logs its arguments to calls.log."""
        bin_dir = os.path.join(self.tmp.name, "bin")
        os.makedirs(bin_dir, exist_ok=True)
        path = os.path.join(bin_dir, name)
        with open(path, "w") as fh:
            fh.write(f"#!/bin/sh\necho \"{name} $*\" >> {self.tmp.name}/calls.log\n{body}\n")
        os.chmod(path, 0o755)
        self.env["PATH"] = bin_dir + os.pathsep + os.environ["PATH"]

    def calls(self):
        with open(os.path.join(self.tmp.name, "calls.log")) as fh:
            return fh.read().splitlines()

    def screenshot(self, name="after home.png"):
        path = os.path.join(self.tmp.name, name)
        with open(path, "wb") as fh:
            fh.write(b"\x89PNG fake")
        return path

    def test_upload_needs_the_contract_to_enable_it(self):
        self.contract({})
        self.fake_tool("gh", "exit 0")
        result = self.run_script("upload", self.screenshot())
        self.assertEqual(result.returncode, 3)
        self.assertIn("github-release", result.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "calls.log")))

    def test_upload_creates_the_month_release_and_names_assets_after_the_branch(self):
        self.contract({"pr": {"evidence": "github-release"}})
        self.fake_tool("gh", 'case "$1 $2" in "release view") exit 1;; "pr view") exit 1;; esac; exit 0')
        result = self.run_script("upload", self.screenshot())
        self.assertEqual(result.returncode, 0, result.stderr)
        tag = "pr-evidence-" + time.strftime("%Y-%m")
        self.assertEqual(result.stdout.strip(),
                         f"![feature-login-after-home.png](https://github.com/acme/shop/releases/download/{tag}/feature-login-after-home.png)")
        calls = self.calls()
        self.assertTrue(any(c.startswith(f"gh release create {tag} -R github.com/acme/shop --prerelease") for c in calls))
        self.assertTrue(any(c.startswith(f"gh release upload {tag} ") and "feature-login-after-home.png -R github.com/acme/shop --clobber" in c
                            for c in calls))
        self.assertFalse(any(c.startswith(("gh release delete", "gh release delete-asset")) for c in calls))

    def test_upload_names_assets_after_the_pull_request_and_links_videos(self):
        self.contract({"pr": {"evidence": "github-release"}})
        self.fake_tool("gh", 'case "$1 $2" in "pr view") echo 42;; esac; exit 0')
        result = self.run_script("upload", self.screenshot("flow.mp4"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("[pr42-flow.mp4](https://github.com/acme/shop/releases/download/"))
        self.assertFalse(any(c.startswith("gh release create") for c in self.calls()))

    def test_upload_reports_a_missing_file_before_calling_github(self):
        self.contract({"pr": {"evidence": "github-release"}})
        self.fake_tool("gh", "exit 0")
        result = self.run_script("upload", os.path.join(self.tmp.name, "nope.png"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("no such file", result.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "calls.log")))

    def test_shot_never_passes_an_earlier_capture_for_a_new_one(self):
        for name in ("brave-browser", "google-chrome"):
            self.fake_tool(name, 'for a in "$@"; do case "$a" in --screenshot=*) echo page > "${a#--screenshot=}";; esac; done')
        first = self.run_script("shot", "http://127.0.0.1:1/", "after-login")
        self.assertEqual(first.returncode, 0, first.stderr)
        for name in ("brave-browser", "google-chrome"):
            self.fake_tool(name, "echo 'no display' >&2; exit 1")
        again = self.run_script("shot", "http://127.0.0.1:1/", "after-login")
        self.assertEqual((again.returncode, again.stdout), (1, ""))
        self.assertIn("no display", again.stderr)
        self.assertFalse(os.path.exists(first.stdout.strip()))

    def test_emu_saves_the_emulator_screenshot_in_the_branch_folder(self):
        self.fake_tool("adb", "printf '\\211PNG fake'")
        result = self.run_script("emu", "after home")
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout.strip()
        self.assertTrue(out.endswith(os.path.join("feature-login", "after-home.png")))
        with open(out, "rb") as fh:
            self.assertTrue(fh.read().startswith(b"\x89PNG"))

    def test_emu_without_a_device_fails(self):
        self.fake_tool("adb", "echo 'error: no devices/emulators found' >&2; exit 1")
        result = self.run_script("emu", "after")
        self.assertEqual(result.returncode, 1)
        self.assertIn("no devices", result.stderr)

    def test_draft_pairs_the_captures_and_quotes_the_verify_line(self):
        self.contract({})
        self.commit("one.txt")
        out = self.run_script("dir").stdout.strip()
        for name in ("before-home-es.png", "after-home-es.png", "after-cart.png", "notes.txt"):
            open(os.path.join(out, name), "w").close()
        os.utime(os.path.join(out, "before-home-es.png"), (1, 1))
        result = self.run_script("draft")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertIn('| home-es | <img src="before-home-es.png" width="280"> | <img src="after-home-es.png" width="280"> |', result.stdout)
        self.assertIn('| cart | not captured | <img src="after-cart.png" width="280"> |', result.stdout)
        self.assertIn("**Checked:** not verified: no full receipt for", result.stdout)
        self.assertIn("**Not shown:** cart: no before capture", result.stdout)
        os.utime(os.path.join(out, "after-cart.png"), (1, 1))
        self.assertIn("capture again unless the commit cannot change them: after-cart.png", self.run_script("draft").stderr)

    def test_draft_without_captures_leaves_the_table_out(self):
        self.contract({})
        self.commit("one.txt")
        out = self.run_script("draft").stdout
        self.assertNotIn("| Before |", out)
        self.assertIn("- **Before:** <what was wrong", out)

    def test_usage_errors_exit_64(self):
        self.assertEqual(self.run_script().returncode, 64)
        self.assertEqual(self.run_script("shot", "http://x").returncode, 64)
        self.assertEqual(self.run_script("stop", "abc").returncode, 64)
        self.assertEqual(self.run_script("upload").returncode, 64)


if __name__ == "__main__":
    unittest.main()
