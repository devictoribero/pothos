# The recorder and the stage

## The contract's `demo` section

```json
"demo": {
  "recorder": "cypress",
  "command": "CYPRESS_BASE_URL={url} npx cypress run --e2e --browser chrome --headless --config-file {config} --spec {spec}",
  "config": "cypress.config.ts",
  "specs": "cypress/e2e",
  "dev": "npm run dev -- --port 3011 --strictPort",
  "url": "http://localhost:3011",
  "address": "app.example.com",
  "voice": "Zoe (Premium)"
}
```

| Field | Meaning |
|---|---|
| `command` | Runs the recorder from the repository root. Required. `{url}`, `{config}` and `{spec}` are filled in. Add whatever the repository's own end-to-end runs need, such as an environment file. |
| `recorder` | `cypress` (default) uses the recorder this skill ships. `command` means the repository has its own; see "A recorder of your own". |
| `config`, `specs` | The repository's Cypress configuration (`.ts` or `.js`), and its folder of end-to-end specs. |
| `dev`, `url` | How to start the app for a recording and where it answers. They fall back to `run.dev` and `run.url`. A port of its own keeps a recording away from the server a person is using. |
| `address` | The address drawn in the browser frame. Use the public one, not localhost. |
| `voice` | The macOS `say` voice. `say -v '?'` lists the installed ones. |
| `allow_writes` | Requests every demo may really send, as patterns tested against `METHOD url`. See "Writes". |

Save it with `/pothos:plant`, or pipe the whole contract through `contract.py write`, which validates it first.

## What the Cypress recorder does

For one run, `demo.py` copies three files into the repository and removes them when the run ends, also when it fails or is told to stop: `cypress.demo-recorder.config.ts` beside the repository's configuration, and `demo-recorder.cy.ts` and `demo-recorder.stage.ts` in the specs folder. It refuses to start if git already tracks a file with one of those names.

The configuration extends the repository's own, so sign-in commands, environment files and plugins keep working. It opens the browser at three times the pixel density, records the page through the browser's own screencast (Cypress's video is too soft to read at full screen), hides the runner's command log, leaves the repository's screenshots and downloads folders alone, and writes a heartbeat at every step and action. `demo.py` watches the heartbeat and the log: when neither moves for `--stall` seconds (default 180), the recorder and every process it started are stopped.

A rehearsal uses the same files at normal density, with pauses cut to a fraction and scrolls made instant, and takes one screenshot at the end of each step.

## Writes

A demo must not send, create, change or delete anything real by accident. While the steps play, the Cypress recorder stops in the browser every POST, PUT, PATCH and DELETE that nothing answered, lets the run finish, then fails it and names each one with its step. Nothing reached a server. For each request named:

- **The demo shows it happening** (a save, a send): answer it in the stage with a stubbed reply, so the screen behaves and nothing is written.
- **It changes nothing a person would see** (a token refresh, analytics, a search sent as a POST): allow it, by a pattern in the stage's `allowWrites`, or in the contract's `demo.allow_writes` when every demo of the repository sends it.
- **The demo has to write for real:** allow it in that demo's stage, tell the person before the first rehearsal, and say it in the closing line.

Requests sent before the first step (signing in, loading the starting page) are not stopped.

## A stage

A stage is one file in the recorder's language. With the Cypress recorder it is a TypeScript module that may import anything a spec of the repository can:

```ts
// @ts-nocheck
/* eslint-disable */
/**
 * Stage: a store with forty orders across three regions, signed in as a manager.
 * The orders are sample data answered from the fixture below. Saving an order is answered here and writes nothing.
 */
export const before = ({ url }) => {
  cy.login('manager');
  cy.intercept('GET', '**/orders?*', { fixture: 'orders-three-regions.json' }).as('orders');
  cy.intercept('PUT', '**/orders/*', { statusCode: 200, body: {} });
};

export const actions = {
  waitForOrders: () => cy.wait('@orders'),
};

export const allowWrites = [/^POST https:\/\/auth\.example\.com\/token/];
```

- `before({ url, plan })` runs once, before the first page loads: sign in, register intercepts.
- `actions` holds what a step calls with `{"run": "name", "args": {…}}`. Each receives `(args, { url, find, point, reveal, pause })`.
- `allowWrites` is optional: patterns of requests this demo may really send.

Save a stage several demos can share as `_stages/<name>.ts` and name it in the script's `stage`. Open the file with one comment that says who is signed in, what the viewer will see and what is not real: `demo.py script` prints it to the person who approves the narration, and the next demo's author reads only that.

Rules for a stage:

- **Prefer real data.** Reshape or stub only what the environment lacks, and keep the app's own responses for everything else, so the demo shows the real screen.
- **Answer the writes the demo shows.** The recorder stops the ones you miss, and an error on screen is a failed take.
- **Use believable data.** Names, places and amounts that fit together, and enough rows to make the point (four selected out of nine reads; one out of one does not).

## A recorder of your own

With `"recorder": "command"`, nothing is copied: `demo.command` is all that runs, with these variables.

| Variable | Holds |
|---|---|
| `DEMO_PLAN` | A JSON file, described below. |
| `DEMO_OUT` | The folder to write into. It is emptied before every attempt; the plan is the only file in it. |
| `DEMO_MODE` | `record` or `rehearse`. |
| `DEMO_STAGE` | The stage file, or empty. |

The plan is the script plus what a recorder needs to play it the way every recorder does:

| Field | Holds |
|---|---|
| `format` | `1`. Copy it into `marks.json`. |
| `url` | Where the app answers, without a trailing slash. |
| `viewport` | `width`, `height` and `scale`: the page size in CSS pixels and the pixel density to record at. |
| `timing.actions` | For each action verb, `lead` (seconds the cursor is shown before the action) and `after` (seconds the screen holds once it is done, unless the action carries its own `after`). |
| `timing.min_rest` | The least a step rests after its actions. `timing.type_delay` is seconds per typed character, `timing.rehearsal_pace` the fraction of every pause a rehearsal sits through. |
| `steps[].seconds` | The least the step lasts from its start, in a recording: its line and the silence around it. Zero in a rehearsal. |
| `allowWrites` | The contract's `demo.allow_writes`. |

Per step: note when it starts, perform its actions in order, note when they are done, then rest until `seconds` have passed since the start (never less than `min_rest`). Start capturing only after `start.path` has loaded and `start.ready` is visible.

It must exit 0 and leave, in `DEMO_OUT`:

- **record:** `frames/` with still images of one size, `frames.txt` and `marks.json`.
  - `frames.txt` is an ffmpeg concat list with paths relative to `DEMO_OUT`: pairs of `file 'frames/00001.jpg'` and `duration 0.0420`, then the last `file` line once more.
  - `marks.json` is `{"format": 1, "crop": {"x": 438, "y": 240, "w": 4320, "h": 2700}, "steps": [{"id": "intro", "start": 0.0, "settled": 0.0}]}`. `steps` has one entry per step of the plan, same ids, same order. `start` is when the step began and `settled` when its actions were done, both in seconds from the first frame. `crop` is where the page sits in each frame, in frame pixels; omit it when the frame is the page.
- **rehearse:** `shots/NN-<step id>.png`, exactly one per step.
- **both:** a file named `heartbeat`, rewritten with the current step's id at every step and action. A run whose heartbeat and output both stay still for the stall time is stopped.

The page should match the plan's viewport (16:10); any other shape is fitted with white bars. Stopping stray writes is the recorder's job too.

## When a run fails

| What it prints | Usual cause |
|---|---|
| A selector was not found, last step reached `<id>` | The step before it did not leave the screen as expected. Look at that step's rehearsal screenshot. |
| The element is covered by another element | It sits inside a scrolling box. Put a `reveal` of the same target before the `press`. |
| Requests that would change something were stopped | See "Writes". |
| The recorder stalled | The machine was busy. Close what is heavy and record again. |
| It never reached the first step | Sign-in or the starting page failed: read the log's first error, then the stage's `before`. |
| The take was recorded in another format | It predates this version of the skill. Record again. |
