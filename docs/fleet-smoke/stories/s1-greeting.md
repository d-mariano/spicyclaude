# Story: a greeting function

## Context

This is a throwaway story for trying `ship-fleet`; its code is never merged. Create a new top-level folder `smoke/`. Standard library only. Test command, from the repository root: `python3 -m unittest discover -s smoke`

## Acceptance criteria

- AC-1: `smoke/greeting.py` has a function `greeting(name)` that returns `Hello, <name>!`.
- AC-2: Unit tests in `smoke/test_greeting.py` cover AC-1, written RED first, and the test command passes.

## Out of scope

- Any file outside `smoke/`.
