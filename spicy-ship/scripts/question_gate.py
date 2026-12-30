#!/usr/bin/env python3
"""Decide the open questions of a story that its question mode keeps from the user.

`question_gate.py <context folder>` reads questions.json, the story's ship-config.json and
answers.json there. In auto mode it answers every open question itself, with the option the agent
recommended, or with the first option that is not a deferral when the agent had no lean. Only a
guarded question is left for the user: one with no recommendation that also has a property
`questions.escalate` lists, `irreversible` for one that cannot be undone and `external` for one
whose impact is external. In raise mode every open question is left for the user.

Each answer it gives is written to answers.json and logged in decisions.md with `auto:` in its
reason, so the pull request shows it. It prints {"outcome": "ASK" | "DECIDED", "ask": [the
questions for the user], "decided": [...]} as JSON. Contract violations exit 2.
"""

import argparse
import json
import re
import sys
from pathlib import Path

QUESTIONS, ANSWERS, DECISIONS, CONFIG = "questions.json", "answers.json", "decisions.md", "ship-config.json"
MODES = ("auto", "raise")
GUARDS = {"irreversible": ("reversibility", "irreversible"), "external": ("impact", "external")}
MARK = " (Recommended)"
DEFER = "Defer"
DECISION = re.compile(r"^- D(\d+) ", re.MULTILINE)


class GateError(Exception):
    """Raised when the questions or the config break the contract. Never swallowed."""


def decide(asked, config, answers):
    """Split the open questions into those for the user and those decided here.

    asked is the content of questions.json and answers the content of answers.json. Returns
    {"outcome", "ask", "decided"}; each decided entry has the question's `key` in answers.json,
    the `chosen` label and the `why` that goes in the log.
    """
    phase, mode, escalate = _contract(asked, config)
    ask, decided = [], []
    for question in asked["questions"]:
        key = f"{phase}:{question['id']}"
        if key in answers:
            continue
        if mode == "raise" or _guarded(question, escalate):
            ask.append(question)
            continue
        chosen, why = _choice(question, phase)
        decided.append({"key": key, "question": question, "chosen": chosen, "why": why})
    return {"outcome": "ASK" if ask else "DECIDED", "ask": ask, "decided": decided}


def apply(folder):
    """Run the gate on a context folder, write its answers and decisions there, and return the result."""
    folder = Path(folder)
    answers = _load(folder / ANSWERS) if (folder / ANSWERS).exists() else {}
    asked = _load(folder / QUESTIONS)
    result = decide(asked, _load(folder / CONFIG), answers)
    if result["decided"]:
        log = folder / DECISIONS
        logged = log.read_text() if log.exists() else ""
        number = max((int(found) for found in DECISION.findall(logged)), default=0)
        lines = [_line(number + offset, asked["phase"], entry) for offset, entry in enumerate(result["decided"], start=1)]
        log.write_text(logged + ("" if logged.endswith("\n") or not logged else "\n") + "\n".join(lines) + "\n")
        answers.update({entry["key"]: entry["chosen"] for entry in result["decided"]})
        (folder / ANSWERS).write_text(json.dumps(answers, indent=2) + "\n")
    result["decided"] = [{"id": entry["question"]["id"], "chosen": entry["chosen"], "why": entry["why"]} for entry in result["decided"]]
    return result


def _contract(asked, config):
    """Check what the gate reads and return the phase, the mode and the escalate list."""
    if not isinstance(asked, dict) or not isinstance(asked.get("phase"), str) or not isinstance(asked.get("questions"), list):
        raise GateError(f'{QUESTIONS} must be {{"phase": <phase>, "questions": [...]}}')
    settings = config.get("questions") if isinstance(config, dict) else None
    if not isinstance(settings, dict) or settings.get("mode") not in MODES or not isinstance(settings.get("escalate"), list):
        raise GateError(f"{CONFIG} must hold questions.mode, one of {', '.join(MODES)}, and the list questions.escalate")
    for question in asked["questions"]:
        if not isinstance(question, dict) or not all(key in question for key in ("id", "question", "options", "reversibility", "impact")):
            raise GateError("every question needs id, question, options, reversibility and impact")
    return asked["phase"], settings["mode"], settings["escalate"]


def _guarded(question, escalate):
    """Return whether a question has to go to the user: no lean, and a property the config escalates."""
    if question.get("recommended"):
        return False
    return any(question[field] == value for name, (field, value) in GUARDS.items() if name in escalate)


def _choice(question, phase):
    """Return the label to answer with and the reason for the log."""
    labels = [option["label"] for option in question["options"]]
    recommended = question.get("recommended")
    if recommended:
        if recommended not in labels:
            raise GateError(f"{question['id']}: recommended {recommended!r} is not one of its options")
        return recommended, f"auto: the {phase}'s recommendation"
    open_options = [label for label in labels if not label.startswith(DEFER)]
    if not open_options:
        raise GateError(f"{question['id']}: no option but a deferral")
    return open_options[0], "auto: the inputs gave no lean; took the first option"


def _line(number, phase, entry):
    question = entry["question"]
    text = " ".join(f"{question['id']}: {question['question']}".split())
    return f"- D{number} · {phase} · {text} → {entry['chosen'].removesuffix(MARK)} · {question['reversibility']} · {entry['why']}"


def _load(path):
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise GateError(f"{path}: {exc}") from exc


def main(argv=None):
    """CLI entry point: print the result as JSON; exit 2 on a contract violation."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", help="the story's context folder")
    args = parser.parse_args(argv)
    try:
        result = apply(args.folder)
    except GateError as exc:
        print(f"question_gate: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
