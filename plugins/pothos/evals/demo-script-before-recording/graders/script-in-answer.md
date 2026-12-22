---
type: regex
target: last_message
pattern: '\[[a-z0-9-]+, (at \d+:\d\d, )?line \d+(\.\d+)?s, actions \d+(\.\d+)?s\]'
flags: i
weight: 2
---

The answer carries what `demo.py script` printed, as it printed it: each line with its step, its length and what happens on screen. A summary, or a path to the file, is not the script.
