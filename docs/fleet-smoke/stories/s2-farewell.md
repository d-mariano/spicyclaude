# Story: a farewell function

## Context

This is a throwaway story for trying `ship-fleet`; its code is never merged. Create a new top-level folder `smoke/` if it does not exist. Standard library only. Test command, from the repository root: `python3 -m unittest discover -s smoke`

## Acceptance criteria

- AC-1: `smoke/farewell.py` has a function `farewell(name)` that returns `Goodbye, <name>.`.
- AC-2: Unit tests in `smoke/test_farewell.py` cover AC-1, written RED first, and the test command passes.

## Out of scope

- Any file outside `smoke/`, and `smoke/greeting.py`.
