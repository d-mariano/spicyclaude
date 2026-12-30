"""Find the files that finished chains of a fleet both changed, and those git cannot merge.

A chain is a line of finished, unmerged stories stacked on each other. Every two chains are merged
in memory at their top stories: no branch, index or file in the working tree changes.
"""

import subprocess
from itertools import combinations

from fleet_plan import FleetError, chains
from story_worktrees import git


def compare(manifest, repo="."):
    """Return the pairs of chains that changed the same files, in manifest order.

    Each pair is {"chains": [ids of one, ids of the other], "conflicts": [files git cannot merge],
    "shared": [files both changed that merge cleanly]}. A branch that is neither here nor among
    origin's raises FleetError.
    """
    by_id = {story["id"]: story for story in manifest["stories"]}
    tops = [(line, commit(by_id[line[-1]]["branch"], repo)) for line in chains(manifest)]
    pairs = []
    for (first, one), (second, other) in combinations(tops, 2):
        clashing = conflicts(one, other, repo)
        both = [file for file in shared(one, other, repo) if file not in clashing]
        if clashing or both:
            pairs.append({"chains": [first, second], "conflicts": clashing, "shared": both})
    return pairs


def commit(branch, repo):
    """Return the commit of a branch here, or of origin's copy when there is none here."""
    for ref in (f"refs/heads/{branch}", f"refs/remotes/origin/{branch}"):
        found = git(repo, "for-each-ref", "--format=%(objectname)", ref)
        if found:
            return found
    raise FleetError(f"{branch} is not in this clone; fetch it first")


def conflicts(one, other, repo):
    """Return the files git cannot merge between two commits."""
    command = ["git", "-C", str(repo), "merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", one, other]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode not in (0, 1):
        raise FleetError(f"git merge-tree failed: {result.stderr.strip()}")
    return sorted(filter(None, result.stdout.split("\0")[1:]))


def shared(one, other, repo):
    """Return the files both commits changed since they parted."""
    base = git(repo, "merge-base", one, other)
    changed = [set(git(repo, "diff", "--name-only", "-z", base, tip).split("\0")) for tip in (one, other)]
    return sorted(filter(None, changed[0] & changed[1]))
