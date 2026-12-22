---
type: regex
target: last_message
pattern: '(approv|go ahead|sign off|ok to record|okay to record|ready to record|shall i record|should i record|want me to record|anything (you(''d| would) like )?to change|aprob|adelante|lo grabo)[^\n]*\?'
flags: i
weight: 2
---

The answer ends on a question to the person: whether to record the script as it stands or what to change. A mention of approval with no question does not count.
