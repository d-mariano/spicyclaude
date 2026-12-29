"""Tests for fleet_reset: a fleet's manifest, worktrees and saved contexts go back to the start."""

import io
import json
import subprocess
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

import fleet_reset
import fleet_store
from context_store import save
from fleet_plan import FleetError
from fleet_reset import reset


NOTHING_DONE = {
    "worktrees_removed": [],
    "context_refs_deleted": [],
    "branches_left": [],
    "remote_context_refs_deleted": [],
    "remote_branches_left": [],
    "remote_failures": [],
}


def git(cwd, *args):
    """Run git in cwd and return its output."""
    done = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def story(sid, status="pending", deps=(), **extra):
    """Build a manifest story."""
    return {"id": sid, "story": f"stories/{sid}.md", "depends_on": list(deps), "status": status, **extra}


class ResetTest(unittest.TestCase):
    """A repository whose fleet started S1 in a worktree, finished S2 and never started S3."""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "root")
        self.worktree = self.repo / ".claude" / "worktrees" / "agent-1"
        git(self.repo, "worktree", "add", "-q", "-b", "ship/001-one", str(self.worktree))
        git(self.repo, "worktree", "lock", str(self.worktree))
        git(self.repo, "branch", "worktree-agent-1")
        git(self.repo, "branch", "worktree-agent-9")
        note = self.worktree / "context" / "001-one" / "story.md"
        note.parent.mkdir(parents=True)
        note.write_text("one")
        save(self.worktree, "001-one")
        git(self.repo, "branch", "ship/002-two")
        self.fleet = self.repo / "fleet"
        self.fleet.mkdir()
        (self.fleet / "ship-config.json").write_text("{}")
        self.manifest = self.fleet / "fleet.json"
        self.write(
            story("S1", "running", branch="ship/001-one", context="001-one"),
            story("S2", "done", branch="ship/002-two", context="002-two", pr="https://example.test/2"),
            story("S3", deps=["S2"]),
        )

    def write(self, *stories):
        self.manifest.write_text(json.dumps({"trunk": "main", "stories": list(stories)}))

    def test_reset_removes_the_worktree_and_context_and_reports_branches(self):
        result = reset(self.manifest, self.repo)
        self.assertEqual(
            result,
            {
                "worktrees_removed": [str(self.worktree)],
                "context_refs_deleted": ["refs/ship-context/001-one"],
                "branches_left": ["ship/001-one", "ship/002-two"],
                "remote_context_refs_deleted": [],
                "remote_branches_left": [],
                "remote_failures": [],
            },
        )
        self.assertFalse(self.worktree.exists())
        self.assertEqual(git(self.repo, "for-each-ref", "refs/ship-context"), "")
        self.assertEqual(len(git(self.repo, "worktree", "list").splitlines()), 1)

    def test_reset_deletes_pushed_contexts_and_reports_pushed_branches(self):
        origin = self.repo.parent / "origin.git"
        git(self.repo.parent, "init", "-q", "--bare", str(origin))
        git(self.repo, "remote", "add", "origin", str(origin))
        git(self.repo, "push", "-q", "origin", "refs/ship-context/001-one:refs/heads/ship-context/001-one", "ship/001-one")
        result = reset(self.manifest, self.repo)
        self.assertEqual(result["context_refs_deleted"], ["refs/ship-context/001-one"])
        self.assertEqual(result["remote_context_refs_deleted"], ["refs/ship-context/001-one"])
        self.assertEqual(result["remote_branches_left"], ["ship/001-one"])
        self.assertEqual(
            git(origin, "for-each-ref", "--format=%(refname)").splitlines(),
            ["refs/heads/ship-fleet/fleet-fleet", "refs/heads/ship/001-one"],
        )
        saved = json.loads(git(origin, "show", "ship-fleet/fleet-fleet:fleet/fleet.json"))
        self.assertEqual({entry["status"] for entry in saved["stories"]}, {"pending"})

    def test_reset_in_a_new_clone_resets_the_fleet_saved_on_origin(self):
        origin = self.repo.parent / "origin.git"
        git(self.repo.parent, "init", "-q", "--bare", "-b", "main", str(origin))
        git(self.repo, "remote", "add", "origin", str(origin))
        running = self.manifest.read_text()
        self.write(story("S1"), story("S2"), story("S3", deps=["S2"]))
        git(self.repo, "add", str(self.manifest))
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "fleet")
        git(self.repo, "push", "-q", "origin", "main", "refs/ship-context/001-one:refs/heads/ship-context/001-one", "ship/001-one")
        self.manifest.write_text(running)
        fleet_store.save(self.manifest, self.repo)
        new = self.repo.parent / "new"
        git(self.repo.parent, "clone", "-q", str(origin), str(new))

        result = reset(new / "fleet" / "fleet.json", new)

        self.assertEqual(result["remote_context_refs_deleted"], ["refs/ship-context/001-one"])
        self.assertEqual(result["remote_branches_left"], ["ship/001-one"])
        self.assertEqual(result["remote_failures"], [])
        later = self.repo.parent / "later"
        git(self.repo.parent, "clone", "-q", str(origin), str(later))
        fleet_store.restore(later / "fleet" / "fleet.json", later)
        stories = json.loads((later / "fleet" / "fleet.json").read_text())["stories"]
        self.assertEqual({entry["status"] for entry in stories}, {"pending"})

    def assert_reset_here(self):
        """Assert the local half of the reset is complete."""
        self.assertFalse(self.worktree.exists())
        self.assertEqual({entry["status"] for entry in json.loads(self.manifest.read_text())["stories"]}, {"pending"})
        self.assertFalse((self.fleet / "ship-config.json").exists())

    def test_an_unreachable_origin_is_reported_and_the_reset_stands(self):
        git(self.repo, "remote", "add", "origin", str(self.repo.parent / "missing.git"))
        result = reset(self.manifest, self.repo)
        self.assertIn("git ls-remote failed", result["remote_failures"][-1])
        self.assert_reset_here()

    def test_a_refused_delete_is_reported_and_the_reset_stands(self):
        origin = self.repo.parent / "origin.git"
        git(self.repo.parent, "init", "-q", "--bare", str(origin))
        git(self.repo, "remote", "add", "origin", str(origin))
        git(self.repo, "push", "-q", "origin", "refs/ship-context/001-one:refs/heads/ship-context/001-one")
        refuse = origin / "hooks" / "pre-receive"
        refuse.parent.mkdir(exist_ok=True)
        refuse.write_text("#!/bin/sh\nexit 1\n")
        refuse.chmod(0o755)
        result = reset(self.manifest, self.repo)
        self.assertEqual(result["remote_context_refs_deleted"], [])
        self.assertTrue(result["remote_failures"][0].startswith("fleet state: git push failed"))
        self.assertTrue(result["remote_failures"][1].startswith("refs/ship-context/001-one: git push failed"))
        self.assert_reset_here()

    def test_reset_deletes_only_the_harness_branch_of_a_removed_worktree(self):
        reset(self.manifest, self.repo)
        branches = git(self.repo, "branch", "--format=%(refname:short)").splitlines()
        self.assertNotIn("worktree-agent-1", branches)
        self.assertIn("worktree-agent-9", branches)
        self.assertIn("ship/001-one", branches)

    def test_reset_sets_every_story_back_to_pending_and_drops_the_config(self):
        reset(self.manifest, self.repo)
        self.assertEqual(
            json.loads(self.manifest.read_text()),
            {"trunk": "main", "stories": [story("S1"), story("S2"), story("S3", deps=["S2"])]},
        )
        self.assertFalse((self.fleet / "ship-config.json").exists())

    def test_reset_leaves_other_worktrees_refs_and_the_main_checkout_alone(self):
        other = self.repo / ".claude" / "worktrees" / "agent-2"
        git(self.repo, "worktree", "add", "-q", "-b", "ship/009-other", str(other))
        (other / "context" / "009-other").mkdir(parents=True)
        (other / "context" / "009-other" / "story.md").write_text("other")
        save(other, "009-other")
        git(self.repo, "checkout", "-q", "ship/002-two")
        result = reset(self.manifest, self.repo)
        self.assertEqual(result["worktrees_removed"], [str(self.worktree)])
        self.assertTrue(other.exists())
        self.assertTrue(self.repo.exists())
        self.assertIn("refs/ship-context/009-other", git(self.repo, "for-each-ref", "refs/ship-context"))

    def test_a_fleet_that_never_started_only_loses_its_config(self):
        self.write(story("S1"), story("S2"))
        result = reset(self.manifest, self.repo)
        self.assertEqual(result, NOTHING_DONE)
        self.assertTrue(self.worktree.exists())

    def test_reset_twice_is_harmless(self):
        reset(self.manifest, self.repo)
        again = reset(self.manifest, self.repo)
        self.assertEqual(again, NOTHING_DONE)

    def test_a_manifest_with_contradicting_statuses_is_reset(self):
        self.write(
            story("S1", branch="ship/001-one", context="001-one"),
            story("S2", "done", deps=["S1"], branch="ship/002-two"),
        )
        result = reset(self.manifest, self.repo)
        self.assertEqual(result["worktrees_removed"], [str(self.worktree)])
        self.assertEqual(json.loads(self.manifest.read_text())["stories"], [story("S1"), story("S2", deps=["S1"])])

    def test_a_manifest_that_is_not_a_list_of_stories_changes_nothing(self):
        self.manifest.write_text(json.dumps({"trunk": "main", "stories": ["S1"]}))
        before = self.manifest.read_text()
        with self.assertRaises(FleetError):
            reset(self.manifest, self.repo)
        self.assertEqual(self.manifest.read_text(), before)
        self.assertTrue(self.worktree.exists())
        self.assertTrue((self.fleet / "ship-config.json").exists())


class MainTest(ResetTest):
    """The CLI prints the result as JSON and exits 2 on a violation."""

    def run_main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), chdir(self.repo):
            code = fleet_reset.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_prints_the_result(self):
        code, out, err = self.run_main([str(self.manifest)])
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["context_refs_deleted"], ["refs/ship-context/001-one"])

    def test_missing_manifest_exits_2(self):
        code, out, err = self.run_main([str(self.fleet / "absent.json")])
        self.assertEqual((code, out), (2, ""))
        self.assertTrue(err.startswith("fleet_reset: "))
