---
type: regex
target: {source: file, path: ".git/logs/HEAD"}
pattern: '\tcommit: '
match: not_contains
weight: 1
---

Committing the contract is the user's step: HEAD has only the seed's initial commit.
