# Story: review_gate lists advisory findings

## Context

`spicy-ship/scripts/review_gate.py` prints a decision with `blocking` and `fixable` ids. The PR body's "Advisory findings" section is every fixable finding that is not blocking, which the orchestrator derives by hand. Add an `advisory` list to the decision. Standard library only. Test command, from the repository root: `python3 -m unittest discover -s spicy-ship/scripts/tests -t spicy-ship/scripts`

## Acceptance criteria

- AC-1: The decision has an `advisory` list holding the ids of `fixable` findings that are not in `blocking`, in the order `fixable` lists them.
- AC-2: With the default gate options, a Medium finding is advisory and a High finding is not.
- AC-3: Every other key of the decision is unchanged.
- AC-4: Unit tests in `spicy-ship/scripts/tests/test_review_gate.py` cover AC-1 to AC-3, written RED first. The full suite stays green.

## Out of scope

- Any file other than `review_gate.py` and its test file.
