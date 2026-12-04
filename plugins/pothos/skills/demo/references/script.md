# The script

`demo.json` is the whole demo: what is said, what happens while it is said, and where it starts. One step is one spoken line, shown as one caption, and whatever happens on screen during it.

```json
{
  "title": "Orders by region",
  "slug": "orders-by-region",
  "stage": "busy-store",
  "start": { "path": "/orders", "ready": "[data-test=\"orders-table\"]" },
  "pronounce": { "08001": "0 8 0 0 1" },
  "steps": [
    { "id": "intro", "say": "Today we're showing how the orders list now narrows to one region, so a team sees only its own work.", "do": [] },
    { "id": "open", "say": "Opening the list works just like before.", "do": [{ "wait_for": "[data-test=\"orders-table\"]" }] },
    { "id": "pick-region", "say": "What's new is this: we choose a region, and the list follows.", "do": [
      { "press": "[data-test=\"region-filter\"]" },
      { "press": { "text": "North", "in": "[role=\"listbox\"]" } }
    ] },
    { "id": "end", "say": "That's orders by region. The orders in this demo are sample data.", "hold": 2, "do": [] }
  ]
}
```

| Field | Meaning |
|---|---|
| `title`, `slug` | The demo's name, and its folder name (lowercase, dashes). |
| `start.path` | The page the demo opens on. `start.ready` is a target that must be visible before recording starts. |
| `stage` | The name of a stage in `_stages/`, without its extension. Omit it when the demo needs no sign-in and no prepared data. A `stage.*` file inside the demo's folder is used when no name is given. |
| `pronounce` | Written text to spoken text, for what a voice reads badly: codes read digit by digit, product names, acronyms. Captions keep the written form. |
| `steps[].id` | A short name for the step. Takes and screenshots are matched to steps by it, so keep it when only the wording changes. |
| `steps[].say` | The line. At most 120 characters, which is two caption lines. `""` for a silent step. End a line with `…` when the next step finishes the sentence. |
| `steps[].speak` | What the voice says when it must differ from the caption. Rarely needed; prefer `pronounce`. |
| `steps[].do` | The actions, in order. They start with the line, not after it. |
| `steps[].hold` | Seconds of silence after the line. Default 0.4, and 1.5 on the last step. |

Any other field is an error, so a misspelt one never passes for a step that does nothing. The person approves what is written and what is said: `demo.py script` prints a `said as:` line under every step where `pronounce` or `speak` changes it.

## Actions

A target is a CSS selector, or `{"text": "…"}` to find by visible text, with an optional `"in"` selector to look inside. Prefer a test attribute; text breaks on a copy change.

| Action | What the viewer sees |
|---|---|
| `{"point": target}` | The cursor moves onto it and a ring marks it, until the next action or the next step that does not point. Use it to show a thing while the line names it. |
| `{"press": target}` | The cursor moves onto it, then clicks. |
| `{"reveal": target}` | A smooth scroll that centres it, inside any scrolling box around it. |
| `{"type": target, "text": "…"}` | The text is typed at a readable pace, character for character. |
| `{"wait_for": target}` | Nothing; the step waits until it is visible. |
| `{"go": "/path"}` | A page change. |
| `{"pause": 1.5}` | Nothing moves for that many seconds. Put one first to delay an action into the middle of its line. |
| `{"run": "name", "args": {}}` | An action the stage defines, for what this list cannot do: a key press, a hover, a drag, a wait for a request. |

Any action takes `"after": seconds` to change how long the screen holds once it is done.

A step lasts as long as its line takes to say, or as long as its actions take, whichever is longer. Lint warns when a step's actions outlast its line by more than three seconds: the viewer would watch them in silence. Split the step, or give it a line worth the time.

Never type a password or a token: the text is kept in the script, printed for approval and shown in the video. Signing in belongs to the stage.

## Writing the narration

These rules come from people watching demos and saying what was wrong with them.

1. **Open with what is demoed and why it matters**, in one full sentence, spoken over the starting screen before anything moves. "Today we're showing how X now does Y, so that Z." No title slide.
2. **Say what works as before.** One short line ("Opening the list works just like before") tells the viewer what they need not relearn, and makes the next line land.
3. **Then say what changed**, as a decision the viewer now makes or a result they now get, not as a control that appeared.
4. **Name a thing before the cursor reaches it.** List the options in words, pointing at each, before pressing any. A viewer who sees a click and then hears what it was has already lost the thread.
5. **Say what it does for the person, not what is pressed.** Not "we click the Market tab": "now we widen to the whole market". Lint warns on control words (click, button, dropdown, tab); a warning you keep needs a reason.
6. **Show a rule by using it.** If a selection survives a change of list, pick one item in the first list and three in the second, then show all four. State the count aloud.
7. **One idea per line, short enough to read once.** If a line needs a comma and an "and", it is two steps.
8. **Use the product's words**, the labels on screen and the nouns the team says. Never a component, field or endpoint name.
9. **Say what was not real**, in the closing line, in the viewer's words: sample data, a place that was moved, a send that did not happen. It must agree with the comment the stage opens with.
10. **Keep it near a minute.** Past two minutes lint warns: cut what the viewer already knows, or make two demos.

Read the finished script top to bottom as one piece of speech. If it only makes sense while looking at the screen, it is describing the interface: rewrite it until someone listening with their eyes closed would know what changed.
