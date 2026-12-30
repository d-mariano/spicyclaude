"""Tests for conduct_guard: which Bash calls from spicy-ship agents are refused."""

import io
import json
import unittest
from contextlib import redirect_stderr
from unittest import mock

import conduct_guard
from conduct_guard import verdict, violation


ABSENT = object()


def event(command, agent_type="spicy-ship:phase:executor", tool_name="Bash"):
    """Build a PreToolUse hook event."""
    built = {"tool_name": tool_name, "tool_input": {"command": command}}
    if agent_type is not ABSENT:
        built["agent_type"] = agent_type
    return built


class PlainCommandTest(unittest.TestCase):
    """One plain command passes, whatever its quoted arguments hold."""

    def test_plain_commands_pass(self):
        commands = [
            "git status",
            "git rev-parse --verify --quiet ship/003-counts",
            "python3 -m unittest discover -s spicy-ship/scripts/tests -t spicy-ship/scripts",
            'git commit -m "feat: counts; totals | zeros & order > none" -m "- second"',
            "git commit -m 'uses `counts` and $(nothing)'",
            'git commit -m "first line\nsecond line"',
            'git commit -m "an escaped \\" quote; still inside"',
            "git log --format=%H\\;%s -1",
            "",
        ]
        for command in commands:
            with self.subTest(command):
                self.assertIsNone(violation(command))


class ViolationTest(unittest.TestCase):
    """Compound commands, substitutions and shell reads or writes are refused."""

    def test_operators_outside_quotes_are_refused(self):
        commands = {
            'git rev-parse --verify --quiet b; echo "rc=$?"': "`;`",
            "git add a && git commit -m x": "`&`",
            "python3 -m unittest | tail -3": "`|`",
            "git status > out.txt": "`>`",
            "python3 - <<'EOF'\nprint(1)\nEOF": "`<`",
            "git status\ngit log": "`newline`",
            'git commit -m "closed"; git push': "`;`",
        }
        for command, operator in commands.items():
            with self.subTest(command):
                self.assertIn(operator, violation(command))

    def test_substitution_is_refused_unless_single_quoted(self):
        for command in ("git log $(git rev-parse HEAD)", 'git commit -m "add `counts`"', 'git tag "v$(date)"'):
            with self.subTest(command):
                self.assertEqual(violation(command), "command substitution is not allowed")

    def test_forbidden_programs_are_refused_by_name(self):
        for program in conduct_guard.FORBIDDEN_PROGRAMS:
            with self.subTest(program):
                self.assertEqual(violation(f"  {program} context"), f"`{program}` is not allowed in the shell")

    def test_commands_that_bend_a_story_branch_are_refused(self):
        for command in ("git merge main", "git pull origin main", "git rebase main", "git -C wt merge --no-edit FETCH_HEAD"):
            with self.subTest(command):
                self.assertIn("a story's branch stays one line on its base", violation(command))

    def test_git_commands_that_only_read_merges_pass(self):
        for command in ("git merge-base main HEAD", "git merge-tree --write-tree a b", "git log --merges", "git branch --merged"):
            with self.subTest(command):
                self.assertIsNone(violation(command))

    def test_a_program_that_only_starts_with_a_forbidden_name_passes(self):
        for command in ("catalog build", "git grep-like", "git log --grep fix", "NAME=value git status"):
            with self.subTest(command):
                self.assertIsNone(violation(command))

    def test_forbidden_programs_are_refused_behind_a_path_or_an_assignment(self):
        commands = {
            "/bin/cat notes": "cat",
            "X=1 ls .": "ls",
            "A=1 B=2 /usr/bin/grep x": "grep",
            "git grep counts": "git grep",
            "git -C /repo grep counts": "git grep",
            "git --no-pager -c core.pager=cat grep counts": "git grep",
        }
        for command, program in commands.items():
            with self.subTest(command):
                self.assertEqual(violation(command), f"`{program}` is not allowed in the shell")


class VerdictTest(unittest.TestCase):
    """Only Bash calls from spicy-ship agents are judged."""

    def test_refuses_a_compound_command_from_a_ship_agent(self):
        for agent_type in ("spicy-ship:phase:executor", "spicy-ship:story-runner"):
            with self.subTest(agent_type):
                message = verdict(event("git add a && git commit", agent_type))
                self.assertTrue(message.startswith("conduct_guard: `&` joins or redirects commands. "))
                self.assertIn(conduct_guard.ADVICE, message)

    def test_passes_a_plain_command_from_a_ship_agent(self):
        self.assertIsNone(verdict(event("git status")))

    def test_ignores_other_agents_and_the_main_session(self):
        for agent_type in ("spicy-review:lens", "general-purpose", "", None, ABSENT):
            with self.subTest(agent_type):
                self.assertIsNone(verdict(event("a && b", agent_type)))

    def test_ignores_other_tools(self):
        self.assertIsNone(verdict({"tool_name": "Write", "agent_type": "spicy-ship:phase:executor"}))


class MainTest(unittest.TestCase):
    """The hook exits 2 with the refusal on stderr, 0 otherwise."""

    def run_main(self, hook_event):
        stderr = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(json.dumps(hook_event))), redirect_stderr(stderr):
            return conduct_guard.main(), stderr.getvalue()

    def test_refusal_exits_2_with_the_message(self):
        code, err = self.run_main(event("ls context"))
        self.assertEqual(code, 2)
        self.assertEqual(err, f"conduct_guard: `ls` is not allowed in the shell. {conduct_guard.ADVICE}\n")

    def test_allowed_call_exits_0_silently(self):
        self.assertEqual(self.run_main(event("git status")), (0, ""))
