"""Tests for fleet_store: a fleet's manifest and config survive the loss of the clone."""

import io
import json
import subprocess
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

import fleet_store
from context_store import StoreError
from fleet_store import keep_here, keep_origin, restore, save


def git(cwd, *args):
    """Run git in cwd and return its output."""
    done = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


class FleetStoreTest(unittest.TestCase):
    """A clone with a fleet folder, its origin, and a second clone standing in for a new session."""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.origin = base / "origin.git"
        git(base, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.repo = self.clone(base / "repo")
        self.commit(self.write(self.repo, "pending", config=False))
        self.other = self.clone(base / "other")
        self.manifest = self.write(self.repo, "running")

    def clone(self, path):
        git(path.parent, "clone", "-q", str(self.origin), str(path))
        return path

    def commit(self, manifest):
        """Commit a manifest on main in its clone and push it."""
        repo = manifest.parents[2]
        git(repo, "add", str(manifest))
        git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "manifest")
        git(repo, "push", "-q", "origin", "HEAD:main")

    def write(self, repo, status, config=True):
        """Write a one-story manifest with the given status into repo and return its path."""
        folder = repo / "fleets" / "night"
        folder.mkdir(parents=True, exist_ok=True)
        if config:
            (folder / "ship-config.json").write_text("{}")
        manifest = folder / "fleet.json"
        manifest.write_text(json.dumps({"status": status}))
        return manifest

    def status(self, repo):
        return json.loads((repo / "fleets" / "night" / "fleet.json").read_text())["status"]

    def test_save_pushes_a_branch_named_after_the_manifest(self):
        self.assertEqual(save(self.manifest, self.repo), "refs/ship-fleet/fleets-night-fleet")
        self.assertEqual(
            git(self.origin, "ls-tree", "-r", "--name-only", "ship-fleet/fleets-night-fleet").splitlines(),
            ["fleets/night/fleet.json", "fleets/night/ship-config.json"],
        )

    def test_a_new_clone_restores_what_another_saved(self):
        save(self.manifest, self.repo)
        self.assertEqual(self.status(self.other), "pending")
        self.assertTrue(restore(self.other / "fleets" / "night" / "fleet.json", self.other))
        self.assertEqual(self.status(self.other), "running")
        self.assertTrue((self.other / "fleets" / "night" / "ship-config.json").exists())

    def test_restore_leaves_a_manifest_edited_here_alone(self):
        save(self.manifest, self.repo)
        self.write(self.repo, "edited by hand")
        self.assertFalse(restore(self.manifest, self.repo))
        self.assertEqual(self.status(self.repo), "edited by hand")

    def edited_after_the_night(self):
        """Save a run, then commit an edit of the manifest to main and return it in a new clone."""
        save(self.manifest, self.repo)
        self.commit(self.write(self.repo, "edited", config=False))
        return self.clone(self.repo.parent / "third") / "fleets" / "night" / "fleet.json"

    def test_restore_refuses_to_replace_an_edit_the_saved_fleet_never_held(self):
        theirs = self.edited_after_the_night()
        with self.assertRaisesRegex(StoreError, "fleets/night/fleet.json was edited"):
            restore(theirs, theirs.parents[2])
        self.assertEqual(self.status(theirs.parents[2]), "edited")

    def test_a_refused_restore_is_refused_again(self):
        theirs = self.edited_after_the_night()
        for _ in range(2):
            with self.assertRaises(StoreError):
                restore(theirs, theirs.parents[2])

    def test_keeping_origins_copy_replaces_the_edit(self):
        theirs = self.edited_after_the_night()
        keep_origin(theirs, theirs.parents[2])
        self.assertEqual(self.status(theirs.parents[2]), "running")
        self.assertTrue((theirs.parent / "ship-config.json").exists())

    def test_keeping_the_edit_saves_it_as_the_newest(self):
        theirs = self.edited_after_the_night()
        keep_here(theirs, theirs.parents[2])
        self.assertEqual(self.status(theirs.parents[2]), "edited")
        self.assertTrue(restore(self.manifest, self.repo))
        self.assertEqual(self.status(self.repo), "edited")

    def test_restore_takes_a_run_whose_own_start_was_edited_in_a_commit(self):
        self.commit(self.write(self.repo, "second night", config=False))
        self.write(self.repo, "running")
        save(self.manifest, self.repo)
        third = self.clone(self.repo.parent / "third")
        self.assertTrue(restore(third / "fleets" / "night" / "fleet.json", third))
        self.assertEqual(self.status(third), "running")

    def test_restore_brings_back_a_manifest_that_was_never_committed(self):
        generated = self.repo / "breakdown" / "fleet.json"
        generated.parent.mkdir()
        generated.write_text("{}")
        save(generated, self.repo)
        self.assertTrue(restore(self.other / "breakdown" / "fleet.json", self.other))
        self.assertTrue((self.other / "breakdown" / "fleet.json").exists())

    def test_restore_without_anything_saved_changes_nothing(self):
        self.assertFalse(restore(self.manifest, self.repo))
        self.assertEqual(self.status(self.repo), "running")

    def test_a_later_save_from_another_clone_wins(self):
        save(self.manifest, self.repo)
        theirs = self.other / "fleets" / "night" / "fleet.json"
        restore(theirs, self.other)
        self.write(self.other, "done")
        save(theirs, self.other)
        self.assertTrue(restore(self.manifest, self.repo))
        self.assertEqual(self.status(self.repo), "done")

    def test_a_refused_push_raises_with_the_state_saved_here(self):
        git(self.repo, "remote", "set-url", "origin", str(self.repo.parent / "missing.git"))
        with self.assertRaisesRegex(StoreError, "git push failed"):
            save(self.manifest, self.repo)
        self.assertTrue(git(self.repo, "for-each-ref", "refs/ship-fleet"))

    def test_a_manifest_outside_the_repository_is_refused(self):
        with self.assertRaisesRegex(StoreError, "not inside the repository"):
            save(self.repo.parent / "fleet.json", self.repo)


class MainTest(FleetStoreTest):
    """The CLI saves and restores from the repository root and exits 1 on a failure."""

    def run_main(self, repo, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), chdir(repo):
            code = fleet_store.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_save_then_restore_elsewhere(self):
        self.assertEqual(
            self.run_main(self.repo, "save", "fleets/night/fleet.json"),
            (0, "saved refs/ship-fleet/fleets-night-fleet\n", ""),
        )
        self.assertEqual(self.run_main(self.other, "restore", "fleets/night/fleet.json")[:2], (0, "restored from origin\n"))
        self.assertEqual(self.run_main(self.other, "restore", "fleets/night/fleet.json")[:2], (0, "nothing newer on origin\n"))

    def test_an_edited_manifest_exits_1_and_keep_settles_it(self):
        theirs = self.edited_after_the_night()
        code, out, err = self.run_main(theirs.parents[2], "restore", "fleets/night/fleet.json")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("--keep=here", err)
        self.assertEqual(self.run_main(theirs.parents[2], "restore", "fleets/night/fleet.json", "--keep=origin")[:2], (0, "restored from origin\n"))
        self.assertEqual(self.run_main(theirs.parents[2], "restore", "fleets/night/fleet.json", "--keep=here")[:2], (0, "kept the files here\n"))

    def test_bad_arguments_and_failures_exit_1(self):
        for argv in ([], ["save"], ["drop", "x"], ["restore", "x", "--keep=both"], ["save", "x", "--keep=here"], ["save", "absent/fleet.json"]):
            with self.subTest(argv):
                code, out, err = self.run_main(self.repo, *argv)
                self.assertEqual((code, out), (1, ""))
                self.assertTrue(err.startswith("fleet_store: "))
