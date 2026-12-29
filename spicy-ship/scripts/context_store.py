#!/usr/bin/env python3
"""Keep a story's context folder in git, so it outlives the checkout it was written in.

A story-runner's context folder is untracked and lives in a worktree the harness may remove, and
ship-it's lives in the main checkout, which a cloud session loses. As a PostToolUse hook
(`context_store.py hook`) this saves the folder to refs/ship-context/<name> each time a file in it
is written: in a worktree any story's folder, in the main checkout a numbered one while a ship/*
branch is checked out.
`context_store.py restore <name>`, run from the checkout's root, writes the saved folder back.

When the repository has an origin remote the story also outlives the machine: each time the
story's state, progress or a reply file is written, the hook pushes the saved context and the story's
ship/* branch, and restore first brings both up to date with origin. On origin the context is
the branch ship-context/<name>, because a cloud session may push branches and nothing else.
Each save is a child of the one before it and nothing is force-pushed, so a machine with old
progress cannot replace newer.

A hook that fails exits 2, which is the exit code the harness shows to the agent that made the
write; any other code would reach nobody in an unattended run.
"""

import json
import os
import re
import subprocess
import sys
import tempfile

REF_PREFIX = "refs/ship-context/"
CONTEXT_FILE = re.compile(r"^(?P<root>.*/\.claude/worktrees/[^/]+)/context/(?P<name>[^/]+)/.+")
MAIN_CONTEXT_FILE = re.compile(r"^(?P<root>.+)/context/(?P<name>[0-9]{3,}-[^/]+)/[^/]+$")
MARKER = "story.md"
MILESTONE = re.compile(r"ship-state\.json|progress-.*\.md|reply-.*\.json")
REMOTE = "origin"
BRANCH_REF = "refs/heads/"
BRANCH_PREFIX = "ship/"
REMOTE_TIMEOUT = 60
IDENTITY = ("-c", "user.name=spicy-ship", "-c", "user.email=spicy-ship@localhost")


class StoreError(Exception):
    """Raised when git refuses a save or a restore. Never swallowed."""


def remote_ref(ref):
    """Return the branch on origin that holds a saved ref: refs/ship-context/x is ship-context/x there."""
    return BRANCH_REF + ref.removeprefix("refs/")


def commit_paths(root, ref, paths, message):
    """Commit the given paths under root to ref, as a child of what ref held, and return ref."""
    with tempfile.TemporaryDirectory() as tmp:
        index = os.path.join(tmp, "index")
        git(root, index, "add", "--force", "--", *paths)
        tree = git(root, index, "write-tree")
    parent = ("-p", ref) if _exists(root, ref) else ()
    commit = git(root, None, *IDENTITY, "commit-tree", tree, *parent, "-m", message)
    git(root, None, "update-ref", ref, commit)
    return ref


def save(root, name):
    """Save context/<name> under the worktree at root to the story's ref and return the ref."""
    return commit_paths(root, REF_PREFIX + name, [f"context/{name}"], f"context of {name}")


def publish(root, name):
    """Push the story's saved context and its ship/* branch to origin; return what was pushed.

    The two land together or not at all, so the context on origin matches the branch there. If
    origin refuses them together, the branch is pushed alone, so the story's commits are safe,
    and the failure is raised. A repository without an origin remote pushes nothing.
    """
    if not has_remote(root):
        return []
    ref = REF_PREFIX + name
    pushed = [f"{ref}:{remote_ref(ref)}"]
    branch = _story_branch(root)
    if not branch:
        push(root, *pushed)
        return pushed
    pushed.append(f"{branch}:{branch}")
    try:
        push(root, *pushed)
    except StoreError as exc:
        push(root, pushed[1])
        raise StoreError(f"pushed {branch} without its saved context: {exc}") from exc
    return pushed


def push(root, *refspecs):
    """Push refspecs to origin, all or none, never forced and without the repository's push hooks."""
    remote_git(root, "push", "--quiet", "--atomic", "--no-verify", REMOTE, *refspecs)


def restore(root, name):
    """Write the saved context/<name> into the worktree at root; return False when nothing is saved.

    With an origin remote, the checked-out ship/* branch and the context are brought up to date
    first. When origin cannot be reached, says so on stderr and uses what is saved here.
    """
    ref = REF_PREFIX + name
    refs = remote_refs(root)
    if refs is not None:
        _update_branch(root, refs)
    take_newer(root, ref, refs)
    if not _exists(root, ref):
        return False
    write_out(root, ref)
    return True


def remote_refs(root):
    """Return the names of origin's refs, or None when there is no origin or it cannot be reached."""
    if not has_remote(root):
        return None
    try:
        listed = remote_git(root, "ls-remote", REMOTE)
    except StoreError as exc:
        print(f"context_store: origin not reached, using what is saved here: {exc}", file=sys.stderr)
        return None
    return {line.split("\t")[1] for line in listed.splitlines()}


def newer_on_origin(root, ref, refs):
    """Fetch origin's copy of ref and return its commit, or None unless it holds more than the one here.

    refs is what remote_refs returned. When both moved on from the last push, another machine
    continued the work, so origin's wins.
    """
    source = remote_ref(ref)
    if refs is None or source not in refs:
        return None
    remote_git(root, "fetch", "--quiet", REMOTE, source)
    if _exists(root, ref) and _is_ancestor(root, "FETCH_HEAD", ref):
        return None
    return git(root, None, "rev-parse", "FETCH_HEAD")


def take_newer(root, ref, refs):
    """Move ref to origin's copy when that is newer; return whether it moved."""
    commit = newer_on_origin(root, ref, refs)
    if commit is None:
        return False
    git(root, None, "update-ref", ref, commit)
    return True


def write_out(root, ref):
    """Write every file saved in ref into the working tree at root, over what is there."""
    with tempfile.TemporaryDirectory() as tmp:
        index = os.path.join(tmp, "index")
        git(root, index, "read-tree", ref)
        git(root, index, "checkout-index", "--all", "--force")


def save_from_event(event):
    """Save the story context folder a Write or Edit hook event touched and return its ref.

    Any other file returns None: one outside a checkout's context/<name>/, or in a folder
    that holds no story.md and so is not a story's context. A write of the story's state,
    progress or a reply file also publishes the story.
    """
    path = event.get("tool_input", {}).get("file_path") or ""
    match = CONTEXT_FILE.match(path) or _in_main_checkout(path)
    if not match or not os.path.isfile(os.path.join(match["root"], "context", match["name"], MARKER)):
        return None
    ref = save(match["root"], match["name"])
    if MILESTONE.fullmatch(os.path.basename(path)):
        publish(match["root"], match["name"])
    return ref


def _in_main_checkout(path):
    """Match a file in a story's folder at the top of a checkout that is on a ship/* branch."""
    match = MAIN_CONTEXT_FILE.match(path)
    if not match or not os.path.exists(os.path.join(match["root"], ".git")):
        return None
    return match if _story_branch(match["root"]) else None


def has_remote(root):
    """Return whether the repository at root has an origin remote."""
    return REMOTE in git(root, None, "remote").split()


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


def _update_branch(root, refs):
    """Fast-forward the checked-out ship/* branch to origin's; raise when the two have diverged."""
    branch = _story_branch(root)
    if not branch or BRANCH_REF + branch not in refs:
        return
    remote_git(root, "fetch", "--quiet", REMOTE, BRANCH_REF + branch)
    if _is_ancestor(root, "FETCH_HEAD", "HEAD"):
        return
    if not _is_ancestor(root, "HEAD", "FETCH_HEAD"):
        raise StoreError(f"{branch} here and on {REMOTE} both have commits the other lacks; keep one and delete the other")
    git(root, None, "merge", "--quiet", "--ff-only", "FETCH_HEAD")


def _story_branch(root):
    branch = git(root, None, "branch", "--show-current")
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


def git(root, index, *args):
    """Run a git command in root, on its own index file when one is given, and return its output."""
    env = dict(os.environ, GIT_INDEX_FILE=index) if index else None
    result = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, env=env)
    if result.returncode != 0:
        raise StoreError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def main(argv=None):
    """CLI entry point: `hook` reads a hook event from stdin, `restore <name>` runs in a worktree root.

    A failed hook exits 2 and any other failure exits 1.
    """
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
        return 2 if argv == ["hook"] else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
