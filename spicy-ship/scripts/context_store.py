#!/usr/bin/env python3
"""Keep a fleet story's context folder in git, so it outlives the worktree it was written in.

A story-runner's context folder is untracked and lives in a worktree the harness may remove.
As a PostToolUse hook (`context_store.py hook`) this saves the folder to
refs/ship-context/<name> each time a file in it is written. `context_store.py restore <name>`,
run from a worktree's root, writes the saved folder back.

When the repository has an origin remote the story also outlives the machine: each time the
story's state or progress file is written, the hook pushes the saved context and the story's
ship/* branch, and restore first brings both up to date with origin. Each save is a child of the
one before it and nothing is force-pushed, so a machine with old progress cannot replace newer.
"""

import json
import os
import re
import subprocess
import sys
import tempfile

REF_PREFIX = "refs/ship-context/"
CONTEXT_FILE = re.compile(r"^(?P<root>.*/\.claude/worktrees/[^/]+)/context/(?P<name>[^/]+)/.+")
MARKER = "story.md"
MILESTONE = re.compile(r"ship-state\.json|progress-.*\.md")
REMOTE = "origin"
BRANCH_PREFIX = "ship/"
REMOTE_TIMEOUT = 60
IDENTITY = ("-c", "user.name=spicy-ship", "-c", "user.email=spicy-ship@localhost")


class StoreError(Exception):
    """Raised when git refuses a save or a restore. Never swallowed."""


def save(root, name):
    """Save context/<name> under the worktree at root to the story's ref and return the ref."""
    with tempfile.TemporaryDirectory() as tmp:
        index = os.path.join(tmp, "index")
        _git(root, index, "add", "--force", "--", f"context/{name}")
        tree = _git(root, index, "write-tree")
    ref = REF_PREFIX + name
    parent = ("-p", ref) if _exists(root, ref) else ()
    commit = _git(root, None, *IDENTITY, "commit-tree", tree, *parent, "-m", f"context of {name}")
    _git(root, None, "update-ref", ref, commit)
    return ref


def publish(root, name):
    """Push the story's saved context and its ship/* branch to origin; return what was pushed.

    The two land together or not at all, so the context on origin always matches the branch there.
    Repository push hooks are skipped: this saves progress, it does not deliver the work. A
    repository without an origin remote pushes nothing.
    """
    if not _has_remote(root):
        return []
    ref = REF_PREFIX + name
    pushed = [f"{ref}:{ref}"]
    branch = _story_branch(root)
    if branch:
        pushed.append(f"{branch}:{branch}")
    remote_git(root, "push", "--quiet", "--atomic", "--no-verify", REMOTE, *pushed)
    return pushed


def restore(root, name):
    """Write the saved context/<name> into the worktree at root; return False when nothing is saved.

    With an origin remote, the checked-out ship/* branch and the context are brought up to date
    first. When origin cannot be reached, says so on stderr and uses what is saved here.
    """
    ref = REF_PREFIX + name
    known = _exists(root, ref)
    if _has_remote(root):
        try:
            on_remote = remote_git(root, "ls-remote", REMOTE)
        except StoreError as exc:
            print(f"context_store: origin not reached, using what is saved here: {exc}", file=sys.stderr)
        else:
            refs = {line.split("\t")[1] for line in on_remote.splitlines()}
            _update_branch(root, refs)
            if ref in refs:
                _update_context(root, ref, known)
                known = True
    if not known:
        return False
    with tempfile.TemporaryDirectory() as tmp:
        index = os.path.join(tmp, "index")
        _git(root, index, "read-tree", ref)
        _git(root, index, "checkout-index", "--all", "--force")
    return True


def save_from_event(event):
    """Save the story context folder a Write or Edit hook event touched and return its ref.

    Any other file returns None: one outside a worktree's context/<name>/, or in a folder
    that holds no story.md and so is not a story's context. A write of the story's state or
    progress file also publishes the story.
    """
    path = event.get("tool_input", {}).get("file_path") or ""
    match = CONTEXT_FILE.match(path)
    if not match or not os.path.isfile(os.path.join(match["root"], "context", match["name"], MARKER)):
        return None
    ref = save(match["root"], match["name"])
    if MILESTONE.fullmatch(os.path.basename(path)):
        publish(match["root"], match["name"])
    return ref


def _update_branch(root, refs):
    """Fast-forward the checked-out ship/* branch to origin's; raise when the two have diverged."""
    branch = _story_branch(root)
    if not branch or f"refs/heads/{branch}" not in refs:
        return
    remote_git(root, "fetch", "--quiet", REMOTE, f"refs/heads/{branch}")
    if _is_ancestor(root, "FETCH_HEAD", "HEAD"):
        return
    if not _is_ancestor(root, "HEAD", "FETCH_HEAD"):
        raise StoreError(f"{branch} here and on {REMOTE} both have commits the other lacks; keep one and delete the other")
    _git(root, None, "merge", "--quiet", "--ff-only", "FETCH_HEAD")


def _update_context(root, ref, known):
    """Take origin's context unless the one here already builds on it.

    When both moved on from the last push, another machine continued the story, so origin's wins.
    """
    remote_git(root, "fetch", "--quiet", REMOTE, ref)
    if not (known and _is_ancestor(root, "FETCH_HEAD", ref)):
        _git(root, None, "update-ref", ref, "FETCH_HEAD")


def _story_branch(root):
    branch = _git(root, None, "branch", "--show-current")
    return branch if branch.startswith(BRANCH_PREFIX) else None


def _exists(root, ref):
    return _check(root, "rev-parse", "--verify", "--quiet", ref)


def _is_ancestor(root, older, newer):
    return _check(root, "merge-base", "--is-ancestor", older, newer)


def _check(root, *args):
    """Run a git command that answers yes with 0 and no with 1; anything else raises."""
    result = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True)
    if result.returncode not in (0, 1):
        raise StoreError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.returncode == 0


def remote_git(root, *args):
    """Run a git command that talks to origin, in a session with no terminal so it can never prompt."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    try:
        result = subprocess.run(
            ["git", "-C", root, *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=REMOTE_TIMEOUT,
            start_new_session=True,
        )
    except subprocess.TimeoutExpired as exc:
        raise StoreError(f"git {args[0]} gave no answer in {REMOTE_TIMEOUT} seconds") from exc
    if result.returncode != 0:
        raise StoreError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def _has_remote(root):
    return REMOTE in _git(root, None, "remote").split()


def _git(root, index, *args):
    env = dict(os.environ, GIT_INDEX_FILE=index) if index else None
    result = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, env=env)
    if result.returncode != 0:
        raise StoreError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def main(argv=None):
    """CLI entry point: `hook` reads a hook event from stdin, `restore <name>` runs in a worktree root."""
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv == ["hook"]:
            save_from_event(json.load(sys.stdin))
        elif len(argv) == 2 and argv[0] == "restore" and re.fullmatch(r"[^/]+", argv[1]):
            print("restored" if restore(os.getcwd(), argv[1]) else "nothing saved")
        else:
            raise StoreError("usage: context_store.py hook | restore <context-folder-name>")
    except StoreError as exc:
        print(f"context_store: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
