---
name: plant
description: Connect a repository to Pothos by writing its agent contract, which tells the other skills how the repo is verified, run, documented and shipped. The contract is private by default, outside the repository, so the repo and its team see no change; it goes into the repository only when asked. Use it the first time Pothos works in a repo, when the session context says the repository has no contract and the task needs one, when asked to onboard, connect or set up a repository for Pothos, or with "audit" to check an existing contract for drift.
argument-hint: "[audit]"
---

# plant

Plant Pothos in a repository: write or audit the repository's agent contract, the only place where Pothos learns project specifics. Every other skill reads the contract; none of them hardcode a command, path or tracker.

The contract is private by default. It lives under `~/.config/pothos/contracts/`, keyed by the repository's origin remote, so every clone and worktree of the repo shares it. `shared/contract.py` decides the location; never write the file yourself.

**Output:** a saved contract that passes strict validation, and a readiness report listing what still blocks autonomous work. The repository is left exactly as it was, unless the user asked for a committed contract.

## Rules

- Never create, edit or delete a file inside the repository. Not AGENTS.md, not CLAUDE.md, not `.agents/`. `git status` must be unchanged when you finish. The one exception is `.pothos/contract.json`, and only under **A committed contract**.
- Never invent a command. Every command in the contract must come from the draft or the detection report: a declared script, or scripts chained with `&&`. If a role has no candidate, leave the field out and report it as a gap.
- Ask only what `open` leaves as a real choice, such as two icon packages or no obvious verify command. When nobody can answer, apply the rules in `references/mapping.md`, and list each assumption in the report.

If the user says the repository follows its own workflow, skip the steps: save `{"version": 1, "workflow": "repo"}` with `contract.py write` and say that Pothos will stand aside in this repo.

## Steps

1. **Draft.** Run the draft script from the repository root and read its JSON:
   ```bash
   python3 "${CLAUDE_SKILL_DIR}/scripts/draft.py" .
   ```
   `contract` holds every field the repository settles by itself, `assumptions` the choices the script made, `open` what it could not settle, `gaps` the start of the readiness report. If `existing_contract` is set, or the argument is `audit`, follow **Audit mode** instead, which reads the whole detection report (`scripts/detect.py`).
2. **Read context.** Skim AGENTS.md or CLAUDE.md, any `docs/agents/*.md` files, and the CI files. They settle what no script can, such as "we do not use Jira", and they win over the draft.
3. **Settle the rest.** Go through `open`. Each entry has the question, a proposal when there is one, and the section of the mapping with its rule: `draft.py --rules tracker ui` prints those sections alone. Then add the fields only a reader can find, when this repository has something for them: `run.login`, `review`, `build`, and the `ui.screens`, `ui.locales` and `run.capture` of an app with screens. `deps`, `demo`, `pr.evidence`, `pr.auto_merge` and `pr.risk` only when the user asks for what they enable. `${CLAUDE_PLUGIN_ROOT}/templates/contract.json` has the shape of every field.
4. **Confirm.** Show the draft and its assumptions in one message, and ask about the open choices only. Always ask which screenshots each app supports (`run.screenshots`, and per app in a monorepo): evidence relies on it to avoid trying what cannot work. In a repository with UI, show the `ui` section too. Skip this step when the user asked for no questions or nobody is available.
5. **Save.** Pipe the draft to the contract script, which validates it strictly and saves it only if it is valid:
   ```bash
   python3 "${CLAUDE_PLUGIN_ROOT}/shared/contract.py" write <<'JSON'
   { ...the draft... }
   JSON
   ```
   Fix and re-run until it prints `ok: saved`.
6. **Smoke-run.** Run `verify.fast`, or `verify.full` when there is no fast command, once. Record whether it passed, failed on code, or could not start because of the environment, such as a missing tool or credentials. Do not try to fix a failure.
7. **Report.** Print the readiness report from `references/report.md`, starting from the draft's `assumptions` and `gaps`; drop a gap you closed on the way.

## A committed contract

Only when the user asks for the contract to live in the repository, so that a checkout without the private file reads it (a cloud session, another person's clone):

- Save with `contract.py write --in-repo`, which writes `.pothos/contract.json`. Committing it is the user's step.
- Every command in it must run on any machine: no absolute path, and no port, database or credential that exists only on this one. Read a value that differs per machine from the environment.
- A private contract wins over a committed one. When both exist, say so and ask which to keep; `git rm` or deleting the private file is the user's step.
- Its `pr` section decides merges only as the remote's default branch has it. Until the file lands there, and on a branch that changes that section, `tend`'s merge gate leaves the merge to a person.

## Audit mode

1. Run `python3 "${CLAUDE_PLUGIN_ROOT}/shared/contract.py" validate --strict` and the detection script. The contract in use is the detection report's `existing_contract`: the committed one when it ends in `.pothos/contract.json`. To audit a committed contract that a private one replaces here, add `--in-repo` to both.
2. Compare them. Every entry of the report's `contract_drift` is drift, and its `proposed` value is the fix: a `verify.fast` that is not the root `check:fast` script, or is missing while that script exists, and a `ui.screens` or `ui.locales` pattern that matches no file, where `proposed` is null and the fix comes from the report's candidates. Drift also means a command that names a script that no longer exists, a path that no longer exists (including `ui` folders, token files, screens and copy, and the doc of a capture command), a UI the contract has no `ui` section for, CI that now runs scripts `verify.full` does not, or a new e2e tool, mutation tool or docs folder the contract ignores.
3. Report each drift with a proposed fix. Apply the fixes with `contract.py write` only after the user confirms, adding `--in-repo` when the contract you audited is the committed one: without it the fix lands in a new private file that replaces the committed one on this machine only. Without a user, change nothing and report.
4. End with the readiness report.

## Next step

Tell the user which gap to close first. The verification gaps come before everything else, because no other skill can prove its work without them.
