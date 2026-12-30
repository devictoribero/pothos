#!/usr/bin/env python3
"""Mechanics of a narrated demo video: check the script, rehearse it, record it, voice it and compose it.

Usage:
  demo.py dir [SLUG]                      print (and create) this repository's demos folder, or one demo's
  demo.py list                            the demos and stages this repository already has
  demo.py lint SLUG                       check demo.json: errors stop a recording, warnings are writing rules
  demo.py script SLUG                     print the script the way a person reads and approves it
  demo.py approve SLUG --quote WORDS      note that a person approved the narration, in their own words
  demo.py rehearse SLUG [--stall SECS]    play the steps fast with one screenshot per step; records nothing
  demo.py record SLUG [--stall SECS] [--retries N]
                                          record a take; needs the narration approved
  demo.py compose SLUG [--preview SECS]   voice the lines, fit the newest take to them and write the video
  demo.py sheet SLUG                      one still per step of the composed video, in a grid
  demo.py open SLUG                       show the video in the file manager

A demo lives in $POTHOS_HOME/demos/<host>/<owner>/<repo>/<slug>/, never in the repository; stages shared by
several demos live in .../_stages/. The recorder comes from the contract's demo section. With recorder cypress,
three throwaway files are copied into the repository for the run and removed after it, also when the run fails
or this script is interrupted or told to stop.
DEMO_VOICE=off composes captions without a voice; DEMO_FFMPEG names the ffmpeg to use.
Exit codes: 0 ok, 1 failed, 2 no contract, 3 nothing to run (no demo section, no take, narration not approved),
64 usage.
"""
import glob
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.realpath(os.path.join(HERE, "..", "..", "..", "shared")))
import contract  # noqa: E402
import demolib as lib  # noqa: E402
from paths import demos_dir  # noqa: E402

ASSETS = os.path.realpath(os.path.join(HERE, "..", "assets"))
RECORDER = os.path.join(ASSETS, "recorders", "cypress")
CONFIG_NAME, SPEC_NAME, STAGE_NAME = "cypress.demo-recorder.config.ts", "demo-recorder.cy.ts", "demo-recorder.stage.ts"
KEPT_TAKES = 2   # a take is hundreds of megabytes of frames
COMMANDS = ("lint", "script", "approve", "rehearse", "record", "compose", "sheet", "open")
EXIT_FAILED, EXIT_NO_CONTRACT, EXIT_NOTHING, EXIT_USAGE = 1, 2, 3, 64


class Stop(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def flag(args, name, default=None):
    if name not in args:
        return default
    at = args.index(name)
    if at + 1 >= len(args) or args[at + 1].startswith("--"):
        raise Stop(EXIT_USAGE, f"{name} needs a value")
    return args[at + 1]


def number_flag(args, name, default, least=0.0, whole=False):
    """A numeric flag above `least` (or from it up, for a whole number), or a usage error that says so."""
    value = flag(args, name)
    if value is None:
        return default
    try:
        number = int(value) if whole else float(value)
    except ValueError:
        number = None
    if number is None or number < least or (not whole and number == least):
        raise Stop(EXIT_USAGE, f"{name} needs a number {'from' if whole else 'above'} {least:g}, got {value!r}")
    return number


def demo_dir(root, slug):
    if not lib.is_name(slug):
        raise Stop(EXIT_USAGE, f"'{slug}' is not a demo name: lowercase letters, digits and single dashes")
    return os.path.join(demos_dir(root), slug)


def settings(root, needs_recorder):
    """The contract's demo section, with run.dev and run.url behind it."""
    path = contract.locate(root)
    if not path:
        if needs_recorder:
            raise Stop(EXIT_NO_CONTRACT, "no pothos contract for this repository; run /pothos:plant")
        return {}
    try:
        data = contract.load(path)
    except json.JSONDecodeError as exc:
        raise Stop(EXIT_NO_CONTRACT, f"the contract at {path} is not valid JSON ({exc}); run /pothos:plant")
    demo = dict(data.get("demo") or {})
    if needs_recorder and not demo.get("command"):
        raise Stop(EXIT_NOTHING, "the contract has no demo section, so nothing can record here; "
                                 "references/recorder.md lists what it needs, and /pothos:plant saves it")
    run = data.get("run") or {}
    demo.setdefault("dev", run.get("dev"))
    demo.setdefault("url", run.get("url"))
    return demo


def read_script(folder):
    script = lib.load_script(os.path.join(folder, "demo.json"))
    errors, warnings = lib.validate(script)
    return script, errors, warnings


def valid_script(folder):
    script, errors, _ = read_script(folder)
    if errors:
        raise Stop(EXIT_FAILED, "demo.json has errors; run lint:\n" + "\n".join("  " + e for e in errors))
    if script["slug"] != os.path.basename(folder):
        raise Stop(EXIT_FAILED, f"demo.json says slug '{script['slug']}' but lives in '{os.path.basename(folder)}'")
    return script


def read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None


def approval(root, folder, script):
    """approved, changed (approved once, what is said or what the stage says is not real moved since) or never."""
    saved = read_json(os.path.join(folder, "approved.json"))
    if not isinstance(saved, dict):
        return "never"
    note = stage_note(root, folder, script)
    # An approval from before the note was kept has no "stage".
    same = saved.get("narration") == lib.narration_hash(script) and saved.get("stage", note) == note
    return "approved" if same else "changed"


def need_approval(root, folder, script):
    state = approval(root, folder, script)
    if state != "approved":
        why = "was never approved" if state == "never" else "changed since it was approved"
        raise Stop(EXIT_NOTHING, f"the narration {why}: show `demo.py script {script['slug']}` to the person and run "
                                 "`approve --quote` with their words once they say yes")


def lengths(script, folder, cfg):
    """How long each line takes: voiced when this machine has a voice, estimated otherwise."""
    seconds = lib.voice(script, folder, cfg.get("voice"))
    if seconds is None:
        print("no voice (no `say` on this machine, or DEMO_VOICE=off): lines are timed by their length and the video "
              "gets captions without a voice", file=sys.stderr)
        return [lib.estimate(step["say"]) for step in script["steps"]], False
    return seconds, True


def answers(url):
    try:
        with urllib.request.urlopen(url, timeout=3) as resp:
            return resp.status < 500
    except urllib.error.HTTPError as exc:
        return exc.code < 500
    except (urllib.error.URLError, OSError, ValueError):
        return False


def group_alive(pid):
    try:
        os.killpg(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def kill_group(proc, patience=8.0):
    """Stops a process started in a session of its own, with everything it started: asked first, then killed,
    since the shell that leads the group dies at once and what it started may not."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    deadline = time.monotonic() + patience
    while time.monotonic() < deadline and (proc.poll() is None or group_alive(proc.pid)):
        time.sleep(0.2)
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=patience)
    except subprocess.TimeoutExpired:
        pass


def start_app(root, cfg, folder):
    """Starts the app when nothing answers at its URL. Returns the process to stop afterwards, or None."""
    url = cfg.get("url")
    if not url:
        raise Stop(EXIT_NOTHING, "the contract names no URL for the app (demo.url or run.url)")
    if answers(url):
        return None
    if not cfg.get("dev"):
        raise Stop(EXIT_NOTHING, f"nothing answers at {url} and the contract has no command to start the app "
                                 "(demo.dev or run.dev)")
    log_path = os.path.join(folder, "app.log")
    with open(log_path, "w", encoding="utf-8") as log:
        proc = subprocess.Popen(cfg["dev"], shell=True, cwd=root, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True)
    try:
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            if proc.poll() is not None and proc.returncode != 0:
                raise Stop(EXIT_FAILED, f"the app's command exited with {proc.returncode} before {url} answered; "
                                        f"log {log_path}")
            if answers(url):
                return proc
            time.sleep(0.2)
        raise Stop(EXIT_FAILED, f"{url} did not answer in 180 seconds; stopped the app; log {log_path}")
    except BaseException:
        kill_group(proc)
        raise


def stage_file(root, folder, script):
    name = script.get("stage")
    where = os.path.join(demos_dir(root), "_stages", name + ".*") if name else os.path.join(folder, "stage.*")
    found = sorted(path for path in glob.glob(where) if os.path.isfile(path))
    if name and not found:
        raise Stop(EXIT_FAILED, f"no stage named '{name}' in {os.path.dirname(where)}")
    return found[0] if found else None


def stage_note(root, folder, script):
    """What the person approving the script needs to know about the stage: its name and its opening comment."""
    try:
        path = stage_file(root, folder, script)
    except Stop:
        return f"{script['stage']}: not written yet"
    if not path:
        return "none: nobody is signed in and no data is prepared"
    label = script.get("stage") or "this demo's own"
    summary = lib.stage_summary(path)
    return f"{label}\n{summary}" if summary else (f"{label}: its file opens with no comment saying what is prepared "
                                                  "and what is not real")


def tracked(root, rel):
    return subprocess.run(["git", "-C", root, "ls-files", "--error-unmatch", rel], capture_output=True).returncode == 0


def install_recorder(root, cfg, stage, installed):
    """Copies the bundled recorder into the repository under names of its own, noting each file in `installed`
    before it is written so a failure halfway still gets it removed. Returns the config and spec to run."""
    base = cfg.get("config", "cypress.config.ts")
    specs = cfg.get("specs", "cypress/e2e").strip("/")
    if not os.path.isfile(os.path.join(root, base)):
        raise Stop(EXIT_FAILED, f"the contract's demo.config '{base}' does not exist in {root}")
    if os.path.splitext(base)[1] not in (".ts", ".js"):
        raise Stop(EXIT_FAILED, f"the bundled recorder extends a .ts or .js Cypress configuration, not '{base}'; "
                                "use a recorder of the repository's own (recorder: command)")
    config = os.path.join(os.path.dirname(base), CONFIG_NAME)
    spec, staged = f"{specs}/{SPEC_NAME}", f"{specs}/{STAGE_NAME}"
    for rel in (config, spec, staged):
        if tracked(root, rel):
            raise Stop(EXIT_FAILED, f"{rel} is a file of this repository; the recorder will not overwrite it")
    with open(os.path.join(RECORDER, CONFIG_NAME), encoding="utf-8") as fh:
        text = fh.read()
    text = text.replace("__BASE_CONFIG__", "./" + os.path.splitext(os.path.basename(base))[0]).replace("__SPEC__", spec)
    os.makedirs(os.path.join(root, specs), exist_ok=True)
    installed.append(config)
    with open(os.path.join(root, config), "w", encoding="utf-8") as fh:
        fh.write(text)
    installed.append(spec)
    shutil.copyfile(os.path.join(RECORDER, SPEC_NAME), os.path.join(root, spec))
    installed.append(staged)
    shutil.copyfile(stage or os.path.join(RECORDER, STAGE_NAME), os.path.join(root, staged))
    return config, spec


def watch(proc, signs, stall, clock=time.time, sleep=time.sleep):
    """Waits for the recorder. `signs` are the files that move while it works (its heartbeat, written at every
    step and action, and its log). Returns its exit code, or 'stalled' once none has moved for `stall` seconds;
    stopping it is the caller's job."""
    began = clock()
    while proc.poll() is None:
        sleep(0.2)
        alive = max([began] + [os.path.getmtime(path) for path in signs if os.path.exists(path)])
        if clock() - alive > stall:
            return "stalled"
    return proc.returncode


def where_it_stopped(out, log_path):
    """What a failed run leaves to go on: the last step it reached, the writes it stopped, the end of its log."""
    lines = []
    try:
        with open(os.path.join(out, "heartbeat"), encoding="utf-8") as fh:
            lines.append(f"last step reached: {fh.read().strip()}")
    except OSError:
        lines.append("it never reached the first step")
    blocked = read_json(os.path.join(out, "writes.json")) or []
    if blocked:
        lines.append(f"{len(blocked)} request(s) that would change something were stopped before leaving the browser:")
        lines += [f"  {b.get('method')} {b.get('url')} (step {b.get('step')})" for b in blocked]
        lines.append("Answer each in the stage. One the demo must really send is allowed by a pattern in the stage's "
                     "allowWrites, or in the contract's demo.allow_writes when every demo sends it.")
    try:
        with open(log_path, encoding="utf-8", errors="replace") as fh:
            lines.append("".join(fh.readlines()[-25:]).rstrip())
    except OSError:
        pass
    return "\n".join(lines)


def play(root, folder, script, cfg, mode, out, stall):
    """One run of the recorder. Returns 0, an exit code, or 'stalled'."""
    seconds = lengths(script, folder, cfg)[0] if mode == "record" else [0.0] * len(script["steps"])
    stage = stage_file(root, folder, script)
    plan = {**lib.build_plan(script, cfg["url"], seconds, cfg.get("allow_writes") or []), "stage_hash": lib.file_hash(stage)}
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    plan_path = os.path.join(out, "plan.json")
    with open(plan_path, "w", encoding="utf-8") as fh:
        json.dump(plan, fh, indent=1, ensure_ascii=False)
    env = {**os.environ, "DEMO_PLAN": plan_path, "DEMO_OUT": out, "DEMO_MODE": mode, "DEMO_STAGE": stage or ""}
    command, installed, proc = cfg["command"], [], None
    log_path = os.path.join(folder, f"{mode}.log")
    try:
        if cfg.get("recorder", "cypress") == "cypress":
            config, spec = install_recorder(root, cfg, stage, installed)
            command = command.replace("{config}", config).replace("{spec}", spec)
            env["CYPRESS_NO_COMMAND_LOG"] = "1"   # the runner's command log would take the room the page needs
        command = command.replace("{url}", plan["url"])
        with open(log_path, "w", encoding="utf-8") as log:
            proc = subprocess.Popen(command, shell=True, cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=True)
        return watch(proc, [os.path.join(out, "heartbeat"), log_path], stall)
    finally:
        if proc:
            kill_group(proc, patience=8.0 if proc.poll() is None else 2.0)
        for rel in installed:
            try:
                os.remove(os.path.join(root, rel))
            except OSError:
                pass


def take_folders(folder):
    return sorted(glob.glob(os.path.join(folder, "takes", "[0-9][0-9][0-9]")))


def finished_takes(folder):
    return [take for take in take_folders(folder) if os.path.isfile(os.path.join(take, "marks.json"))]


def rehearse(root, slug, args):
    folder = demo_dir(root, slug)
    script, cfg = valid_script(folder), settings(root, True)
    stall = number_flag(args, "--stall", 180.0)
    app = start_app(root, cfg, folder)
    out = os.path.join(folder, "rehearsal")
    try:
        result = play(root, folder, script, cfg, "rehearse", out, stall)
    finally:
        if app:
            kill_group(app)
    shots = sorted(glob.glob(os.path.join(out, "shots", "*.png")))
    if result != 0 or len(shots) != len(script["steps"]):
        print(f"the rehearsal {'stalled' if result == 'stalled' else 'failed'} with {len(shots)} of "
              f"{len(script['steps'])} steps done; log {os.path.join(folder, 'rehearse.log')}", file=sys.stderr)
        print(where_it_stopped(out, os.path.join(folder, "rehearse.log")), file=sys.stderr)
        return EXIT_FAILED
    for shot in shots:
        print(shot)
    ffmpeg = lib.find_ffmpeg()
    if ffmpeg:
        stills = os.path.join(out, "stills")
        os.makedirs(stills, exist_ok=True)
        for i, shot in enumerate(shots):
            shutil.copyfile(shot, os.path.join(stills, f"{i + 1:02d}.png"))
        try:
            print("sheet=" + lib.tile(ffmpeg, stills, len(shots), os.path.join(out, "sheet.png"), width=720))
        except lib.DemoError as exc:
            # The rehearsal passed; the grid is a convenience over the screenshots above.
            print(f"no contact sheet: {exc}", file=sys.stderr)
    return 0


def record(root, slug, args):
    folder = demo_dir(root, slug)
    script, cfg = valid_script(folder), settings(root, True)
    need_approval(root, folder, script)
    stall, retries = number_flag(args, "--stall", 180.0), number_flag(args, "--retries", 1, whole=True)
    for unfinished in set(take_folders(folder)) - set(finished_takes(folder)):
        shutil.rmtree(unfinished, ignore_errors=True)   # left by a run that was interrupted
    existing = take_folders(folder)
    take = os.path.join(folder, "takes", f"{int(os.path.basename(existing[-1])) + 1 if existing else 1:03d}")
    app = start_app(root, cfg, folder)
    log_path = os.path.join(folder, "record.log")
    try:
        for attempt in range(retries + 1):
            result = play(root, folder, script, cfg, "record", take, stall)
            if result == 0 and os.path.isfile(os.path.join(take, "marks.json")):
                break
            what = f"stalled for {stall:.0f} seconds and was stopped" if result == "stalled" else f"failed ({result})"
            print(f"attempt {attempt + 1}: the recorder {what}", file=sys.stderr)
            print(where_it_stopped(take, log_path), file=sys.stderr)
            shutil.rmtree(take, ignore_errors=True)
            # A stall is the machine, so the same take is worth one more try; a failure is the script or the app.
            if result != "stalled" or attempt == retries:
                print(f"no take was recorded; log {log_path}", file=sys.stderr)
                return EXIT_FAILED
    finally:
        if app:
            kill_group(app)
    _, frame_lengths, marks = lib.read_take(take)
    for old in finished_takes(folder)[:-KEPT_TAKES]:
        shutil.rmtree(old, ignore_errors=True)
    print(f"take={take} seconds={sum(frame_lengths):.1f} steps={len(marks['steps'])}")
    return 0


def compose(root, slug, args):
    folder = demo_dir(root, slug)
    script, cfg = valid_script(folder), settings(root, False)
    preview = number_flag(args, "--preview", None)
    need_approval(root, folder, script)
    takes = finished_takes(folder)
    if not takes:
        raise Stop(EXIT_NOTHING, "no take to compose; run record first")
    take = takes[-1]
    frames, frame_lengths, marks = lib.read_take(take)
    ids = [step["id"] for step in script["steps"]]
    plan = read_json(os.path.join(take, "plan.json"))
    current = lib.file_hash(stage_file(root, folder, script))
    if (not lib.same_screen(script, plan) or plan.get("stage_hash", current) != current
            or [s["id"] for s in marks["steps"]] != ids):
        raise Stop(EXIT_NOTHING, "the start, the stage or a step's actions changed since the newest take was recorded; "
                                 "rehearse and record again (a change to a line's wording alone needs no new take)")
    seconds, voiced = lengths(script, folder, cfg)
    build = os.path.join(folder, "build")
    os.makedirs(build, exist_ok=True)
    frames, frame_lengths, starts, total = lib.retime(frames, frame_lengths, marks["steps"],
                                                     lib.step_targets(script, seconds))
    frames_list = lib.write_frames(frames, frame_lengths, os.path.join(build, "frames.txt"))
    audio = lib.write_track(script, folder, cfg.get("voice"), starts, total,
                            os.path.join(build, "track.wav")) if voiced else None
    address = cfg.get("address") or urllib.parse.urlparse(cfg.get("url") or "").netloc or "localhost"
    scene, mask = lib.render_scene(ASSETS, build, address)
    with open(os.path.join(build, "captions.ass"), "w", encoding="utf-8") as fh:
        fh.write(lib.captions(script, starts, total))
    out = os.path.join(folder, f"{slug}-preview.mp4" if preview else f"{slug}.mp4")
    lib.compose(build, frames_list, scene, mask, marks.get("crop"), total, out, audio=audio,
                fonts=os.path.join(ASSETS, "fonts"), preview=preview)
    if not preview:
        with open(os.path.join(build, "timeline.json"), "w", encoding="utf-8") as fh:
            json.dump({"steps": ids, "starts": starts, "total": total, "take": os.path.basename(take),
                       "voiced": voiced, "narration": lib.narration_hash(script)}, fh)
    print(f"video={out} seconds={total:.1f} voice={'yes' if voiced else 'no'} take={os.path.basename(take)}")
    return 0


def timeline(folder, slug):
    video, times = os.path.join(folder, slug + ".mp4"), read_json(os.path.join(folder, "build", "timeline.json"))
    if not isinstance(times, dict) or not os.path.isfile(video):
        raise Stop(EXIT_NOTHING, "no composed video yet; run compose first")
    return video, times


def listing(root):
    base = demos_dir(root)
    for path in sorted(glob.glob(os.path.join(base, "*", "demo.json"))):
        name = os.path.basename(os.path.dirname(path))
        script = read_json(path)
        if not isinstance(script, dict):
            print(f"demo  {name}  (unreadable: demo.json is not a JSON object)")
            continue
        made = "video" if os.path.isfile(os.path.join(os.path.dirname(path), name + ".mp4")) else "no video"
        print(f"demo  {name}  {script.get('title', '')}  ({made})")
    for path in sorted(glob.glob(os.path.join(base, "_stages", "*.*"))):
        summary = (lib.stage_summary(path) or "").splitlines()
        print(f"stage {os.path.splitext(os.path.basename(path))[0]}  {summary[0] if summary else path}")
    return 0


def show_script(root, folder):
    script = valid_script(folder)
    times = read_json(os.path.join(folder, "build", "timeline.json")) or {}
    current = times.get("narration") == lib.narration_hash(script) and times.get("steps") == [s["id"] for s in script["steps"]]
    print(lib.render_script(script, lib.measured(script, folder, settings(root, False).get("voice")),
                            stage_note(root, folder, script), times.get("starts") if current else None))
    for warning in read_script(folder)[2]:
        print(f"warning: {warning}")
    print({"approved": "\nApproved as it stands.", "changed": "\nWhat is said, or what the stage prepares, changed since it was approved.",
           "never": "\nNot approved yet."}[approval(root, folder, script)])
    return 0


def approve(root, folder, args):
    script = valid_script(folder)
    quote = (flag(args, "--quote") or "").strip()
    if not quote:
        raise Stop(EXIT_USAGE, "approve needs --quote with the person's own words of approval, as they typed them")
    with open(os.path.join(folder, "approved.json"), "w", encoding="utf-8") as fh:
        json.dump({"narration": lib.narration_hash(script), "stage": stage_note(root, folder, script), "quote": quote, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}, fh)
    print(f"approved: {len(script['steps'])} lines of '{script['title']}'")
    return 0


def lint(folder):
    _, errors, warnings = read_script(folder)
    for line in [f"error: {e}" for e in errors] + [f"warning: {w}" for w in warnings]:
        print(line)
    print("ok" if not errors and not warnings else f"{len(errors)} error(s), {len(warnings)} warning(s)")
    return EXIT_FAILED if errors else 0


def stop_on_signal(signum, _frame):
    """A terminal closing or a caller's timeout ends the run the way an error does, so the recorder's files leave
    the repository and what was started is stopped."""
    raise SystemExit(128 + signum)


def main(argv):
    args = list(argv)
    if not args or args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0 if args else EXIT_USAGE
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, stop_on_signal)
    command, root = args.pop(0), contract.repo_root(os.getcwd())
    slug = args[0] if args and not args[0].startswith("--") else None
    try:
        if command == "dir":
            path = demo_dir(root, slug) if slug else demos_dir(root)
            os.makedirs(path, exist_ok=True)
            print(path)
            return 0
        if command == "list":
            return listing(root)
        if command not in COMMANDS or not slug:
            print(__doc__.strip(), file=sys.stderr)
            return EXIT_USAGE
        folder = demo_dir(root, slug)
        if command == "lint":
            return lint(folder)
        if command == "script":
            return show_script(root, folder)
        if command == "approve":
            return approve(root, folder, args)
        if command == "rehearse":
            return rehearse(root, slug, args)
        if command == "record":
            return record(root, slug, args)
        if command == "compose":
            return compose(root, slug, args)
        video, times = timeline(folder, slug)
        if command == "sheet":
            print(lib.sheet(video, lib.moments(times["starts"], times["total"]), os.path.join(folder, "sheet.png"),
                            os.path.join(folder, "build", "stills")))
            return 0
        opener = ["open", "-R", video] if sys.platform == "darwin" else ["xdg-open", folder] if shutil.which("xdg-open") else None
        if opener:
            subprocess.run(opener, capture_output=True)
        print(video)
        return 0
    except Stop as exc:
        print(exc, file=sys.stderr)
        return exc.code
    except lib.DemoError as exc:
        print(exc, file=sys.stderr)
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
