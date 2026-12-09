# Story: the ship-fleet reply reports the plan's counts

## Context

Story S1 of this fleet adds a `counts` object to `fleet_plan.py`'s decision, one integer per status. The Reply step of `spicy-ship/skills/ship-fleet/SKILL.md` should use it instead of having the orchestrator count stories. Test command, from the repository root: `python3 -m unittest discover -s spicy-ship/scripts/tests -t spicy-ship/scripts`

## Acceptance criteria

- AC-1: The Reply step of `spicy-ship/skills/ship-fleet/SKILL.md` starts with one line of the plan's `counts`, taken from the last plan run and not counted by hand.
- AC-2: The `fleet_plan.py` bullet in `spicy-ship/README.md` says the decision includes per-status counts.
- AC-3: `claude plugin validate --strict ./spicy-ship` passes and the full suite stays green.

## Out of scope

- Any code change.
