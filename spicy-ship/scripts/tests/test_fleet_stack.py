"""Tests for fleet_stack: chains of pull requests linked as GitHub stacks, and the report on them."""

import io
import json
import os
import subprocess
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import fleet_stack
from fleet_plan import FleetError
from fleet_stack import link, report
from tests import fake_gh

HEADER = ["-H", "X-GitHub-Api-Version: 2026-03-10"]
STACKS = "repos/{owner}/{repo}/stacks"


def git(cwd, *args):
    """Run git in cwd with an identity and return its output."""
    command = ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip()


class StackTest(unittest.TestCase):
    """A repository whose finished stories each have a branch and a pull request, with a stand-in for gh."""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.repo = base / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        self.commit({"README.md": "".join(f"line {n}\n" for n in range(20))})
        self.stories = []
        self.gh_log = fake_gh.install(self, base)

    def commit(self, files):
        for name, text in files.items():
            (self.repo / name).write_text(text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "work")

    def finish(self, sid, files, deps=(), number=None):
        """Commit files on the story's branch, stacked on its last dependency, with pull request `number`."""
        git(self.repo, "checkout", "-q", "-b", f"ship/{sid}", f"ship/{deps[-1]}" if deps else "main")
        self.commit(files)
        entry = {"id": sid, "story": f"{sid}.md", "depends_on": list(deps), "status": "done", "branch": f"ship/{sid}"}
        if number:
            entry["pr"] = f"https://example.test/pull/{number}"
        self.stories.append(entry)

    def manifest(self):
        return {"trunk": "main", "stories": self.stories}

    def stacks(self, *held):
        """Have GitHub hold these stacks, each {"number": n, "pull_requests": [numbers from the bottom]}."""
        env = patch.dict(os.environ, {"GH_STACKS": json.dumps(list(held))})
        env.start()
        self.addCleanup(env.stop)

    def posts(self):
        """Return [path, body] of every call that sent a body."""
        return [[call[5], json.loads(call[-1])] for call in fake_gh.calls(self.gh_log) if "--input" in call]


class LinkTest(StackTest):
    """Pull requests listed from the bottom are made one stack, or added to the stack below them."""

    def test_pull_requests_in_no_stack_become_a_new_one(self):
        self.assertEqual(link([6, 7, 8], self.repo), 5)
        self.assertEqual(self.posts(), [[STACKS, {"pull_requests": [6, 7, 8]}]])
        self.assertEqual(fake_gh.calls(self.gh_log)[0], ["api", *HEADER, f"{STACKS}?pull_request=8"])

    def test_new_pull_requests_are_added_on_top_of_the_stack_below_them(self):
        self.stacks({"number": 3, "pull_requests": [6, 7]})
        self.assertEqual(link([6, 7, 8, 9], self.repo), 3)
        self.assertEqual(self.posts(), [[f"{STACKS}/3/add", {"pull_requests": [8, 9]}]])

    def test_a_pull_request_already_in_a_stack_changes_nothing(self):
        self.stacks({"number": 3, "pull_requests": [6, 7]})
        self.assertEqual(link([6, 7], self.repo), 3)
        self.assertEqual(self.posts(), [])

    def test_a_pull_request_that_is_not_the_top_of_its_stack_takes_no_other_on_top(self):
        self.stacks({"number": 3, "pull_requests": [6, 7]})
        with self.assertRaisesRegex(FleetError, "pull request 6 already has another on top of it in stack 3"):
            link([6, 9], self.repo)
        self.assertEqual(self.posts(), [])

    def test_a_closed_stack_does_not_count(self):
        self.stacks({"number": 3, "pull_requests": [6, 7], "open": False})
        self.assertEqual(link([6, 7], self.repo), 5)

    def test_a_refusal_raises_with_what_github_said(self):
        with patch.dict(os.environ, {"GH_STACK_FAIL": "1"}), self.assertRaisesRegex(FleetError, "Validation Failed"):
            link([6, 7], self.repo)

    def test_a_story_without_a_pull_request_cannot_be_linked(self):
        self.finish("A", {"a.txt": "a"})
        self.finish("B", {"b.txt": "b"}, deps=["A"], number=7)
        with self.assertRaisesRegex(FleetError, "story 'A' has no pull request"):
            fleet_stack.link_chain(self.manifest(), ["A", "B"], self.repo)


class ReportTest(StackTest):
    """The report names each chain's stack, its shape against the trunk, and what two chains both changed."""

    def test_a_straight_chain_is_linked_and_reported_from_the_bottom(self):
        self.finish("A", {"a.txt": "a"}, number=6)
        self.finish("B", {"b.txt": "b"}, deps=["A"], number=7)
        self.assertEqual(report(self.manifest(), self.repo)["stacks"], [{
            "stories": ["A", "B"], "pull_requests": ["https://example.test/pull/6", "https://example.test/pull/7"],
            "stack": 5, "not_linked": None, "straight": True, "not_straight": [], "behind_trunk": 0, "trunk_conflicts": [],
        }])

    def test_a_chain_of_one_story_is_no_stack(self):
        self.finish("A", {"a.txt": "a"}, number=6)
        self.assertEqual(report(self.manifest(), self.repo), {"stacks": [], "overlaps": []})
        self.assertEqual(fake_gh.calls(self.gh_log), [])

    def test_a_merge_of_the_trunk_inside_a_chain_is_not_straight(self):
        self.finish("A", {"a.txt": "a"}, number=6)
        git(self.repo, "checkout", "-q", "main")
        self.commit({"trunk.txt": "t"})
        git(self.repo, "checkout", "-q", "-b", "ship/B", "ship/A")
        git(self.repo, "merge", "-q", "--no-edit", "main")
        self.commit({"b.txt": "b"})
        self.stories.append({"id": "B", "story": "B.md", "depends_on": ["A"], "status": "done", "branch": "ship/B", "pr": "x/pull/7"})
        found = report(self.manifest(), self.repo)["stacks"][0]
        self.assertEqual((found["straight"], found["behind_trunk"]), (False, 0))
        self.assertRegex(found["not_straight"][0], r"^1 merge commit\(s\) inside it, the newest [0-9a-f]{7}$")

    def test_a_branch_that_lacks_the_tip_of_the_one_below_is_not_straight(self):
        self.finish("A", {"a.txt": "a"}, number=6)
        self.finish("B", {"b.txt": "b"}, deps=["A"], number=7)
        git(self.repo, "checkout", "-q", "ship/A")
        self.commit({"a.txt": "after review"})
        found = report(self.manifest(), self.repo)["stacks"][0]
        self.assertEqual(found["not_straight"], ["ship/B does not hold the tip of ship/A"])

    def test_a_chain_behind_a_trunk_it_conflicts_with_says_so(self):
        self.finish("A", {"README.md": "ours\n"}, number=6)
        self.finish("B", {"b.txt": "b"}, deps=["A"], number=7)
        git(self.repo, "checkout", "-q", "main")
        self.commit({"README.md": "theirs\n"})
        found = report(self.manifest(), self.repo)["stacks"][0]
        self.assertEqual((found["straight"], found["behind_trunk"], found["trunk_conflicts"]), (True, 1, ["README.md"]))

    def test_a_chain_github_will_not_link_is_reported_with_the_reason(self):
        self.finish("A", {"a.txt": "a"}, number=6)
        self.finish("B", {"b.txt": "b"}, deps=["A"], number=7)
        with patch.dict(os.environ, {"GH_STACK_FAIL": "1"}):
            found = report(self.manifest(), self.repo)["stacks"][0]
        self.assertEqual(found["stack"], None)
        self.assertIn("Validation Failed", found["not_linked"])
        self.assertTrue(found["straight"])

    def test_the_second_chain_on_one_story_is_reported_as_not_linked(self):
        self.finish("A", {"a.txt": "a"}, number=6)
        self.finish("B", {"b.txt": "b"}, deps=["A"], number=7)
        self.finish("C", {"c.txt": "c"}, deps=["A"], number=8)
        self.stacks({"number": 3, "pull_requests": [6, 7]})
        first, second = report(self.manifest(), self.repo)["stacks"]
        self.assertEqual((first["stack"], second["stack"]), (3, None))
        self.assertIn("stack is one line", second["not_linked"])

    def test_files_two_chains_both_changed_are_listed(self):
        self.finish("A", {"notes.md": "a"}, number=6)
        self.finish("B", {"b.txt": "b"}, deps=["A"], number=7)
        self.finish("C", {"notes.md": "c"}, number=8)
        self.assertEqual(
            report(self.manifest(), self.repo)["overlaps"],
            [{"chains": [["A", "B"], ["C"]], "conflicts": ["notes.md"], "shared": []}],
        )

    def test_the_cli_prints_json_and_exits_1_on_a_failure(self):
        self.finish("A", {"a.txt": "a"}, number=6)
        self.finish("B", {"b.txt": "b"}, deps=["A"], number=7)
        manifest = self.repo / "fleet.json"
        for branch, expected in (("ship/B", 0), ("ship/gone", 1)):
            self.stories[1]["branch"] = branch
            manifest.write_text(json.dumps(self.manifest()))
            out, err = io.StringIO(), io.StringIO()
            with self.subTest(branch), redirect_stdout(out), redirect_stderr(err), chdir(self.repo):
                self.assertEqual(fleet_stack.main([str(manifest)]), expected)
            self.assertEqual(bool(out.getvalue()), expected == 0)
