"""The engine of a demo video: the script, the plan a recorder plays, the voice, the retiming and the composition.

Nothing here knows about a contract or about where demos are kept: every function takes a folder or plain values,
so this file works unchanged from any other home. demo.py is the adapter that finds the folders and the recorder.

Standard library only. compose and sheet need ffmpeg built with libass, the frame needs a Chromium-based browser,
and the voice needs macOS `say`; each is looked for and reported as missing, never replaced with something else.
"""
import array
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import wave

FORMAT = 1             # of plan.json and marks.json; a take on disk outlives the code that recorded it

LEAD = 0.25            # silence before each line
HOLD = 0.4             # silence after a line before the next step starts
LAST_HOLD = 1.5        # the closing line stays a little longer
MIN_REST = 0.4         # a step whose actions outlast its line still rests this long
WORDS_PER_SECOND = 2.6  # how long a line takes when no voice measured it
MAX_LINE = 120         # a caption holds two lines at the size it is drawn
LONG_DEMO = 120.0
SILENT_ACTING = 3.0    # actions that outlast their line by more than this leave the viewer watching in silence
SAMPLE_RATE = 22050

# The picture. scene.html and mask.html are drawn from these, and the recorder gets the viewport in its plan.
CANVAS = (3840, 2400)
CONTENT = (440, 204, 2960, 1850)   # x, y, width, height of the page inside the browser window
BAR = 104                          # the browser window's title bar, above the page
RADIUS = 26
VIEWPORT = {"width": 1440, "height": 900, "scale": 3}
CAPTION_SIZE = 108
CAPTION_MARGIN = 108
CAPTION_ALPHA = "40"   # hex, 00 opaque to FF transparent

# What a step can do, the one list every recorder plays. `value` is what the verb's own field holds, `lead` how
# long the cursor is shown before the action, `after` how long the screen holds once it is done.
ACTIONS = {
    "go": {"value": "path", "lead": 0.0, "after": 1.5},
    "wait_for": {"value": "target", "lead": 0.0, "after": 0.3},
    "reveal": {"value": "target", "lead": 0.0, "after": 0.9},
    "point": {"value": "target", "lead": 0.0, "after": 1.2},
    "press": {"value": "target", "lead": 0.5, "after": 1.3},
    "type": {"value": "target", "lead": 0.4, "after": 0.8, "fields": ("text",)},
    "pause": {"value": "seconds", "lead": 0.0, "after": 0.0},
    "run": {"value": "name", "lead": 0.0, "after": 0.5, "fields": ("args",)},
}
TYPE_DELAY = 0.045     # seconds per typed character
REHEARSAL_PACE = 0.15  # a rehearsal sits through this fraction of every pause

SCRIPT_KEYS = {"title", "slug", "stage", "start", "pronounce", "steps"}
STEP_KEYS = {"id", "say", "speak", "do", "hold"}
NAME = r"[a-z0-9]+(-[a-z0-9]+)*"
CONTROL_WORDS = ("click", "button", "dropdown", "checkbox", "toggle", "tab", "modal", "icon", "menu item")
BROWSERS = [
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "brave-browser", "google-chrome", "chromium", "chromium-browser",
]


class DemoError(Exception):
    """Something the person or the agent has to fix; the message says what."""


# ---------------------------------------------------------------- script

def load_script(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        raise DemoError(f"no script at {path}")
    except json.JSONDecodeError as exc:
        raise DemoError(f"{path} is not valid JSON ({exc})")


def is_seconds(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def is_name(value):
    return isinstance(value, str) and re.fullmatch(NAME, value) is not None


def target_error(value):
    if isinstance(value, str) and value.strip():
        return None
    if isinstance(value, dict) and isinstance(value.get("text"), str) and value["text"].strip() \
            and set(value) <= {"text", "in"} and isinstance(value.get("in", ""), str):
        return None
    return 'a target is a CSS selector, or {"text": "…"} with an optional "in" selector'


def verb_of(action):
    return next(verb for verb in ACTIONS if verb in action)


def action_errors(action, where):
    if not isinstance(action, dict):
        return [f"{where}: an action is an object such as {{\"press\": \"<selector>\"}}"]
    verbs = [v for v in ACTIONS if v in action]
    if len(verbs) != 1:
        return [f"{where}: needs exactly one of {', '.join(ACTIONS)}"]
    verb, errors = verbs[0], []
    kind, value = ACTIONS[verb]["value"], action[verbs[0]]
    extra = set(action) - {verb, "after", *ACTIONS[verb].get("fields", ())}
    if extra:
        errors.append(f"{where}: unknown field {sorted(extra)[0]!r}")
    if kind == "target" and target_error(value):
        errors.append(f"{where}.{verb}: {target_error(value)}")
    if kind == "path" and not (isinstance(value, str) and value.startswith("/")):
        errors.append(f"{where}.{verb}: a path of the app, starting with /")
    if kind == "name" and not (isinstance(value, str) and value):
        errors.append(f"{where}.{verb}: the name of an action the stage defines")
    if kind == "seconds" and not is_seconds(value):
        errors.append(f"{where}.{verb}: must be a number of seconds")
    if verb == "type" and not isinstance(action.get("text"), str):
        errors.append(f"{where}: type needs the text to type")
    if "after" in action and not is_seconds(action["after"]):
        errors.append(f"{where}.after: must be a number of seconds")
    return errors


def words(text):
    return len(re.findall(r"[\w'’]+", text))


def estimate(text):
    return words(text) / WORDS_PER_SECOND


def hold_of(script, index):
    step = script["steps"][index]
    if is_seconds(step.get("hold")):
        return float(step["hold"])
    return LAST_HOLD if index == len(script["steps"]) - 1 else HOLD


def acting(step):
    """About how long a step's actions take on screen. Waiting for the app is not counted: nobody knows it."""
    total = 0.0
    for action in step.get("do") or []:
        verb = verb_of(action)
        total += ACTIONS[verb]["lead"] + action.get("after", ACTIONS[verb]["after"])
        total += action["pause"] if verb == "pause" else len(action["text"]) * TYPE_DELAY if verb == "type" else 0
    return total


def step_errors(step, where, seen):
    if not isinstance(step, dict):
        return [f"{where}: must be an object"]
    errors = [f"{where}: unknown field {key!r}" for key in sorted(set(step) - STEP_KEYS)]
    if not is_name(step.get("id")):
        errors.append(f"{where}.id: lowercase letters, digits and dashes")
    elif step["id"] in seen:
        errors.append(f"{where}.id: '{step['id']}' is used twice")
    else:
        seen.add(step["id"])
    say = step.get("say")
    if not isinstance(say, str):
        errors.append(f"{where}.say: the line spoken during this step (\"\" for a silent step)")
    elif len(say) > MAX_LINE:
        errors.append(f"{where}.say: {len(say)} characters, a caption holds {MAX_LINE}; split the step in two")
    elif "\\" in say:
        errors.append(f"{where}.say: a caption cannot draw a backslash")
    if "speak" in step and not isinstance(step["speak"], str):
        errors.append(f"{where}.speak: must be a string")
    if "hold" in step and not is_seconds(step["hold"]):
        errors.append(f"{where}.hold: must be a number of seconds")
    actions = step.get("do", [])
    if not isinstance(actions, list):
        return errors + [f"{where}.do: a list of actions"]
    for j, action in enumerate(actions):
        errors.extend(action_errors(action, f"{where}.do[{j}]"))
    return errors


def validate(script):
    """Errors stop a recording; warnings are the script-writing rules a regex can see."""
    errors, warnings = [], []
    if not isinstance(script, dict):
        return ["the script must be a JSON object"], warnings
    errors += [f"unknown field {key!r}" for key in sorted(set(script) - SCRIPT_KEYS)]
    if not (isinstance(script.get("title"), str) and script["title"].strip()):
        errors.append("title: missing")
    if not is_name(script.get("slug")):
        errors.append("slug: lowercase letters, digits and single dashes only")
    start = script.get("start")
    if not (isinstance(start, dict) and isinstance(start.get("path"), str) and start["path"].startswith("/")):
        errors.append('start.path: the path the demo opens on, such as "/orders"')
    elif set(start) - {"path", "ready"}:
        errors.append(f"start: unknown field {sorted(set(start) - {'path', 'ready'})[0]!r}")
    elif "ready" in start and target_error(start["ready"]):
        errors.append(f"start.ready: {target_error(start['ready'])}")
    if "stage" in script and not (isinstance(script["stage"], str) and re.fullmatch(r"[A-Za-z0-9._-]+", script["stage"])):
        errors.append("stage: the name of a stage file, without its folder")
    if "pronounce" in script and not (isinstance(script["pronounce"], dict)
                                      and all(isinstance(v, str) for v in script["pronounce"].values())):
        errors.append("pronounce: an object of written text to spoken text")
    steps = script.get("steps")
    if not (isinstance(steps, list) and steps):
        return errors + ["steps: at least one step"], warnings
    seen = set()
    for i, step in enumerate(steps):
        errors.extend(step_errors(step, f"steps[{i}]", seen))
    if errors:
        return errors, warnings
    for i, step in enumerate(steps):
        where, say = f"steps[{i}]", step["say"]
        if not say.strip() and not step.get("do"):
            warnings.append(f"{where}: says nothing and does nothing; remove it")
        named = [w for w in CONTROL_WORDS if re.search(rf"\b{re.escape(w)}s?\b", say.lower())]
        if named:
            warnings.append(f"{where}.say: names a control ({', '.join(named)}); say what it does for the person, "
                            "not which control is pressed")
        line = LEAD + estimate(say) + hold_of(script, i)
        if say.strip() and acting(step) - line > SILENT_ACTING:
            warnings.append(f"{where}: its actions take about {acting(step):.0f}s under a line of {line:.0f}s, so the "
                            "viewer watches in silence; split the step, or give it a line worth the time")
    first = steps[0]
    if any(v in a for a in first.get("do", []) for v in ("press", "type", "go")):
        warnings.append("steps[0]: the opening line is spoken over the starting screen, before anything is pressed")
    if words(first["say"]) < 8:
        warnings.append("steps[0].say: open by saying what is demoed and why it matters, in one full sentence")
    total = sum(step_lengths(script, [estimate(s["say"]) for s in steps]))
    if total > LONG_DEMO:
        warnings.append(f"about {clock(total)} long; past two minutes people stop watching, so cut or split it")
    return errors, warnings


def spoken(script, step):
    text = step.get("speak") or step["say"]
    for written, said in (script.get("pronounce") or {}).items():
        text = text.replace(written, said)
    return text.replace("…", " ").strip()


def narration_hash(script):
    """What a person approves: the title, each line as it is written and as it is said. Not the selectors."""
    lines = [script.get("title", "")] + [[step.get("say", ""), spoken(script, step)] for step in script.get("steps", [])]
    return hashlib.sha256(json.dumps(lines, ensure_ascii=False).encode("utf-8")).hexdigest()


def clock(seconds):
    return f"{int(seconds // 60)}:{int(seconds % 60):02d}"


def short(selector, limit=48):
    return selector if len(selector) <= limit else selector[:limit - 1] + "…"


def target_text(target):
    if isinstance(target, str):
        return short(target)
    return f'"{target["text"]}"' + (f" in {short(target['in'])}" if target.get("in") else "")


def action_text(action):
    verb = verb_of(action)
    kind = ACTIONS[verb]["value"]
    if kind == "seconds":
        return f"pause {action[verb]}s"
    if kind in ("path", "name"):
        return f"{'go to' if verb == 'go' else verb} {action[verb]}"
    tail = f' "{action["text"]}"' if verb == "type" else ""
    return f"{verb.replace('_', ' ')} {target_text(action[verb])}{tail}"


def step_targets(script, seconds):
    """How long each step lasts at least: the lead, its line and its hold. seconds: measured or estimated lengths."""
    return [LEAD + seconds[i] + hold_of(script, i) if step["say"].strip() else None
            for i, step in enumerate(script["steps"])]


def step_lengths(script, seconds):
    """About how long each step lasts: its line or its actions, whichever is longer."""
    return [max(target or 0.0, acting(step) + MIN_REST)
            for step, target in zip(script["steps"], step_targets(script, seconds))]


def stage_summary(path):
    """The comment a stage file opens with: what the viewer will see and what is not real. None when it has none.
    Only what comes before the first line of code counts, imports aside: `/*` further down can be part of a glob."""
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return None
    while True:
        text = text.lstrip()
        block = re.match(r"/\*+(.*?)\*/", text, re.S)
        lines = re.match(r"(?:[ \t]*(?://|#).*(?:\n|$))+", text)
        skipped = block or lines or re.match(r"(?:import\b[^'\";=(]*)?(['\"]).*?\1;?", text)
        if not skipped or not skipped.group(0):
            return None
        said = block.group(1).strip().splitlines() if block else lines.group(0).splitlines() if lines else []
        said = [re.sub(r"^\s*(?:\*(?!/)|//+|#) ?" if lines else r"^\s*\*? ?", "", line).rstrip() for line in said
                if not (lines and re.match(r"\s*(?:#!|//+ ?(?:@ts-|eslint-)|/// ?<|# ?(?:@ts-|eslint-))", line))]
        summary = "\n".join(line for line in said if line)
        if summary and not summary.startswith("eslint-"):
            return summary
        text = text[skipped.end():]


def file_hash(path):
    """What a file holds right now, or None without one."""
    if not path or not os.path.isfile(path):
        return None
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def render_script(script, seconds=None, stage_note=None, starts=None):
    """The script the way a person reads and approves it. seconds: the measured length of each line, when known.
    stage_note: what the stage prepares. starts: when each step starts in the composed video, when there is one."""
    steps = script["steps"]
    known = bool(seconds) and all(s is not None for s in seconds)
    said = [seconds[i] if seconds and seconds[i] is not None else estimate(s["say"]) for i, s in enumerate(steps)]
    total = sum(step_lengths(script, said))
    out = [f"{script['title']}  ({script['slug']})",
           f"{len(steps)} steps, about {clock(total)}" + ("" if known else ", lengths estimated"),
           f"Opens on {script['start']['path']}"]
    if stage_note:
        out += ["", "Stage, what is prepared and what is not real:"] + ["  " + line for line in stage_note.splitlines()]
    out.append("")
    for i, step in enumerate(steps):
        out.append(f"{i + 1:>2}. {step['say'] or '(silent)'}")
        if spoken(script, step) != step["say"].replace("…", " ").strip():
            out.append(f"    said as: {spoken(script, step)}")
        at = f"at {clock(starts[i])}, " if starts else ""
        doing = "; ".join(action_text(a) for a in step.get("do", [])) or "nothing moves"
        out.append(f"    [{step['id']}, {at}line {said[i]:.1f}s, actions {acting(step):.1f}s] {doing}")
    return "\n".join(out)


# ---------------------------------------------------------------- plan

def build_plan(script, url, seconds, allow_writes=()):
    """What a recorder plays: the script, where the app answers, how long each step lasts at least, the pace of
    every action and the size of the page. A recorder needs nothing else from this file."""
    targets = step_targets(script, seconds)
    return {
        **script,
        "format": FORMAT,
        "url": url.rstrip("/"),
        "viewport": dict(VIEWPORT),
        "timing": {"min_rest": MIN_REST, "type_delay": TYPE_DELAY, "rehearsal_pace": REHEARSAL_PACE,
                   "actions": {verb: {"lead": spec["lead"], "after": spec["after"]} for verb, spec in ACTIONS.items()}},
        "allowWrites": list(allow_writes),
        "steps": [{**step, "seconds": target or 0} for step, target in zip(script["steps"], targets)],
    }


def same_screen(script, plan):
    """True when a plan was made from this script as far as the screen goes: start, stage and every step's actions."""
    def shape(source):
        return (source.get("start"), source.get("stage"),
                [(step.get("id"), step.get("do") or []) for step in source.get("steps") or []])
    return isinstance(plan, dict) and shape(script) == shape(plan)


# ---------------------------------------------------------------- voice

def voice_available():
    """DEMO_VOICE=off asks for captions alone on a machine that has a voice."""
    return os.environ.get("DEMO_VOICE") != "off" and shutil.which("say") is not None


def clip_path(folder, voice_name, text):
    key = hashlib.sha1(f"{voice_name}|{text}".encode("utf-8")).hexdigest()[:16]
    return os.path.join(folder, "voice", "lines", key + ".wav")


def clip_seconds(path):
    with wave.open(path) as clip:
        return clip.getnframes() / clip.getframerate()


def measured(script, folder, voice_name):
    """The length of each line from clips already on disk, or None where a line was never voiced."""
    out = []
    for step in script["steps"]:
        text = spoken(script, step)
        path = clip_path(folder, voice_name, text)
        out.append(0.0 if not text else clip_seconds(path) if os.path.isfile(path) else None)
    return out


def voice(script, folder, voice_name=None):
    """One clip per line, kept by what it says so an unchanged line is never voiced twice.
    Returns the length of each line in seconds, or None when this machine has no voice."""
    if not voice_available():
        return None
    out = []
    for step in script["steps"]:
        text = spoken(script, step)
        if not text:
            out.append(0.0)
            continue
        path = clip_path(folder, voice_name, text)
        if not os.path.isfile(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            cmd = ["say"] + (["-v", voice_name] if voice_name else [])
            cmd += ["--file-format=WAVE", f"--data-format=LEI16@{SAMPLE_RATE}", "-o", path, text]
            done = subprocess.run(cmd, capture_output=True, text=True)
            if done.returncode != 0 or not os.path.isfile(path):
                raise DemoError(f"the voice {voice_name or 'default'!r} could not say a line: "
                                f"{done.stderr.strip() or 'no output'} (`say -v '?'` lists the installed voices)")
        out.append(clip_seconds(path))
    return out


def write_track(script, folder, voice_name, starts, total, out):
    """One audio track with every line at its step's start."""
    track = array.array("h", bytes(int((total + 1) * SAMPLE_RATE) * 2))
    for step, start in zip(script["steps"], starts):
        text = spoken(script, step)
        if not text:
            continue
        with wave.open(clip_path(folder, voice_name, text)) as clip:
            pcm = array.array("h", clip.readframes(clip.getnframes()))
        at = int((start + LEAD) * SAMPLE_RATE)
        track[at:at + len(pcm)] = pcm[:max(0, len(track) - at)]
    with wave.open(out, "w") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(2)
        fh.setframerate(SAMPLE_RATE)
        fh.writeframes(track.tobytes())
    return out


# ---------------------------------------------------------------- take

def marks_error(marks):
    if not isinstance(marks, dict) or marks.get("format") != FORMAT:
        return f"it was recorded in another format (this version reads format {FORMAT})"
    steps = marks.get("steps")
    if not (isinstance(steps, list) and steps and all(
            isinstance(s, dict) and isinstance(s.get("id"), str) and is_seconds(s.get("start")) for s in steps)):
        return "marks.json needs steps, each with an id and the second it started"
    crop = marks.get("crop")
    if crop is not None and not (isinstance(crop, dict) and all(is_seconds(crop.get(k)) for k in "xywh")):
        return "marks.json has a crop without x, y, w and h"
    return None


def read_take(take):
    """A take is what a recorder leaves behind: frames.txt (an ffmpeg concat list of frames with their lengths)
    and marks.json (when each step started and when its actions were done, and where the page sits in the frames)."""
    try:
        with open(os.path.join(take, "marks.json"), encoding="utf-8") as fh:
            marks = json.load(fh)
        with open(os.path.join(take, "frames.txt"), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except (OSError, json.JSONDecodeError) as exc:
        raise DemoError(f"{take} is not a finished take ({exc})")
    problem = marks_error(marks)
    if problem:
        raise DemoError(f"{take} cannot be used: {problem}; record again")
    frames, lengths = [], []
    for line in lines:
        match = re.match(r"file '(.+)'", line)
        if match:
            frames.append(os.path.join(take, match.group(1)))
        match = re.match(r"duration (\S+)", line)
        if match:
            lengths.append(float(match.group(1)))
    frames = frames[:len(lengths)]
    if not frames:
        raise DemoError(f"{take} holds no frames")
    return frames, lengths, marks


def retime(frames, lengths, steps, targets):
    """Fit each step to its line without touching the pace of what moves.

    steps: [{"start": s, "settled": s}] on the recording's clock; settled is when the step's actions were done.
    targets: the least each step lasts (lead, line and hold), or None for a step that keeps its recorded length.
    From start to settled the frames keep their length. The rest, the still screen before the next step, is
    stretched or cut so the step lasts its target, and never drops below MIN_REST.
    Returns (frames, lengths, the new start of each step, the new total)."""
    total = sum(lengths)
    starts = [0.0] + [min(max(s["start"], 0.0), total) for s in steps[1:]]
    ends = starts[1:] + [total]
    settled = [min(max(s.get("settled", e), b), e) for s, b, e in zip(steps, starts, ends)]
    cuts = sorted(set(starts + settled))
    pieces, clock_at = [], 0.0
    for frame, length in zip(frames, lengths):
        edges = [clock_at] + [c for c in cuts if clock_at < c < clock_at + length] + [clock_at + length]
        pieces += [[frame, a, b - a] for a, b in zip(edges, edges[1:])]
        clock_at += length
    new_starts, now = [], 0.0
    for begin, done, end, target in zip(starts, settled, ends, targets):
        new_starts.append(now)
        mine = [p for p in pieces if begin <= p[1] < end]
        rest = [p for p in mine if p[1] >= done]
        acting_for = sum(p[2] for p in mine) - sum(p[2] for p in rest)
        if target is not None:
            want = max(target - acting_for, MIN_REST)
            have = sum(p[2] for p in rest)
            if have > 0:
                for piece in rest:
                    piece[2] *= want / have
            elif mine:
                # No still screen was recorded after the actions: hold the last frame for what the line still needs.
                mine[-1][2] += max(target - acting_for, 0.0)
        now += sum(p[2] for p in mine)
    return [p[0] for p in pieces], [p[2] for p in pieces], new_starts, now


def write_frames(frames, lengths, out):
    def quoted(path):
        return "'" + path.replace("'", "'\\''") + "'"

    with open(out, "w", encoding="utf-8") as fh:
        for frame, length in zip(frames, lengths):
            fh.write(f"file {quoted(frame)}\nduration {max(length, 0.001):.4f}\n")
        fh.write(f"file {quoted(frames[-1])}\n")
    return out


# ---------------------------------------------------------------- tools

def find_ffmpeg():
    """The first ffmpeg that can burn captions: DEMO_FFMPEG, then PATH, then the one a Cypress install ships."""
    candidates = [os.environ.get("DEMO_FFMPEG"), shutil.which("ffmpeg")]
    for cache in ("~/Library/Caches/Cypress", "~/.cache/Cypress"):
        candidates += sorted(glob.glob(os.path.expanduser(cache + "/*/**/@ffmpeg-installer/*/ffmpeg"), recursive=True),
                             reverse=True)
    for path in candidates:
        if not path or not os.path.isfile(path):
            continue
        try:
            filters = subprocess.run([path, "-hide_banner", "-filters"], capture_output=True, text=True, timeout=30).stdout
        except (OSError, subprocess.TimeoutExpired):
            continue
        if re.search(r"\bsubtitles\b", filters):
            return path
    return None


def find_browser():
    for candidate in BROWSERS:
        path = candidate if os.path.isabs(candidate) else shutil.which(candidate)
        if path and os.path.exists(path):
            return path
    return None


def render_page(html_path, width, height, out):
    exe = find_browser()
    if not exe:
        raise DemoError("no Chromium-based browser found to draw the desktop and browser frame")
    cmd = [exe, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
           f"--window-size={width},{height}", f"--screenshot={out}", "file://" + html_path]
    try:
        subprocess.run(cmd, capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        raise DemoError("the browser did not finish drawing the frame in 120 seconds")
    if not os.path.isfile(out):
        raise DemoError("the browser drew no frame")
    return out


def frame_values(address):
    x, y, width, height = CONTENT
    return {"CANVAS_W": CANVAS[0], "CANVAS_H": CANVAS[1], "WIN_X": x, "WIN_Y": y - BAR, "WIN_W": width,
            "WIN_H": height + BAR, "BAR": BAR, "RADIUS": RADIUS, "PAGE_W": width, "PAGE_H": height,
            "ADDRESS": address.replace("&", "&amp;").replace("<", "&lt;")}


def render_scene(assets, build, address):
    """The desktop with the browser window, and the mask that rounds the page's bottom corners, both drawn from
    the geometry above. Drawn once per geometry and address."""
    os.makedirs(build, exist_ok=True)
    drawn = []
    for name, size in (("scene", CANVAS), ("mask", CONTENT[2:])):
        with open(os.path.join(assets, name + ".html"), encoding="utf-8") as fh:
            html = fh.read()
        for key, value in frame_values(address).items():
            html = html.replace("{{" + key + "}}", str(value))
        image = os.path.join(build, f"{name}-{hashlib.sha1(html.encode('utf-8')).hexdigest()[:12]}.png")
        if not os.path.isfile(image):
            page = os.path.join(build, name + ".html")
            with open(page, "w", encoding="utf-8") as fh:
                fh.write(html)
            render_page(page, size[0], size[1], image)
        drawn.append(image)
    return drawn


# ---------------------------------------------------------------- compose

def ass_time(seconds):
    hours, rest = divmod(max(seconds, 0), 3600)
    minutes, secs = divmod(rest, 60)
    return f"{int(hours)}:{int(minutes):02d}:{secs:05.2f}"


def captions(script, starts, total):
    """The captions as an ASS file: each line from its step's start to the next step's."""
    events = []
    for i, (step, start) in enumerate(zip(script["steps"], starts)):
        end = starts[i + 1] if i + 1 < len(starts) else total
        text = step["say"].strip().replace("\n", " ").replace("{", "(").replace("}", ")")
        if text:
            events.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Caption,,0,0,0,,\\h{text}\\h")
    return f"""[Script Info]
ScriptType: v4.00+
PlayResX: {CANVAS[0]}
PlayResY: {CANVAS[1]}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,Roboto,{CAPTION_SIZE},&H00FFFFFF,&H00FFFFFF,&H{CAPTION_ALPHA}080808,&H{CAPTION_ALPHA}080808,0,0,0,0,100,100,0,0,3,14,0,2,240,240,{CAPTION_MARGIN},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
""" + "\n".join(events) + "\n"


def filter_graph(crop):
    x, y, width, height = CONTENT
    # Each still is decoded once and its frame repeated; `-loop 1` on the input would decode the PNG again per frame.
    still = "loop=loop=-1:size=1:start=0,setpts=N/30/TB"
    cut = f"crop={crop['w']}:{crop['h']}:{crop['x']}:{crop['y']}," if crop else ""
    return (f"[0:v]{cut}scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:white,fps=30,format=rgba[cap];"
            f"[2:v]format=gray,scale={width}:{height},{still}[m];[cap][m]alphamerge[capm];"
            f"[1:v]format=rgba,{still}[bg];[bg][capm]overlay={x}:{y}:shortest=1,"
            "subtitles=captions.ass:fontsdir=fonts,format=yuv420p[out]")


def compose(build, frames_list, scene, mask, crop, total, out, audio=None, fonts=None, preview=None):
    """The capture inside the browser frame on the desktop, captions burned under the window. Runs in build,
    where captions.ass already is, so the filter names no absolute path."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise DemoError("no ffmpeg that can burn captions (needs libass); install one or point DEMO_FFMPEG at it")
    link = os.path.join(build, "fonts")
    if fonts and not os.path.exists(link):
        shutil.copytree(fonts, link)
    cmd = [ffmpeg, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", frames_list,
           "-framerate", "30", "-i", scene, "-framerate", "30", "-i", mask]
    cmd += ["-i", audio] if audio else []
    # The looped scene and mask never end, so the length is set here.
    cmd += ["-t", f"{min(total, preview) if preview else total:.3f}", "-filter_complex", filter_graph(crop), "-map", "[out]"]
    cmd += ["-map", "3:a", "-c:a", "aac", "-b:a", "192k"] if audio else []
    cmd += ["-c:v", "libx264", "-preset", "slow", "-crf", "16", "-tune", "stillimage", "-profile:v", "high",
            "-level", "5.2", "-movflags", "+faststart", out]
    done = subprocess.run(cmd, cwd=build, capture_output=True, text=True)
    if done.returncode != 0 or not os.path.isfile(out):
        raise DemoError(f"ffmpeg could not compose the video: {done.stderr.strip()[-800:]}")
    return out


def sheet(video, moments, out, stills, columns=4, width=960):
    """One still per step in a grid, so the whole video is checked in one look. stills: a folder to keep them in."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise DemoError("no ffmpeg to draw the contact sheet")
    shutil.rmtree(stills, ignore_errors=True)
    os.makedirs(stills)
    for i, moment in enumerate(moments):
        subprocess.run([ffmpeg, "-v", "error", "-y", "-ss", f"{moment:.2f}", "-i", video, "-frames:v", "1",
                        "-vf", f"scale={width}:-2", os.path.join(stills, f"{i + 1:02d}.png")], capture_output=True)
    return tile(ffmpeg, stills, len(moments), out, columns)


def tile(ffmpeg, folder, count, out, columns=4, width=None):
    """The numbered stills of a folder (01.png, 02.png, …) in one grid, scaled to `width` each when given."""
    rows = -(-count // columns)
    scale = f"scale={width}:-2," if width else ""
    done = subprocess.run([ffmpeg, "-v", "error", "-y", "-start_number", "1", "-i", os.path.join(folder, "%02d.png"),
                           "-vf", f"{scale}tile={columns}x{rows}:padding=12:margin=12:color=white", "-frames:v", "1", out],
                          capture_output=True, text=True)
    if done.returncode != 0 or not os.path.isfile(out):
        raise DemoError(f"ffmpeg could not draw the contact sheet: {done.stderr.strip()[-400:]}")
    return out


def moments(starts, total):
    """A moment late in each step, when what the line talks about is on screen."""
    ends = starts[1:] + [total]
    return [start + max(min((end - start) * 0.7, end - start - 0.2), 0.0) for start, end in zip(starts, ends)]
