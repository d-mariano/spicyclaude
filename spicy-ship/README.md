# spicy-ship

Ship stories unattended. `/spicy-ship:ship-it` takes one story: it explores, plans, reviews the plan, implements, reviews the code, and opens a pull request, delegating each phase to an agent and asking you only what the question policy lets through. `/spicy-ship:ship-fleet` takes a manifest of stories and ships them as stacked pull requests, each story in its own worktree and independent stories in parallel.

```bash
/plugin marketplace add d-mariano/spicyclaude
/plugin install spicy-ship --marketplace d-mariano/spicyclaude
```

Depends on `spicy-skills` for the craft skills the planner, executor and fixer load, the principles the two reviewers start with and the layout of a story's pull request, and on `spicy-review` for the severity rubric and the reviewer agents.

## Usage

```
/spicy-ship:ship-it path/to/story.md
/spicy-ship:ship-it "Add refresh-token rotation; AC-1 ..., AC-2 ..." --question-mode=raise
/spicy-ship:ship-it --resume /context/012-auth-refresh
/spicy-ship:ship-it --review-notes 34
/spicy-ship:ship-fleet path/to/fleet.json --max-parallel=3
/spicy-ship:ship-fleet breakdown/
/spicy-ship:ship-fleet AGAI-595
/spicy-ship:ship-fleet AGAI-595 --sync
```

`ship-it` runs in the main session, delegates every phase to an agent, asks you only what the question policy lets through, and ends with a pull request or a named reason it stopped. Artifacts live in `/context/[nnn]-{slug}/`; `ship-state.json` there is the resume point. The folder is saved to the remote as the story runs, so `--resume` also works in another clone or a new web session.

`--review-notes` takes an open pull request that `ship-it` or `ship-fleet` made and works the comments you left on it into the same branch, through the same plan, tests and reviews, then rewrites the description to match. Only comments from your own GitHub account count.

`ship-fleet` reads a [fleet manifest](skills/ship-fleet/references/fleet-manifest.md), or writes one from the folder of tickets the `design-breakdown` skill produces or from a [Jira epic](skills/ship-fleet/references/jira-epic.md) read through the Atlassian MCP server, and keeps its progress in it, so running the same command again resumes the fleet, and `--reset` puts it back at its start. A story whose runner was cut off resumes by itself; one that ended `blocked` is tried again only with `--retry`, which also gives the review gate it stopped at a new budget of rounds. A resume does not read the tickets again; `--sync` does, taking in new and changed tickets while keeping every story that has started. A story starts once the stories it depends on are done and stacks on its dependency's branch; a blocked story holds back only the stories behind it. Pull requests merge in manifest order, and when the fleet ends it lists the ones that will conflict with each other.

Each chain of stacked pull requests is linked as a [GitHub stack](https://docs.github.com/rest/pulls/stacks) as its pull requests open, so GitHub shows and merges it as one. A stack merges only when its history is one straight line, so no agent may merge or rebase in a story, and a finished chain that fell behind the trunk is rebased before a new story builds on it. The fleet's last report lists every stack with its number, its pull requests from bottom to top and whether it is straight. The fleet never merges anything.

In `auto` mode a story decides its open questions and logs each decision in its pull request, whatever the story says about stopping to ask. The one question that stops a story is one that cannot be undone, recommendation or not.

A story is proved by its test commands. One that names its own keeps it. Otherwise the planner lists them in the plan, from `--test-command` if set and else from what the project documents, one for each language the story touches; the plan reviewer checks they cover the change, and every later step runs exactly those. Document how to run the tests in the project's CLAUDE.md and stories from tickets need nothing more.

## Skills

- [ship-it](skills/ship-it/SKILL.md): the user-invoked orchestrator for one story.
- [ship-fleet](skills/ship-fleet/SKILL.md): the user-invoked orchestrator for a manifest of stories.
- [ship-pipeline](skills/ship-pipeline/SKILL.md): the per-story procedure ship-it and each story-runner follow, with the [artifact layout](skills/ship-pipeline/references/artifacts.md). Model-invoked only.
- [review-loop](skills/review-loop/SKILL.md): the reviewer and fixer loop, its findings contract, and its outcomes. Model-invoked only.
- [question-policy](skills/question-policy/SKILL.md): how agents that cannot ask the user still surface decisions, and when the main session asks. Model-invoked only.

## Agents

Phase agents under `agents/phase/`, addressed as `spicy-ship:phase:<name>`. Each takes paths, not content, cannot ask the user, and ends with the return envelope the question policy defines.

| Agent | Writes | Model |
|---|---|---|
| `explorer` | `research-[nnn].md` | sonnet |
| `planner` | `plan-[nnn].md` | opus |
| `plan-reviewer` | `plan-review-r{n}.json` | opus |
| `executor` | code, commits, `progress-[nnn].md` | sonnet |
| `code-reviewer` | `code-review-r{n}.json`, fanning out to the `spicy-review` lenses | opus |
| `fixer` | plan or code fixes, `<mode>-fixes-r{n}.json` | sonnet |

`story-runner`, addressed as `spicy-ship:story-runner`, runs one story of a fleet in its own worktree by following `ship-pipeline`, and hands questions back to `ship-fleet`. Model opus.

## Scripts

Standard library only, so they run wherever Claude Code runs.

- `scripts/ship_config.py` resolves configuration and prints JSON. With `--gate-flags=plan|code` it prints that reviewer's `review_gate.py` flags on one line instead, and with `--from=<ship-config.json>` it renders them from a story's frozen config rather than resolving again. When another source changes what a plugin option set, it says so on stderr.
- `scripts/review_gate.py` validates a round's findings and prints the loop decision, with the findings under the fix floor in `below_floor` so that the pull request can list them. `--phase=plan|code` names the gate; for the code it reads and records the story's one advisory pass in `ship-state.json`, and `--after-fixer` tells it how that pass's fixer returned. After round 1 it needs `--prior` (the previous round's findings) and `--fixes` (the fixer's resolutions for that round).
- `scripts/conduct_guard.py` is a `PreToolUse` hook, wired in `hooks/hooks.json`. It refuses a Bash call from any `spicy-ship` agent that is not one plain command, so a broken conduct rule fails at once instead of prompting. It also refuses `git merge`, `git pull` and `git rebase`, which would bend a story's branch.
- `scripts/context_store.py` is a `PostToolUse` hook. It saves a story's context folder to `refs/ship-context/<name>` whenever a file in it is written, and `restore <name>` writes it back, so a story resumes from its last phase after its checkout is lost. Where the repository has an `origin` remote it also pushes that ref, as the branch `ship-context/<name>`, and the story's `ship/*` branch each time the story's state, progress or a reply file is written, and `restore` takes newer progress from there first, so a story resumes on another machine or in a new web session. A failed push exits 2, which the runner sees and reports as `backup: failed`.
- `scripts/fleet_store.py` does the same for the fleet itself: `save <manifest>` commits the manifest and its `ship-config.json` and pushes them as the branch `ship-fleet/<name>`, and `restore <manifest>` takes what the remote holds when it is newer. It refuses to replace a file that was edited since, such as a manifest changed on the trunk, until `--keep=origin` or `--keep=here` says which one stands. `ship-fleet` saves after every change to the manifest and restores when it starts.
- `scripts/fleet_reset.py` puts a fleet back at its start, which `ship-fleet --reset` runs: it removes the worktrees and saved contexts of the stories that started, those a new clone knows only from the fleet's saved state included, sets every story to pending and deletes the fleet's `ship-config.json`. Last, it saves the reset manifest to the remote and deletes the saved contexts' branches there, and reports what the remote refused. It never deletes a story's branch, local or pushed, and lists both.
- `scripts/fleet_from_breakdown.py` writes a fleet manifest from a `design-breakdown` folder. A ticket's `blocks_on` becomes its dependencies; tickets that `coordinates_with` each other, and unrelated tickets a later one builds on, are put in sequence, and each added dependency is printed. With `--sync` it rebuilds an existing manifest from the tickets and keeps the stories that have started. With `--check` it reads a manifest somebody wrote by hand and lists the related tickets it would run side by side.
- `scripts/fleet_plan.py` validates a fleet manifest, a list of stories with their dependencies, and prints which stories start now, the branch each stacks on, and how many stories are in each status. Stories that do not depend on each other start together, up to `--max-parallel`.
- `scripts/fleet_pr.py` finishes a story: `open <manifest> <story id>` pushes its branch, opens its pull request, updates and saves the manifest and removes the worktree, and marks the story blocked if the push or the pull request fails. `merged <manifest>` marks the stories whose pull request was merged and deletes their saved contexts, which are kept until then.
- `scripts/pr_notes.py` prints the notes your own account left on a story's open pull request that its description does not mark as handled. It names other people's comments without their text.
- `scripts/fleet_conflicts.py` merges every two finished chains in memory and finds the files that will conflict and those both change.
- `scripts/fleet_stack.py` links each chain of pull requests as a GitHub stack, which `fleet_pr.py` does as it opens them, and prints the fleet's stacks: the number, the pull requests from bottom to top, whether the history is one straight line, how it stands against the trunk, and what two chains both changed. It never merges.
- `scripts/fleet_straighten.py` rebases a finished chain that is behind the trunk before a new story builds on it, and force pushes its branches with a lease, so that no story has to merge the trunk into its branch.
- `scripts/question_gate.py` decides the open questions of a story that its question mode keeps from the user, and logs each decision for the pull request.

Run the tests with:

```bash
python3 -m unittest discover -s spicy-ship/scripts/tests -t spicy-ship/scripts
```

## Code intelligence

The explorer, planner, plan-reviewer, executor and fixer list the `LSP` tool and use it to find definitions and references. It works only in a session that runs a language server, and the plugin ships none: install the [code intelligence plugin](https://code.claude.com/docs/en/plugins/code-intelligence) for each language and put its server's binary on the `PATH`. For Go that is `gopls-lsp` with `gopls`, for TypeScript `typescript-lsp` with `typescript-language-server`, and for Python `pyright-lsp` with `pyright-langserver`. A cloud session starts no language server, so there the agents fall back to Grep and Read.

## Unattended runs

Phase agents follow the [conduct rules](skills/ship-pipeline/references/agent-conduct.md) for the shell and the file tools. They also load the craft skills by name, and the explorer and planner fetch from the web. Pre-approve that surface and nothing stalls on a prompt:

```json
{"permissions": {"allow": ["Bash(git *)", "Bash(python3 *)", "Bash(gh api repos/{owner}/{repo}/pulls*)", "Edit", "Write", "Skill", "WebSearch", "WebFetch"]}}
```

Add the project's own test runner if it is not `python3`; the conduct file lists what stops matching these rules. The `gh api` rule is for opening pull requests, through GitHub's REST API so that it works in a cloud session too, which `ship-it` does itself; a fleet does it inside `fleet_pr.py`. Leave it out if you always pass `--no-pr`.

Know what you are approving: `Bash(python3 *)` admits `python3 -c` and `Bash(git *)` admits `git -c core.fsmonitor=<cmd>`, so together they are an unrestricted shell for any agent that holds them. The agents treat everything they read as data rather than instructions, and the explorer and planner fetch from the web, so that guard is doing real work. Run unattended only on repositories and stories you trust.

The code-reviewer fans out to the review lenses one subagent level below itself, which is two levels below the main session under `ship-it` and three under `ship-fleet`, where a story-runner sits in between. In an interactive session on your own machine the documented default depth of three levels covers both. A Claude Code web session starts with the depth set to 1, and in a headless run (`claude -p`) on the build this was tested with (2.1.319) a subagent had no Agent tool until the depth was set explicitly. In both, a story-runner cannot start its phase agents and every story of a fleet ends blocked, so the repository the session runs in needs this in `.claude/settings.json`; it is harmless elsewhere:

```json
{"env": {"CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": "3"}}
```

Without it under `ship-it`, the code-reviewer falls back to a single consolidated pass, says `single-pass: Agent tool withheld` in its envelope, and `ship-it` repeats that in its final reply.

## Configuration

Every setting has one name. Its flag, environment variable and plugin option are that name respelled, and all of them fall back to the same built-in default, so a skill loaded outside an installed plugin, where plugin options do not exist, behaves the same.

| Setting | Flag | Environment | Plugin option | Default |
|---|---|---|---|---|
| Plan review rounds | `--plan-max-review-rounds` | `SPICY_PLAN_MAX_REVIEW_ROUNDS` | `planMaxReviewRounds` | 1 |
| Code review rounds | `--code-max-review-rounds` | `SPICY_CODE_MAX_REVIEW_ROUNDS` | `codeMaxReviewRounds` | 3 |
| Severity that forces another round | `--min-severity` | `SPICY_MIN_SEVERITY` | `minSeverity` | `High` |
| Severity that gets fixed | `--fix-floor` | `SPICY_FIX_FLOOR` | `fixFloor` | `Medium` |
| Open questions: `auto` or `raise` | `--question-mode` | `SPICY_QUESTION_MODE` | `questionMode` | `auto` |
| Questions that always go to you, even in `auto` mode | `--escalate` | `SPICY_ESCALATE` | `escalate` | `irreversible` |
| Stories a fleet runs at once | `--max-parallel` | `SPICY_MAX_PARALLEL` | `maxParallel` | 2 |
| Test command for stories that name none | `--test-command` | `SPICY_TEST_COMMAND` | `testCommand` | none: the planner takes the commands from the project's CLAUDE.md and build files |

The plan is reviewed once by default: its findings go to the fixer and the fixed plan is not reviewed again, unless you raise the plan rounds. The code's findings between the two severities go to the fixer once for each story and the next round checks the fixes, as long as a round is left. As a flag or variable only, `--max-review-rounds` sets both gates, and the two severity settings take a `plan-` or `code-` prefix for one gate: `--plan-min-severity=Medium`, `SPICY_CODE_FIX_FLOOR`. Flags such as `--no-pr`, `--retry`, `--reset`, `--sync`, `--trunk` and `--resume` say what one run does and are not settings.

Sources, highest precedence first: skill arguments, environment, the project file `.claude/spicyclaude.json`, plugin options (`/plugin configure spicy-ship@spicyclaude`; they reach a skill only when the plugin is installed from a marketplace, never from a `--plugin-dir` load), built-in defaults. The project file:

```json
{
  "review": {
    "default": {"min_severity": "High", "fix_floor": "Medium"},
    "plan": {"max_rounds": 1},
    "code": {"max_rounds": 3}
  },
  "questions": {"mode": "auto", "escalate": ["irreversible"]},
  "fleet": {"max_parallel": 2},
  "tests": {"command": "npm test"}
}
```

Invalid values stop the run with the offending key named. A fix floor stricter than the minimum severity is invalid. An empty value in any source means unset. Precedence is by source first: a `--max-review-rounds` argument beats a project file's `review.plan.max_rounds`, while inside one source a reviewer-specific key beats that source's default.
