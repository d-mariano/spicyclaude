#!/usr/bin/env python3
"""Resolve spicy-ship configuration and print it as JSON.

--gate-flags=plan|code prints that reviewer's review_gate.py flags on one line instead.

Precedence, highest first: CLI flags, SPICY_* environment variables, the
project file .claude/spicyclaude.json at the project root, plugin userConfig
values passed as --plugin-config KEY=VALUE, built-in defaults. An empty value
in any source means unset. Invalid input exits non-zero. When a higher source changes what a
plugin option set, a line on stderr names both.

Every setting has one name, such as code-max-review-rounds, and its flag
(--code-max-review-rounds), environment variable (SPICY_CODE_MAX_REVIEW_ROUNDS)
and plugin option (codeMaxReviewRounds) are that name respelled. The plan and
code gates have their own round limits. As a flag or variable only,
max-review-rounds sets both, and min-severity and fix-floor take a plan- or
code- prefix for one gate.
"""

import copy
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from conduct_guard import violation  # noqa: E402
from severities import SEVERITIES, at_least  # noqa: E402

MODES = ("auto", "raise")
ESCALATIONS = ("irreversible", "external")
REVIEWERS = ("plan", "code")
REVIEW_KEYS = ("max_rounds", "min_severity", "fix_floor")
PROJECT_FILE = Path(".claude", "spicyclaude.json")
GATE_FLAGS = "--gate-flags"
FROM = "--from"
PLUGIN_SOURCE = "the plugin options"

DEFAULTS = {
    "review": {
        "default": {"min_severity": "High", "fix_floor": "Medium"},
        "plan": {"max_rounds": 1},
        "code": {"max_rounds": 3},
    },
    "questions": {"mode": "auto", "escalate": ["irreversible"]},
    "fleet": {"max_parallel": 2},
    "tests": {"command": ""},
}

SETTINGS = {
    "plan-max-review-rounds": ("review", "plan", "max_rounds"),
    "code-max-review-rounds": ("review", "code", "max_rounds"),
    "min-severity": ("review", "default", "min_severity"),
    "fix-floor": ("review", "default", "fix_floor"),
    "question-mode": ("questions", "mode"),
    "escalate": ("questions", "escalate"),
    "max-parallel": ("fleet", "max_parallel"),
    "test-command": ("tests", "command"),
}
OVERRIDES = {
    "max-review-rounds": ("review", "default", "max_rounds"),
    **{
        f"{reviewer}-{name}": ("review", reviewer, name.replace("-", "_"))
        for reviewer in REVIEWERS
        for name in ("min-severity", "fix-floor")
    },
}


def option_name(setting):
    """Return a setting's plugin option name: code-max-review-rounds is codeMaxReviewRounds."""
    head, *rest = setting.split("-")
    return head + "".join(word.capitalize() for word in rest)


ARG_PATHS = {f"--{name}": path for name, path in (SETTINGS | OVERRIDES).items()}
ENV_PATHS = {
    "SPICY_" + name.upper().replace("-", "_"): path for name, path in (SETTINGS | OVERRIDES).items()
}
PLUGIN_CONFIG_PATHS = {option_name(name): path for name, path in SETTINGS.items()}


class ConfigError(Exception):
    """Raised for any unknown key or invalid value. Never swallowed."""


def resolve(argv, env, project_path=None):
    """Merge every config source in precedence order and return the resolved config."""
    return _finalize(list(_sources(argv, env, project_path).values()))


def overridden(argv, env, project_path=None):
    """Return one line for each plugin option whose value a higher source changed, naming that source."""
    sources = _sources(argv, env, project_path)
    names = list(sources)
    options = sources[PLUGIN_SOURCE]
    before = _finalize([DEFAULTS, options])
    after = _finalize(list(sources.values()))
    lines = []
    for option, path in PLUGIN_CONFIG_PATHS.items():
        if _get(options, path) is None:
            continue
        targets = [("review", reviewer, path[-1]) for reviewer in REVIEWERS] if path[1] == "default" else [path]
        for target in targets:
            old, new = _get(before, target), _get(after, target)
            if old == new:
                continue
            paths = (target, ("review", "default", target[-1])) if target[0] == "review" else (target,)
            winner = [name for name in names if any(_get(sources[name], each) is not None for each in paths)][-1]
            lines.append(f"{'.'.join(target)} is {_shown(new)} from {winner}, not {_shown(old)} from the plugin option {option}")
    return lines


def _sources(argv, env, project_path):
    """Return each source's settings by name, lowest precedence first."""
    flags, plugin_pairs = _split_argv(argv)
    path = project_path if project_path is not None else project_file(env)
    return {
        "the defaults": DEFAULTS,
        PLUGIN_SOURCE: _from_pairs(plugin_pairs, PLUGIN_CONFIG_PATHS, "plugin option", "KEY=VALUE"),
        f"the project file {PROJECT_FILE}": _from_project_file(path),
        "an environment variable": _from_paths(ENV_PATHS, env, "environment variable"),
        "an argument": _from_pairs(flags, ARG_PATHS, "argument", "--flag=value"),
    }


def _get(layer, path):
    """Return the value at path in a layer, or None when the layer does not set it."""
    for key in path:
        if key not in layer:
            return None
        layer = layer[key]
    return layer


def _shown(value):
    """Return a value the way the user would type it."""
    return (",".join(value) or "none") if isinstance(value, list) else value


def project_file(env, cwd=None):
    """Locate .claude/spicyclaude.json from CLAUDE_PROJECT_DIR or the git top level, never the cwd."""
    root = env.get("CLAUDE_PROJECT_DIR")
    if not root:
        try:
            result = subprocess.run(
                ["git", "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True, text=True
            )
        except OSError as exc:
            raise ConfigError(f"cannot run git to locate the project root ({exc}); set CLAUDE_PROJECT_DIR") from exc
        if result.returncode != 0:
            raise ConfigError("cannot locate the project root: set CLAUDE_PROJECT_DIR or run inside a git repository")
        root = result.stdout.strip()
    return Path(root) / PROJECT_FILE


def _split_argv(argv):
    flags, plugin_pairs = [], []
    items = iter(argv)
    for raw in items:
        if raw == "--plugin-config":
            plugin_pairs.append(next(items, None))
        elif raw.startswith("--plugin-config="):
            plugin_pairs.append(raw.split("=", 1)[1])
        else:
            flags.append(raw)
    if None in plugin_pairs:
        raise ConfigError("--plugin-config needs KEY=VALUE")
    return flags, plugin_pairs


def _from_pairs(pairs, table, label, shape):
    layer = {}
    for raw in pairs:
        if "=" not in raw:
            raise ConfigError(f"{label} {raw!r} must look like {shape}")
        key, value = raw.split("=", 1)
        if key not in table:
            raise ConfigError(f"unknown {label} {key!r}; known: {', '.join(sorted(table))}")
        if value == "":
            continue
        _set(layer, table[key], _parse(table[key], value, f"{label} {key}"))
    return layer


def _from_paths(table, source, label):
    layer = {}
    for name, path in table.items():
        value = source.get(name)
        if value is None or value == "":
            continue
        _set(layer, path, _parse(path, value, f"{label} {name}"))
    return layer


def _from_project_file(path):
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return {}
    if not path.is_file():
        raise ConfigError(f"{path} exists but is not a readable file")
    try:
        data = json.loads(path.read_text())
    except OSError as exc:
        raise ConfigError(f"{path} cannot be read: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path} is not valid JSON: {exc}") from exc
    _validate_project_shape(data, path)
    return data


def _validate_project_shape(data, project_file):
    _require_object(data, project_file, "top level")
    allowed_top = set(DEFAULTS)
    unknown = set(data) - allowed_top
    if unknown:
        raise ConfigError(f"{project_file}: unknown top-level keys {sorted(unknown)}")
    review = data.get("review", {})
    _require_object(review, project_file, "review")
    for reviewer, section in review.items():
        if reviewer not in ("default",) + REVIEWERS:
            raise ConfigError(f"{project_file}: unknown review section {reviewer!r}")
        _require_object(section, project_file, f"review.{reviewer}")
        _parse_section(section, REVIEW_KEYS, ("review", reviewer), project_file)
    questions = data.get("questions", {})
    _require_object(questions, project_file, "questions")
    _parse_section(questions, ("mode", "escalate"), ("questions",), project_file)
    fleet = data.get("fleet", {})
    _require_object(fleet, project_file, "fleet")
    _parse_section(fleet, ("max_parallel",), ("fleet",), project_file)
    tests = data.get("tests", {})
    _require_object(tests, project_file, "tests")
    _parse_section(tests, ("command",), ("tests",), project_file)


def _parse_section(section, allowed, path, project_file):
    """Validate one project-file section in place: reject unknown keys, drop empty values, parse the rest."""
    label = ".".join(path)
    for key in list(section):
        if key not in allowed:
            raise ConfigError(f"{project_file}: unknown {label} key {key!r}")
        if section[key] == "":
            del section[key]
            continue
        section[key] = _parse(path + (key,), section[key], f"{project_file} {label}.{key}")


def _require_object(value, project_file, where):
    if not isinstance(value, dict):
        raise ConfigError(f"{project_file}: {where} must be a JSON object, got {type(value).__name__}")


def _parse(path, value, where):
    leaf = path[-1]
    if leaf in ("max_rounds", "max_parallel"):
        number = _as_int(value)
        if number is None:
            raise ConfigError(f"{where}: {leaf} must be an integer, got {value!r}")
        if number < 1:
            raise ConfigError(f"{where}: {leaf} must be at least 1, got {number}")
        return number
    if leaf in ("min_severity", "fix_floor"):
        if value not in SEVERITIES:
            raise ConfigError(f"{where}: severity must be one of {SEVERITIES}, got {value!r}")
        return value
    if leaf == "mode":
        if value not in MODES:
            raise ConfigError(f"{where}: question mode must be one of {MODES}, got {value!r}")
        return value
    if leaf == "escalate":
        items = value if isinstance(value, list) else [v for v in str(value).split(",") if v]
        if items == ["none"]:
            return []
        for item in items:
            if item not in ESCALATIONS:
                raise ConfigError(f"{where}: escalate entries must be in {ESCALATIONS} or 'none', got {item!r}")
        return items
    if leaf == "command":
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f"{where}: the test command must be a non-empty string, got {value!r}")
        reason = violation(value)
        if reason:
            raise ConfigError(f"{where}: the test command must be one plain command: {reason}")
        return value
    raise ConfigError(f"{where}: unknown config key {leaf!r}")


def _as_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value)
    return None


def _set(layer, path, value):
    node = layer
    for key in path[:-1]:
        node = node.setdefault(key, {})
    node[path[-1]] = value


def _finalize(layers):
    """Resolve each reviewer section by applying sources lowest to highest.

    Each source applies its default first and then its reviewer-specific values, so a reviewer
    key beats the default inside one source, while any higher source beats every lower one: an
    argument always wins over the project file.
    """
    review = {}
    for reviewer in REVIEWERS:
        section = {}
        for layer in layers:
            sections = layer.get("review", {})
            section.update(sections.get("default", {}))
            section.update(sections.get(reviewer, {}))
        _check_floors(section, f"review.{reviewer}")
        review[reviewer] = {key: section[key] for key in REVIEW_KEYS}
    questions, fleet, tests = {}, {}, {}
    for layer in layers:
        questions.update(layer.get("questions", {}))
        fleet.update(layer.get("fleet", {}))
        tests.update(layer.get("tests", {}))
    return copy.deepcopy({"review": review, "questions": questions, "fleet": fleet, "tests": tests})


def _pop_option(argv: list[str], name: str) -> tuple[str | None, list[str]]:
    """Split one --name[=value] option out of argv; the last occurrence wins, a bare flag is ''."""
    value, rest = None, []
    for raw in argv:
        if raw == name or raw.startswith(name + "="):
            value = raw.partition("=")[2]
        else:
            rest.append(raw)
    return value, rest


def _gate_flags_line(section: dict[str, int | str]) -> str:
    """Render one resolved review section as review_gate.py flags, in REVIEW_KEYS order."""
    return " ".join(f"--{key.replace('_', '-')} {section[key]}" for key in REVIEW_KEYS)


def _check_floors(section, label):
    """Fail loud when a section's fix floor is stricter than its minimum severity."""
    if at_least(section["fix_floor"], section["min_severity"]) and section["fix_floor"] != section["min_severity"]:
        raise ConfigError(
            f"{label}: fix_floor {section['fix_floor']!r} is stricter than "
            f"min_severity {section['min_severity']!r}; a fix floor can only be equal or looser"
        )


def _frozen_section(path: str, reviewer: str) -> dict[str, int | str]:
    """Read a review section from a ship-config.json this script wrote earlier, validating each value."""
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"{FROM}: cannot read {path}: {exc}") from exc
    _require_object(data, path, "top level")
    review = data.get("review", {})
    _require_object(review, path, "review")
    section = review.get(reviewer)
    if not isinstance(section, dict):
        raise ConfigError(f"{FROM}: {path} has no review.{reviewer} section")
    missing = [key for key in REVIEW_KEYS if key not in section]
    if missing:
        raise ConfigError(f"{FROM}: {path} review.{reviewer} is missing {missing}")
    parsed = {key: _parse(("review", reviewer, key), section[key], f"{path} review.{reviewer}.{key}") for key in REVIEW_KEYS}
    _check_floors(parsed, f"{path} review.{reviewer}")
    return parsed


def _gate_flags(reviewer: str, from_path: str | None, rest: list[str]) -> str:
    """Resolve the flags line for a reviewer, from the frozen file when given, else from live sources."""
    if reviewer not in REVIEWERS:
        raise ConfigError(f"{GATE_FLAGS} must be one of {', '.join(REVIEWERS)}, got {reviewer!r}")
    if from_path is None:
        return _gate_flags_line(resolve(rest, os.environ)["review"][reviewer])
    if from_path == "":
        raise ConfigError(f"{FROM} needs the path of a ship-config.json")
    if rest:
        raise ConfigError(f"{FROM} renders the frozen config; other flags do not apply: {' '.join(rest)}")
    return _gate_flags_line(_frozen_section(from_path, reviewer))


def main(argv=None):
    """CLI entry point: print the resolved config, or with --gate-flags=plan|code that reviewer's
    review_gate.py flags on one line, read from --from=<ship-config.json> when given so a story's
    frozen config is what the gate sees. On error print the message to stderr and exit non-zero."""
    try:
        argv = sys.argv[1:] if argv is None else argv
        reviewer, rest = _pop_option(argv, GATE_FLAGS)
        from_path, rest = _pop_option(rest, FROM)
        if reviewer is None:
            if from_path is not None:
                raise ConfigError(f"{FROM} only applies together with {GATE_FLAGS}=plan|code")
            print(json.dumps(resolve(rest, os.environ), indent=2))
            for line in overridden(rest, os.environ):
                print(f"ship_config: {line}", file=sys.stderr)
        else:
            print(_gate_flags(reviewer, from_path, rest))
    except ConfigError as exc:
        print(f"ship_config: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
