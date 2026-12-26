#!/usr/bin/env python3
"""Keep a fleet's manifest and config in git, so a fleet outlives the machine it ran on.

`fleet_store.py save <manifest>` commits the manifest and the ship-config.json beside it to
refs/ship-fleet/<name> and, where there is an origin remote, pushes that to the branch
ship-fleet/<name>. `fleet_store.py restore <manifest>` writes back what origin holds when it is
newer than what this clone saved, and otherwise leaves the files alone, so a manifest edited by
hand here is kept. Run both from the repository root. Each save is a child of the one before it
and nothing is force-pushed. Failures exit 1 with the reason.
"""

import re
import sys
from pathlib import Path

from context_store import StoreError, commit_paths, has_remote, push, remote_ref, remote_refs, take_newer, write_out

REF_PREFIX = "refs/ship-fleet/"
CONFIG = "ship-config.json"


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

    The commit is made before the push, so a refused push raises with the state saved here.
    """
    root = str(Path(repo).resolve())
    ref = ref_for(manifest, root)
    files = [Path(manifest).resolve(), Path(manifest).resolve().parent / CONFIG]
    paths = [str(path.relative_to(root)) for path in files if path.is_file()]
    if not paths:
        raise StoreError(f"{manifest} does not exist")
    commit_paths(root, ref, paths, "fleet state")
    if has_remote(root):
        push(root, f"{ref}:{remote_ref(ref)}")
    return ref


def restore(manifest, repo="."):
    """Write origin's saved manifest and config over the local ones when origin's are newer; return whether it did."""
    root = str(Path(repo).resolve())
    ref = ref_for(manifest, root)
    if not take_newer(root, ref, remote_refs(root)):
        return False
    write_out(root, ref)
    return True


def main(argv=None):
    """CLI entry point: `save <manifest>` or `restore <manifest>`, run from the repository root."""
    argv = sys.argv[1:] if argv is None else argv
    try:
        if len(argv) != 2 or argv[0] not in ("save", "restore"):
            raise StoreError("usage: fleet_store.py save|restore <manifest>")
        if argv[0] == "save":
            print(f"saved {save(argv[1])}")
        else:
            print("restored from origin" if restore(argv[1]) else "nothing newer on origin")
    except StoreError as exc:
        print(f"fleet_store: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
