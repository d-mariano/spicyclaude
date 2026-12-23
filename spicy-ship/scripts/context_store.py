#!/usr/bin/env python3
"""Keep a fleet story's context folder in git, so it outlives the worktree it was written in.

A story-runner's context folder is untracked and lives in a worktree the harness may remove.
As a PostToolUse hook (`context_store.py hook`) this saves the folder to
refs/ship-context/<name> each time a file in it is written. `context_store.py restore <name>`,
run from a worktree's root, writes the saved folder back.

When the repository has an origin remote the story also outlives the machine: each time the
story's state or progress file is written, the hook pushes the saved context and the story's
ship/* branch, and restore fetches a context this clone has never seen.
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
IDENTITY = ("-c", "user.name=spicy-ship", "-c", "user.email=spicy-ship@localhost")


class StoreError(Exception):
    """Raised when git refuses a save or a restore. Never swallowed."""


def save(root, name):
    """Save context/<name> under the worktree at root to the story's ref and return the ref."""
    with tempfile.TemporaryDirectory() as tmp:
        index = os.path.join(tmp, "index")
        _git(root, index, "add", "--force", "--", f"context/{name}")
        tree = _git(root, index, "write-tree")
    commit = _git(root, None, *IDENTITY, "commit-tree", tree, "-m", f"context of {name}")
    _git(root, None, "update-ref", REF_PREFIX + name, commit)
    return REF_PREFIX + name


def publish(root, name):
    """Push the story's saved context and its ship/* branch to origin; return what was pushed.

    The context ref is replaced on the remote, since each save is a new commit. A repository
    without an origin remote pushes nothing.
    """
    if not _has_remote(root):
        return []
    ref = REF_PREFIX + name
    pushed = [f"+{ref}:{ref}"]
    branch = _git(root, None, "rev-parse", "--abbrev-ref", "HEAD")
    if branch.startswith(BRANCH_PREFIX):
        pushed.append(f"{branch}:{branch}")
    _git(root, None, "push", "--quiet", REMOTE, *pushed)
    return pushed


def restore(root, name):
    """Write the saved context/<name> into the worktree at root; return False when nothing is saved.

    A context this clone does not have is fetched from origin first, when origin has it.
    """
    ref = REF_PREFIX + name
    known = subprocess.run(["git", "-C", root, "rev-parse", "--verify", "--quiet", ref], capture_output=True, text=True)
    if known.returncode not in (0, 1):
        raise StoreError(f"git rev-parse failed: {known.stderr.strip()}")
    if known.returncode == 1:
        if not (_has_remote(root) and _git(root, None, "ls-remote", REMOTE, ref)):
            return False
        _git(root, None, "fetch", "--quiet", REMOTE, f"+{ref}:{ref}")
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
