# Story: the greeting handles a blank name

## Context

This is a throwaway story for trying `ship-fleet`; its code is never merged. Story S1 of this fleet adds `smoke/greeting.py` with `greeting(name)`. Test command, from the repository root: `python3 -m unittest discover -s smoke`

## Acceptance criteria

- AC-1: `greeting("")` and `greeting("   ")` return `Hello, stranger!`.
- AC-2: Every other name greets as before.
- AC-3: Unit tests in `smoke/test_greeting.py` cover AC-1 and AC-2, written RED first, and the test command passes.

## Out of scope

- Any file other than `smoke/greeting.py` and `smoke/test_greeting.py`.
