"""Tests for fleet_straighten: finished chains are moved onto the trunk before a new story builds on them."""

import io
import json
import subprocess
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

import fleet_straighten
from fleet_straighten import straighten


def git(cwd, *args):
    """Run git in cwd and return its output."""
    done = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


class StraightenTest(unittest.TestCase):
    """A clone and its origin: A and B finished in a line, C waits on B, and the trunk moved on since."""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.origin, self.repo = base / "origin.git", base / "repo"
        git(base, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(base, "clone", "-q", str(self.origin), str(self.repo))
        git(self.repo, "config", "user.name", "t")
        git(self.repo, "config", "user.email", "t@t")
        git(self.repo, "checkout", "-q", "-b", "main")
        self.commit({"README.md": "one\n"})
        self.stories = []
        self.finish("A", {"a.txt": "a\n"})
        self.finish("B", {"b.txt": "b\n"}, deps=["A"])
        self.stories.append({"id": "C", "story": "C.md", "depends_on": ["B"], "status": "pending"})
        git(self.repo, "checkout", "-q", "main")
        self.commit({"trunk.txt": "new on the trunk\n"})
        git(self.repo, "push", "-q", "origin", "main", "ship/A", "ship/B")

    def commit(self, files, message="work"):
        for name, text in files.items():
            (self.repo / name).write_text(text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", message)

    def finish(self, sid, files, deps=()):
        git(self.repo, "checkout", "-q", "-b", f"ship/{sid}", f"ship/{deps[-1]}" if deps else "main")
        self.commit(files, f"story {sid}")
        self.stories.append({"id": sid, "story": f"{sid}.md", "depends_on": list(deps), "status": "done", "branch": f"ship/{sid}"})

    def run_it(self):
        return straighten({"trunk": "main", "stories": self.stories}, self.repo)

    def refs(self, repo):
        return git(repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads")

    def subjects(self, branch, repo=None):
        return git(repo or self.repo, "log", "--format=%s", f"main..{branch}").splitlines()

    def assert_unchanged(self, before):
        self.assertEqual((self.refs(self.repo), self.refs(self.origin)), before)

    def test_a_stale_chain_is_moved_onto_the_trunk_here_and_on_origin(self):
        self.assertEqual(self.run_it(), {"straightened": [{"stories": ["A", "B"], "branches": ["ship/A", "ship/B"], "pull_requests": []}], "left": []})
        for repo in (self.repo, self.origin):
            with self.subTest(repo.name):
                self.assertEqual(git(repo, "merge-base", "main", "ship/A"), git(repo, "rev-parse", "main"))
                self.assertEqual((self.subjects("ship/A", repo), self.subjects("ship/B", repo)), (["story A"], ["story B", "story A"]))
                self.assertEqual(git(repo, "show", "ship/B:trunk.txt"), "new on the trunk")

    def test_the_pull_requests_whose_commits_were_rewritten_are_named(self):
        self.stories[1]["pr"] = "https://example.test/pull/7"
        self.assertEqual(self.run_it()["straightened"][0]["pull_requests"], ["https://example.test/pull/7"])

    def test_a_merge_of_the_trunk_inside_the_chain_is_left_out(self):
        git(self.repo, "checkout", "-q", "ship/B")
        git(self.repo, "merge", "-q", "--no-edit", "main")
        self.commit({"b.txt": "b\nmore\n"}, "story B, after the merge")
        git(self.repo, "push", "-q", "origin", "ship/B")
        git(self.repo, "checkout", "-q", "main")
        self.assertEqual(len(self.run_it()["straightened"]), 1)
        self.assertEqual(git(self.repo, "rev-list", "--merges", "main..ship/B"), "")
        self.assertEqual(self.subjects("ship/B"), ["story B, after the merge", "story B", "story A"])

    def test_the_checkout_the_fleet_runs_in_is_left_as_it_was(self):
        before = git(self.repo, "rev-parse", "HEAD"), git(self.repo, "status", "--porcelain"), git(self.repo, "worktree", "list")
        self.run_it()
        self.assertEqual((git(self.repo, "rev-parse", "HEAD"), git(self.repo, "status", "--porcelain"), git(self.repo, "worktree", "list")), before)

    def test_commits_that_do_not_apply_on_the_trunk_leave_everything_as_it_was(self):
        self.commit({"a.txt": "the trunk's own\n"})
        git(self.repo, "push", "-q", "origin", "main")
        before = self.refs(self.repo), self.refs(self.origin)
        self.assertEqual(self.run_it(), {
            "straightened": [],
            "left": [{"stories": ["A", "B"], "why": "the commits of ship/A do not apply on the trunk: conflicts in a.txt"}],
        })
        self.assert_unchanged(before)

    def test_a_branch_that_changed_on_origin_meanwhile_is_left(self):
        git(self.repo, "push", "-q", "origin", "main:ship/A", "--force")
        before = self.refs(self.repo), self.refs(self.origin)
        left = self.run_it()["left"]
        self.assertEqual(left[0]["stories"], ["A", "B"])
        self.assertIn("origin refused the moved branches", left[0]["why"])
        self.assert_unchanged(before)

    def test_a_chain_with_a_story_still_at_work_is_left(self):
        self.stories[1]["status"] = "running"
        before = self.refs(self.repo), self.refs(self.origin)
        self.assertEqual(self.run_it()["left"], [{"stories": ["A", "B"], "why": "story 'B' is still running"}])
        self.assert_unchanged(before)

    def test_a_branch_checked_out_in_a_worktree_is_left(self):
        held = self.repo / ".claude" / "worktrees" / "agent-1"
        git(self.repo, "worktree", "add", "-q", str(held), "ship/B")
        self.assertEqual(self.run_it()["left"], [{"stories": ["A", "B"], "why": f"ship/B is checked out in {held}"}])

    def test_a_branch_known_only_from_origin_is_moved_too(self):
        git(self.repo, "branch", "-D", "ship/B")
        self.assertEqual(len(self.run_it()["straightened"]), 1)
        self.assertEqual(self.subjects("ship/B", self.origin), ["story B", "story A"])

    def test_a_branch_that_is_nowhere_leaves_the_chain(self):
        git(self.repo, "branch", "-D", "ship/B")
        git(self.repo, "push", "-q", "origin", "--delete", "ship/B")
        self.assertEqual(self.run_it()["left"], [{"stories": ["A", "B"], "why": "ship/B is not in this clone"}])

    def test_a_chain_nothing_waits_on_is_not_touched(self):
        self.stories.pop()
        before = self.refs(self.repo), self.refs(self.origin)
        self.assertEqual(self.run_it(), {"straightened": [], "left": []})
        self.assert_unchanged(before)

    def test_a_chain_that_holds_the_trunk_is_not_touched(self):
        self.run_it()
        before = self.refs(self.repo), self.refs(self.origin)
        self.assertEqual(self.run_it(), {"straightened": [], "left": []})
        self.assert_unchanged(before)

    def test_a_merged_story_at_the_bottom_is_passed_over(self):
        self.stories[0]["merged"] = True
        self.assertEqual(self.run_it()["straightened"], [{"stories": ["B"], "branches": ["ship/B"], "pull_requests": []}])
        self.assertEqual(self.subjects("ship/B"), ["story B"])

    def test_a_commit_the_trunk_already_holds_is_passed_over(self):
        git(self.repo, "cherry-pick", "ship/A")
        git(self.repo, "push", "-q", "origin", "main")
        self.assertEqual(len(self.run_it()["straightened"]), 1)
        self.assertEqual((self.subjects("ship/A"), self.subjects("ship/B")), ([], ["story B"]))

    def test_the_cli_prints_json_and_exits_1_on_a_failure(self):
        manifest = self.repo / "fleet.json"
        for trunk, expected in (("main", 0), ("gone", 1)):
            manifest.write_text(json.dumps({"trunk": trunk, "stories": self.stories}))
            out, err = io.StringIO(), io.StringIO()
            with self.subTest(trunk), redirect_stdout(out), redirect_stderr(err), chdir(self.repo):
                self.assertEqual(fleet_straighten.main([str(manifest)]), expected)
            self.assertEqual(bool(out.getvalue()), expected == 0)
