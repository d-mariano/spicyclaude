#!/usr/bin/env python3
"""Decide the next step of a review loop from a round's findings file.

Validates the findings contract, drops findings under the shared confidence
gate of 80, then returns PASS, FIX_ADVISORY, CONTINUE, EXHAUSTED or STALLED.
Violations exit 2 so a SubagentStop hook can reuse this script unchanged.

With `--phase code` it also keeps the story's one advisory pass in the ship-state.json
beside the findings file: FIX_ADVISORY writes `advisory_round` and `advisory_head`, the
commit that was reviewed. The same round asked again gets the same answer. When the fixer
of that pass fails, `--fixer-failed` turns the answer into PASS and writes
`advisory_failed`, but only with the branch still at `advisory_head`, so that no
unreviewed commit ships.
"""

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from severities import SEVERITIES, at_least  # noqa: E402

CONFIDENCE_GATE = 80
PHASES = ("plan", "code")
STATE_FILE = "ship-state.json"
PRIOR_STATUSES = ("resolved", "unresolved", "regressed")
RESOLUTIONS = ("fixed", "rejected")
REPORT_KEYS = ("reviewer", "target", "round", "prior_findings", "findings")
FINDING_KEYS = ("id", "title", "severity", "confidence", "location", "category", "problem", "fix")
CATEGORIES = (
    "correctness", "security", "tests", "design", "ac-coverage", "mental-alignment",
    "code-quality", "documentation", "performance", "deps", "observability", "simplification",
)
ID_PATTERN = re.compile(r"^F[0-9]+$")
LOCATION_PATTERN = re.compile(r"^[^:]+(:[0-9]+(-[0-9]+)?)?$")


class GateError(Exception):
    """Raised when a findings file violates the contract. Never swallowed."""


def decide(
    current, prior=None, fixes=None, *,
    max_rounds=3, min_severity="High", fix_floor="Medium", phase="plan", advisory_round=None, advisory_failed=False,
):
    """Apply the review-loop algorithm to one round and return the decision as a dict.

    After round 1, prior is the previous round's findings and fixes is the fixer's
    resolutions for that round; both are required so stall detection can tell a
    rejected finding from a fix the reviewer judged insufficient.

    The decision's advisory list is the fixable ids that are not blocking, in fixable order.
    below_floor lists the confident findings nobody is asked to fix.

    In the code phase a passing round with advisory findings returns FIX_ADVISORY, so the fixer
    gets them and the next round checks the fixes. That happens in one round of a story:
    advisory_round is the round that had it, None before, and advisory_failed says its fixer
    failed. When a code round that proceeds leaves advisory findings unfixed, advisory_note is
    the reason for the pull request.
    """
    _validate_report(current, "current")
    if current["round"] > 1 and (prior is None or fixes is None):
        raise GateError(f"round {current['round']} needs --prior and --fixes from round {current['round'] - 1}")
    if prior is None and fixes is not None:
        raise GateError("--fixes without --prior: round 1 has no fixes to read")
    if prior is not None:
        _validate_report(prior, "prior")
        if prior["round"] != current["round"] - 1:
            raise GateError(f"prior round is {prior['round']} but current round is {current['round']}")
        _reconcile_priors(current, prior)
        _validate_fixes(fixes, prior, fix_floor)
    if current["round"] > max_rounds:
        raise GateError(f"round {current['round']} exceeds max_rounds {max_rounds}")
    if advisory_round is not None and advisory_round > current["round"]:
        raise GateError(f"{STATE_FILE}: advisory_round is {advisory_round} but current round is {current['round']}")

    confident = [f for f in current["findings"] if f["confidence"] >= CONFIDENCE_GATE]
    dropped = [f["id"] for f in current["findings"] if f["confidence"] < CONFIDENCE_GATE]
    blocking = [f for f in confident if at_least(f["severity"], min_severity)]
    fixable = [f["id"] for f in confident if at_least(f["severity"], fix_floor)]
    blocking_ids = [f["id"] for f in blocking]

    result = {
        "outcome": None,
        "round": current["round"],
        "max_rounds": max_rounds,
        "min_severity": min_severity,
        "blocking": blocking_ids,
        "fixable": fixable,
        "advisory": [i for i in fixable if i not in blocking_ids],
        "advisory_note": None,
        "below_floor": [f["id"] for f in confident if f["id"] not in fixable],
        "dropped_low_confidence": dropped,
        "critical": any(f["severity"] == "Critical" for f in blocking),
    }
    if not blocking:
        result["outcome"] = "PASS"
    elif current["round"] >= max_rounds:
        result["outcome"] = "EXHAUSTED"
    elif prior is not None and _stalled(blocking, _blocking(prior, min_severity), fixes):
        result["outcome"] = "STALLED"
    else:
        result["outcome"] = "CONTINUE"
    if phase == "code" and result["advisory"] and result["outcome"] in ("PASS", "EXHAUSTED"):
        if advisory_round is not None and advisory_round < current["round"]:
            result["advisory_note"] = f"not fixed: the story's one advisory pass was used in round {advisory_round}"
        elif advisory_failed:
            result["advisory_note"] = "not fixed: the fixer of the advisory pass failed"
        elif current["round"] >= max_rounds:
            result["advisory_note"] = f"not fixed: no round left to check a fix after round {max_rounds} of {max_rounds}"
        else:
            result["outcome"] = "FIX_ADVISORY"
    return result


def fingerprint(finding):
    """Stable identity of a finding across rounds: category, file path and normalized title."""
    path = finding["location"].split(":", 1)[0]
    title = re.sub(r"\s+", " ", finding["title"].strip().lower())
    return hashlib.sha1(f"{finding['category']}|{path}|{title}".encode()).hexdigest()


def _reconcile_priors(current, prior):
    prior_ids = {f["id"] for f in prior["findings"]}
    listed = [p["id"] for p in current["prior_findings"]]
    duplicates = sorted({i for i in listed if listed.count(i) > 1})
    if duplicates:
        raise GateError(f"current: prior_findings lists {duplicates} more than once")
    statuses = {p["id"]: p["status"] for p in current["prior_findings"]}
    missing = sorted(prior_ids - set(statuses))
    if missing:
        raise GateError(f"current: prior findings {missing} have no status in prior_findings")
    phantom = sorted(set(statuses) - prior_ids)
    if phantom:
        raise GateError(f"current: prior_findings lists {phantom}, which are not in the prior round")
    current_ids = {f["id"] for f in current["findings"]}
    relisted_resolved = sorted(i for i, st in statuses.items() if st == "resolved" and i in current_ids)
    if relisted_resolved:
        raise GateError(f"current: {relisted_resolved} marked resolved but still listed in findings")


def _blocking(report, min_severity):
    return [
        f for f in report["findings"]
        if f["confidence"] >= CONFIDENCE_GATE and at_least(f["severity"], min_severity)
    ]


def _stalled(blocking, prior_blocking, fixes):
    """True when every blocking finding repeats one the fixer rejected last round.

    A repeat is the same id or, for a renumbered re-raise, the same fingerprint. A
    repeat after an attempted fix is progress the reviewer judged insufficient, not a
    stall, so another round runs.
    """
    rejected = {f["id"] for f in fixes if f["resolution"] == "rejected"}
    by_id = {f["id"]: f for f in prior_blocking}
    by_print = {fingerprint(f): f for f in prior_blocking}
    for f in blocking:
        match = by_id.get(f["id"]) or by_print.get(fingerprint(f))
        if match is None or match["id"] not in rejected:
            return False
    return True


def _validate_fixes(fixes, prior, fix_floor):
    if not isinstance(fixes, list):
        raise GateError("fixes: file must be a JSON list of {id, resolution, note}")
    prior_ids = {f["id"] for f in prior["findings"]}
    seen = []
    for entry in fixes:
        if not isinstance(entry, dict) or set(entry) != {"id", "resolution", "note"}:
            raise GateError("fixes: each entry needs exactly id, resolution and note")
        if entry["resolution"] not in RESOLUTIONS:
            raise GateError(f"fixes: resolution for {entry['id']!r} must be one of {RESOLUTIONS}")
        if entry["id"] not in prior_ids:
            raise GateError(f"fixes: {entry['id']!r} is not a finding of the prior round")
        if entry["id"] in seen:
            raise GateError(f"fixes: {entry['id']!r} listed more than once")
        seen.append(entry["id"])
    handed = {f["id"] for f in _blocking(prior, fix_floor)}
    missing = sorted(handed - set(seen))
    if missing:
        raise GateError(f"fixes: no resolution recorded for {missing}; every finding at or above the fix floor needs one")


def _validate_report(report, label):
    if not isinstance(report, dict):
        raise GateError(f"{label}: findings file must be a JSON object")
    missing = [k for k in REPORT_KEYS if k not in report]
    if missing:
        raise GateError(f"{label}: missing keys {missing}")
    extra = sorted(set(report) - set(REPORT_KEYS))
    if extra:
        raise GateError(f"{label}: unexpected keys {extra}")
    for key in ("reviewer", "target"):
        if not isinstance(report[key], str) or not report[key].strip():
            raise GateError(f"{label}: {key} must be a non-empty string")
    if not isinstance(report["round"], int) or report["round"] < 1:
        raise GateError(f"{label}: round must be a positive integer")
    if not isinstance(report["findings"], list) or not isinstance(report["prior_findings"], list):
        raise GateError(f"{label}: findings and prior_findings must be lists")
    ids = set()
    for finding in report["findings"]:
        _validate_finding(finding, label)
        if finding["id"] in ids:
            raise GateError(f"{label}: duplicate finding id {finding['id']!r}")
        ids.add(finding["id"])
    for prior in report["prior_findings"]:
        if not isinstance(prior, dict) or set(prior) != {"id", "status"}:
            raise GateError(f"{label}: prior_findings entries need exactly id and status")
        if prior["status"] not in PRIOR_STATUSES:
            raise GateError(f"{label}: prior status must be one of {PRIOR_STATUSES}")
        if prior["status"] != "resolved" and prior["id"] not in ids:
            raise GateError(f"{label}: prior finding {prior['id']!r} is {prior['status']} but not re-listed in findings")


def _validate_finding(finding, label):
    if not isinstance(finding, dict):
        raise GateError(f"{label}: each finding must be an object")
    missing = [k for k in FINDING_KEYS if k not in finding]
    if missing:
        raise GateError(f"{label}: finding {finding.get('id', '?')!r} missing keys {missing}")
    extra = sorted(set(finding) - set(FINDING_KEYS))
    if extra:
        raise GateError(f"{label}: finding {finding.get('id', '?')!r} has unexpected keys {extra}")
    if finding["severity"] not in SEVERITIES:
        raise GateError(f"{label}: finding {finding['id']!r} severity must be one of {SEVERITIES}")
    if not isinstance(finding["confidence"], int) or not 0 <= finding["confidence"] <= 100:
        raise GateError(f"{label}: finding {finding['id']!r} confidence must be an integer 0-100")
    for key in ("id", "title", "location", "category", "problem", "fix"):
        if not isinstance(finding[key], str) or not finding[key].strip():
            raise GateError(f"{label}: finding {finding.get('id', '?')!r} {key} must be a non-empty string")
    if not ID_PATTERN.match(finding["id"]):
        raise GateError(f"{label}: finding id {finding['id']!r} must look like F12")
    if finding["category"] not in CATEGORIES:
        raise GateError(f"{label}: finding {finding['id']!r} category must be one of {CATEGORIES}")
    if not LOCATION_PATTERN.match(finding["location"]):
        raise GateError(f"{label}: finding {finding['id']!r} location must be path, path:line or path:start-end")


def _load(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise GateError(f"{path}: {exc}") from exc


def _load_state(path):
    """Return the story's state, checked for the one key the gate reads."""
    state = _load(path)
    if not isinstance(state, dict):
        raise GateError(f"{path}: must be a JSON object")
    used = state.get("advisory_round")
    if used is not None and (type(used) is not int or used < 1):
        raise GateError(f"{path}: advisory_round must be null or a round number, not {used!r}")
    return state


def _git(folder, *args):
    """Return the output of a git command run in the story's worktree."""
    result = subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True)
    if result.returncode != 0:
        raise GateError(f"git {args[0]} failed in {folder}: {result.stderr.strip()}")
    return result.stdout.strip()


def _check_failed_pass(state, current_round, folder):
    """Raise unless this round had the advisory pass and its fixer left the reviewed commit as it was."""
    if state.get("advisory_round") != current_round:
        raise GateError(f"--fixer-failed: round {current_round} did not have the advisory pass")
    head, reviewed = _git(folder, "rev-parse", "HEAD"), state.get("advisory_head")
    if head != reviewed:
        raise GateError(f"the fixer failed and left the branch at {head}, not at the reviewed {reviewed}")
    if _git(folder, "status", "--porcelain", "--untracked-files=no"):
        raise GateError("the fixer failed and left uncommitted changes")


def main(argv=None):
    """CLI entry point: print the decision as JSON; exit 2 on a contract violation."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("current", help="this round's findings JSON")
    parser.add_argument("--phase", choices=PHASES, required=True, help="which gate this is; code also uses ship-state.json")
    parser.add_argument("--prior", help="previous round's findings JSON; required after round 1")
    parser.add_argument("--fixes", help="previous round's fixes JSON from the fixer; required after round 1")
    parser.add_argument("--max-rounds", type=int, default=3)
    parser.add_argument("--min-severity", choices=SEVERITIES, default="High")
    parser.add_argument("--fix-floor", choices=SEVERITIES, default="Medium")
    parser.add_argument("--fixer-failed", action="store_true", help="the fixer of this round's advisory pass returned FAILED")
    args = parser.parse_args(argv)
    try:
        state_path = Path(args.current).resolve().with_name(STATE_FILE)
        state = _load_state(state_path) if args.phase == "code" else {}
        record = {}
        current = _load(args.current)
        if args.fixer_failed:
            _validate_report(current, "current")
            _check_failed_pass(state, current["round"], state_path.parent)
            record = {"advisory_failed": True}
        result = decide(
            current,
            _load(args.prior) if args.prior else None,
            _load(args.fixes) if args.fixes else None,
            max_rounds=args.max_rounds,
            min_severity=args.min_severity,
            fix_floor=args.fix_floor,
            phase=args.phase,
            advisory_round=state.get("advisory_round"),
            advisory_failed=args.fixer_failed or state.get("advisory_failed", False),
        )
        if result["outcome"] == "FIX_ADVISORY" and state.get("advisory_round") is None:
            record = {"advisory_round": result["round"], "advisory_head": _git(state_path.parent, "rev-parse", "HEAD")}
    except GateError as exc:
        print(f"review_gate: {exc}", file=sys.stderr)
        return 2
    if record:
        state_path.write_text(json.dumps({**state, **record}, indent=2) + "\n")
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
