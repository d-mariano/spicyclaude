#!/usr/bin/env python3
"""Reset a fleet so its manifest can run again from the start.

For every story that was started, in the manifest or in the fleet's saved state, here or on
origin: removes the worktree that holds its branch, with whatever is uncommitted in it and the
empty worktree-* branch the harness made for it, and deletes its saved context ref. Then sets every story back to pending without its bookkeeping
keys and deletes the ship-config.json beside the manifest. Last, when there is an origin
remote, saves the reset manifest there and deletes the saved contexts' branches; a failure on
origin is reported and leaves the reset standing. Story branches are never deleted: the commits on them are the stories' work, and the next
run numbers its stories past them. Prints what it removed and the branches it left, here and
on origin, as JSON.
A manifest whose statuses contradict each other is reset all the same. Run from the repository
root. A manifest that is not a list of stories, and git failures, exit 2.
"""

import argparse
import json
import sys
from pathlib import Path

import fleet_store
import story_worktrees
from context_store import REF_PREFIX, REMOTE, StoreError, remote_git, remote_ref
from fleet_plan import BOOKKEEPING_KEYS, FleetError
from story_worktrees import BRANCH_REF, git


def reset(manifest_path, repo="."):
    """Reset the fleet at manifest_path in the repository at repo and return what was done."""
    path = Path(manifest_path)
    manifest = _load(path)
    started = [story for story in _stories(manifest) if "branch" in story]
    saved, failures = _saved(repo, path)
    known = {story["branch"] for story in started}
    started += [story for story in saved or [] if "branch" in story and story["branch"] not in known]
    names = [story["branch"] for story in started]
    holders = story_worktrees.holders(repo)
    worktrees, refs = [], []
    for story in started:
        holder = holders.get(story["branch"])
        if holder:
            story_worktrees.remove(repo, holder)
            worktrees.append(holder)
        ref = REF_PREFIX + story.get("context", "")
        if "context" in story and git(repo, "for-each-ref", ref):
            git(repo, "update-ref", "-d", ref)
            refs.append(ref)
    contexts = [REF_PREFIX + story["context"] for story in started if "context" in story]
    for story in manifest["stories"]:
        for key in BOOKKEEPING_KEYS:
            story.pop(key, None)
        story["status"] = "pending"
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    config = path.parent / "ship-config.json"
    config.unlink(missing_ok=True)
    branches = [name for name in names if git(repo, "for-each-ref", BRANCH_REF + name)]
    return {
        "worktrees_removed": worktrees,
        "context_refs_deleted": refs,
        "branches_left": branches,
        **_reset_remote(repo, path, names, contexts, failures),
    }


def _saved(repo, path):
    """Return the stories of the fleet saved here or on origin, None when nothing is, and any failures.

    A new clone's manifest is the one on the trunk, where nothing has started; the run it has to
    reset is the saved one. The fleet's ref is brought up to date, so the reset can be saved on top.
    """
    try:
        saved = fleet_store.adopt(path, repo)
    except StoreError as exc:
        return None, [f"fleet state: {exc}"]
    return (None if saved is None else _stories(saved)), []


def _reset_remote(repo, path, names, contexts, failures):
    """Save the reset manifest to origin and delete the contexts there.

    Returns what was deleted, the story branches left and any failures, those given included.
    """
    done = {"remote_context_refs_deleted": [], "remote_branches_left": [], "remote_failures": failures}
    if not names or REMOTE not in git(repo, "remote").split():
        return done
    try:
        fleet_store.save(path, repo)
    except StoreError as exc:
        done["remote_failures"].append(f"fleet state: {exc}")
    try:
        listed = remote_git(str(repo), "ls-remote", REMOTE)
    except StoreError as exc:
        done["remote_failures"].append(str(exc))
        return done
    remote = {line.split("\t")[1] for line in listed.splitlines()}
    done["remote_branches_left"] = [name for name in names if BRANCH_REF + name in remote]
    for ref in contexts:
        if remote_ref(ref) not in remote:
            continue
        try:
            remote_git(str(repo), "push", "--quiet", "--no-verify", REMOTE, "--delete", remote_ref(ref))
            done["remote_context_refs_deleted"].append(ref)
        except StoreError as exc:
            done["remote_failures"].append(f"{ref}: {exc}")
    return done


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
