"""Tests for context_store: a story's context folder survives the loss of its worktree."""

import io
import json
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import context_store
from context_store import publish, restore, save, save_from_event

NAME = "001-counts"


def git(cwd, *args):
    """Run git in cwd and return its output."""
    done = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


class RepoTest(unittest.TestCase):
    """A repository with two agent worktrees, the first holding a context folder."""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "root")
        self.first = self.worktree("agent-1")
        self.second = self.worktree("agent-2")
        self.write(self.first, "ship-state.json", '{"phase": "plan"}')
        self.write(self.first, "story.md", "# Story\n")

    def worktree(self, agent):
        path = self.repo / ".claude" / "worktrees" / agent
        git(self.repo, "worktree", "add", "-q", "--detach", str(path))
        return path

    def write(self, root, file, text):
        path = root / "context" / NAME / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def files(self, root):
        folder = root / "context" / NAME
        return {path.name: path.read_text() for path in folder.iterdir()} if folder.is_dir() else {}


class SaveRestoreTest(RepoTest):
    """save stores the folder on a ref; restore writes it into another worktree."""

    def test_restore_brings_the_folder_back_in_another_worktree(self):
        self.assertEqual(save(self.first, NAME), "refs/ship-context/001-counts")
        self.assertTrue(restore(self.second, NAME))
        self.assertEqual(self.files(self.second), {"ship-state.json": '{"phase": "plan"}', "story.md": "# Story\n"})

    def test_context_survives_removal_of_its_worktree(self):
        save(self.first, NAME)
        git(self.repo, "worktree", "remove", "--force", str(self.first))
        self.assertTrue(restore(self.second, NAME))
        self.assertEqual(set(self.files(self.second)), {"ship-state.json", "story.md"})

    def test_a_later_save_replaces_the_earlier_one(self):
        save(self.first, NAME)
        self.write(self.first, "ship-state.json", '{"phase": "execute"}')
        (self.first / "context" / NAME / "story.md").unlink()
        save(self.first, NAME)
        restore(self.second, NAME)
        self.assertEqual(self.files(self.second), {"ship-state.json": '{"phase": "execute"}'})

    def test_restore_without_a_save_changes_nothing(self):
        self.assertFalse(restore(self.second, NAME))
        self.assertEqual(self.files(self.second), {})

    def test_save_leaves_the_branch_index_and_other_stories_alone(self):
        self.write(self.first, "../002-other/story.md", "other")
        head = git(self.first, "rev-parse", "HEAD")
        save(self.first, NAME)
        self.assertEqual(git(self.first, "rev-parse", "HEAD"), head)
        self.assertEqual(git(self.first, "diff", "--cached", "--name-only"), "")
        self.assertEqual(git(self.repo, "ls-tree", "-r", "--name-only", "refs/ship-context/001-counts").splitlines(),
                         ["context/001-counts/ship-state.json", "context/001-counts/story.md"])

    def test_save_stores_a_gitignored_context_folder(self):
        (self.first / ".gitignore").write_text("context/\n")
        save(self.first, NAME)
        self.assertTrue(restore(self.second, NAME))

    def test_git_failure_raises(self):
        with self.assertRaises(context_store.StoreError) as raised:
            save(self.first, "missing")
        self.assertIn("git add failed", str(raised.exception))


class HookTest(RepoTest):
    """The hook saves only writes inside a worktree's context folder."""

    def event(self, path):
        return {"tool_name": "Write", "tool_input": {"file_path": str(path)}}

    def test_a_write_in_a_worktree_context_folder_is_saved(self):
        path = self.write(self.first, "research-001.md", "notes")
        self.assertEqual(save_from_event(self.event(path)), "refs/ship-context/001-counts")
        restore(self.second, NAME)
        self.assertEqual(self.files(self.second)["research-001.md"], "notes")

    def test_other_writes_are_ignored(self):
        paths = [
            self.repo / "context" / NAME / "story.md",
            self.first / "src" / "context.py",
            self.first / "context" / "loose.md",
            self.repo / ".claude" / "worktrees" / "gone" / "context" / NAME / "story.md",
            self.second / "context" / "AuthContext" / "index.tsx",
        ]
        for path in paths:
            with self.subTest(path):
                self.assertIsNone(save_from_event(self.event(path)))
        self.assertIsNone(save_from_event({"tool_name": "Write", "tool_input": {}}))
        self.assertEqual(git(self.repo, "for-each-ref", "refs/ship-context"), "")


class MainCheckoutTest(RepoTest):
    """A story shipped in the main checkout is saved while its ship/* branch is checked out."""

    def setUp(self):
        super().setUp()
        self.write(self.repo, "story.md", "# Story\n")

    def event(self, path):
        return {"tool_input": {"file_path": str(path)}}

    def test_a_story_on_its_ship_branch_is_saved(self):
        git(self.repo, "checkout", "-q", "-b", "ship/001-counts")
        path = self.write(self.repo, "plan-001.md", "plan")
        self.assertEqual(save_from_event(self.event(path)), "refs/ship-context/001-counts")
        self.assertTrue(restore(self.second, NAME))
        self.assertEqual(set(self.files(self.second)), {"story.md", "plan-001.md"})

    def test_a_folder_on_another_branch_is_left_alone(self):
        self.assertIsNone(save_from_event(self.event(self.repo / "context" / NAME / "story.md")))

    def test_only_a_numbered_folder_at_the_top_of_the_checkout_is_a_story(self):
        git(self.repo, "checkout", "-q", "-b", "ship/001-counts")
        for folder in ("context/notes", "app/context/001-counts"):
            path = self.repo / folder / "story.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x")
            with self.subTest(folder):
                self.assertIsNone(save_from_event(self.event(path)))


class RemoteTest(RepoTest):
    """With an origin remote, a story's context and branch survive the loss of the whole clone."""

    def setUp(self):
        super().setUp()
        self.origin = self.repo.parent / "origin.git"
        git(self.repo.parent, "init", "-q", "--bare", str(self.origin))
        git(self.repo, "remote", "add", "origin", str(self.origin))
        git(self.first, "checkout", "-q", "-b", "ship/001-counts")

    def event(self, file):
        return {"tool_input": {"file_path": str(self.first / "context" / NAME / file)}}

    def remote_refs(self):
        return git(self.origin, "for-each-ref", "--format=%(refname)").splitlines()

    def test_a_state_write_pushes_the_context_and_the_branch(self):
        save_from_event(self.event("ship-state.json"))
        self.assertEqual(self.remote_refs(), ["refs/heads/ship-context/001-counts", "refs/heads/ship/001-counts"])

    def test_a_reply_file_write_pushes(self):
        save_from_event(self.event("reply-plan-review-r1.json"))
        self.assertEqual(len(self.remote_refs()), 2)

    def test_a_progress_write_pushes_and_other_writes_do_not(self):
        save_from_event(self.event("story.md"))
        self.assertEqual(self.remote_refs(), [])
        save_from_event(self.event("progress-001.md"))
        self.assertEqual(len(self.remote_refs()), 2)

    def test_a_later_publish_replaces_the_pushed_context(self):
        save_from_event(self.event("ship-state.json"))
        self.write(self.first, "ship-state.json", '{"phase": "execute"}')
        save_from_event(self.event("ship-state.json"))
        self.assertEqual(
            git(self.origin, "rev-parse", "refs/heads/ship-context/001-counts"),
            git(self.repo, "rev-parse", "refs/ship-context/001-counts"),
        )

    def test_only_a_ship_branch_is_pushed(self):
        save(self.first, NAME)
        self.assertEqual(publish(self.second, NAME), ["refs/ship-context/001-counts:refs/heads/ship-context/001-counts"])

    def test_restore_fetches_a_context_a_fresh_clone_never_saw(self):
        save_from_event(self.event("ship-state.json"))
        clone = self.repo.parent / "clone"
        git(self.repo.parent, "clone", "-q", str(self.origin), str(clone))
        self.assertTrue(restore(clone, NAME))
        self.assertEqual(self.files(clone)["ship-state.json"], '{"phase": "plan"}')

    def test_restore_reports_nothing_when_origin_has_no_context(self):
        clone = self.repo.parent / "clone"
        git(self.repo.parent, "clone", "-q", str(self.origin), str(clone))
        self.assertFalse(restore(clone, NAME))

    def commit(self, root, message):
        git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", message)

    def other_machine(self, phase):
        """Continue the pushed story in a clone up to the given phase, push it, and return the clone."""
        clone = self.repo.parent / "clone"
        git(self.repo.parent, "clone", "-q", "-b", "ship/001-counts", str(self.origin), str(clone))
        restore(clone, NAME)
        self.commit(clone, phase)
        self.write(clone, "ship-state.json", json.dumps({"phase": phase}))
        save(clone, NAME)
        publish(clone, NAME)
        return clone

    def test_restore_takes_the_newer_context_and_branch_from_origin(self):
        save_from_event(self.event("ship-state.json"))
        clone = self.other_machine("code-review")
        self.assertTrue(restore(self.first, NAME))
        self.assertEqual(self.files(self.first)["ship-state.json"], '{"phase": "code-review"}')
        self.assertEqual(git(self.first, "rev-parse", "HEAD"), git(clone, "rev-parse", "HEAD"))
        save_from_event(self.event("ship-state.json"))

    def test_restore_keeps_local_progress_that_was_never_pushed(self):
        save_from_event(self.event("ship-state.json"))
        self.write(self.first, "ship-state.json", '{"phase": "execute"}')
        save(self.first, NAME)
        restore(self.first, NAME)
        self.assertEqual(self.files(self.first)["ship-state.json"], '{"phase": "execute"}')

    def test_old_progress_never_replaces_newer_on_origin(self):
        save_from_event(self.event("ship-state.json"))
        self.other_machine("code-review")
        before = git(self.origin, "for-each-ref")
        with self.assertRaisesRegex(context_store.StoreError, "git push failed"):
            save_from_event(self.event("ship-state.json"))
        self.assertEqual(git(self.origin, "for-each-ref"), before)

    def test_a_rejected_branch_stops_the_context_too(self):
        save_from_event(self.event("ship-state.json"))
        clone = self.other_machine("execute")
        self.commit(clone, "more")
        git(clone, "push", "-q", "origin", "ship/001-counts")
        git(self.first, "fetch", "-q", "origin", "+refs/heads/ship-context/*:refs/ship-context/*")
        before = git(self.origin, "for-each-ref")
        with self.assertRaises(context_store.StoreError):
            save_from_event(self.event("ship-state.json"))
        self.assertEqual(git(self.origin, "for-each-ref"), before)

    def test_restore_refuses_a_branch_that_diverged(self):
        save_from_event(self.event("ship-state.json"))
        self.other_machine("execute")
        self.commit(self.first, "local")
        with self.assertRaisesRegex(context_store.StoreError, "both have commits"):
            restore(self.first, NAME)

    def test_restore_without_reaching_origin_uses_what_is_here(self):
        git(self.repo, "remote", "set-url", "origin", str(self.repo.parent / "missing.git"))
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertFalse(restore(self.second, NAME))
            save(self.first, NAME)
            self.assertTrue(restore(self.second, NAME))
        self.assertIn("origin not reached", err.getvalue())

    def test_a_push_never_prompts_runs_hooks_or_waits_forever(self):
        hook = self.repo / ".git" / "hooks" / "pre-push"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        save(self.first, NAME)
        real = subprocess.run
        with mock.patch("context_store.subprocess.run", side_effect=real) as run:
            publish(self.first, NAME)
        options = run.call_args.kwargs
        self.assertEqual(options["env"]["GIT_TERMINAL_PROMPT"], "0")
        self.assertTrue(options["start_new_session"])
        self.assertEqual(options["timeout"], context_store.REMOTE_TIMEOUT)
        with mock.patch("context_store.subprocess.run", side_effect=subprocess.TimeoutExpired("git", 60)):
            with self.assertRaisesRegex(context_store.StoreError, "gave no answer"):
                context_store.remote_git(str(self.first), "push")

    def test_a_refused_context_still_gets_the_branch_to_origin(self):
        refuse = self.origin / "hooks" / "update"
        refuse.parent.mkdir(exist_ok=True)
        refuse.write_text('#!/bin/sh\ncase "$1" in refs/heads/ship-context/*) exit 1;; esac\n')
        refuse.chmod(0o755)
        with self.assertRaisesRegex(context_store.StoreError, "pushed ship/001-counts without its saved context"):
            save_from_event(self.event("ship-state.json"))
        self.assertEqual(self.remote_refs(), ["refs/heads/ship/001-counts"])

    def test_a_refused_push_raises(self):
        git(self.repo, "remote", "set-url", "origin", str(self.repo.parent / "missing.git"))
        with self.assertRaisesRegex(context_store.StoreError, "git push failed"):
            save_from_event(self.event("ship-state.json"))


class MainTest(RepoTest):
    """The CLI saves from a hook event and restores by name from the current directory."""

    def run_main(self, argv, stdin="", cwd=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(stdin)), redirect_stdout(out), redirect_stderr(err):
            with mock.patch("os.getcwd", return_value=str(cwd or self.second)):
                code = context_store.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_hook_then_restore(self):
        event = json.dumps({"tool_input": {"file_path": str(self.first / "context" / NAME / "story.md")}})
        self.assertEqual(self.run_main(["hook"], stdin=event), (0, "", ""))
        self.assertEqual(self.run_main(["restore", NAME]), (0, "restored\n", ""))
        self.assertEqual(set(self.files(self.second)), {"ship-state.json", "story.md"})

    def test_restore_reports_when_nothing_is_saved(self):
        self.assertEqual(self.run_main(["restore", NAME]), (0, "nothing saved\n", ""))

    def test_bad_arguments_fail_loud(self):
        for argv in ([], ["restore"], ["restore", "a/b"], ["save", NAME]):
            with self.subTest(argv):
                code, out, err = self.run_main(argv)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("context_store: usage", err)

    def test_git_failure_exits_1_with_the_message(self):
        code, out, err = self.run_main(["restore", NAME], cwd=self.repo.parent)
        self.assertEqual((code, out), (1, ""))
        self.assertTrue(err.startswith("context_store: git"), err)

    def test_a_failed_hook_exits_2_so_the_agent_sees_it(self):
        git(self.repo, "remote", "add", "origin", str(self.repo.parent / "missing.git"))
        event = json.dumps({"tool_input": {"file_path": str(self.first / "context" / NAME / "ship-state.json")}})
        code, out, err = self.run_main(["hook"], stdin=event)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("context_store: git push failed", err)
