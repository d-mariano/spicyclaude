#!/usr/bin/env python3
"""List which finished stories of a fleet will conflict when their pull requests merge.

Merges every two unmerged stories that are not stacked on each other, in memory, and prints a JSON
list of the pairs that touch the same files: {"stories": [first, second], "conflicts": [files git
cannot merge], "shared": [files both change that merge cleanly but deserve a look]}. A file
already listed for the stories below a pair is not repeated for it. No branch, index or file in
the working tree changes. A branch that is neither here nor among origin's exits 1.
"""

import argparse
import json
import subprocess
import sys
from itertools import combinations
from pathlib import Path

from fleet_plan import FleetError, decide
from story_worktrees import git


def compare(manifest, repo="."):
    """Return the pairs of finished, unmerged stories that touch the same files, in manifest order."""
    decide(manifest)
    below = {}
    for story in manifest["stories"]:
        below[story["id"]] = {story["id"]}.union(*(below[dep] for dep in story["depends_on"]))
    waiting = [story for story in manifest["stories"] if story["status"] == "done" and not story.get("merged")]
    commits = {story["id"]: _commit(story["branch"], repo) for story in waiting}
    pairs = []
    for first, second in combinations(commits, 2):
        if first in below[second]:
            continue
        lower = [pair for pair in pairs if _is_below(pair["stories"], first, second, below)]
        told = {file for pair in lower for file in pair["conflicts"]}
        conflicts = [file for file in _conflicts(commits[first], commits[second], repo) if file not in told]
        told.update(conflicts, *(pair["shared"] for pair in lower))
        shared = [file for file in _shared(commits[first], commits[second], repo) if file not in told]
        if conflicts or shared:
            pairs.append({"stories": [first, second], "conflicts": conflicts, "shared": shared})
    return pairs


def _is_below(pair, first, second, below):
    one, other = pair
    return (one in below[first] and other in below[second]) or (one in below[second] and other in below[first])


def _commit(branch, repo):
    """Return the commit of a branch here, or of origin's copy when there is none here."""
    for ref in (f"refs/heads/{branch}", f"refs/remotes/origin/{branch}"):
        found = git(repo, "for-each-ref", "--format=%(objectname)", ref)
        if found:
            return found
    raise FleetError(f"{branch} is not in this clone; fetch it first")


def _conflicts(one, other, repo):
    """Return the files git cannot merge between two commits."""
    command = ["git", "-C", str(repo), "merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", one, other]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode not in (0, 1):
        raise FleetError(f"git merge-tree failed: {result.stderr.strip()}")
    return sorted(filter(None, result.stdout.split("\0")[1:]))


def _shared(one, other, repo):
    """Return the files both commits changed since they parted."""
    base = git(repo, "merge-base", one, other)
    changed = [set(git(repo, "diff", "--name-only", "-z", base, tip).split("\0")) for tip in (one, other)]
    return sorted(filter(None, changed[0] & changed[1]))


def main(argv=None):
    """CLI entry point: print the pairs as JSON; exit 1 with the reason on a failure."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", help="the fleet manifest JSON")
    parser.add_argument("--repo", default=".", help="the repository, by default the current folder")
    args = parser.parse_args(argv)
    try:
        pairs = compare(json.loads(Path(args.manifest).read_text()), args.repo)
    except (FleetError, OSError, json.JSONDecodeError) as exc:
        print(f"fleet_conflicts: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(pairs))
    return 0


if __name__ == "__main__":
    sys.exit(main())
