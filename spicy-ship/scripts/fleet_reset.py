#!/usr/bin/env python3
"""Reset a fleet so its manifest can run again from the start.

For every story of the manifest that was started: removes the worktree that holds its branch,
with whatever is uncommitted in it and the empty worktree-* branch the harness made for it, and
deletes its saved context ref, here and on the origin remote when there is one. Then sets every story
back to pending without its bookkeeping keys and deletes the ship-config.json beside the
manifest. Branches are never deleted: the commits on them are the stories' work, and the next
run numbers its stories past them. Prints what it removed and the branches it left, here and
on origin, as JSON.
A manifest whose statuses contradict each other is reset all the same. Run from the repository
root. A manifest that is not a list of stories, and git failures, exit 2.
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from context_store import REF_PREFIX, REMOTE
from fleet_plan import BOOKKEEPING_KEYS, FleetError

BRANCH_REF = "refs/heads/"
HARNESS_BRANCH_PREFIX = "worktree-"


def reset(manifest_path, repo="."):
    """Reset the fleet at manifest_path in the repository at repo and return what was done."""
    path = Path(manifest_path)
    manifest = _load(path)
    started = [story for story in _stories(manifest) if "branch" in story]
    names = [story["branch"] for story in started]
    holders = _worktrees(repo)
    remote = _remote_refs(repo, started)
    worktrees, refs = [], []
    for story in started:
        holder = holders.get(story["branch"])
        if holder:
            _git(repo, "worktree", "remove", "--force", "--force", holder)
            worktrees.append(holder)
            leftover = HARNESS_BRANCH_PREFIX + Path(holder).name
            if _git(repo, "for-each-ref", BRANCH_REF + leftover):
                _git(repo, "branch", "-D", leftover)
        ref = REF_PREFIX + story.get("context", "")
        if "context" in story and _git(repo, "for-each-ref", ref):
            _git(repo, "update-ref", "-d", ref)
            refs.append(ref)
        if "context" in story and ref in remote:
            _git(repo, "push", "--quiet", REMOTE, "--delete", ref)
            refs.append(f"{REMOTE} {ref}")
    for story in manifest["stories"]:
        for key in BOOKKEEPING_KEYS:
            story.pop(key, None)
        story["status"] = "pending"
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    config = path.parent / "ship-config.json"
    config.unlink(missing_ok=True)
    branches = [name for name in names if _git(repo, "for-each-ref", BRANCH_REF + name)]
    return {
        "worktrees_removed": worktrees,
        "context_refs_deleted": refs,
        "branches_left": branches,
        "remote_branches_left": [name for name in names if BRANCH_REF + name in remote],
    }


def _remote_refs(repo, started):
    """Return the stories' branch and context refs that exist on origin; none without an origin."""
    if not started or REMOTE not in _git(repo, "remote").split():
        return set()
    wanted = [BRANCH_REF + story["branch"] for story in started]
    wanted += [REF_PREFIX + story["context"] for story in started if "context" in story]
    listed = _git(repo, "ls-remote", REMOTE, *wanted)
    return {line.split("\t")[1] for line in listed.splitlines()}


def _stories(manifest):
    """Return the manifest's stories; only the shape is checked, so a fleet in any state can be reset."""
    stories = manifest.get("stories") if isinstance(manifest, dict) else None
    if not isinstance(stories, list) or not all(isinstance(story, dict) for story in stories):
        raise FleetError("manifest must be a JSON object with a list of story objects")
    return stories


def _load(path):
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise FleetError(f"{path}: {exc}") from exc


def _worktrees(repo):
    """Map each branch checked out in a linked worktree to that worktree's path; the main checkout is left out."""
    holders = {}
    blocks = _git(repo, "worktree", "list", "--porcelain").split("\n\n")
    for block in blocks[1:]:
        fields = dict(line.split(" ", 1) for line in block.splitlines() if " " in line)
        if fields.get("branch", "").startswith(BRANCH_REF):
            holders[fields["branch"][len(BRANCH_REF):]] = fields["worktree"]
    return holders


def _git(repo, *args):
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise FleetError(f"git {' '.join(args[:2])} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def main(argv=None):
    """CLI entry point: print what the reset did as JSON; exit 2 on a contract violation or a git failure."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", help="the fleet manifest JSON")
    args = parser.parse_args(argv)
    try:
        result = reset(args.manifest)
    except FleetError as exc:
        print(f"fleet_reset: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
