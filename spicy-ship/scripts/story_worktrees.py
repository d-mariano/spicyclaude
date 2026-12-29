"""Find and remove the worktrees that hold a fleet's story branches."""

import subprocess
from pathlib import Path

from fleet_plan import FleetError

BRANCH_REF = "refs/heads/"
HARNESS_BRANCH_PREFIX = "worktree-"


def holders(repo):
    """Map each branch checked out in a linked worktree to that worktree's path; the main checkout is left out."""
    found = {}
    blocks = git(repo, "worktree", "list", "--porcelain").split("\n\n")
    for block in blocks[1:]:
        fields = dict(line.split(" ", 1) for line in block.splitlines() if " " in line)
        if fields.get("branch", "").startswith(BRANCH_REF):
            found[fields["branch"][len(BRANCH_REF):]] = fields["worktree"]
    return found


def remove(repo, worktree):
    """Remove a worktree, locked or not, with what is uncommitted in it and the empty branch the harness made for it."""
    git(repo, "worktree", "remove", "--force", "--force", worktree)
    leftover = HARNESS_BRANCH_PREFIX + Path(worktree).name
    if git(repo, "for-each-ref", BRANCH_REF + leftover):
        git(repo, "branch", "-D", leftover)


def git(repo, *args):
    """Run git in repo and return its output; a failure raises FleetError."""
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise FleetError(f"git {' '.join(args[:2])} failed: {result.stderr.strip()}")
    return result.stdout.strip()
