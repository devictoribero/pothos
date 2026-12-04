---
name: demo
description: Records a narrated demo video of a feature in the running app, for the people who will use it. It writes a script of steps (what is said, what happens on screen), sets the stage (who is signed in, what data shows), has the person approve the narration, rehearses, records the app at high resolution, voices the lines, and composes the capture inside a browser window on a desktop with captions under it, all stored outside the repository. Use when asked for a "demo", a "demo video", a "product demo", "graba una demo", "haz un vídeo de", or to record an existing demo again after the screen or the wording changed. Not for proof that a change works for a reviewer: that is evidence.
---

# Demo

A demo shows people who use the product what changed and why it helps them, in about a minute. It is not a tour of the screen. This skill writes the script, records it and composes the video, and keeps everything in `~/.config/pothos/demos/<repo>/<demo>/`, never in the repository.

Mechanics go through `python3 "${CLAUDE_SKILL_DIR}/scripts/demo.py"`, run from inside the repository. `demo.py dir <demo>` prints the demo's folder.

`rehearse`, `record` and `compose` run for minutes. Run each in the background, or with the longest timeout the shell allows, and wait for it: a shell that gives up early stops the run halfway.

## The parts

| Part | What it is | Where it lives |
|---|---|---|
| Script | `demo.json`: the steps, each with the line spoken and what happens on screen. The source of truth. | The demo's folder |
| Stage | Who is signed in and what data is on screen. Code in the recorder's language, reusable across demos. | `_stages/` beside the demos |
| Recorder | Plays the script against the running app and leaves a take. | The contract's `demo` section |
| Voice and frame | One clip per line, the take fitted to them, the capture inside a browser window on a desktop, captions under it. | This skill |

Steps anchor everything. A line is never placed by a time, so recording again after the screen changes keeps the narration in place, and rewording a line needs no new recording.

## Steps

1. **Look for what exists.** `demo.py list` names the demos and stages this repository already has. Record an existing demo again instead of writing a second one, and reuse a stage that already shows the data you need.

2. **Learn the feature before writing.** Read the spec and the code of what is demoed. Never write the script from the diff alone. Done when you can say in one sentence what changed for the person who uses it, you know what still works as before and what limits remain, and you have a stable selector for everything the demo touches.

3. **Write the script** as `demo.json` in the demo's folder, following [references/script.md](references/script.md): the format, and the rules for a narration people want to watch. Run `demo.py lint <demo>`. Done when it prints no error, and every warning left is one you can justify to the person.

4. **Set the stage.** Decide who is signed in and what data shows, and reuse or write the stage as [references/recorder.md](references/recorder.md) describes. Open its file with a comment that says what the viewer will see and what is not real: the person reads that comment when they approve. The closing line of the script says the same in the viewer's words.

5. **Show the script and wait.** Print it with `demo.py script <demo>` and give its output to the person as it is, in the conversation: the lines, how each is said when that differs, the stage and what is not real in it, and the warnings. Wait for their answer. Apply what they change and show it again. When they say yes, run `demo.py approve <demo> --quote "<their words>"` with the words they typed. Nothing else counts as approval: not your own judgment, not an earlier session's summary. `record` and `compose` refuse a narration nobody approved, and a hook refuses a quote the person did not type. When `script` ends with "Approved as it stands", go on without asking again.

6. **Rehearse.** `demo.py rehearse <demo>` plays every step fast and keeps one screenshot per step, in about a minute. Open `rehearsal/sheet.png` with the Read tool. Done when it exits 0 and every step's screenshot shows what its line talks about. A failure prints the last step reached, the recorder's log, and every request it stopped: while the steps play, a request that would change something is stopped in the browser unless the stage answered it. Answer each one in the stage; never allow a write to get a rehearsal through.

7. **Record.** Tell the person first: it takes about five minutes and the whole machine, so other heavy runs should wait. Then `demo.py record <demo>`. It starts the app when nothing answers at its URL and stops it afterwards. A recorder that stops moving is stopped and tried once more; a second failure is reported, not retried.

8. **Compose and check.** `demo.py compose <demo>` voices the lines, fits the take to them and writes `<demo>.mp4`. Then `demo.py sheet <demo>` draws one still per step: open it. Done when every caption sits over the screen it describes, nothing is cut off and no loading state is frozen under a line.

9. **Hand it over.** `demo.py open <demo>` shows the file in the file manager. Tell the person the path, the length, what in the video was staged, and when each step starts (`demo.py script <demo>` prints the times), so they can point at a moment. Say what a change costs, from the table below. Stop there: sending the video to anyone is theirs to do.

## What a change costs

| The person asks to change | Run again | About |
|---|---|---|
| The wording of a line, how something is pronounced | step 5 for that line, then `compose` | 3 minutes |
| The silence after a line (`hold`) | `compose` | 3 minutes |
| An action, a pause before one, the order, a step added or removed, where it starts | `rehearse`, `record`, `compose` | 6 minutes |
| The data on screen | the stage, then `rehearse`, `record`, `compose` | 6 minutes and the stage |
| The voice or the address in the frame | the contract, then `compose` | 3 minutes |

`compose --preview 15` writes only the first seconds, to check a look before paying for the whole encode.

## When something is missing

- **Exit 3 from `rehearse` or `record`, no `demo` section:** this repository cannot record yet. Say what the section needs ([references/recorder.md](references/recorder.md)) and stop. Do not record with another tool.
- **No voice on the machine:** `compose` says so and writes the video with captions only. Report it; do not look for another voice.
- **No ffmpeg or no browser for the frame:** the command names what is missing. Report it and stop.
- **The screen changed after the take:** `compose` asks for a new recording. Rehearse first.

## Never

- Commit, or leave behind, the recorder's files. `demo.py` removes them after every run; if `cypress.demo-recorder.config.ts`, `demo-recorder.cy.ts` or `demo-recorder.stage.ts` is still in the repository, delete it.
- Write a script, a stage or a video into the repository.
- Put a password or a token in a step. Signing in belongs to the stage, through the repository's own test sign-in.
- Add a title slide or an outro. The first line gives the context, spoken over the starting screen.
