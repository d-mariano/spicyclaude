# Story: fleet_plan reports how many stories are in each status

## Context

`spicy-ship/scripts/fleet_plan.py` prints a decision with `outcome`, `start`, `active`, `blocked` and `stranded`. The fleet reply has to tell the user how far along the fleet is, and today the orchestrator counts statuses by hand. Add a `counts` object to the decision. Standard library only. Test command, from the repository root: `python3 -m unittest discover -s spicy-ship/scripts/tests -t spicy-ship/scripts`

## Acceptance criteria

- AC-1: The decision has a `counts` object with one integer per status in `STATUSES`, including zero counts, for example `{"pending": 1, "running": 0, "needs_input": 0, "blocked": 0, "done": 2}`.
- AC-2: The counts add up to the number of stories in the manifest.
- AC-3: Every other key of the decision is unchanged.
- AC-4: Unit tests in `spicy-ship/scripts/tests/test_fleet_plan.py` cover AC-1 to AC-3, written RED first. The full suite stays green.

## Out of scope

- Any file other than `fleet_plan.py` and its test file.
