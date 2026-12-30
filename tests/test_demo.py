import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "plugins", "pothos", "skills", "demo", "scripts")
SCRIPT = os.path.join(SCRIPTS, "demo.py")
GUARD = os.path.join(ROOT, "plugins", "pothos", "shared", "merge_guard.py")
sys.path.insert(0, SCRIPTS)
import demo  # noqa: E402
import demolib  # noqa: E402

# A recorder of the repository's own: it leaves what the take format asks for, and can be told to misbehave.
RECORDER = r'''
import json, os, signal, subprocess, sys, time
out, mode = os.environ["DEMO_OUT"], os.environ["DEMO_MODE"]
plan = json.load(open(os.environ["DEMO_PLAN"]))
installed = {path: open(path).read() for path in sys.argv[1:] if os.path.isfile(path)}
stage = [name for name in os.listdir("cypress/e2e") if "stage" in name] if os.path.isdir("cypress/e2e") else []
open(os.path.join(out, "seen.json"), "w").write(json.dumps({
    "argv": sys.argv[1:], "stage": os.environ["DEMO_STAGE"], "installed": installed,
    "staged": open(os.path.join("cypress/e2e", stage[0])).read() if stage else None,
    "command_log": os.environ.get("CYPRESS_NO_COMMAND_LOG")}))
attempts = os.path.join(os.path.dirname(os.environ["DEMO_PLAN"]), "..", "..", "attempts")
open(attempts, "a").write("x")
behaviour = open("behaviour").read().strip() if os.path.exists("behaviour") else "ok"
if behaviour == "fail":
    sys.exit(7)
if behaviour == "writes":
    json.dump([{"step": "pick", "method": "POST", "url": "https://shop.test/orders"}], open(os.path.join(out, "writes.json"), "w"))
    sys.exit(1)
if behaviour == "stubborn":
    # Something the recorder started that ignores being asked to stop, as a browser can.
    child = subprocess.Popen([sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(120)"])
    open("child.pid", "w").write(str(child.pid))
    time.sleep(120)
if behaviour == "stall" or (behaviour == "stall-once" and len(open(attempts).read()) == 1):
    time.sleep(120)
open(os.path.join(out, "heartbeat"), "w").write("start\n")
if mode == "rehearse":
    os.makedirs(os.path.join(out, "shots"))
    for i, step in enumerate(plan["steps"]):
        open(os.path.join(out, "shots", f"{i + 1:02d}-{step['id']}.png"), "wb").write(b"png")
    sys.exit(0)
os.makedirs(os.path.join(out, "frames"))
lines, marks, at = [], [], 0.0
for i, step in enumerate(plan["steps"]):
    open(os.path.join(out, "frames", f"{i:05d}.jpg"), "wb").write(b"jpg")
    lines += [f"file 'frames/{i:05d}.jpg'", f"duration {step['seconds']:.4f}"]
    marks.append({"id": step["id"], "start": at, "settled": at})
    at += step["seconds"]
lines.append(f"file 'frames/{len(plan['steps']) - 1:05d}.jpg'")
open(os.path.join(out, "frames.txt"), "w").write("\n".join(lines) + "\n")
json.dump({"format": plan["format"], "steps": marks}, open(os.path.join(out, "marks.json"), "w"))
'''

DEMO = {
    "title": "Orders by region", "slug": "orders-by-region", "start": {"path": "/orders"},
    "steps": [
        {"id": "intro", "say": "Today we're showing how the orders list narrows to one region for each team.", "do": []},
        {"id": "pick", "say": "We choose a region, and the list follows.", "do": [{"press": "[data-test=region]"}]},
    ],
}
YES = "yes, record it"


def read(path):
    with open(path) as fh:
        return fh.read()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def listening(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def alive(pid, patience=5.0):
    """Whether a process is still there after `patience` seconds: one that was killed stays visible until init reaps it."""
    deadline = time.monotonic() + patience
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        time.sleep(0.1)
    return True


class DemoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = os.path.join(self.tmp.name, "repo")
        self.home = os.path.join(self.tmp.name, "home")
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)
        subprocess.run(["git", "-C", self.repo, "remote", "add", "origin", "https://github.com/acme/shop.git"], check=True)
        self.env = {**os.environ, "POTHOS_HOME": self.home, "DEMO_VOICE": "off"}
        self.demos = os.path.join(self.home, "demos", "github.com", "acme", "shop")
        self.folder = os.path.join(self.demos, "orders-by-region")
        with open(os.path.join(self.repo, "recorder.py"), "w") as fh:
            fh.write(RECORDER)

    def contract(self, demo=None, **more):
        path = os.path.join(self.home, "contracts", "github.com", "acme", "shop.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        data = {"version": 1, "verify": {"full": "true"}, **more}
        if demo is not None:
            self.port = free_port()
            data["demo"] = {"recorder": "command", "command": f"{sys.executable} recorder.py",
                            "dev": f"{sys.executable} -m http.server {self.port} --bind 127.0.0.1",
                            "url": f"http://127.0.0.1:{self.port}", **demo}
        with open(path, "w") as fh:
            json.dump(data, fh)

    def script(self, folder=None, **changes):
        folder = folder or self.folder
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "demo.json"), "w") as fh:
            json.dump({**DEMO, **changes}, fh)

    def run_script(self, *args, timeout=90):
        return subprocess.run([sys.executable, SCRIPT, *args], cwd=self.repo, env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=timeout)

    def behave(self, how):
        with open(os.path.join(self.repo, "behaviour"), "w") as fh:
            fh.write(how)

    def approved(self, **changes):
        self.script(**changes)
        self.assertEqual(self.run_script("approve", "orders-by-region", "--quote", YES).returncode, 0)

    def lint(self, **changes):
        self.script(**changes)
        return self.run_script("lint", "orders-by-region")

    def shown(self):
        return self.run_script("script", "orders-by-region").stdout

    def test_dir_is_per_repository_outside_the_repo(self):
        self.assertEqual(self.run_script("dir").stdout.strip(), self.demos)
        out = self.run_script("dir", "orders-by-region").stdout.strip()
        self.assertEqual(out, self.folder)
        self.assertTrue(os.path.isdir(out))
        self.assertFalse(out.startswith(self.repo))

    def test_a_name_that_could_leave_the_folder_is_refused(self):
        self.assertEqual(self.run_script("dir", "../elsewhere").returncode, 64)

    def test_list_names_demos_and_stages_and_survives_a_broken_demo(self):
        self.script()
        for name, text in (("broken", "{"), ("a-list", "[]")):
            os.makedirs(os.path.join(self.demos, name))
            with open(os.path.join(self.demos, name, "demo.json"), "w") as fh:
                fh.write(text)
        os.makedirs(os.path.join(self.demos, "_stages"))
        with open(os.path.join(self.demos, "_stages", "busy-store.ts"), "w") as fh:
            fh.write("/** Stage: a store with forty orders. */\n")
        result = self.run_script("list")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("demo  orders-by-region  Orders by region  (no video)", result.stdout)
        self.assertIn("demo  broken  (unreadable", result.stdout)
        self.assertIn("demo  a-list  (unreadable", result.stdout)
        self.assertIn("stage busy-store  Stage: a store with forty orders.", result.stdout)

    def test_lint_passes_a_sound_script(self):
        result = self.lint()
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "ok"))

    def test_lint_errors_stop_and_name_the_field(self):
        steps = [{"id": "a", "say": "x" * 121, "do": [{"press": "", "point": "b"}]}, {"id": "a", "say": "again"}]
        result = self.lint(steps=steps, start={})
        self.assertEqual(result.returncode, 1)
        for expected in ("start.path", "121 characters", "needs exactly one of", "'a' is used twice"):
            self.assertIn(expected, result.stdout)

    def test_lint_reports_wrong_types_instead_of_crashing(self):
        steps = [{"id": [], "say": 3, "do": "press"}, {"id": {}, "say": "ok", "hold": "2", "do": [7, {"go": "orders"}]},
                 {"id": "c", "say": "Back\\slash", "hold": -3, "dos": []}, "nope"]
        result = self.lint(steps=steps, pronounce=[], stage=9, extra=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stderr, "")
        for expected in ("unknown field 'extra'", "pronounce:", "stage:", "steps[0].id", "steps[0].say", "steps[0].do",
                         "steps[1].hold", "steps[1].do[0]", "steps[1].do[1].go: a path of the app",
                         "steps[2].hold", "steps[2]: unknown field 'dos'", "cannot draw a backslash", "steps[3]: must be an object"):
            self.assertIn(expected, result.stdout)

    def test_lint_warns_on_a_narration_that_describes_the_interface(self):
        result = self.lint(steps=[{"id": "intro", "say": "Click the button.", "do": [{"press": "#go"}]}])
        self.assertEqual(result.returncode, 0)
        for expected in ("names a control (click, button)", "before anything is pressed", "what is demoed and why"):
            self.assertIn(expected, result.stdout)

    def test_lint_warns_when_actions_run_long_under_a_short_line(self):
        busy = {"id": "pick", "say": "We pick three.", "do": [{"press": "#a"}, {"press": "#b"}, {"press": "#c"}, {"press": "#d"}]}
        result = self.lint(steps=[DEMO["steps"][0], busy])
        self.assertEqual(result.returncode, 0)
        self.assertIn("steps[1]: its actions take about 7s under a line of 3s", result.stdout)

    def test_approve_needs_the_persons_words_and_keeps_them(self):
        self.script()
        result = self.run_script("approve", "orders-by-region")
        self.assertEqual(result.returncode, 64)
        self.assertFalse(os.path.exists(os.path.join(self.folder, "approved.json")))
        self.assertEqual(self.run_script("approve", "orders-by-region", "--quote", YES).returncode, 0)
        self.assertEqual(json.loads(read(os.path.join(self.folder, "approved.json")))["quote"], YES)

    def test_approval_follows_what_is_said_not_the_actions(self):
        self.script()
        self.assertIn("Not approved yet.", self.shown())
        self.run_script("approve", "orders-by-region", "--quote", YES)
        self.assertIn("Approved as it stands.", self.shown())
        self.script(steps=[DEMO["steps"][0], {**DEMO["steps"][1], "do": [{"press": "#another"}]}])
        self.assertIn("Approved as it stands.", self.shown())
        for change in ({"steps": [DEMO["steps"][0], {**DEMO["steps"][1], "say": "We pick a region."}]},
                       {"steps": [DEMO["steps"][0], {**DEMO["steps"][1], "speak": "Something nobody read."}]},
                       {"pronounce": {"region": "religion"}}):
            self.script(**change)
            self.assertIn("changed since it was approved", self.shown(), change)

    def test_approval_and_the_take_follow_the_stage(self):
        stage = os.path.join(self.folder, "stage.ts")
        self.script()
        self.contract(demo={})
        with open(stage, "w") as fh:
            fh.write("// SAMPLE data; saving writes nothing.\nexport const a = 1;\n")
        self.run_script("approve", "orders-by-region", "--quote", YES)
        self.assertEqual(self.run_script("record", "orders-by-region").returncode, 0)
        with open(stage, "w") as fh:
            fh.write("// SAMPLE data; saving writes nothing.\nexport const a = 2;\n")
        self.assertIn("Approved as it stands.", self.shown())
        result = self.run_script("compose", "orders-by-region")
        self.assertEqual(result.returncode, 3)
        self.assertIn("record again", result.stderr)
        with open(stage, "w") as fh:
            fh.write("// REAL customer data; saving sends e-mails.\nexport const a = 2;\n")
        self.assertIn("changed since it was approved", self.shown())
        self.assertIn("changed since it was approved", self.run_script("record", "orders-by-region").stderr)

    def test_script_shows_what_the_voice_says_when_it_differs(self):
        self.script(pronounce={"region": "REE-jun"})
        self.assertIn("said as: We choose a REE-jun, and the list follows.", self.shown())

    def test_script_shows_what_the_stage_prepares(self):
        self.script()
        self.assertIn("none: nobody is signed in", self.shown())
        self.script(stage="busy-store")
        self.assertIn("busy-store: not written yet", self.shown())
        os.makedirs(os.path.join(self.demos, "_stages"))
        with open(os.path.join(self.demos, "_stages", "busy-store.ts"), "w") as fh:
            fh.write("// @ts-nocheck\n/* eslint-disable */\n/**\n * Stage: forty sample orders.\n * Nothing is written.\n */\n")
        self.assertIn("  busy-store\n  Stage: forty sample orders.\n  Nothing is written.", self.shown())

    def test_a_script_that_moved_folders_is_refused(self):
        self.script(folder=os.path.join(self.demos, "another-name"))
        result = self.run_script("script", "another-name")
        self.assertEqual(result.returncode, 1)
        self.assertIn("says slug 'orders-by-region' but lives in 'another-name'", result.stderr)

    def test_record_without_a_contract_exits_2(self):
        self.script()
        self.assertEqual(self.run_script("record", "orders-by-region").returncode, 2)

    def test_record_without_a_demo_section_exits_3(self):
        self.script()
        self.contract()
        self.assertEqual(self.run_script("record", "orders-by-region").returncode, 3)

    def test_record_refuses_a_narration_nobody_approved(self):
        self.script()
        self.contract(demo={})
        result = self.run_script("record", "orders-by-region")
        self.assertEqual(result.returncode, 3)
        self.assertIn("was never approved", result.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.folder, "attempts")))

    def test_bad_flag_values_are_usage_errors(self):
        self.approved()
        self.contract(demo={})
        for args in (("record", "orders-by-region", "--stall", "abc"), ("record", "orders-by-region", "--retries", "-1"),
                     ("compose", "orders-by-region", "--preview"), ("compose", "orders-by-region", "--preview", "0")):
            result = self.run_script(*args)
            self.assertEqual((result.returncode, "Traceback" in result.stderr), (64, False), args)
        self.assertFalse(os.path.exists(os.path.join(self.folder, "attempts")))

    def test_rehearse_needs_no_approval_and_keeps_a_shot_per_step(self):
        self.script()
        self.contract(demo={})
        result = self.run_script("rehearse", "orders-by-region")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(os.path.join("rehearsal", "shots", "02-pick.png"), result.stdout)

    def test_a_run_names_the_writes_the_recorder_stopped(self):
        self.script()
        self.contract(demo={})
        self.behave("writes")
        result = self.run_script("rehearse", "orders-by-region")
        self.assertEqual(result.returncode, 1)
        self.assertIn("POST https://shop.test/orders (step pick)", result.stderr)

    def test_record_leaves_a_take_and_hands_the_recorder_its_plan(self):
        self.approved()
        self.contract(demo={"allow_writes": ["^POST https://auth\\.test/"]})
        result = self.run_script("record", "orders-by-region")
        self.assertEqual(result.returncode, 0, result.stderr)
        take = os.path.join(self.folder, "takes", "001")
        self.assertIn(f"take={take}", result.stdout)
        plan = json.loads(read(os.path.join(take, "plan.json")))
        self.assertEqual(plan["format"], demolib.FORMAT)
        self.assertEqual(plan["url"], f"http://127.0.0.1:{self.port}")
        self.assertEqual(plan["viewport"], {"width": 1440, "height": 900, "scale": 3})
        self.assertEqual(plan["timing"]["actions"]["press"], {"lead": 0.5, "after": 1.3})
        self.assertEqual(plan["allowWrites"], ["^POST https://auth\\.test/"])
        self.assertTrue(all(step["seconds"] > 1 for step in plan["steps"]))

    def test_the_app_it_started_is_stopped_after_the_run(self):
        self.approved()
        self.contract(demo={})
        self.assertEqual(self.run_script("record", "orders-by-region").returncode, 0)
        self.assertFalse(listening(self.port))

    def test_only_the_newest_two_takes_are_kept_and_an_interrupted_one_is_cleared(self):
        self.approved()
        self.contract(demo={})
        os.makedirs(os.path.join(self.folder, "takes", "007", "frames"))
        for _ in range(3):
            self.assertEqual(self.run_script("record", "orders-by-region").returncode, 0)
        self.assertEqual(sorted(os.listdir(os.path.join(self.folder, "takes"))), ["002", "003"])

    def test_a_failing_recorder_is_not_tried_again(self):
        self.approved()
        self.contract(demo={})
        self.behave("fail")
        result = self.run_script("record", "orders-by-region")
        self.assertEqual(result.returncode, 1)
        self.assertIn("failed (7)", result.stderr)
        self.assertEqual(read(os.path.join(self.folder, "attempts")), "x")
        self.assertEqual(os.listdir(os.path.join(self.folder, "takes")), [])
        self.assertFalse(listening(self.port))

    def test_a_stalled_recorder_is_stopped_and_tried_once_more(self):
        self.approved()
        self.contract(demo={})
        self.behave("stall-once")
        result = self.run_script("record", "orders-by-region", "--stall", "6")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("stalled for 6 seconds and was stopped", result.stderr)
        self.assertEqual(read(os.path.join(self.folder, "attempts")), "xx")

    def test_a_stalled_recorder_takes_what_it_started_with_it(self):
        self.approved()
        self.contract(demo={})
        self.behave("stubborn")
        result = self.run_script("record", "orders-by-region", "--stall", "3", "--retries", "0")
        self.assertEqual(result.returncode, 1)
        self.assertIn("no take was recorded", result.stderr)
        self.assertFalse(alive(int(read(os.path.join(self.repo, "child.pid")))))

    def cypress_contract(self):
        self.contract(demo={"recorder": "cypress", "config": "cypress.config.ts", "specs": "cypress/e2e",
                            "command": f"{sys.executable} recorder.py {{config}} {{spec}}"})
        os.makedirs(os.path.join(self.repo, "cypress", "e2e"))
        open(os.path.join(self.repo, "cypress.config.ts"), "w").close()

    def repo_status(self):
        return subprocess.run(["git", "-C", self.repo, "status", "--porcelain", "--untracked-files=all", "--ignored"],
                              capture_output=True, text=True).stdout

    def test_the_cypress_recorder_is_installed_for_the_run_and_removed_after_it(self):
        os.makedirs(os.path.join(self.demos, "_stages"))
        with open(os.path.join(self.demos, "_stages", "busy-store.ts"), "w") as fh:
            fh.write("export const before = () => { /* forty orders */ };\n")
        self.approved(stage="busy-store")
        self.cypress_contract()
        result = self.run_script("record", "orders-by-region")
        self.assertEqual(result.returncode, 0, result.stderr)
        seen = json.loads(read(os.path.join(self.folder, "takes", "001", "seen.json")))
        config, spec = "cypress.demo-recorder.config.ts", "cypress/e2e/demo-recorder.cy.ts"
        self.assertEqual(seen["argv"], [config, spec])
        self.assertIn("import baseConfig from './cypress.config';", seen["installed"][config])
        self.assertIn(f"specPattern: '{spec}'", seen["installed"][config])
        self.assertIn("forty orders", seen["staged"])
        self.assertEqual(seen["command_log"], "1")
        self.assertNotIn("demo-recorder", self.repo_status())

    def test_the_recorder_is_removed_when_the_run_fails(self):
        self.approved()
        self.cypress_contract()
        self.behave("fail")
        self.assertEqual(self.run_script("record", "orders-by-region").returncode, 1)
        self.assertNotIn("demo-recorder", self.repo_status())

    def test_the_recorder_is_removed_when_installing_it_fails_halfway(self):
        self.approved()
        self.cypress_contract()
        os.makedirs(os.path.join(self.repo, "cypress", "e2e", "demo-recorder.stage.ts"))   # the last file cannot be written
        result = self.run_script("record", "orders-by-region")
        self.assertEqual(result.returncode, 1)
        self.assertFalse(os.path.exists(os.path.join(self.folder, "attempts")))
        self.assertFalse(os.path.exists(os.path.join(self.repo, "cypress.demo-recorder.config.ts")))
        self.assertFalse(os.path.exists(os.path.join(self.repo, "cypress", "e2e", "demo-recorder.cy.ts")))

    def test_being_told_to_stop_removes_the_recorder_and_stops_what_it_started(self):
        self.approved()
        self.cypress_contract()
        self.behave("stall")
        proc = subprocess.Popen([sys.executable, SCRIPT, "record", "orders-by-region"], cwd=self.repo, env=self.env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        spec = os.path.join(self.repo, "cypress", "e2e", "demo-recorder.cy.ts")
        for _ in range(300):
            if os.path.exists(spec) and os.path.exists(os.path.join(self.folder, "attempts")):
                break
            self.assertIsNone(proc.poll())
            time.sleep(0.1)
        proc.terminate()
        self.assertEqual(proc.wait(timeout=40), 128 + 15)
        self.assertNotIn("demo-recorder", self.repo_status())
        self.assertFalse(listening(self.port))

    def test_a_tracked_file_is_never_overwritten(self):
        self.approved()
        self.cypress_contract()
        spec = os.path.join(self.repo, "cypress", "e2e", "demo-recorder.cy.ts")
        with open(spec, "w") as fh:
            fh.write("// ours\n")
        subprocess.run(["git", "-C", self.repo, "add", "cypress/e2e/demo-recorder.cy.ts"], check=True)
        result = self.run_script("record", "orders-by-region")
        self.assertEqual(result.returncode, 1)
        self.assertIn("will not overwrite it", result.stderr)
        self.assertEqual(read(spec), "// ours\n")

    def test_a_missing_stage_is_named(self):
        self.approved(stage="nowhere")
        self.contract(demo={})
        result = self.run_script("record", "orders-by-region")
        self.assertEqual(result.returncode, 1)
        self.assertIn("no stage named 'nowhere'", result.stderr)

    def test_compose_refuses_a_narration_nobody_approved(self):
        self.approved()
        self.contract(demo={})
        self.assertEqual(self.run_script("record", "orders-by-region").returncode, 0)
        self.script(steps=[DEMO["steps"][0], {**DEMO["steps"][1], "say": "Reworded after the approval."}])
        result = self.run_script("compose", "orders-by-region")
        self.assertEqual(result.returncode, 3)
        self.assertIn("changed since it was approved", result.stderr)

    def test_compose_without_a_take_exits_3(self):
        self.approved()
        self.assertEqual(self.run_script("compose", "orders-by-region").returncode, 3)

    def test_compose_asks_for_a_new_take_when_the_screen_changed(self):
        self.approved()
        self.contract(demo={})
        self.assertEqual(self.run_script("record", "orders-by-region").returncode, 0)
        for change in ({"steps": [DEMO["steps"][0], {**DEMO["steps"][1], "id": "choose"}]},
                       {"steps": [DEMO["steps"][0], {**DEMO["steps"][1], "do": [{"press": "#another"}]}]},
                       {"start": {"path": "/elsewhere"}}):
            self.approved(**change)
            result = self.run_script("compose", "orders-by-region")
            self.assertEqual(result.returncode, 3, change)
            self.assertIn("record again", result.stderr)

    def test_a_take_in_another_format_is_refused(self):
        self.approved()
        self.contract(demo={})
        self.assertEqual(self.run_script("record", "orders-by-region").returncode, 0)
        marks = os.path.join(self.folder, "takes", "001", "marks.json")
        with open(marks, "w") as fh:
            json.dump({"steps": [{"id": "intro", "start": 0}, {"id": "pick", "start": 1}]}, fh)
        result = self.run_script("compose", "orders-by-region")
        self.assertEqual(result.returncode, 1)
        self.assertIn("recorded in another format", result.stderr)

    def test_the_demo_section_validates_and_its_paths_must_exist(self):
        self.cypress_contract()
        check = os.path.join(ROOT, "plugins", "pothos", "shared", "contract.py")

        def validate():
            return subprocess.run([sys.executable, check, "validate", "--strict"], cwd=self.repo, env=self.env,
                                  capture_output=True, text=True)
        self.assertEqual(validate().returncode, 0, validate().stdout)
        os.remove(os.path.join(self.repo, "cypress.config.ts"))
        self.assertIn("contract.demo.config", validate().stdout)


class GuardTest(unittest.TestCase):
    """The hook that lets a demo be marked approved only with words the person typed in the session."""

    def guard(self, command, typed="Looks good, record it"):
        with tempfile.TemporaryDirectory() as tmp:
            transcript = os.path.join(tmp, "session.jsonl")
            with open(transcript, "w") as fh:
                fh.write(json.dumps({"type": "user", "message": {"role": "user", "content": typed}}) + "\n")
            event = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": tmp, "transcript_path": transcript})
            return subprocess.run([sys.executable, GUARD], input=event, capture_output=True, text=True,
                                  env={**os.environ, "POTHOS_HOME": tmp})

    def test_approval_passes_with_the_persons_own_words(self):
        result = self.guard('python3 "/x/demo/scripts/demo.py" approve orders --quote "looks good, record it"')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_approval_is_blocked_with_words_the_person_did_not_type(self):
        result = self.guard("python3 demo.py approve orders --quote 'approved by the team'")
        self.assertEqual(result.returncode, 2)
        self.assertIn("cannot approve the demo's narration", result.stderr)

    def test_approval_is_blocked_without_a_quote(self):
        result = self.guard("python3 demo.py approve orders")
        self.assertEqual(result.returncode, 2)
        self.assertIn("show them the script and wait", result.stderr)

    def test_the_other_commands_pass(self):
        for command in ("python3 demo.py script orders", "python3 demo.py record orders", "grep -n approve demo.py"):
            self.assertEqual(self.guard(command).returncode, 0, command)


class FakeRecorder:
    returncode = None

    def poll(self):
        return None


class WatchTest(unittest.TestCase):
    """The stall rule on a clock of its own: a recorder is stuck once nothing it writes has moved for the stall time."""

    def watch(self, last_sign_at, stall, until=100):
        with tempfile.TemporaryDirectory() as tmp:
            heartbeat = os.path.join(tmp, "heartbeat")
            open(heartbeat, "w").close()
            os.utime(heartbeat, (last_sign_at, last_sign_at))
            ticks = iter(range(until + 1))
            now = [0]

            def clock():
                return now[0]

            def sleep(_seconds):
                now[0] = next(ticks) + 1
            return demo.watch(FakeRecorder(), [heartbeat, os.path.join(tmp, "missing.log")], stall, clock, sleep), now[0]

    def test_it_is_stalled_once_the_last_sign_is_older_than_the_stall_time(self):
        self.assertEqual(self.watch(last_sign_at=10, stall=5), ("stalled", 16))

    def test_a_recorder_that_never_wrote_is_measured_from_when_it_started(self):
        self.assertEqual(self.watch(last_sign_at=-50, stall=5), ("stalled", 6))


class RetimeTest(unittest.TestCase):
    """Three seconds of recording: a step that acts for one second and rests for one, then a step that only rests."""

    frames = ["a", "b", "c"]
    lengths = [1.0, 1.0, 1.0]
    steps = [{"id": "one", "start": 0.0, "settled": 1.0}, {"id": "two", "start": 2.0, "settled": 2.0}]

    def test_the_rest_stretches_to_fit_a_longer_line_and_what_moves_keeps_its_pace(self):
        frames, lengths, starts, total = demolib.retime(self.frames, self.lengths, self.steps, [4.0, 1.0])
        self.assertEqual(frames, ["a", "b", "c"])
        self.assertEqual([round(x, 3) for x in lengths], [1.0, 3.0, 1.0])
        self.assertEqual([round(x, 3) for x in starts], [0.0, 4.0])
        self.assertAlmostEqual(total, 5.0)

    def test_the_rest_is_cut_for_a_shorter_line_but_never_to_nothing(self):
        _, lengths, starts, _ = demolib.retime(self.frames, self.lengths, self.steps, [1.5, 0.1])
        self.assertEqual([round(x, 3) for x in lengths], [1.0, 0.5, demolib.MIN_REST])
        self.assertAlmostEqual(starts[1], 1.5)

    def test_actions_longer_than_the_line_are_left_alone(self):
        _, lengths, _, _ = demolib.retime(self.frames, self.lengths, self.steps, [0.5, 1.0])
        self.assertEqual([round(x, 3) for x in lengths[:2]], [1.0, demolib.MIN_REST])

    def test_a_silent_step_keeps_its_recorded_length(self):
        _, lengths, _, total = demolib.retime(self.frames, self.lengths, self.steps, [None, None])
        self.assertEqual(lengths, [1.0, 1.0, 1.0])
        self.assertAlmostEqual(total, 3.0)

    def test_a_frame_that_spans_two_steps_is_cut_at_the_boundary(self):
        steps = [{"id": "one", "start": 0.0, "settled": 0.0}, {"id": "two", "start": 1.5, "settled": 1.5}]
        frames, lengths, starts, _ = demolib.retime(["a", "b"], [1.0, 2.0], steps, [3.0, 3.0])
        self.assertEqual(frames, ["a", "b", "b"])
        self.assertEqual([round(x, 3) for x in lengths], [2.0, 1.0, 3.0])
        self.assertAlmostEqual(starts[1], 3.0)

    def test_a_step_with_no_still_screen_holds_its_last_frame(self):
        steps = [{"id": "one", "start": 0.0, "settled": 3.0}]
        _, lengths, _, total = demolib.retime(self.frames, self.lengths, steps, [5.0])
        self.assertEqual(lengths, [1.0, 1.0, 3.0])
        self.assertAlmostEqual(total, 5.0)


class ScriptTest(unittest.TestCase):
    def test_captions_run_from_a_step_to_the_next_and_skip_silent_steps(self):
        script = {"steps": [{"say": "First."}, {"say": ""}, {"say": "Last."}]}
        text = demolib.captions(script, [0.0, 2.0, 3.5], 6.0)
        self.assertIn("Dialogue: 0,0:00:00.00,0:00:02.00,Caption,,0,0,0,,\\hFirst.\\h", text)
        self.assertIn("Dialogue: 0,0:00:03.50,0:00:06.00,Caption,,0,0,0,,\\hLast.\\h", text)
        self.assertEqual(text.count("Dialogue:"), 2)

    def test_pronounce_changes_what_is_said_not_what_is_written(self):
        script = {"pronounce": {"08001": "0 8 0 0 1"}, "steps": [{"say": "This store is at 08001…"}]}
        self.assertEqual(demolib.spoken(script, script["steps"][0]), "This store is at 0 8 0 0 1")

    def test_a_step_lasts_its_lead_its_line_and_its_hold(self):
        script = {"steps": [{"say": "One."}, {"say": ""}, {"say": "Three.", "hold": 2}]}
        self.assertEqual(demolib.step_targets(script, [1.0, 0.0, 1.0]),
                         [demolib.LEAD + 1.0 + demolib.HOLD, None, demolib.LEAD + 1.0 + 2])

    def test_actions_are_timed_from_the_one_table_the_recorder_gets(self):
        step = {"do": [{"press": "#a"}, {"type": "#b", "text": "x" * 20}, {"pause": 2}, {"reveal": "#c", "after": 0}]}
        self.assertAlmostEqual(demolib.acting(step), (0.5 + 1.3) + (0.4 + 0.8 + 20 * demolib.TYPE_DELAY) + 2 + 0)

    def test_the_crop_reaches_the_filter_and_a_missing_one_is_left_out(self):
        self.assertIn("crop=4320:2700:438:240,scale=", demolib.filter_graph({"x": 438, "y": 240, "w": 4320, "h": 2700}))
        self.assertTrue(demolib.filter_graph(None).startswith("[0:v]scale="))

    def test_a_frame_path_with_a_quote_survives_the_frame_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = demolib.write_frames(["/home/o'brien/frames/1.jpg"], [0.5], os.path.join(tmp, "frames.txt"))
            self.assertIn("file '/home/o'\\''brien/frames/1.jpg'\nduration 0.5000\n", read(out))

    def test_the_frame_is_drawn_from_one_geometry(self):
        values = demolib.frame_values("shop.example.com")
        x, y, width, height = demolib.CONTENT
        self.assertEqual((values["WIN_Y"] + values["BAR"], values["WIN_H"] - values["BAR"]), (y, height))
        assets = os.path.join(os.path.dirname(SCRIPTS), "assets")
        for name in ("scene.html", "mask.html"):
            html = read(os.path.join(assets, name))
            for key, value in values.items():
                html = html.replace("{{" + key + "}}", str(value))
            self.assertNotIn("{{", html, name)

    def test_a_stage_summary_is_its_opening_comment(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, text, expected in (
                    ("a.ts", "/* eslint-disable */\n/** Stage: forty orders.\n * Nothing is written. */\nexport {}", "Stage: forty orders.\nNothing is written."),
                    ("b.py", "#!/usr/bin/env python3\n# Stage: forty orders.\n# Nothing is written.\nimport os\n# later", "Stage: forty orders.\nNothing is written."),
                    ("c.ts", "export const before = () => {};", None),
                    ("d.ts", "// Stage: forty orders.\n// Nothing is written.\ncy.intercept('**/orders/*', x);\ncy.intercept('**/orders?*', y);",
                     "Stage: forty orders.\nNothing is written."),
                    ("e.ts", "import { a,\n  b } from './x';\nimport './y';\n\n/* Stage: forty orders. */\nexport {}", "Stage: forty orders."),
                    ("f.ts", "cy.intercept('**/orders/*', x);\n// a note on the code\ncy.intercept('**/a?*', y);", None)):
                path = os.path.join(tmp, name)
                with open(path, "w") as fh:
                    fh.write(text)
                self.assertEqual(demolib.stage_summary(path), expected, name)


if __name__ == "__main__":
    unittest.main()
