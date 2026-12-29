#!/usr/bin/env python3
"""Write a fleet manifest from a design-breakdown folder.

Reads the frontmatter of every ticket in the folder and writes fleet.json beside
them. A ticket's blocks_on becomes its depends_on. Two more dependencies are
added where the fleet needs them, and each is reported: tickets that
coordinate_with each other touch the same code, so the later one waits for the
earlier one, and a ticket that waits for several unrelated tickets gets them
chained, so that one branch holds everything it builds on.

Tickets of type story, task and bug become fleet stories. The epic is left out,
and so is any other type, such as a spike, which is reported as skipped; a
ticket that blocks on a skipped one is an error. Files without frontmatter are
not tickets. Contract violations exit 2.

With --sync the folder already has a fleet.json and the tickets have changed
since it was written. The manifest is built again from the tickets, and what the
fleet has done is kept: a story that has started stays exactly as it is, a
pending story takes its ticket's dependencies afresh, a new ticket becomes a
pending story, and a pending story whose ticket is gone is dropped. Started
stories on separate branches cannot be chained any more. A ticket that only
coordinates with them is not made to wait and is reported as a conflict; one
that blocks on them is an error until their pull requests are merged.

With --check the first argument is a manifest somebody wrote by hand. Nothing is written: it
prints the stories whose tickets block on or coordinate with each other and which the manifest
would still run side by side.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from fleet_plan import FleetError, decide

MANIFEST = "fleet.json"
SHIPPABLE = ("story", "task", "bug")
LIST_KEYS = ("blocks_on", "coordinates_with")
FRONTMATTER = re.compile(r"\A---\n(?P<body>.*?)\n---\n", re.DOTALL)
FIELD = re.compile(r"^(?P<key>[a-z_]+):\s*(?P<value>.*?)\s*(?:#.*)?$")


class BreakdownError(Exception):
    """Raised when a breakdown folder cannot become a fleet. Never swallowed."""


def build(folder, trunk=None, *, sync=False):
    """Write fleet.json in the folder and return what was done as a dict.

    Without sync the folder must have no manifest and trunk is required. With sync it must have
    one, whose trunk and started stories are kept. stories counts the fleet's stories, added
    lists each dependency the breakdown did not state as {"story", "depends_on", "why"}, conflicts
    lists tickets that touch the same code and could not be put in sequence as {"story", "with"},
    skipped lists the tickets left out by type, and new and removed list the ids a sync brought in
    and dropped.
    """
    folder = Path(folder)
    target = folder / MANIFEST
    previous = _previous(target, sync)
    if not sync and not trunk:
        raise BreakdownError("a new manifest needs a trunk")
    started = {story["id"]: story for story in previous["stories"] if story["status"] != "pending"}
    tickets, skipped = _tickets(folder)
    if not tickets and not started:
        raise BreakdownError(f"{folder}: no story, task or bug tickets with frontmatter")
    deps = _stated(tickets, skipped, started)
    order = _order(deps, started)
    stuck = _unstackable(deps, started)
    if stuck:
        raise BreakdownError(
            f"{tickets[stuck[0]]['file']}: builds on {stuck[1]!r} and {stuck[2]!r}, which already started on "
            "separate branches; merge their pull requests, mark both stories merged in the manifest and sync again"
        )
    added, conflicts = _serialise(tickets, deps, order, started)
    added += _stack(deps, order, started)
    stories = [
        started.get(sid)
        or {"id": sid, "story": tickets[sid]["file"], "depends_on": deps[sid], "status": "pending"}
        for sid in order
    ]
    manifest = {"trunk": previous.get("trunk") or trunk, "stories": stories}
    try:
        decide(manifest)
    except FleetError as exc:
        raise BreakdownError(f"the manifest built from {folder} is invalid: {exc}") from exc
    target.write_text(json.dumps(manifest, indent=2) + "\n")
    before = {story["id"] for story in previous["stories"]}
    return {
        "manifest": str(target),
        "stories": len(stories),
        "added": added,
        "conflicts": conflicts,
        "skipped": skipped,
        "new": [sid for sid in order if sync and sid not in before],
        "removed": sorted(before.difference(order)),
    }


def unordered(manifest_path):
    """Return the pairs of stories a manifest runs side by side although their tickets name each other.

    Each is {"story", "with", "why"}, in manifest order. Stories without ticket frontmatter are
    passed over, as are pairs that have both started or of which one is merged.
    """
    path = Path(manifest_path)
    manifest = _previous(path, True)
    stories = {story["id"]: story for story in manifest["stories"]}
    deps = {sid: story["depends_on"] for sid, story in stories.items()}
    tickets, ids = {}, {}
    for sid, story in stories.items():
        fields = _frontmatter(path.parent / story["story"])
        if fields:
            tickets[sid] = fields
            ids[fields.get("breakdown_id")] = sid
    order = list(stories)
    found = {}
    for sid, fields in tickets.items():
        for key in LIST_KEYS:
            for ticket in fields.get(key) or ():
                other = ids.get(ticket)
                if other in (None, sid) or other in _ancestors(sid, deps) or sid in _ancestors(other, deps):
                    continue
                pair = tuple(sorted((sid, other), key=order.index))
                entries = [stories[each] for each in pair]
                if any(entry.get("merged") for entry in entries) or all(entry["status"] != "pending" for entry in entries):
                    continue
                found.setdefault(pair, f"{sid} {'blocks on' if key == 'blocks_on' else 'coordinates with'} {other}")
    pairs = sorted(found, key=lambda pair: [order.index(sid) for sid in pair])
    return [{"story": later, "with": earlier, "why": found[earlier, later]} for earlier, later in pairs]


def _previous(target, sync):
    if not sync:
        if target.exists():
            raise BreakdownError(f"{target} already exists; run the fleet from it, or pass --sync")
        return {"stories": []}
    try:
        manifest = json.loads(target.read_text())
        decide(manifest)
    except (OSError, json.JSONDecodeError, FleetError) as exc:
        raise BreakdownError(f"cannot read the manifest {target}: {exc}") from exc
    return manifest


def _tickets(folder):
    tickets, skipped = {}, []
    for path in sorted(folder.glob("*.md")):
        fields = _frontmatter(path)
        if not fields:
            continue
        kind = fields.get("type")
        if kind == "epic":
            continue
        sid = fields.get("breakdown_id")
        if not isinstance(sid, str) or not sid:
            raise BreakdownError(f"{path.name}: breakdown_id must be a quoted id")
        if kind not in SHIPPABLE:
            skipped.append(sid)
            continue
        if sid in tickets:
            raise BreakdownError(f"{path.name}: breakdown_id {sid!r} is also in {tickets[sid]['file']}")
        for key in LIST_KEYS:
            value = fields.get(key)
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise BreakdownError(f"{path.name}: {key} must be a list of quoted ids")
        tickets[sid] = {"file": path.name, **{key: fields[key] for key in LIST_KEYS}}
    return tickets, skipped


def _frontmatter(path):
    """Return a ticket's frontmatter fields, empty when the file has none."""
    match = FRONTMATTER.match(path.read_text())
    return _fields(path, match["body"]) if match else {}


def _fields(path, body):
    fields = {}
    for line in body.splitlines():
        match = FIELD.match(line)
        if not match:
            continue
        value = match["value"]
        try:
            fields[match["key"]] = json.loads(value)
        except json.JSONDecodeError:
            if value.startswith(("[", '"')):
                raise BreakdownError(f"{path.name}: cannot read {match['key']}: {value}") from None
            fields[match["key"]] = value
    return fields


def _stated(tickets, skipped, started):
    deps = {sid: list(story["depends_on"]) for sid, story in started.items()}
    for sid, ticket in tickets.items():
        if sid in started:
            continue
        for key in LIST_KEYS:
            for other in ticket[key]:
                if other in skipped and key == "blocks_on":
                    raise BreakdownError(
                        f"{ticket['file']}: blocks on {other!r}, which is not a story, task or bug; "
                        "finish it and drop it from blocks_on first"
                    )
                if other not in tickets and other not in skipped and other not in started:
                    raise BreakdownError(f"{ticket['file']}: {key} names unknown ticket {other!r}")
                if other == sid:
                    raise BreakdownError(f"{ticket['file']}: {key} names itself")
        deps[sid] = list(ticket["blocks_on"])
    return deps


def _order(deps, started):
    order, placed = [], set()
    candidates = sorted(deps, key=lambda sid: (sid not in started, sid))
    while len(order) < len(deps):
        ready = [sid for sid in candidates if sid not in placed and placed.issuperset(deps[sid])]
        if not ready:
            stuck = ", ".join(sorted(set(deps) - placed))
            raise BreakdownError(f"blocks_on forms a cycle among {stuck}")
        order.append(ready[0])
        placed.add(ready[0])
    return order


def _ancestors(sid, deps):
    found, queue = set(), list(deps[sid])
    while queue:
        dep = queue.pop()
        if dep not in found:
            found.add(dep)
            queue.extend(deps[dep])
    return found


def _link(later, earlier, why, deps, started):
    """Make later depend on earlier unless it already does or has started; return the addition, if any."""
    if later in started or earlier in _ancestors(later, deps):
        return []
    deps[later].append(earlier)
    return [{"story": later, "depends_on": earlier, "why": why}]


def _unstackable(deps, started):
    """Return a pending story and two started ones it builds on that share no branch, or None."""
    for sid in deps:
        if sid in started:
            continue
        bases = sorted(_ancestors(sid, deps).intersection(started))
        if all(started[base].get("merged") for base in bases):
            continue
        if any(_ancestors(base, deps).issuperset(set(bases) - {base}) for base in bases):
            continue
        for number, one in enumerate(bases):
            for other in bases[number + 1 :]:
                if one not in _ancestors(other, deps) and other not in _ancestors(one, deps):
                    return sid, one, other
    return None


def _serialise(tickets, deps, order, started):
    added, conflicts = [], []
    for sid in order:
        for other in tickets.get(sid, {}).get("coordinates_with", ()):
            if other not in deps:
                continue
            earlier, later = sorted((sid, other), key=order.index)
            if later in started or started.get(earlier, {}).get("merged"):
                continue
            link = _link(later, earlier, "they touch the same code", deps, started)
            if link and _unstackable(deps, started):
                deps[later].remove(earlier)
                conflicts.append({"story": later, "with": earlier})
            else:
                added += link
    return added, conflicts


def _stack(deps, order, started):
    added = []
    changed = True
    while changed:
        changed = False
        for sid in order:
            chain = sorted(deps[sid], key=order.index)
            for earlier, later in zip(chain, chain[1:]):
                new = _link(later, earlier, f"{sid} builds on both", deps, started)
                added += new
                changed = changed or bool(new)
    return added


def main(argv=None):
    """CLI entry point: print what was written as JSON; exit 2 on a contract violation."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", help="the design-breakdown folder, or with --check a manifest")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--trunk", help="the branch a new fleet starts from")
    mode.add_argument("--sync", action="store_true", help="rebuild the folder's manifest, keeping progress")
    mode.add_argument("--check", action="store_true", help="list the related stories a manifest would run side by side")
    args = parser.parse_args(argv)
    try:
        result = unordered(args.folder) if args.check else build(args.folder, args.trunk, sync=args.sync)
    except (BreakdownError, OSError) as exc:
        print(f"fleet_from_breakdown: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
