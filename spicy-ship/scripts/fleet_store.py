#!/usr/bin/env python3
"""Keep a fleet's manifest and config in git, so a fleet outlives the machine it ran on.

`fleet_store.py save <manifest>` commits the manifest and the ship-config.json beside it to
refs/ship-fleet/<name> and, where there is an origin remote, pushes that to the branch
ship-fleet/<name>. `fleet_store.py restore <manifest>` writes back what origin holds when it is
newer than what this clone saved, and otherwise leaves the files alone. A file here that the saved
fleet never held was edited since, usually by a commit to the trunk: restore then changes nothing
and fails, and `--keep=origin` or `--keep=here` says which one stands. Run both from the
repository root. Each save is a child of the one before it and nothing is force-pushed. Failures
exit 1 with the reason.
"""

import json
import re
import sys
from pathlib import Path

from context_store import (
    StoreError, commit_paths, git, has_remote, newer_on_origin, push, remote_ref, remote_refs, take_newer, write_out,
)

REF_PREFIX = "refs/ship-fleet/"
CONFIG = "ship-config.json"
COMMITTED = "Committed"


def ref_for(manifest, repo="."):
    """Return the ref that holds this manifest's fleet, named after the manifest's path in the repository."""
    try:
        relative = Path(manifest).resolve().relative_to(Path(repo).resolve())
    except ValueError as exc:
        raise StoreError(f"{manifest} is not inside the repository") from exc
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", relative.with_suffix("").as_posix()).strip("-")
    return REF_PREFIX + name


def save(manifest, repo="."):
    """Commit the manifest and its config to the fleet's ref, push it to origin, and return the ref.

    The commit is made before the push, so a refused push raises with the state saved here. Its
    message names the version of each file the checked-out branch holds, which is the one a new
    clone starts from and restore may replace.
    """
    root = str(Path(repo).resolve())
    ref = ref_for(manifest, root)
    paths = [path for path in _paths(manifest, root) if (Path(root) / path).is_file()]
    if not paths:
        raise StoreError(f"{manifest} does not exist")
    committed = [line.split()[2] for line in git(root, None, "ls-tree", "HEAD", "--", *paths).splitlines()]
    trailers = "\n".join(f"{COMMITTED}: {blob}" for blob in committed)
    commit_paths(root, ref, paths, f"fleet state\n\n{trailers}".strip())
    if has_remote(root):
        push(root, f"{ref}:{remote_ref(ref)}")
    return ref


def restore(manifest, repo="."):
    """Write origin's saved manifest and config over the local ones when origin's are newer; return whether it did.

    Raises, and changes nothing, when a local file is one the saved fleet never held.
    """
    root = str(Path(repo).resolve())
    ref = ref_for(manifest, root)
    commit = newer_on_origin(root, ref, remote_refs(root))
    if commit is None:
        return False
    paths = _paths(manifest, root)
    known = _versions(root, commit, paths)
    edited = [path for path in paths if (Path(root) / path).is_file() and git(root, None, "hash-object", path) not in known]
    if edited:
        raise StoreError(
            f"{' and '.join(edited)} was edited after the fleet saved on origin last held it; run restore again "
            "with --keep=origin to continue the saved fleet and drop the edit, or --keep=here to keep the files "
            "here and drop the saved progress"
        )
    git(root, None, "update-ref", ref, commit)
    write_out(root, ref)
    return True


def keep_origin(manifest, repo="."):
    """Write the saved manifest and config over the local ones, whatever was edited here."""
    root = str(Path(repo).resolve())
    ref = ref_for(manifest, root)
    take_newer(root, ref, remote_refs(root))
    write_out(root, ref)


def keep_here(manifest, repo="."):
    """Save the local manifest and config as the newest state, after whatever origin holds."""
    adopt(manifest, repo)
    save(manifest, repo)


def adopt(manifest, repo="."):
    """Bring the fleet's ref up to date with origin, leaving the files alone; return the manifest it holds, or None."""
    root = str(Path(repo).resolve())
    ref = ref_for(manifest, root)
    take_newer(root, ref, remote_refs(root))
    if not git(root, None, "for-each-ref", ref):
        return None
    return json.loads(git(root, None, "show", f"{ref}:{_paths(manifest, root)[0]}"))


def _paths(manifest, root):
    """Return the manifest's path and its config's, relative to root, whether or not they exist."""
    path = Path(manifest).resolve()
    return [each.relative_to(root).as_posix() for each in (path, path.parent / CONFIG)]


def _versions(root, commit, paths):
    """Return every version of the files that commit's history held or started from, as blob ids."""
    history = git(root, None, "log", "--format=", "--raw", "--no-abbrev", commit, "--", *paths)
    started_from = git(root, None, "log", f"--format=%(trailers:key={COMMITTED},valueonly)", commit)
    return {line.split()[3] for line in history.splitlines() if line} | set(started_from.split())


def main(argv=None):
    """CLI entry point: `save <manifest>` or `restore <manifest> [--keep=origin|here]`, run from the repository root."""
    argv = sys.argv[1:] if argv is None else argv
    try:
        match argv:
            case ["save", manifest]:
                print(f"saved {save(manifest)}")
            case ["restore", manifest]:
                print("restored from origin" if restore(manifest) else "nothing newer on origin")
            case ["restore", manifest, "--keep=origin"]:
                keep_origin(manifest)
                print("restored from origin")
            case ["restore", manifest, "--keep=here"]:
                keep_here(manifest)
                print("kept the files here")
            case _:
                raise StoreError("usage: fleet_store.py save <manifest> | restore <manifest> [--keep=origin|here]")
    except StoreError as exc:
        print(f"fleet_store: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
