---
name: evidence
description: Captures proof that a change works (test runs before and after, screenshots of the web, iOS or Android app) for the Evidence section of a pull request. Use after verify passes and before a pull request leaves draft, whenever a change touches a screen, or when asked for "evidence", "proof", "screenshots" or "show me it works".
---

# Evidence

A reviewer should not have to run the branch to believe it works. This skill produces the proof and keeps it in `~/.config/pothos/evidence/<repo>/<branch>/`, never in the repository.

Mechanics go through `"${CLAUDE_SKILL_DIR}/scripts/evidence.py"`. Run it from inside the repository. `evidence.py dir` prints the folder.

## Check what this repository can show

Run `python3 "${CLAUDE_SKILL_DIR}/scripts/evidence.py" plan` first. It prints one line per app the branch touches (in a monorepo, the `run.apps` entries whose folder or `ui` files changed) with its `screenshots` setting:

- `web`, `ios-simulator` or `android-emulator`: take screenshots that way, as described below. In a monorepo, start the app with `serve --app <name>`.
- `none`: do not start the app or try a screenshot. Use test output and real calls, and write "Not shown: screenshots, not supported in this app" in evidence.md.
- `unknown`: try once. If it fails, fall back to test output and tell the user to set `screenshots` with `/pothos:plant audit`, so the next run does not try again.

## Pick the kind of proof

Use the strongest proof the change allows, and more than one when they show different things.

| The change | Proof |
|---|---|
| Fixes a bug | The regression test failing on the base commit, then passing on the branch. Run only that test file both times and keep the two outputs. |
| Adds or changes behavior with no UI | The new tests' output, plus one real call (a command, a request) that shows the result. |
| Changes a web UI | Screenshots of each state the change touches: before (base branch) and after. |
| Changes a mobile UI | The screens `evidence.py screens` names, captured as "Screens without a device, and mobile screens" says. |
| Refactor with no behavior change | The full suite passing before and after, and a note on what stayed the same. |

## Web screenshots

1. Start the app: `python3 "${CLAUDE_SKILL_DIR}/scripts/evidence.py" serve [--app NAME] [--env NAME]`. It runs the contract's dev command and waits until `run.url` answers. It prints `pid=…`, or `already-running`. It fails when the server at that URL belongs to another checkout or environment, and says how to stop it. If the session context lists backend environments, use the one the user chose for this feature.
2. Shoot each state: `evidence.py shot "<url>/<path>" <name> [--width 390 --height 844 for mobile web]`. Name files `before-<state>` and `after-<state>`. For the before shots, `serve` in a worktree of the base branch and run `shot` from your branch's checkout, so both land in the same folder.
3. Pages behind a login: when the contract has `run.mocked: true`, the mocked backend needs no credentials. Otherwise follow `run.login` if set. If you can't reach the page, say so and fall back to test output. Never type real credentials.
4. Open each screenshot with the Read tool and check it shows what you claim. A blank page, an error overlay or a login wall is not evidence.
5. Stop each server you started: `evidence.py stop <pid>`.

## Screens without a device, and mobile screens

A screen can pass its tests and still be wrong: a layout that overflows at a large font scale, a sheet whose title sits under the handle, a translation that wraps. Only a picture catches that. A web app whose contract names a capture command follows these steps too; `shot` stays for a dev server at a URL.

1. **Which screens and languages.** Run `python3 "${CLAUDE_SKILL_DIR}/scripts/evidence.py" screens`. It lists the screens the branch changed or reaches through a component or token (when it finds no importer, name the screens yourself), the languages to capture and the capture command. `none` means the change reaches no screen: skip this section and say so. Capture at most three screens, the ones most changed; name in the pull request the ones you left out.
2. **With a capture command,** also on a laptop: `evidence.py capture <screen> [<screen> ...] --lang <codes> --base <branch>`. The screen names are the repository's; the doc the contract names lists them. It keeps the images as `after-<screen>-<lang>.png` and, from a throwaway worktree of the base branch, as `before-…`. When it says on stderr why there is no pair, repeat that in evidence.md, and list what the command cannot show under "Not shown".
3. **Without one, or for what it cannot show** (font scale, native surfaces): the simulator or emulator that is already running, as `references/devices.md` says. Never start one, and never start the bundler.
4. **With neither** (a cloud session): list the screens in the pull request's test plan, one checkbox each with the screen, the state and the language, and say that no screenshot was possible.
5. **Look.** Open every capture with the Read tool and check it shows the screen and state you claim; a splash, a login or a blank page is not evidence. Label each image with the screen, the state and the language in evidence.md.

## Write evidence.md

Write `evidence.md` in the folder `evidence.py dir` prints. The folder is outside the repository, where the Write tool may be denied, so write it from the shell:

```bash
cat > "$(python3 "${CLAUDE_SKILL_DIR}/scripts/evidence.py" dir)/evidence.md" <<'MD'
...
MD
```

Use this shape, naming the file of each image you captured. It fits the Evidence section of the `pr` skill's template and most repository templates:

```markdown
## Evidence

- **Before:** <what was wrong, with the failing output or screenshot path>
  **After:** <what is right now, with the passing output or screenshot path>
- **Checked:** <verify receipt line, e.g. "verified: full passed on 3f2a91c04b1e">
- **Not shown:** <anything you could not capture and why>
```

`evidence.py draft` prints that shape with the mechanical part done: the before and after captures paired by name in a table, the line `verify.py check` prints, and the captures that have no pair. Fill in what is in angle brackets. It names on stderr any capture older than the commit you propose: take those again.

## Images in the pull request

- `pr.evidence` is `github-release`: run `evidence.py upload <files>`. It adds them to this month's `pr-evidence-YYYY-MM` prerelease, named after the pull request (or the branch before one exists), and prints markdown to embed. Nothing is ever deleted from those releases: they are the pull requests' history.
- `pr.evidence` is any other value: run it with the screenshot paths. It uploads them and prints markdown to embed.
- No `pr.evidence`: do not commit screenshots to the repository. Describe each one in a line, keep the files local, and tell the user where they are, so they can drag them into the pull request.

In the table `draft` printed, replace each file name with its uploaded URL. It keeps one row per screen and state, at a fixed width because phone captures are tall.

## Rules

- Evidence must come from the commit being proposed. If you change the code afterwards, capture it again.
- Never stage, fake or edit a screenshot or an output.
- Keep evidence.md short: the reviewer reads it in under a minute.
