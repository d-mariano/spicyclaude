# spicy-skills

Craft skills that other plugins load while planning and implementing. Shared leaf dependency; nothing here invokes a subagent or asks a question.

```bash
/plugin marketplace add d-mariano/spicyclaude
/plugin install spicy-skills --marketplace d-mariano/spicyclaude
```

- [engineering-principles](skills/engineering-principles/SKILL.md): principles for code, evidence and tests, rules for documentation and `CLAUDE.md` files, and the commit protocol. Loaded by the planner, the executor and the fixer before anything else. This repository's own `CLAUDE.md` imports it.
- [test-driven-development](skills/test-driven-development/SKILL.md): RED, GREEN, REFACTOR, test doubles, test-case discovery, anti-patterns. Loaded unconditionally during implementation; it self-gates where it does not apply.
- [python-development](skills/python-development/SKILL.md): typing, project structure, tooling with uv, ruff, mypy and pytest.
- [terraform-development](skills/terraform-development/SKILL.md): module development, state, security, testing, troubleshooting.

Plans annotate each parent task with a `**Skills:**` field drawn from these names; executors load them with `Skill(<name>)`.
