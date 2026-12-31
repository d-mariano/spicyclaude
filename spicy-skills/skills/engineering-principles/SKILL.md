---
name: engineering-principles
description: >
  The engineering principles the spicy plugins work by: keep it small, remove
  what a change makes unneeded, fail loud, docs that say what is true now,
  conventional commits. Load before planning, writing, fixing or reviewing
  code or docs in any repository. A repository's own CLAUDE.md wins where it
  differs.
---

# Engineering principles

A repository's own `CLAUDE.md` wins wherever it differs from this.

## Principles

- Keep it small. Build for a small team that changes its mind often, not for an enterprise. Add a piece when something needs it, not before.
- Remove what a change makes unneeded, in the same change. Every pull request gives its lines added, its lines deleted, and what it made unneeded.
- Fail fast and loud. An error is never swallowed. Where a step is skipped on purpose, its docblock says so.
- No backwards compatibility unless someone asked for it by name.
- A public function or type has a docblock. A comment gives a reason, never what the code does.
- Do not silence a lint or type rule to get past it. Fix the code, or change the rule for everyone and say why.
- For finding a definition or a reference, use the language server where the session has one. Search text for everything else.

## Documentation

- A README is a map. It links to deeper docs and holds no guide of its own.
- A doc says what is true now. What used to be and what was reversed are not in it: they belong in the commit and the pull request.
- A plan lives in a file that is plainly a plan, never mixed into a doc of what exists.
- The same goes for comments: none says what the code used to do.
- Do not restate what readable code says. Write down what is not obvious: an invariant, a trap, a limit chosen on purpose.

### CLAUDE.md files

- An index and a few conventions. Not a guide, and not a list of files.
- It covers only the top level of the folder it is in. A subfolder gets its own if it needs one.
- It holds no fact that an ordinary edit makes false, such as a count or a list of every file.

## Commits

Conventional commits: `feat:`, `fix:`, `refactor:`, `docs:`, `test:`, `chore:`. One line that says what changed, then one line for each part.

```bash
git commit -m "feat: {what changed}" \
  -m "- {part 1}" \
  -m "- {part 2}"
```
