#!/usr/bin/env python3
"""Move a fleet's finished chains onto the trunk before a new story builds on them.

A story that starts on a finished story's branch gets only what that branch holds. When the trunk
has moved on since, the new story lacks the trunk's commits, and merging the trunk into it puts a
merge commit in the chain, which GitHub then cannot merge as a stack.

`fleet_straighten.py <manifest>` finds each tree of finished, unmerged stories that is behind the
trunk and that a story not yet started builds on, replays every branch's own commits onto the
trunk in a throwaway worktree, and pushes the branches together with a lease, so a branch that
changed on origin meanwhile is left alone. The push skips the repository's push hooks, as every
push of a fleet does: a hook that runs checks or asks something would stop an unattended run. It
prints {"straightened": [...], "left": [...]} as JSON. A tree in `straightened` names its stories,
its branches and the pull requests whose commits were rewritten; a tree in `left` is unchanged,
with the reason. Tests are not run on the moved commits.
Run from the repository root.
"""

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import story_worktrees
from context_store import StoreError, has_remote, remote_git
from fleet_conflicts import commit
from fleet_plan import FleetError, stacks_on
from fleet_stack import fetch
from story_worktrees import git


class Left(Exception):
    """Raised with the reason a tree is left as it is."""


def straighten(manifest, repo="."):
    """Rebase the stale trees a new story builds on and return {"straightened": [...], "left": [...]}."""
    below = stacks_on(manifest)
    fetch([story["branch"] for story in manifest["stories"] if story["status"] == "done" and not story.get("merged")], repo)
    trunk = commit(manifest["trunk"], repo)
    done = {"straightened": [], "left": []}
    for tree in _trees(manifest["stories"], below):
        started = [story for story in tree if story["status"] != "pending"]
        if len(started) == len(tree) or git(repo, "rev-list", "--count", f"{commit(started[0]['branch'], repo)}..{trunk}") == "0":
            continue
        ids = [story["id"] for story in started]
        try:
            _move(started, below, _tips(manifest["stories"], repo), trunk, repo)
        except Left as exc:
            done["left"].append({"stories": ids, "why": str(exc)})
        else:
            done["straightened"].append({
                "stories": ids,
                "branches": [story["branch"] for story in started],
                "pull_requests": [story["pr"] for story in started if story.get("pr")],
            })
    return done


def _trees(stories, below):
    """Group the stories by the finished, unmerged story on the trunk that each builds on, in manifest order."""
    root, trees = {}, {}
    for story in stories:
        sid = story["id"]
        if below[sid] is None:
            if story["status"] != "done" or story.get("merged"):
                continue
            root[sid] = sid
        elif below[sid] in root:
            root[sid] = root[below[sid]]
        else:
            continue
        trees.setdefault(root[sid], []).append(story)
    return trees.values()


def _tips(stories, repo):
    """Map each story whose branch is in this clone to that branch's commit."""
    tips = {}
    for story in stories:
        try:
            tips[story["id"]] = commit(story.get("branch", ""), repo)
        except FleetError:
            continue
    return tips


def _move(started, below, old, trunk, repo):
    """Replay the branches of one tree onto the trunk and push them; raise Left when it cannot be done.

    old maps every story with a branch here to its tip. What a story depends on is not replayed
    with it, merged or not.
    """
    unfinished = [story for story in started if story["status"] != "done"]
    if unfinished:
        raise Left(f"story {unfinished[0]['id']!r} is still {unfinished[0]['status']}")
    absent = [story["branch"] for story in started if story["id"] not in old]
    if absent:
        raise Left(f"{absent[0]} is not in this clone")
    held = story_worktrees.holders(repo)
    new = {}
    with tempfile.TemporaryDirectory() as tmp:
        work = str(Path(tmp) / "straighten")
        git(repo, "worktree", "add", "--quiet", "--detach", work, trunk)
        try:
            for story in started:
                sid, branch = story["id"], story["branch"]
                if branch in held:
                    raise Left(f"{branch} is checked out in {held[branch]}")
                base = below[sid]
                under = [old[dep] for dep in story["depends_on"] if dep in old]
                new[sid] = _replay(work, old[sid], [trunk, *under], new[base] if base else trunk, branch)
        finally:
            git(repo, "worktree", "remove", "--force", work)
    if has_remote(str(repo)):
        leases = [f"--force-with-lease=refs/heads/{story['branch']}:{old[story['id']]}" for story in started]
        updates = [f"{new[story['id']]}:refs/heads/{story['branch']}" for story in started]
        try:
            remote_git(str(repo), "push", "--quiet", "--atomic", "--no-verify", *leases, "origin", *updates)
        except StoreError as exc:
            raise Left(f"origin refused the moved branches: {exc}") from exc
    for story in started:
        git(repo, "update-ref", f"refs/heads/{story['branch']}", new[story["id"]])


def _replay(work, tip, already, onto, branch):
    """Apply a branch's own commits, without its merges, on top of onto and return the new tip.

    A commit whose change the trunk already holds is passed over.
    """
    own = git(work, "rev-list", "--reverse", "--no-merges", tip, "--not", *already).split()
    git(work, "checkout", "--quiet", "--detach", onto)
    for each in own:
        picked = subprocess.run(["git", "-C", work, "cherry-pick", "--allow-empty", each], capture_output=True, text=True)
        if picked.returncode == 0:
            continue
        files = git(work, "diff", "--name-only", "--diff-filter=U").split()
        if files or git(work, "status", "--porcelain", "--untracked-files=no"):
            subprocess.run(["git", "-C", work, "cherry-pick", "--abort"], capture_output=True)
            where = f"conflicts in {', '.join(files)}" if files else picked.stderr.strip()
            raise Left(f"the commits of {branch} do not apply on the trunk: {where}")
        git(work, "cherry-pick", "--skip")
    return git(work, "rev-parse", "HEAD")


def main(argv=None):
    """CLI entry point: print what was moved and what was left as JSON; exit 1 with the reason on a failure."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", help="the fleet manifest JSON")
    args = parser.parse_args(argv)
    try:
        result = straighten(json.loads(Path(args.manifest).read_text()))
    except (FleetError, OSError, json.JSONDecodeError) as exc:
        print(f"fleet_straighten: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
