#!/usr/bin/env python3
"""PreToolUse hook: refuse Bash calls from spicy-ship agents that break the shell conduct rules."""

import json
import re
import sys

AGENT_PREFIX = "spicy-ship:"
OPERATORS = ";|&<>\n"
SUBSTITUTIONS = ("$(", "`")
FORBIDDEN_PROGRAMS = ("cd", "ls", "cat", "head", "tail", "find", "grep", "sed", "awk", "tee")
GIT_OPTIONS_WITH_VALUE = ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path")
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
ADVICE = (
    "Run one plain command per Bash call. Read with Read, Grep and Glob, and change files with "
    "Edit and Write. See agent-conduct.md."
)


def violation(command):
    """Return why a shell command breaks the conduct rules, or None when it is one plain command."""
    words = [word for word in command.split() if not ASSIGNMENT.match(word)]
    program = words[0].rsplit("/", 1)[-1] if words else ""
    if program == "git" and _git_subcommand(words[1:]) == "grep":
        program = "git grep"
    if program in FORBIDDEN_PROGRAMS or program == "git grep":
        return f"`{program}` is not allowed in the shell"
    quote = None
    index = 0
    while index < len(command):
        char = command[index]
        if char == "\\" and quote != "'":
            index += 2
            continue
        if quote != "'" and command.startswith(SUBSTITUTIONS, index):
            return "command substitution is not allowed"
        if quote is None and char in OPERATORS:
            return f"`{char.strip() or 'newline'}` joins or redirects commands"
        if char in "'\"":
            if quote is None:
                quote = char
            elif quote == char:
                quote = None
        index += 1
    return None


def _git_subcommand(words):
    """Return git's subcommand, passing over the options git takes before it."""
    words = iter(words)
    for word in words:
        if word in GIT_OPTIONS_WITH_VALUE:
            next(words, None)
        elif not word.startswith("-"):
            return word
    return None


def verdict(event):
    """Return the refusal message for a hook event, or None when the call may proceed."""
    if event.get("tool_name") != "Bash":
        return None
    if not (event.get("agent_type") or "").startswith(AGENT_PREFIX):
        return None
    reason = violation(event["tool_input"]["command"])
    return reason and f"conduct_guard: {reason}. {ADVICE}"


def main():
    """Read one hook event from stdin; exit 2 with the refusal on stderr when the call is refused."""
    message = verdict(json.load(sys.stdin))
    if message:
        print(message, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
