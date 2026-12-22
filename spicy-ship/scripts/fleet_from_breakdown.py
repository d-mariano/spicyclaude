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


def build(folder, trunk):
    """Write fleet.json in the folder and return what was done as a dict.

    stories counts the fleet's stories, added lists each dependency the breakdown did not state
    as {"story", "depends_on", "why"}, and skipped lists the tickets left out by type.
    """
    folder = Path(folder)
    target = folder / MANIFEST
    if target.exists():
        raise BreakdownError(f"{target} already exists; run the fleet from it or delete it")
    tickets, skipped = _tickets(folder)
    if not tickets:
        raise BreakdownError(f"{folder}: no story, task or bug tickets with frontmatter")
    deps = _stated(tickets, skipped)
    order = _order(deps)
    added = _serialise(tickets, deps, order) + _stack(deps, order)
    stories = [
        {"id": sid, "story": tickets[sid]["file"], "depends_on": deps[sid], "status": "pending"}
        for sid in order
    ]
    manifest = {"trunk": trunk, "stories": stories}
    try:
        decide(manifest)
    except FleetError as exc:
        raise BreakdownError(f"the manifest built from {folder} is invalid: {exc}") from exc
    target.write_text(json.dumps(manifest, indent=2) + "\n")
    return {"manifest": str(target), "stories": len(stories), "added": added, "skipped": skipped}


def _tickets(folder):
    tickets, skipped = {}, []
    for path in sorted(folder.glob("*.md")):
        match = FRONTMATTER.match(path.read_text())
        if not match:
            continue
        fields = _fields(path, match["body"])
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


def _stated(tickets, skipped):
    deps = {}
    for sid, ticket in tickets.items():
        for key in LIST_KEYS:
            for other in ticket[key]:
                if other in skipped and key == "blocks_on":
                    raise BreakdownError(
                        f"{ticket['file']}: blocks on {other!r}, which is not a story, task or bug; "
                        "finish it and drop it from blocks_on first"
                    )
                if other not in tickets and other not in skipped:
                    raise BreakdownError(f"{ticket['file']}: {key} names unknown ticket {other!r}")
                if other == sid:
                    raise BreakdownError(f"{ticket['file']}: {key} names itself")
        deps[sid] = list(ticket["blocks_on"])
    return deps


def _order(deps):
    order, placed = [], set()
    while len(order) < len(deps):
        ready = [sid for sid in sorted(deps) if sid not in placed and placed.issuperset(deps[sid])]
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


def _link(later, earlier, why, deps):
    """Make later depend on earlier unless it already does; return the addition, if any."""
    if earlier in _ancestors(later, deps):
        return []
    deps[later].append(earlier)
    return [{"story": later, "depends_on": earlier, "why": why}]


def _serialise(tickets, deps, order):
    added = []
    for sid in order:
        for other in tickets[sid]["coordinates_with"]:
            if other not in deps:
                continue
            earlier, later = sorted((sid, other), key=order.index)
            added += _link(later, earlier, "they touch the same code", deps)
    return added


def _stack(deps, order):
    added = []
    changed = True
    while changed:
        changed = False
        for sid in order:
            chain = sorted(deps[sid], key=order.index)
            for earlier, later in zip(chain, chain[1:]):
                new = _link(later, earlier, f"{sid} builds on both", deps)
                added += new
                changed = changed or bool(new)
    return added


def main(argv=None):
    """CLI entry point: print what was written as JSON; exit 2 on a contract violation."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", help="the design-breakdown folder")
    parser.add_argument("--trunk", required=True, help="the branch the fleet starts from")
    args = parser.parse_args(argv)
    try:
        result = build(args.folder, args.trunk)
    except (BreakdownError, OSError) as exc:
        print(f"fleet_from_breakdown: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
