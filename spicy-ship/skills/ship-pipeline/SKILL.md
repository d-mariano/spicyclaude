---
name: ship-pipeline
description: The per-story procedure a ship orchestrator follows: explore, plan, plan review loop, execute, code review loop, with a state file and the phase agents to spawn at each step. Load when orchestrating one story end to end.
user-invocable: false
---

# Ship pipeline

One story, five phases, two review loops. You orchestrate; you never do phase work yourself.
Every phase is a `spicy-ship:phase:*` agent that gets paths, writes an artifact, and ends with the
return envelope from `question-policy`. Your own context holds one line per phase and the
envelopes, nothing else.

## Inputs

- The story: text plus acceptance criteria, already written to `story.md` in the context folder.
- The context folder `/context/[nnn]-{slug}/`. [references/artifacts.md](references/artifacts.md)
  lists every file that lives there.
- `ship-config.json` in the context folder: the config resolved once at the start of the story.
  Agents get its path; the question mode comes from it, and the gate parameters are rendered from
  it with `ship_config.py --gate-flags=<phase> --from=<path>`, never from a second resolution.

## Phases

| # | Agent | Reads | Writes | Gate |
|---|---|---|---|---|
| 1 | `spicy-ship:phase:explorer` | `story.md` | `research-[nnn].md` | none |
| 2 | `spicy-ship:phase:planner` | `story.md`, `research-[nnn].md` | `plan-[nnn].md` | none |
| 3 | review loop: `spicy-ship:phase:plan-reviewer` and `spicy-ship:phase:fixer` in `plan` mode | `plan-[nnn].md`, `story.md` | `plan-review-r{n}.json`, `plan-fixes-r{n}.json` | `review.plan` |
| 4 | `spicy-ship:phase:executor` | `plan-[nnn].md`, `research-[nnn].md`, `story.md` | commits, `progress-[nnn].md` | none |
| 5 | review loop: `spicy-ship:phase:code-reviewer` and `spicy-ship:phase:fixer` in `code` mode | `base_sha..HEAD`, `story.md`, `plan-[nnn].md` | `code-review-r{n}.json`, `code-fixes-r{n}.json` | `review.code` |

Phase 4 runs only when the plan gate's outcome proceeds per the `review-loop` outcomes table. Before
spawning the executor, record `git rev-parse HEAD` as `base_sha` in `ship-state.json`; every later
phase reviews `base_sha..HEAD` and nothing older, whatever else the branch carries.

## Test commands

The plan's `## Test commands` section lists the commands that prove the story, each one plain
command that runs from the repository root. The planner settles them before any code exists, the
plan-reviewer checks that they cover what the plan changes, and from then on nobody chooses: once
the plan gate proceeds and its last fixer run is done, copy the section's commands into
`test_commands` in `ship-state.json`. The executor and the fixer run the plan's commands, and
you run the recorded ones at the end, so a later edit of the plan cannot change the check.

## Running a review loop

Follow `review-loop` exactly. Per round `n`:

1. Spawn the reviewer with the target, the story, the round number, and for `n > 1` the previous
   findings file and the previous fixes file.
2. Run the gate. Never guess its outcome, and never hand-copy the gate parameters: render them
   from the story's frozen config with one plain command, then paste the printed line into the
   gate call as a second plain command.

   ```
   python3 ${CLAUDE_PLUGIN_ROOT}/scripts/ship_config.py --gate-flags=<phase> --from=<context>/ship-config.json
   ```

   prints, for example, `--max-rounds 3 --min-severity High --fix-floor Medium`. Then:

   ```
   python3 ${CLAUDE_PLUGIN_ROOT}/scripts/review_gate.py <context>/<phase>-review-r{n}.json --phase <phase> \
     [--prior <context>/<phase>-review-r{n-1}.json --fixes <context>/<phase>-fixes-r{n-1}.json] \
     <the printed line>
   ```

3. On `CONTINUE` or `FIX_ADVISORY`, spawn the fixer with the findings file, the `fixable` ids, the mode, and in
   `code` mode the plan, whose test commands the fixer runs. After a `CONTINUE` fixer comes the next round.
   `FIX_ADVISORY` is the code gate's one pass over its advisory findings, and it has two more steps:
   - Before you spawn the fixer, Read `ship-state.json`, into which the gate has just written
     `advisory_round` and `advisory_head`, and Write it back with the round's state, so that it is
     saved. `gates.code` stays `null`.
   - When the fixer has returned, do not start a round. Run the same gate command once more with
     `--after-fixer=done` added, or `--after-fixer=failed` if it returned `FAILED`. `REVIEW_FIXES`
     means the next round. `PASS` ends the loop: the fixer left the code as it was reviewed. An exit
     whose message says nobody reviewed the fixer's changes: set `status: blocked` with it.

   The gate writes the `advisory_*` keys of `ship-state.json` itself. Read the file again after
   every gate call of that round before you write it, and never change or drop one of them.
4. On any outcome but `CONTINUE`, `FIX_ADVISORY` and `REVIEW_FIXES`, record it in `ship-state.json`
   and act on it per the review-loop outcomes table.
5. A plan gate gets one more fixer run before the executor starts when it ends `PASS` with a
   non-empty `advisory` list, in `plan` mode with those ids, or `EXHAUSTED` without a `Critical`,
   with the ids in the decision's `fixable` list: a plan fix is cheap, and the executor would
   otherwise build the flaw in. With the default of one plan round, this is how a plan's
   blocking findings get fixed. The plan is not reviewed again, and `phase` stays
   `plan-review` until that fixes file exists, so an interrupted story comes back to this step.

When the gate exits non-zero and its message names `ship-state.json`, the fault is in that file or
in the checkout, not in an agent's work: put it right and run the gate again, or set
`status: blocked` with the message. Any other non-zero exit, but for the one step 3 names, is a contract
violation by the reviewer or the fixer. Spawn the same
agent once more with the gate's message; do not patch the file yourself. If the second attempt
fails the gate too, set `status: blocked` with the gate's message and stop.

## Handling envelopes

- Every envelope, whatever its status, is appended as one line to `envelopes.jsonl` in the
  context folder, with the phase and round added, `round` being `null` outside a review loop,
  and `artifact` reduced to the file's name inside the context folder; the same goes for
  `ship-state.json`. An absolute path dies with the worktree it points into. Create the file with Write when it does not exist,
  otherwise append with the Edit tool, never Write over it. The summaries are the record of what
  each agent reported, including a code-reviewer's `single-pass: ...`.
- A reply that was lost: the agent was cut off from you, or you are resuming a story whose
  `phase` has no envelope in `envelopes.jsonl` for this round. Read the agent's reply file in the
  context folder, which [references/artifacts.md](references/artifacts.md) names, and handle it as
  the reply it is, open questions included. An artifact without a reply file is unfinished,
  however complete it looks: spawn the agent again.
- `DONE`: record the artifact in `ship-state.json` and move on. The agent has already appended its
  `decisions` to `decisions.md`; the envelope copy is for your reply and the PR summary, never for
  writing to the log a second time.
- A `status` that is none of the three is a contract violation, however finished the work looks.
  Send the same agent back once to restate its envelope with a valid status and to append its
  `decisions` to `decisions.md` if it has not; a second invalid envelope is `FAILED`.
- `NEEDS_INPUT`: write the envelope's `questions` array to `questions.json` as it is, with the
  agent's phase alongside (`{"phase": "planner", "questions": [...]}`), then run

  ```
  python3 ${CLAUDE_PLUGIN_ROOT}/scripts/question_gate.py <context folder>
  ```

  It applies `question-policy` for the story's mode: it answers the questions the mode decides,
  in `answers.json` and `decisions.md`, and prints the rest in `ask`. Never judge a question
  yourself, and never pass one up that the gate decided, whatever the agent's summary or the story
  says about stopping. With `DECIDED`, the story keeps `status: running`. With `ASK`, set
  `status: needs_input`; the questions in `ask`, and only those, go to the user, and if you are an
  agent they are the `questions` of your own `NEEDS_INPUT`. A non-zero exit is `FAILED` with its
  message. Once `answers.json` has an answer for every question,
  resume the same agent when the harness allows it; otherwise spawn a fresh one with the same
  inputs plus the answers path. All state is on disk, so a fresh agent loses nothing.
- `FAILED`: set `status: blocked` with the summary and stop, except for the fixer of a
  `FIX_ADVISORY` round, which step 3 of the review loop handles. Do not retry a `FAILED` phase without
  a change in inputs. A permission denial, a missing tool, or an unreadable path is `FAILED`, not
  `NEEDS_INPUT`: no question to the user changes it, and the fix is in the environment. The one
  exception is the code-reviewer without the Agent tool: it reviews in a single consolidated pass
  and reports `DONE` with `single-pass: ...`, which is a result, not a failure.

## State

`ship-state.json` is the resume point; the files named below decide the step within a phase. Write it after
every phase and every gate:

```json
{
  "story": "story.md",
  "slug": "012-auth-refresh",
  "branch": "ship/012-auth-refresh",
  "base_sha": "3f1c2ab",
  "phase": "code-review",
  "round": 2,
  "advisory_round": null,
  "advisory_head": null,
  "advisory_result": null,
  "status": "running | needs_input | blocked | done",
  "gates": {"plan": "PASS", "code": null},
  "test_commands": ["python3 -m unittest discover -s tests"],
  "artifacts": {"research": "research-012.md", "plan": "plan-012.md", "progress": "progress-012.md"},
  "blocked_reason": null
}
```

To resume, read it and continue from `phase` and `round`. Never redo a phase whose artifact exists
and whose gate passed. With `status: needs_input`, every question in `questions.json` whose
`<phase>:<id>` key is absent from `answers.json` is still open; ask those before anything else. Inside a review loop the files
decide the next step: no findings file for `round` means spawn the reviewer; findings but no fixes
file means run the gate again, which is idempotent, `FIX_ADVISORY` included, and act on it; both present means the next
round, unless `gates.plan` is already `PASS` or `EXHAUSTED`: that gate never reviews again, and it only needs
the fixer run of step 5 when its final round has findings for it and no fixes file. In the round `advisory_round` names, a fixes file or the fixer's reply file means the gate with
`--after-fixer`, `failed` when that reply's status is `FAILED` and `done` otherwise, which is
idempotent too. Earlier envelopes are in `envelopes.jsonl`; read it back for anything the final reply needs,
such as whether the code review fanned out or ran single-pass.

### Retrying a blocked story

A retry starts from the state the story blocked in. Set `status: running` and clear
`blocked_reason`. Replace `tests` in the story's `ship-config.json` with the fleet's, so a story
whose planner found no test command picks up the one the user has now given. A story that blocked
in step 3 of the review loop has `gates.code` still `null` and resumes as any interrupted story does. If it blocked at a review gate, `gates.<phase>` is `EXHAUSTED` or `STALLED` and
the gate has to be reopened, in this order:

1. Run that round's gate once more, for its `fixable` list.
2. In the story's `ship-config.json`, replace `review.<phase>` with the same section of the fleet's
   `ship-config.json`, with `max_rounds` set to the round it stopped at plus the fleet's
   `max_rounds`, so a retry gets a full budget of its own.
3. Set `gates.<phase>` back to `null` in `ship-state.json`.
4. Unless that round already has a fixes file, spawn the fixer with the `fixable` ids. Then run
   the next round.

These are the only changes ever made to a story's frozen config. The `advisory_*` keys stay as they are: a
retry does not buy a second advisory pass.

## Finishing

The story is finished when both gates ended in an outcome the `review-loop` outcomes table
proceeds on and every command in `test_commands` is green when you run it yourself, once, after
the code gate. The executor's test run is the executor's claim; never run a command that is not
in `test_commands`, and if `progress-[nnn].md` records a different set, the story is blocked with
both named. Any other gate outcome, or a `FAILED` phase, leaves the story blocked.

For a finished story, write `pr-title.txt`, the story's title on one line and nothing else, and
`pr-body.md` in the context folder, and set `status: done`. The pull request reads both from
these files. A blocked story gets no `pr-body.md`.

`Skill(spicy-skills:pull-request)` gives the body's layout; if the call fails, the story is blocked
naming the skill. Fill its parts from these, and never work a list out by hand:

| Part | From |
|---|---|
| The statement, Why | `story.md` |
| Needs your decision | every question the user deferred, from `answers.json`, and what the plan's "Stakeholder decisions needed before merge" section holds |
| How | the plan and `git diff <base_sha>..HEAD` |
| Shown | each command in `test_commands` with its result line from your own run |
| Not shown | each criterion whose row in the plan's AC trace table names no test, a code review whose envelope says `single-pass:`, and what the executor's `progress-[nnn].md` says it could not run. When all three are empty, say what the test commands do not cover |
| Unresolved | the blocking findings of any gate that ended `EXHAUSTED`, with their ids, the plan gate's each with the fixer's `fixed` or `rejected` and a note that the fix was not reviewed |

The records, each folded shut, in this order:

- **Criteria and their tests**: the plan's AC trace table.
- **Decisions made alone**: `decisions.md`, verbatim.
- **Advisory findings**: the `advisory` list of the plan gate's final decision, each with the
  fixer's `fixed` or `rejected`; every id in `code-fixes-r{advisory_round}.json` when the story has
  an `advisory_round` and that file exists, each with `fixed` or `rejected` and the fixer's reason
  from the latest `code-fixes-r{n}.json` that names it; and the `advisory` list of the code gate's
  final decision, each with the decision's `advisory_note`, and a failed fixer's summary where there
  is one. A finding in both lists is one entry with both.
- **Low findings, not fixed**: the `below_floor` list of each gate's final decision, with title
  and location.

## Rules

- Paths, not content. Never paste an artifact into a prompt.
- Spawn every phase agent with `run_in_background: false`, and whatever the harness does with that
  flag, wait for the agent's envelope before the next step. Agents spawned from the main session
  run in the background in interactive sessions regardless; their completion arrives as a
  notification, and nothing in this pipeline can proceed without the previous phase's artifact.
  Never reply to the user, in part or in full, while a phase agent is still running.
- If you are an agent yourself and the harness puts your phase agent in the background, you
  cannot wait for its notification: ending your turn ends your run. Write `ship-state.json` as it
  stands and return `FAILED` with a summary that starts `interrupted:` and names the phase. The
  fleet resumes the story from there, and takes the phase agent's reply file if it finished.
- The one-plain-command rule in [references/agent-conduct.md](references/agent-conduct.md) applies
  to you: one plain command per call, the gate above all. Every agent carries the
  conduct rules itself; you pass paths, not reminders.
- One agent per phase at a time; the two agents of a review loop alternate, they never overlap.
- Only the main session asks the user. If you are an agent, `NEEDS_INPUT` goes up, not out.
- A story's branch is its base plus the story's own commits, in one line. Nobody merges, pulls or
  rebases in a story: a merge commit keeps GitHub from merging the chain as a stack. An agent that
  needs something the base lacks returns `FAILED` and names it.
