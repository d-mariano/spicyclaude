#!/usr/bin/env python3
"""Open the pull request of a finished fleet story, and record the ones that were merged.

`fleet_pr.py open <manifest> <story id>` pushes the story's branch, opens its pull request on the
branch the plan stacks it on, marks the story done in the manifest, saves the fleet's state and
removes the story's worktree. A pull request opened on top of another story's is linked with it as
a GitHub stack; a refused link is a warning and the story stays done. The title and body are read from pr-title.txt and pr-body.md in the
story's context folder and never pass through a shell. If the push or the pull request fails, the
story is marked blocked with the reason, its worktree stays, and the exit code is 1. With --no-pr
the story is only marked done.

`fleet_pr.py merged <manifest>` looks up every done story with an open pull request, marks the
merged ones and deletes their saved contexts, here and on origin. Until then a story's saved
context is kept, since review notes on its pull request may need it.

Both print what they did as JSON. Anything that failed without changing the outcome is in
`warnings`. Run from the repository root.
"""

import argparse
import json
import sys
from pathlib import Path

import fleet_stack
import fleet_store
import story_worktrees
from context_store import REF_PREFIX, StoreError, git, has_remote, push, remote_git, remote_ref, remote_refs
from fleet_plan import FleetError, chains, decide
from fleet_stack import gh

TITLE, BODY = "pr-title.txt", "pr-body.md"


def open_pr(manifest_path, story_id, repo=".", *, no_pr=False):
    """Finish a story and return {"story", "pr", "stack", "warnings"}; raise FleetError after marking it blocked."""
    path = Path(manifest_path)
    manifest = _load(path)
    bases = {run["story"]: run["base"] for run in decide(manifest)["active"]}
    if story_id not in bases:
        raise FleetError(f"story {story_id!r} is not a started story of {path}")
    story = next(entry for entry in manifest["stories"] if entry["id"] == story_id)
    link, stack, warnings = None, None, []
    if not no_pr:
        try:
            worktree, link = _publish(story, bases[story_id], repo)
        except (FleetError, StoreError) as exc:
            story.update(status="blocked", blocked_reason=str(exc))
            unsaved = "".join(f"; {warning}" for warning in _store(path, manifest, repo))
            raise FleetError(f"story {story_id!r} is blocked: {exc}{unsaved}") from exc
        story["pr"] = link
        story.pop("worktree", None)
    story["status"] = "done"
    if link:
        stack, warnings = _stack(manifest, story_id, repo)
    warnings += _store(path, manifest, repo)
    if link:
        try:
            story_worktrees.remove(repo, worktree)
        except FleetError as exc:
            warnings.append(f"the worktree {worktree} is still there: {exc}")
    return {"story": story_id, "pr": link, "stack": stack, "warnings": warnings}


def record_merged(manifest_path, repo="."):
    """Mark the done stories whose pull request was merged, drop their contexts and return {"merged", "warnings"}."""
    path = Path(manifest_path)
    manifest = _load(path)
    decide(manifest)
    merged, warnings = [], []
    for story in manifest["stories"]:
        if story["status"] != "done" or not story.get("pr") or story.get("merged"):
            continue
        number = story["pr"].rstrip("/").rsplit("/", 1)[-1]
        try:
            if gh(repo, f"repos/{{owner}}/{{repo}}/pulls/{number}", "--jq", ".merged") == "true":
                story["merged"] = True
                merged.append(story)
        except FleetError as exc:
            warnings.append(f"story {story['id']!r}: {exc}")
    if merged:
        warnings += _store(path, manifest, repo) + _drop_contexts(merged, str(repo))
    return {"merged": [story["id"] for story in merged], "warnings": warnings}


def _publish(story, base, repo):
    """Push the story's branch and open its pull request; return its worktree and the link."""
    branch = story["branch"]
    worktree = story_worktrees.holders(repo).get(branch)
    if worktree is None:
        raise FleetError(f"no worktree holds {branch}, so its {BODY} is not here")
    context = Path(worktree) / "context" / story.get("context", "")
    title = _read(context / TITLE)
    _read(context / BODY)
    push(str(repo), f"refs/heads/{branch}:refs/heads/{branch}")
    link = gh(
        repo, "repos/{owner}/{repo}/pulls", "-f", f"title={title}", "-f", f"head={branch}", "-f", f"base={base}",
        "-F", f"body=@{context / BODY}", "--jq", ".html_url",
    )
    return worktree, link


def _stack(manifest, story_id, repo):
    """Link the chain that ends at a story as a GitHub stack; return its number and a warning when refused."""
    line = next(line for line in chains(manifest) if line[-1] == story_id)
    if len(line) < 2:
        return None, []
    try:
        return fleet_stack.link_chain(manifest, line, repo), []
    except FleetError as exc:
        return None, [f"the chain {', '.join(line)} is not linked as a stack: {exc}"]


def _drop_contexts(stories, repo):
    """Delete the stories' saved contexts here and on origin; return a warning for each that stayed."""
    warnings = []
    listed = remote_refs(repo) if has_remote(repo) else ()
    if listed is None:
        warnings.append("origin was not reached, so the saved contexts of the merged stories are left there")
    for story in stories:
        if "context" not in story:
            continue
        ref = REF_PREFIX + story["context"]
        if git(repo, None, "for-each-ref", ref):
            git(repo, None, "update-ref", "-d", ref)
        if remote_ref(ref) not in (listed or ()):
            continue
        try:
            remote_git(repo, "push", "--quiet", "--no-verify", "origin", "--delete", remote_ref(ref))
        except StoreError as exc:
            warnings.append(f"{remote_ref(ref).removeprefix('refs/heads/')} is left on origin: {exc}")
    return warnings


def _store(path, manifest, repo):
    """Write the manifest and save the fleet's state; return a warning when the save failed."""
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    try:
        fleet_store.save(path, repo)
    except StoreError as exc:
        return [f"fleet state: {exc}"]
    return []


def _read(path):
    try:
        text = path.read_text().strip()
    except OSError as exc:
        raise FleetError(f"{path}: {exc}") from exc
    if not text:
        raise FleetError(f"{path} is empty")
    return text


def _load(path):
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise FleetError(f"{path}: {exc}") from exc


def main(argv=None):
    """CLI entry point: print what was done as JSON; exit 1 with the reason on a failure."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    opening = commands.add_parser("open", help="open the pull request of a finished story")
    opening.add_argument("manifest")
    opening.add_argument("story", help="the story's id")
    opening.add_argument("--no-pr", action="store_true", help="only mark the story done")
    merging = commands.add_parser("merged", help="record the stories whose pull request was merged")
    merging.add_argument("manifest")
    args = parser.parse_args(argv)
    try:
        if args.command == "open":
            result = open_pr(args.manifest, args.story, no_pr=args.no_pr)
        else:
            result = record_merged(args.manifest)
    except (FleetError, StoreError) as exc:
        print(f"fleet_pr: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
