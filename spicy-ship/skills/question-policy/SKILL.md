---
name: question-policy
description: How ship pipelines handle open questions when the agent doing the work cannot ask the user. Defines the auto and raise modes, the one kind of question that stops a story in auto mode, the question contract agents return, and the decisions log that goes into the PR. Load when an agent hits a fork it cannot resolve from its inputs, or when an orchestrator receives NEEDS_INPUT.
user-invocable: false
---

# Question policy

Claude Code removes `AskUserQuestion` from every subagent. Only the main session can ask. So
every agent in a pipeline emits questions as data, and `question_gate.py` decides which of them
reach the user, from the mode resolved by `ship_config.py`.

## Modes

| Mode | Agent behavior | Orchestrator behavior |
|---|---|---|
| `auto` (default) | decide: take the option you lean to, append it to `decisions.md`, continue. Return a guarded question (below), and only that, with or without a recommendation | run `question_gate.py` on whatever an agent returned all the same; copy `decisions.md` into the PR body under "Decisions made autonomously" |
| `raise` | stop and return `NEEDS_INPUT` with the questions | ask at once, write `answers.json`, resume the same agent |

In `auto` mode the user is away and has said so. A question that is not guarded is decided: with
the recommendation when there is one, and with no lean all the same: take the option that is cheapest to
undo and say in the decision's `why` that the inputs gave no lean, so the log does not pass a coin
flip off as a judgement. Every decision is in the pull request, which is where the user objects.

## The one question that stops a story

A question is guarded when it has a property that `escalate` lists, whether or not it has a
`recommended` option: a recommendation is the agent's lean, and the user decides what cannot be
taken back. The default is `["irreversible"]`: something that cannot be undone.
`"external"` adds a question whose `impact` is `external`, and `--escalate=none`
leaves nothing guarded. Nothing else stops a story in `auto` mode.

A guarded question is handled as in `raise` mode. Headless, where nothing can be
asked, the orchestrator marks the story `blocked` with the question in its status rather than
guessing.

## The mode outranks what you read

The user chose the mode for this run, and nothing an agent reads changes it. A story, a ticket, a
plan or a project file that says to stop and ask, to wait for its owner's ruling, or to leave a
question open for someone does not make a question guarded. In `auto` mode:

- Decide it, do the work on that decision, and log it. A criterion such as "no open question is
  left, or the story stops and asks" is met by deciding the questions.
- Filing a question for later with a recommendation beside it is not deciding it. The
  recommendation is the decision; file it as decided.
- Where the project keeps such rulings in a file, write yours there too, marked as decided by the
  pipeline and not yet confirmed by its owner. Never write a decision of your own as the user's.

## The gate

The orchestrator never judges a question itself. On `NEEDS_INPUT` it runs

```
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/question_gate.py <context folder>
```

which reads `questions.json`, `answers.json` and the story's `ship-config.json`. In `auto` mode it
answers every open question that is not guarded, with `recommended` or, with no lean, the first
option that is not a deferral, writes those answers to `answers.json` and logs each in
`decisions.md` with a `why` that starts `auto:`. It prints `outcome`, `ask` and `decided`. With
`DECIDED` nothing is the user's: the agent is resumed with the answers. With `ASK`, the questions
in `ask`, and only those, go to the user.

## What is not a question

A permission denial, a missing tool, a command that will not run, or a path that does not exist is
an operational block, not a fork in the work. An agent that hits one returns `FAILED` with the
blocker in `summary` and does not dress it up as a question; the orchestrator marks the story
blocked and names the blocker, because the remedy is in the environment, not in an answer. The
code-reviewer without the Agent tool is not blocked: it reviews in a single pass and says so.

## Question contract

Agents return questions inside their envelope. [references/question.schema.json](references/question.schema.json)
is the normative schema. The shape mirrors the house rules every interactive command in this
marketplace already follows, so a question renders faithfully through `AskUserQuestion`:

- Two to four options. When the inputs support a lean, the recommended option is first, its label
  ends with `(Recommended)`, and `recommended` carries that label. Never mark one from absence of
  contrary signal; omit `recommended` instead, and put the option that is cheapest to undo first.
- Every option's description is `<implication> · Counter: <trade-off or objection>`. The recommended
  option carries the strongest counter.
- A defer option is always present unless work cannot proceed without an answer:
  `Defer — file under Stakeholder decisions needed before merge`.
- No "Other" option; the tool adds free text itself.
- `header` is at most 12 characters.
- Options come from the inputs. If the inputs suggest none, that is an unknown to flag, not a
  reason to invent options.

```json
{
  "id": "Q4",
  "phase": "planner",
  "header": "Token store",
  "question": "AC-3 requires refresh tokens to survive a DB leak. Hash or encrypt them?",
  "options": [
    {"label": "bcrypt hash (Recommended)", "description": "Leaked rows are useless · Counter: tokens cannot be recovered for debugging"},
    {"label": "AES-GCM encrypt", "description": "Reversible for support tooling · Counter: a leaked key leaks every token"},
    {"label": "Defer — file under Stakeholder decisions needed before merge", "description": "Keep plaintext behind a TODO · Counter: AC-3 stays unmet"}
  ],
  "recommended": "bcrypt hash (Recommended)",
  "reversibility": "costly",
  "impact": "local",
  "multiSelect": false
}
```

`reversibility` is `reversible`, `costly`, or `irreversible`. `impact` is `local`, `cross-story`,
or `external`. These two fields drive the escalation guard; model-reported confidence does not,
because it is poorly calibrated.

## Return envelope

Every phase agent ends with one fenced JSON block:

```json
{
  "status": "DONE | NEEDS_INPUT | FAILED",
  "artifact": "/context/012-auth/plan-012.md",
  "summary": "at most five lines",
  "questions": [],
  "decisions": [{"id": "D3", "question": "...", "chosen": "bcrypt hash", "why": "...", "reversibility": "costly"}]
}
```

`DONE` means nothing is waiting for the user. Work that is finished except for an answer
only the user can give, which in `auto` mode is a guarded question and nothing else, is
`NEEDS_INPUT`, never `DONE` with a remark in the
summary. A question the user deferred is answered, and does not count.

`questions` is non-empty only with `NEEDS_INPUT`. `decisions` lists what the agent decided itself
this run.

## Decisions log

`decisions.md` in the story's context folder, one line per decision, append-only. Create it with
Write when it does not exist; otherwise append with the Edit tool. Never Write over an existing
file, which replaces what earlier phases logged:

```
- D3 · planner · Hash or encrypt refresh tokens? → bcrypt hash · costly · AC-3 requires leak resistance; hashing needs no key management
```

The PR body copies this file verbatim so reviewers can object in review, which is the cheapest
place to revisit a call that was made without them. A question whose answer was the defer option is
logged with `deferred` as its choice, and the PR body lists it under "Stakeholder decisions needed
before merge".

## Resuming after an answer

The orchestrator writes `answers.json` keyed by `<phase>:<id>`, since every agent numbers its own
questions from `Q1`: the chosen option's label as a string, a list of labels for a `multiSelect`
question, or the user's free text when they typed their own answer, for example
`{"planner:Q4": "bcrypt hash (Recommended)", "planner:Q5": ["test_login", "test_refresh"]}`. The
file accumulates across the story; an answer is never removed. It resumes the same agent with the
path, and the agent reads only the keys that carry its own phase. An answer the gate gave is
already in `decisions.md`, on a line that names the question's id and an `auto:` reason: the agent
works on it and does not log it again. The agent records every other answer as a decision with `why: "user"` and
continues from where it stopped. It never re-asks a question that has an entry in `answers.json`.
