"""Tests for fleet_pr: a finished story's branch, pull request, manifest entry and clean-up in one step."""

import io
import json
import os
import subprocess
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import fleet_pr
from context_store import save
from tests import fake_gh

NOT_LINKED = "the chain S1, S2 is not linked as a stack: "


def git(cwd, *args):
    """Run git in cwd and return its output."""
    done = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


class FleetPrTest(unittest.TestCase):
    """A clone whose story S2, stacked on S1, has finished in its worktree, with a stand-in for gh."""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.origin, self.repo = base / "origin.git", base / "repo"
        git(base, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(base, "clone", "-q", str(self.origin), str(self.repo))
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "root")
        git(self.repo, "push", "-q", "origin", "HEAD:main")
        git(self.repo, "branch", "ship/001-one")
        self.worktree = self.repo / ".claude" / "worktrees" / "agent-1"
        git(self.repo, "worktree", "add", "-q", "-b", "ship/002-two", str(self.worktree))
        git(self.repo, "branch", "worktree-agent-1")
        self.context = self.worktree / "context" / "002-two"
        self.context.mkdir(parents=True)
        for name, text in (("story.md", "two"), ("pr-title.txt", "Run `make check` $(id)\n"), ("pr-body.md", "body\n")):
            (self.context / name).write_text(text)
        save(self.worktree, "002-two")
        git(self.repo, "push", "-q", "origin", "refs/ship-context/002-two:refs/heads/ship-context/002-two")
        self.manifest = self.repo / "fleet" / "fleet.json"
        self.manifest.parent.mkdir()
        one = {"id": "S1", "story": "1.md", "depends_on": [], "status": "done", "branch": "ship/001-one"}
        two = {
            "id": "S2", "story": "2.md", "depends_on": ["S1"], "status": "running", "branch": "ship/002-two",
            "context": "002-two", "worktree": str(self.worktree),
        }
        self.manifest.write_text(json.dumps({"trunk": "main", "stories": [one, two]}))
        self.gh_log = fake_gh.install(self, base, "https://example.test/pull/7")

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), chdir(self.repo):
            code = fleet_pr.main(list(argv))
        return code, json.loads(out.getvalue() or "null"), err.getvalue()

    def gh_calls(self):
        return fake_gh.calls(self.gh_log)

    def give_the_story_below_a_pull_request(self):
        manifest = json.loads(self.manifest.read_text())
        manifest["stories"][0]["pr"] = "https://example.test/pull/6"
        self.manifest.write_text(json.dumps(manifest))

    def entry(self):
        return json.loads(self.manifest.read_text())["stories"][1]

    def refuse_pushes(self, pattern):
        """Make origin refuse a push whose updates match a grep pattern."""
        hook = self.origin / "hooks" / "pre-receive"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f"#!/bin/sh\n! grep -q '{pattern}'\n")
        hook.chmod(0o755)

    def test_open_pushes_the_branch_and_opens_the_pull_request_on_its_base(self):
        code, result, _ = self.run_main("open", str(self.manifest), "S2")
        self.assertEqual((code, result["pr"]), (0, "https://example.test/pull/7"))
        self.assertEqual(result["warnings"], [NOT_LINKED + "story 'S1' has no pull request"])
        self.assertIn("ship/002-two", git(self.origin, "branch", "--format=%(refname:short)").splitlines())
        call = self.gh_calls()[0]
        self.assertEqual(call[:2], ["api", "repos/{owner}/{repo}/pulls"])
        for field in ("title=Run `make check` $(id)", "head=ship/002-two", "base=ship/001-one", f"body=@{self.context}/pr-body.md"):
            self.assertIn(field, call)

    def test_open_records_the_story_as_done_here_and_on_origin(self):
        self.run_main("open", str(self.manifest), "S2")
        self.assertEqual((self.entry()["status"], self.entry()["pr"]), ("done", "https://example.test/pull/7"))
        saved = json.loads(git(self.origin, "show", "ship-fleet/fleet-fleet:fleet/fleet.json"))
        self.assertEqual(saved["stories"][1]["status"], "done")

    def test_open_removes_the_worktree_and_keeps_the_saved_context(self):
        self.run_main("open", str(self.manifest), "S2")
        self.assertFalse(self.worktree.exists())
        self.assertNotIn("worktree-agent-1", git(self.repo, "branch", "--format=%(refname:short)").splitlines())
        self.assertNotIn("worktree", self.entry())
        self.assertTrue(git(self.repo, "for-each-ref", "refs/ship-context/002-two"))

    def test_no_pr_marks_the_story_done_and_touches_nothing_else(self):
        code, result, _ = self.run_main("open", str(self.manifest), "S2", "--no-pr")
        self.assertEqual((code, result["pr"]), (0, None))
        self.assertEqual((self.entry()["status"], self.gh_calls()), ("done", []))
        self.assertTrue(self.worktree.exists())

    def test_a_refused_pull_request_blocks_the_story_and_keeps_its_worktree(self):
        with patch.dict(os.environ, {"GH_FAIL": "1"}):
            code, _, err = self.run_main("open", str(self.manifest), "S2")
        self.assertEqual(code, 1)
        self.assertIn("Validation Failed", err)
        self.assertEqual(self.entry()["status"], "blocked")
        self.assertIn("Validation Failed", self.entry()["blocked_reason"])
        self.assertTrue(self.context.exists())

    def test_a_refused_push_blocks_the_story_and_opens_nothing(self):
        self.refuse_pushes("refs/heads/ship/002-two")
        self.assertEqual(self.run_main("open", str(self.manifest), "S2")[0], 1)
        self.assertEqual((self.entry()["status"], self.gh_calls()), ("blocked", []))

    def test_a_story_without_its_description_is_blocked(self):
        (self.context / "pr-body.md").unlink()
        code, _, err = self.run_main("open", str(self.manifest), "S2")
        self.assertEqual((code, self.entry()["status"], self.gh_calls()), (1, "blocked", []))
        self.assertIn("pr-body.md", err)

    def test_a_failed_save_of_the_fleet_is_a_warning(self):
        self.refuse_pushes("refs/heads/ship-fleet")
        code, result, _ = self.run_main("open", str(self.manifest), "S2")
        self.assertEqual((code, self.entry()["status"]), (0, "done"))
        self.assertIn("fleet state", result["warnings"][-1])

    def test_open_links_the_pull_request_with_the_one_below_as_a_stack(self):
        self.give_the_story_below_a_pull_request()
        code, result, _ = self.run_main("open", str(self.manifest), "S2")
        self.assertEqual((code, result["stack"], result["warnings"]), (0, 5, []))
        self.assertEqual(self.gh_calls()[-1][-1], '{"pull_requests": [6, 7]}')

    def test_a_refused_stack_is_a_warning_and_the_story_stays_done(self):
        self.give_the_story_below_a_pull_request()
        with patch.dict(os.environ, {"GH_STACK_FAIL": "1"}):
            code, result, _ = self.run_main("open", str(self.manifest), "S2")
        self.assertEqual((code, result["stack"], self.entry()["status"]), (0, None, "done"))
        self.assertEqual(result["warnings"], [NOT_LINKED + "gh api failed: gh: Validation Failed (HTTP 422)"])
        self.assertFalse(self.worktree.exists())

    def test_a_story_on_the_trunk_makes_no_stack(self):
        manifest = json.loads(self.manifest.read_text())
        manifest["stories"][1]["depends_on"] = []
        self.manifest.write_text(json.dumps(manifest))
        code, result, _ = self.run_main("open", str(self.manifest), "S2")
        self.assertEqual((code, result["stack"], result["warnings"]), (0, None, []))
        self.assertEqual(len(self.gh_calls()), 1)

    def test_no_call_goes_to_a_merge_endpoint(self):
        self.give_the_story_below_a_pull_request()
        self.run_main("open", str(self.manifest), "S2")
        self.run_main("merged", str(self.manifest))
        paths = [arg for call in self.gh_calls() for arg in call if arg.startswith("repos/")]
        self.assertTrue(paths)
        self.assertFalse([path for path in paths if "merge" in path.split("?")[0].split("/")])

    def test_only_a_started_story_can_be_opened(self):
        before = self.manifest.read_text()
        for sid in ("S1", "S9"):
            with self.subTest(sid):
                self.assertEqual(self.run_main("open", str(self.manifest), sid)[0], 1)
        self.assertEqual((self.manifest.read_text(), self.gh_calls()), (before, []))

    def merged(self, answer):
        self.run_main("open", str(self.manifest), "S2")
        self.gh_log.write_text("")
        with patch.dict(os.environ, {"GH_OUT": answer}):
            return self.run_main("merged", str(self.manifest))

    def test_merged_marks_the_story_and_drops_its_saved_context(self):
        code, result, _ = self.merged("true")
        self.assertEqual((code, result), (0, {"merged": ["S2"], "warnings": []}))
        self.assertEqual(self.gh_calls(), [["api", "repos/{owner}/{repo}/pulls/7", "--jq", ".merged"]])
        self.assertIs(self.entry()["merged"], True)
        self.assertEqual(git(self.repo, "for-each-ref", "refs/ship-context"), "")
        self.assertNotIn("ship-context/002-two", git(self.origin, "branch", "--format=%(refname:short)"))

    def test_an_open_pull_request_changes_nothing(self):
        self.assertEqual(self.merged("false")[1], {"merged": [], "warnings": []})
        self.assertNotIn("merged", self.entry())
        self.assertTrue(git(self.repo, "for-each-ref", "refs/ship-context/002-two"))

    def test_a_context_branch_origin_will_not_delete_is_a_warning(self):
        self.run_main("open", str(self.manifest), "S2")
        self.refuse_pushes("refs/heads/ship-context")
        with patch.dict(os.environ, {"GH_OUT": "true"}):
            code, result, _ = self.run_main("merged", str(self.manifest))
        self.assertEqual((code, result["merged"]), (0, ["S2"]))
        self.assertIn("ship-context/002-two is left on origin", result["warnings"][0])

    def test_a_failed_lookup_is_a_warning(self):
        self.run_main("open", str(self.manifest), "S2")
        with patch.dict(os.environ, {"GH_FAIL": "1"}):
            code, result, _ = self.run_main("merged", str(self.manifest))
        self.assertEqual((code, result["merged"]), (0, []))
        self.assertIn("S2", result["warnings"][0])
