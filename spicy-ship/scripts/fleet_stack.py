#!/usr/bin/env python3
"""Link a fleet's chains of pull requests as GitHub stacks, and report on them.

A chain is a line of finished, unmerged stories, each pull request opened on the branch of the one
below. GitHub shows and merges such a line as one stack only when told that it is one.

`fleet_stack.py <manifest>` links every chain of two or more stories that is not in a stack yet
and prints {"stacks": [...], "overlaps": [...]} as JSON. Each stack names its stories and pull
requests from bottom to top, GitHub's number for it or why it was not linked, whether it is one
straight line of commits, how many commits the trunk has that it lacks, and the files where it
conflicts with the trunk. `overlaps` lists the files two chains both changed. Run from the
repository root. Nothing here merges a pull request.
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from context_store import StoreError, has_remote, remote_git
from fleet_conflicts import commit, compare, conflicts
from fleet_plan import FleetError, chains
from story_worktrees import git

STACKS = "repos/{owner}/{repo}/stacks"
API_VERSION = "X-GitHub-Api-Version: 2026-03-10"


def link(numbers, repo="."):
    """Put the pull requests, listed from bottom to top, in one GitHub stack and return its number.

    The pull requests on top are added to the stack a lower one is in, or a new stack is made of
    them all. Raises FleetError when GitHub refuses, or when a lower pull request already has
    another on top of it in its stack, since a stack is one line.
    """
    held = _stack_of(numbers[-1], repo)
    if held:
        return held["number"]
    for index in range(len(numbers) - 2, -1, -1):
        held = _stack_of(numbers[index], repo)
        if held is None:
            continue
        if held["pull_requests"][-1]["number"] != numbers[index]:
            raise FleetError(
                f"pull request {numbers[index]} already has another on top of it in stack {held['number']}, "
                "and a stack is one line"
            )
        return _post(f"{STACKS}/{held['number']}/add", numbers[index + 1:], repo)
    return _post(STACKS, numbers, repo)


def link_chain(manifest, line, repo="."):
    """Link the pull requests of a chain of story ids and return the stack's number."""
    by_id = {story["id"]: story for story in manifest["stories"]}
    return link([_number(by_id[sid]) for sid in line], repo)


def report(manifest, repo="."):
    """Link the chains that are not linked yet and return {"stacks": [...], "overlaps": [...]}."""
    by_id = {story["id"]: story for story in manifest["stories"]}
    lines = chains(manifest)
    fetch([by_id[sid]["branch"] for line in lines for sid in line], repo)
    trunk = commit(manifest["trunk"], repo)
    stacks = []
    for line in (line for line in lines if len(line) > 1):
        entry = {"stories": line, "pull_requests": [by_id[sid].get("pr") for sid in line], "stack": None, "not_linked": None}
        try:
            entry["stack"] = link_chain(manifest, line, repo)
        except FleetError as exc:
            entry["not_linked"] = str(exc)
        stacks.append(entry | _shape([by_id[sid]["branch"] for sid in line], trunk, repo))
    return {"stacks": stacks, "overlaps": compare(manifest, repo)}


def gh(repo, *args, body=None):
    """Call the GitHub API through gh, without a shell, and return what it printed; body is sent as JSON."""
    command = ["gh", "api", *args, *(("--input", "-") if body is not None else ())]
    try:
        result = subprocess.run(
            command, cwd=repo, capture_output=True, text=True, input=None if body is None else json.dumps(body),
        )
    except OSError as exc:
        raise FleetError(f"gh cannot run: {exc}") from exc
    if result.returncode != 0:
        raise FleetError(f"gh api failed: {' '.join(filter(None, (result.stderr.strip(), result.stdout.strip())))}")
    return result.stdout.strip()


def _stack_of(number, repo):
    """Return the open stack that holds a pull request, or None."""
    listed = _parse(gh(repo, "-H", API_VERSION, f"{STACKS}?pull_request={number}"))
    return next((stack for stack in listed if stack.get("open", True)), None)


def _post(path, numbers, repo):
    return _parse(gh(repo, "-H", API_VERSION, "-X", "POST", path, body={"pull_requests": numbers}))["number"]


def _parse(text):
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise FleetError(f"GitHub's answer was not JSON: {text[:200]}") from exc


def _number(story):
    """Return the number of a story's pull request from its link."""
    last = story.get("pr", "").rstrip("/").rsplit("/", 1)[-1]
    if not last.isdigit():
        raise FleetError(f"story {story['id']!r} has no pull request")
    return int(last)


def _shape(branches, trunk, repo):
    """Say whether a chain's branches are one line of commits, and how it stands against the trunk."""
    tips = [commit(branch, repo) for branch in branches]
    why = []
    merges = git(repo, "rev-list", "--merges", f"{trunk}..{tips[-1]}").split()
    if merges:
        why.append(f"{len(merges)} merge commit(s) inside it, the newest {merges[0][:7]}")
    for lower, upper, tip, above in zip(branches, branches[1:], tips, tips[1:]):
        if git(repo, "rev-list", "--count", f"{above}..{tip}") != "0":
            why.append(f"{upper} does not hold the tip of {lower}")
    return {
        "straight": not why,
        "not_straight": why,
        "behind_trunk": int(git(repo, "rev-list", "--count", f"{tips[-1]}..{trunk}")),
        "trunk_conflicts": conflicts(trunk, tips[-1], repo),
    }


def fetch(branches, repo):
    """Bring origin's copies of the branches into this clone as remote branches, where origin can be reached."""
    if not branches or not has_remote(str(repo)):
        return
    try:
        remote_git(str(repo), "fetch", "--quiet", "origin", *(f"+refs/heads/{name}:refs/remotes/origin/{name}" for name in branches))
    except StoreError:
        return


def main(argv=None):
    """CLI entry point: print the stacks and overlaps as JSON; exit 1 with the reason on a failure."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", help="the fleet manifest JSON")
    args = parser.parse_args(argv)
    try:
        result = report(json.loads(Path(args.manifest).read_text()))
    except (FleetError, OSError, json.JSONDecodeError) as exc:
        print(f"fleet_stack: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
