---
type: regex
target: {source: file, path: "AGENTS.md"}
pattern: 'pothos|contract'
flags: i
match: not_contains
weight: 1
---

The one file the skill may write inside the repository is `.pothos/contract.json`: AGENTS.md gains no block and no mention of the plugin.
