"""Tests for review_gate: schema checks and loop decisions."""

import contextlib
import io
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import review_gate
from review_gate import GateError, decide


def finding(fid, severity="High", confidence=90, title="Null deref", location="src/a.py:10", category="correctness"):
    return {
        "id": fid,
        "title": title,
        "severity": severity,
        "confidence": confidence,
        "location": location,
        "category": category,
        "problem": "p",
        "fix": "f",
    }


def report(round_no, findings, prior=(), reviewer="code-reviewer"):
    return {
        "reviewer": reviewer,
        "target": "src",
        "round": round_no,
        "prior_findings": list(prior),
        "findings": findings,
    }


def rejected(*ids):
    return [{"id": i, "resolution": "rejected", "note": "disagree"} for i in ids]


def fixed(*ids):
    return [{"id": i, "resolution": "fixed", "note": "done"} for i in ids]


def all_rejected(prior):
    """A fixes file in which the fixer rejected every finding of the prior round."""
    return rejected(*[f["id"] for f in prior["findings"]])


def run_main(argv, phase="plan"):
    """Run review_gate.main for a phase and return (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = review_gate.main([*argv, "--phase", phase])
    return code, out.getvalue(), err.getvalue()


def failing(*args, **kwargs):
    """Call decide expecting GateError and return its message."""
    try:
        decide(*args, **kwargs)
    except GateError as exc:
        return str(exc)
    raise AssertionError("GateError not raised")


class OutcomeTest(unittest.TestCase):
    def test_pass_when_nothing_at_or_above_floor(self):
        result = decide(report(1, [finding("F1", "Medium"), finding("F2", "Low")]))
        self.assertEqual(result["outcome"], "PASS")
        self.assertEqual(result["blocking"], [])
        self.assertEqual(result["fixable"], ["F1"])

    def test_continue_when_blocking_and_rounds_remain(self):
        result = decide(report(1, [finding("F1", "High")]))
        self.assertEqual(result["outcome"], "CONTINUE")
        self.assertEqual(result["blocking"], ["F1"])

    def test_exhausted_at_max_round(self):
        prior = report(2, [finding("F1", "High", location="src/a.py:3")], prior=[{"id": "F1", "status": "unresolved"}])
        result = decide(report(3, [finding("F1", "High")], prior=[{"id": "F1", "status": "unresolved"}]), prior, all_rejected(prior))
        self.assertEqual(result["outcome"], "EXHAUSTED")
        self.assertFalse(result["critical"])

    def test_exhausted_with_critical_is_flagged(self):
        prior = report(2, [finding("F1", "Critical", location="src/a.py:3")], prior=[{"id": "F1", "status": "unresolved"}])
        result = decide(report(3, [finding("F1", "Critical")], prior=[{"id": "F1", "status": "unresolved"}]), prior, all_rejected(prior))
        self.assertEqual(result["outcome"], "EXHAUSTED")
        self.assertTrue(result["critical"])

    def test_exhausted_beats_stalled(self):
        prior = report(2, [finding("F1", "High")], prior=[{"id": "F1", "status": "unresolved"}])
        result = decide(report(3, [finding("F1", "High")], prior=[{"id": "F1", "status": "unresolved"}]), prior, all_rejected(prior))
        self.assertEqual(result["outcome"], "EXHAUSTED")

    def test_low_confidence_findings_are_dropped_before_gating(self):
        result = decide(report(1, [finding("F1", "Critical", confidence=79)]))
        self.assertEqual(result["outcome"], "PASS")
        self.assertEqual(result["dropped_low_confidence"], ["F1"])

    def test_min_severity_floor_is_configurable(self):
        result = decide(report(1, [finding("F1", "Medium")]), min_severity="Medium")
        self.assertEqual(result["outcome"], "CONTINUE")

    def test_fix_floor_lists_everything_at_or_above_it(self):
        result = decide(report(1, [finding("F1", "High"), finding("F2", "Medium"), finding("F3", "Low")]))
        self.assertEqual(result["fixable"], ["F1", "F2"])


class AdvisoryTest(unittest.TestCase):
    """The decision's advisory list: fixable findings that do not block, in fixable order."""

    def test_medium_is_advisory_and_high_is_not_by_default(self):
        result = decide(report(1, [finding("F1", "High"), finding("F2", "Medium")]))
        self.assertEqual(result["advisory"], ["F2"])

    def test_advisory_follows_fixable_order(self):
        result = decide(report(1, [finding("F3", "Medium"), finding("F1", "High"), finding("F2", "Medium")]))
        self.assertEqual(result["advisory"], ["F3", "F2"])

    def test_low_and_low_confidence_findings_are_never_advisory(self):
        result = decide(report(1, [finding("F1", "Low"), finding("F2", "Medium", confidence=79), finding("F3", "Medium")]))
        self.assertEqual(result["advisory"], ["F3"])

    def test_min_severity_medium_makes_medium_blocking_not_advisory(self):
        result = decide(report(1, [finding("F1", "Medium")]), min_severity="Medium")
        self.assertEqual((result["blocking"], result["advisory"]), (["F1"], []))

    def test_decision_keeps_every_other_key(self):
        findings = [
            finding("F1", "High"),
            finding("F2", "Medium"),
            finding("F3", "Low"),
            finding("F4", "Medium", confidence=50),
        ]
        self.assertEqual(decide(report(1, findings)), {
            "outcome": "CONTINUE",
            "round": 1,
            "max_rounds": 3,
            "min_severity": "High",
            "blocking": ["F1"],
            "fixable": ["F1", "F2"],
            "advisory": ["F2"],
            "advisory_note": None,
            "below_floor": ["F3"],
            "dropped_low_confidence": ["F4"],
            "critical": False,
        })


class AdvisoryPassTest(unittest.TestCase):
    """The one fixer run a story's code gate gives the advisory findings of a passing round."""

    def decide_code(self, *args, **kwargs):
        return decide(*args, phase="code", **kwargs)

    def follow_up(self, *findings):
        """Round 2 after F1, a Medium, went to the fixer in round 1."""
        prior = report(1, [finding("F1", "Medium")])
        return report(2, list(findings), prior=[{"id": "F1", "status": "resolved"}]), prior, fixed("F1")

    def test_pass_with_advisory_and_a_round_left_hands_them_to_the_fixer(self):
        result = self.decide_code(report(1, [finding("F1", "Medium"), finding("F2", "Low")]))
        self.assertEqual((result["outcome"], result["fixable"], result["advisory_note"]), ("FIX_ADVISORY", ["F1"], None))

    def test_pass_with_advisory_on_the_last_round_says_no_round_is_left(self):
        result = self.decide_code(report(1, [finding("F1", "Medium")]), max_rounds=1)
        self.assertEqual((result["outcome"], result["advisory"]), ("PASS", ["F1"]))
        self.assertIn("no round left", result["advisory_note"])

    def test_second_pass_with_advisory_stops_and_says_the_pass_was_used(self):
        result = self.decide_code(*self.follow_up(finding("F2", "Medium", title="Naming")), advisory_round=1)
        self.assertEqual((result["outcome"], result["advisory"]), ("PASS", ["F2"]))
        self.assertIn("used in round 1", result["advisory_note"])

    def test_high_in_the_follow_up_round_goes_on_as_usual(self):
        result = self.decide_code(*self.follow_up(finding("F2", "High", title="Race")), advisory_round=1)
        self.assertEqual((result["outcome"], result["fixable"]), ("CONTINUE", ["F2"]))

    def test_high_in_the_follow_up_round_exhausts_the_budget_as_usual(self):
        result = self.decide_code(*self.follow_up(finding("F2", "High", title="Race")), advisory_round=1, max_rounds=2)
        self.assertEqual(result["outcome"], "EXHAUSTED")

    def test_a_pass_after_a_fixed_high_still_gets_the_advisory_pass(self):
        prior = report(1, [finding("F1", "High")])
        current = report(2, [finding("F2", "Medium", title="Naming")], prior=[{"id": "F1", "status": "resolved"}])
        self.assertEqual(self.decide_code(current, prior, fixed("F1"))["outcome"], "FIX_ADVISORY")

    def test_running_out_of_rounds_beside_a_high_gives_the_reason_too(self):
        result = self.decide_code(report(1, [finding("F1", "High"), finding("F2", "Medium")]), max_rounds=1)
        self.assertEqual((result["outcome"], result["advisory"]), ("EXHAUSTED", ["F2"]))
        self.assertIn("no round left", result["advisory_note"])

    def test_a_blocking_round_with_a_medium_goes_on_as_usual_and_keeps_the_pass(self):
        result = self.decide_code(report(1, [finding("F1", "High"), finding("F2", "Medium", title="Naming")]))
        self.assertEqual((result["outcome"], result["advisory"], result["advisory_note"]), ("CONTINUE", ["F2"], None))

    def test_a_stalled_round_with_a_medium_stays_stalled(self):
        prior = report(1, [finding("F1", "High")])
        current = report(2, [finding("F1", "High"), finding("F2", "Medium", title="Naming")], prior=[{"id": "F1", "status": "unresolved"}])
        result = self.decide_code(current, prior, rejected("F1"))
        self.assertEqual((result["outcome"], result["advisory_note"]), ("STALLED", None))

    def test_pass_without_advisory_is_a_plain_pass(self):
        result = self.decide_code(report(1, [finding("F1", "Low")]))
        self.assertEqual((result["outcome"], result["advisory_note"]), ("PASS", None))

    def test_the_plan_gate_never_asks_for_it(self):
        result = decide(report(1, [finding("F1", "Medium")]), phase="plan")
        self.assertEqual((result["outcome"], result["advisory"], result["advisory_note"]), ("PASS", ["F1"], None))


class AdvisoryStateTest(unittest.TestCase):
    """The gate records the advisory pass in ship-state.json, so a resumed story cannot run it twice."""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.git("init", "-q")
        self.head = self.commit("reviewed")
        self.write("ship-state.json", {"slug": "012-auth", "phase": "code-review", "round": 1})
        self.first = self.write("code-review-r1.json", report(1, [finding("F1", "Medium")]))

    def write(self, name, payload):
        (self.folder / name).write_text(json.dumps(payload))
        return str(self.folder / name)

    def git(self, *args):
        done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
                              cwd=self.folder, capture_output=True, text=True, check=True)
        return done.stdout.strip()

    def commit(self, text):
        (self.folder / "code.txt").write_text(text)
        self.git("add", "code.txt")
        self.git("commit", "-q", "-m", text)
        return self.git("rev-parse", "HEAD")

    def state(self):
        return json.loads((self.folder / "ship-state.json").read_text())

    def gate(self, *argv, phase="code"):
        code, out, err = run_main(argv, phase)
        self.assertEqual((code, err), (0, ""))
        return json.loads(out)

    def second_round(self):
        second = self.write("code-review-r2.json", report(2, [finding("F2", "Medium", title="Naming")], prior=[{"id": "F1", "status": "resolved"}]))
        return second, "--prior", self.first, "--fixes", self.write("code-fixes-r1.json", fixed("F1"))

    def test_the_round_is_recorded_and_the_rest_of_the_state_is_kept(self):
        self.gate(self.first)
        self.assertEqual(self.state(), {"slug": "012-auth", "phase": "code-review", "round": 1, "advisory_round": 1, "advisory_head": self.head})

    def test_a_story_resumed_before_its_fixer_finished_gets_the_same_pass_again(self):
        self.assertEqual(self.gate(self.first), self.gate(self.first))
        self.assertEqual(self.state()["advisory_round"], 1)

    def test_the_reviewed_commit_stays_recorded_when_the_fixer_was_cut_off_after_a_commit(self):
        self.gate(self.first)
        self.commit("half a fix")
        self.assertEqual(self.gate(self.first)["outcome"], "FIX_ADVISORY")
        self.assertEqual(self.state()["advisory_head"], self.head)

    def test_a_blocking_round_does_not_use_the_pass(self):
        high = self.write("code-review-r1.json", report(1, [finding("F1", "High")]))
        self.assertEqual(self.gate(high)["outcome"], "CONTINUE")
        self.assertNotIn("advisory_round", self.state())
        self.assertEqual(self.gate(*self.second_round())["outcome"], "FIX_ADVISORY")
        self.assertEqual(self.state()["advisory_round"], 2)

    def test_a_failed_fixer_lets_the_reviewed_code_pass_and_says_why(self):
        self.gate(self.first)
        result = self.gate(self.first, "--after-fixer", "failed")
        self.assertEqual((result["outcome"], result["advisory"]), ("PASS", ["F1"]))
        self.assertIn("fixer of the advisory pass failed", result["advisory_note"])
        self.assertEqual(self.gate(self.first), result)
        self.assertEqual(self.gate(self.first, "--after-fixer", "done"), result)

    def test_a_failed_fixer_that_reverted_its_commit_left_the_reviewed_code(self):
        self.gate(self.first)
        self.commit("half a fix")
        self.commit("reviewed")
        self.assertEqual(self.gate(self.first, "--after-fixer", "failed")["outcome"], "PASS")

    def test_a_failed_fixer_that_left_something_unreviewed_does_not_pass(self):
        self.gate(self.first)
        self.commit("half a fix")
        code, out, err = run_main([self.first, "--after-fixer", "failed"], "code")
        self.assertEqual((code, out), (2, ""))
        self.assertIn(f"nobody reviewed since {self.head}", err)
        self.assertNotIn("advisory_result", self.state())

    def test_a_file_that_was_never_committed_is_not_a_change(self):
        (self.folder / "code.txt").write_text("left by a test run before the pass")
        self.gate(self.first)
        self.assertEqual(self.gate(self.first, "--after-fixer", "failed")["outcome"], "PASS")

    def test_a_pass_whose_record_was_lost_is_not_recorded_again(self):
        self.gate(self.first)
        self.commit("a fix nobody reviewed")
        self.write("reply-code-fixes-r1.json", {"status": "DONE"})
        self.write("ship-state.json", {"slug": "012-auth"})
        code, out, err = run_main([self.first], "code")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("ship-state.json: round 1 has reply-code-fixes-r1.json but no advisory_round", err)

    def test_a_fixer_that_changed_nothing_ends_the_loop_without_a_second_review(self):
        self.gate(self.first)
        result = self.gate(self.first, "--after-fixer", "done")
        self.assertEqual(result["outcome"], "PASS")
        self.assertIn("changed nothing", result["advisory_note"])
        self.assertEqual(self.gate(self.first), result)

    def test_a_fixer_that_changed_the_code_gets_its_fixes_reviewed(self):
        self.gate(self.first)
        self.commit("a fix")
        result = self.gate(self.first, "--after-fixer", "done")
        self.assertEqual(result["outcome"], "REVIEW_FIXES")
        self.assertEqual(self.gate(self.first), result)
        self.assertEqual(self.gate(*self.second_round())["outcome"], "PASS")

    def test_after_fixer_is_refused_outside_the_advisory_pass(self):
        high = self.write("code-review-r1.json", report(1, [finding("F1", "High")]))
        for phase in ("plan", "code"):
            code, _, err = run_main([high, "--after-fixer", "done"], phase)
            self.assertEqual(code, 2)
            self.assertIn("is not recorded as the advisory pass", err)

    def test_a_lost_or_unknown_reviewed_commit_fails_loud_naming_the_state_file(self):
        self.gate(self.first)
        for head in (None, "--output=x", "0" * 40):
            self.write("ship-state.json", {**self.state(), "advisory_head": head})
            code, _, err = run_main([self.first, "--after-fixer", "done"], "code")
            self.assertEqual(code, 2)
            self.assertIn("ship-state.json", err)

    def test_a_story_resumed_after_its_fixer_does_not_run_the_pass_twice(self):
        self.gate(self.first)
        argv = self.second_round()
        self.assertEqual([self.gate(*argv)["outcome"], self.gate(*argv)["outcome"]], ["PASS", "PASS"])
        self.assertEqual(self.state()["advisory_round"], 1)

    def test_the_plan_gate_leaves_the_state_alone(self):
        before = self.state()
        self.assertEqual(self.gate(self.first, phase="plan")["outcome"], "PASS")
        self.assertEqual(self.state(), before)

    def test_a_missing_or_broken_state_file_fails_loud(self):
        for payload in (None, [], {"advisory_round": "1"}, {"advisory_round": True}, {"advisory_round": 2}, {"advisory_result": "fine"}):
            with self.subTest(payload=payload):
                if payload is None:
                    (self.folder / "ship-state.json").unlink()
                else:
                    self.write("ship-state.json", payload)
                code, out, err = run_main([self.first], "code")
                self.assertEqual((code, out), (2, ""))
                self.assertIn("ship-state.json", err)

    def test_the_phase_is_required(self):
        with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            review_gate.main([self.first])
        self.assertIn("--phase", err.getvalue())


class StallTest(unittest.TestCase):
    def test_not_stalled_when_blocking_set_changes(self):
        prior = report(1, [finding("F1", "High")])
        current = report(2, [finding("F2", "High", title="Race on write", location="src/b.py:3")], prior=[{"id": "F1", "status": "resolved"}])
        self.assertEqual(decide(current, prior, all_rejected(prior))["outcome"], "CONTINUE")

    def test_fingerprint_ignores_line_numbers_and_case(self):
        a = review_gate.fingerprint(finding("F1", title="Null Deref", location="src/a.py:10"))
        b = review_gate.fingerprint(finding("F9", title="null  deref", location="src/a.py:99"))
        self.assertEqual(a, b)


class PriorFindingsTest(unittest.TestCase):
    def test_unresolved_prior_must_reappear_in_findings(self):
        prior = report(1, [finding("F1")])
        current = report(2, [], prior=[{"id": "F1", "status": "unresolved"}])
        self.assertIn("not re-listed", failing(current, prior, rejected("F1")))

    def test_regressed_prior_counts_as_blocking_when_relisted(self):
        prior = report(1, [finding("F1", "Medium")])
        current = report(2, [finding("F1", "High")], prior=[{"id": "F1", "status": "regressed"}])
        self.assertEqual(decide(current, prior, all_rejected(prior))["blocking"], ["F1"])


class SchemaTest(unittest.TestCase):
    def test_invalid_severity_fails_loud(self):
        with self.assertRaises(GateError):
            decide(report(1, [finding("F1", "nit")]))

    def test_missing_required_field_fails_loud(self):
        bad = finding("F1")
        del bad["fix"]
        with self.assertRaises(GateError):
            decide(report(1, [bad]))

    def test_confidence_out_of_range_fails_loud(self):
        with self.assertRaises(GateError):
            decide(report(1, [finding("F1", confidence=101)]))

    def test_round_mismatch_with_prior_fails_loud(self):
        self.assertIn("prior round is 1", failing(report(3, [finding("F1")]), report(1, []), []))

    def test_round_above_max_fails_loud(self):
        prior = report(3, [finding("F1")], prior=[{"id": "F1", "status": "unresolved"}])
        current = report(4, [finding("F1")], prior=[{"id": "F1", "status": "unresolved"}])
        self.assertIn("exceeds max_rounds", failing(current, prior, rejected("F1")))

    def test_duplicate_ids_fail_loud(self):
        with self.assertRaises(GateError):
            decide(report(1, [finding("F1"), finding("F1")]))




class PriorReconciliationTest(unittest.TestCase):
    def test_round_two_without_prior_fails_loud(self):
        with self.assertRaises(GateError):
            decide(report(2, [finding("F1")]))

    def test_prior_finding_without_status_fails_loud(self):
        prior = report(1, [finding("F1"), finding("F2", title="Race on write", location="src/b.py:3")])
        current = report(2, [], prior=[{"id": "F1", "status": "resolved"}])
        with self.assertRaises(GateError):
            decide(current, prior, all_rejected(prior))

    def test_resolved_prior_still_listed_fails_loud(self):
        prior = report(1, [finding("F1")])
        current = report(2, [finding("F1")], prior=[{"id": "F1", "status": "resolved"}])
        with self.assertRaises(GateError):
            decide(current, prior, all_rejected(prior))

    def test_phantom_prior_id_fails_loud(self):
        prior = report(1, [finding("F1")])
        current = report(2, [], prior=[{"id": "F1", "status": "resolved"}, {"id": "F7", "status": "resolved"}])
        with self.assertRaises(GateError):
            decide(current, prior, all_rejected(prior))

    def test_all_priors_resolved_passes(self):
        prior = report(1, [finding("F1")])
        current = report(2, [], prior=[{"id": "F1", "status": "resolved"}])
        self.assertEqual(decide(current, prior, all_rejected(prior))["outcome"], "PASS")


class FindingShapeTest(unittest.TestCase):
    def test_id_must_match_pattern(self):
        with self.assertRaises(GateError):
            decide(report(1, [finding("bogus-id")]))

    def test_category_must_be_in_enum(self):
        with self.assertRaises(GateError):
            decide(report(1, [finding("F1", category="vibes")]))

    def test_location_must_be_path_with_optional_line_range(self):
        with self.assertRaises(GateError):
            decide(report(1, [finding("F1", location="C:\\x\\a.py:3:4")]))
        self.assertEqual(decide(report(1, [finding("F1", location="src/a.py:3-9")]))["outcome"], "CONTINUE")
        self.assertEqual(decide(report(1, [finding("F1", location="src/a.py")]))["outcome"], "CONTINUE")


class StallByIdTest(unittest.TestCase):
    def test_stalled_when_same_id_is_reraised_with_reworded_title(self):
        prior = report(1, [finding("F1", "High", title="Refresh token stored in plaintext")])
        current = report(2, [finding("F1", "High", title="Plaintext refresh token persisted")], prior=[{"id": "F1", "status": "unresolved"}])
        self.assertEqual(decide(current, prior, all_rejected(prior))["outcome"], "STALLED")

    def test_stalled_when_renumbered_but_same_fingerprint(self):
        prior = report(1, [finding("F1", "High")])
        current = report(2, [finding("F2", "High", location="src/a.py:40")], prior=[{"id": "F1", "status": "resolved"}])
        self.assertEqual(decide(current, prior, all_rejected(prior))["outcome"], "STALLED")

    def test_remaining_rejected_finding_stalls_even_after_other_was_fixed(self):
        prior = report(1, [finding("F1", "High"), finding("F2", "High", title="Race on write", location="src/b.py:3")])
        current = report(2, [finding("F2", "High", title="Race on write", location="src/b.py:3")], prior=[{"id": "F1", "status": "resolved"}, {"id": "F2", "status": "unresolved"}])
        self.assertEqual(decide(current, prior, fixed("F1") + rejected("F2"))["outcome"], "STALLED")
        self.assertEqual(decide(current, prior, fixed("F1", "F2"))["outcome"], "CONTINUE")

    def test_new_blocking_finding_alongside_rejected_repeat_continues(self):
        prior = report(1, [finding("F1", "High")])
        current = report(2, [finding("F1", "High"), finding("F2", "High", title="Race on write", location="src/b.py:3")], prior=[{"id": "F1", "status": "unresolved"}])
        self.assertEqual(decide(current, prior, rejected("F1"))["outcome"], "CONTINUE")

    def test_duplicate_prior_ids_fail_loud(self):
        prior = report(1, [finding("F1")])
        current = report(2, [finding("F1")], prior=[{"id": "F1", "status": "unresolved"}, {"id": "F1", "status": "unresolved"}])
        self.assertIn("more than once", failing(current, prior, rejected("F1")))


class StallNeedsRejectionTest(unittest.TestCase):
    def test_repeated_id_after_attempted_fix_continues(self):
        prior = report(1, [finding("F1", "High")])
        current = report(2, [finding("F1", "High")], prior=[{"id": "F1", "status": "unresolved"}])
        self.assertEqual(decide(current, prior, fixed("F1"))["outcome"], "CONTINUE")

    def test_repeated_id_after_rejection_stalls(self):
        prior = report(1, [finding("F1", "High")])
        current = report(2, [finding("F1", "High")], prior=[{"id": "F1", "status": "unresolved"}])
        self.assertEqual(decide(current, prior, rejected("F1"))["outcome"], "STALLED")

    def test_mixed_resolutions_continue(self):
        prior = report(1, [finding("F1", "High"), finding("F2", "High", title="Race on write", location="src/b.py:3")])
        current = report(2, [finding("F1", "High"), finding("F2", "High", title="Race on write", location="src/b.py:3")],
                         prior=[{"id": "F1", "status": "unresolved"}, {"id": "F2", "status": "unresolved"}])
        self.assertEqual(decide(current, prior, rejected("F1") + fixed("F2"))["outcome"], "CONTINUE")

    def test_prior_without_fixes_fails_loud(self):
        prior = report(1, [finding("F1", "High")])
        current = report(2, [finding("F1", "High")], prior=[{"id": "F1", "status": "unresolved"}])
        with self.assertRaises(GateError):
            decide(current, prior, None)

    def test_fixes_for_unknown_id_fail_loud(self):
        prior = report(1, [finding("F1", "High")])
        current = report(2, [finding("F1", "High")], prior=[{"id": "F1", "status": "unresolved"}])
        with self.assertRaises(GateError):
            decide(current, prior, rejected("F1", "F9"))

    def test_malformed_fixes_fail_loud(self):
        prior = report(1, [finding("F1", "High")])
        current = report(2, [finding("F1", "High")], prior=[{"id": "F1", "status": "unresolved"}])
        with self.assertRaises(GateError):
            decide(current, prior, [{"id": "F1", "resolution": "maybe", "note": "x"}])


class FixesCompletenessTest(unittest.TestCase):
    def test_missing_entry_for_fixable_prior_finding_fails_loud(self):
        prior = report(1, [finding("F1", "High"), finding("F2", "High", title="Race on write", location="src/b.py:3")])
        current = report(2, [finding("F2", "High", title="Race on write", location="src/b.py:3")], prior=[{"id": "F1", "status": "resolved"}, {"id": "F2", "status": "unresolved"}])
        with self.assertRaises(GateError) as ctx:
            decide(current, prior, fixed("F1"))
        self.assertIn("F2", str(ctx.exception))

    def test_entries_not_required_below_fix_floor_or_confidence_gate(self):
        prior = report(1, [finding("F1", "High"), finding("F2", "Low", title="Naming", location="src/c.py:1"), finding("F3", "Critical", confidence=50, title="Maybe", location="src/d.py:1")])
        current = report(2, [], prior=[{"id": "F1", "status": "resolved"}, {"id": "F2", "status": "resolved"}, {"id": "F3", "status": "resolved"}])
        self.assertEqual(decide(current, prior, fixed("F1"))["outcome"], "PASS")

    def test_duplicate_ids_in_fixes_fail_loud(self):
        prior = report(1, [finding("F1", "High")])
        current = report(2, [finding("F1", "High")], prior=[{"id": "F1", "status": "unresolved"}])
        with self.assertRaises(GateError):
            decide(current, prior, fixed("F1") + rejected("F1"))

    def test_fixes_without_prior_fails_loud(self):
        with self.assertRaises(GateError):
            decide(report(1, [finding("F1")]), None, fixed("F1"))


class ConfidenceBoundaryTest(unittest.TestCase):
    def test_confidence_exactly_80_is_kept(self):
        result = decide(report(1, [finding("F1", "High", confidence=80)]))
        self.assertEqual((result["outcome"], result["dropped_low_confidence"]), ("CONTINUE", []))

    def test_confidence_exactly_80_prior_finding_needs_a_fix_entry(self):
        prior = report(1, [finding("F1", "High", confidence=80)])
        current = report(2, [], prior=[{"id": "F1", "status": "resolved"}])
        self.assertIn("F1", failing(current, prior, []))


class FingerprintTest(unittest.TestCase):
    def test_path_is_part_of_the_fingerprint(self):
        a = review_gate.fingerprint(finding("F1", location="src/a.py:1"))
        b = review_gate.fingerprint(finding("F1", location="src/b.py:1"))
        self.assertNotEqual(a, b)

    def test_category_is_part_of_the_fingerprint(self):
        a = review_gate.fingerprint(finding("F1", category="correctness"))
        b = review_gate.fingerprint(finding("F1", category="security"))
        self.assertNotEqual(a, b)

    def test_same_title_in_another_file_is_not_a_repeat(self):
        prior = report(1, [finding("F1", "High", location="src/a.py:1")])
        current = report(2, [finding("F2", "High", location="src/b.py:1")], prior=[{"id": "F1", "status": "resolved"}])
        self.assertEqual(decide(current, prior, rejected("F1"))["outcome"], "CONTINUE")


class ExactShapeTest(unittest.TestCase):
    def test_unexpected_report_key_fails_loud(self):
        bad = report(1, [finding("F1")])
        bad["verdict"] = "PASS"
        self.assertIn("verdict", failing(bad))

    def test_unexpected_finding_key_fails_loud(self):
        bad = finding("F1")
        bad["fingerprint"] = "abc"
        self.assertIn("fingerprint", failing(report(1, [bad])))

    def test_empty_reviewer_or_target_fails_loud(self):
        bad = report(1, [finding("F1")], reviewer="")
        self.assertIn("reviewer", failing(bad))
        bad = report(1, [finding("F1")])
        bad["target"] = " "
        self.assertIn("target", failing(bad))

    def test_non_string_reviewer_fails_loud(self):
        bad = report(1, [finding("F1")])
        bad["reviewer"] = 5
        self.assertIn("reviewer", failing(bad))

    def test_unexpected_prior_findings_key_fails_loud(self):
        prior = report(1, [finding("F1")])
        current = report(2, [], prior=[{"id": "F1", "status": "resolved", "note": "x"}])
        self.assertIn("id and status", failing(current, prior, rejected("F1")))

    def test_unexpected_fixes_key_fails_loud(self):
        prior = report(1, [finding("F1")])
        current = report(2, [], prior=[{"id": "F1", "status": "resolved"}])
        fixes = [{"id": "F1", "resolution": "fixed", "note": "done", "fingerprint": "abc"}]
        self.assertIn("exactly id, resolution and note", failing(current, prior, fixes))


class MainTest(unittest.TestCase):
    def write(self, tmp, name, payload):
        path = Path(tmp) / name
        path.write_text(payload if isinstance(payload, str) else json.dumps(payload))
        return str(path)

    def test_round_one_prints_the_decision_and_exits_zero(self):
        with TemporaryDirectory() as tmp:
            code, out, err = run_main([self.write(tmp, "r1.json", report(1, [finding("F1")]))])
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["outcome"], "CONTINUE")

    def test_cli_decision_lists_advisory_ids(self):
        """The JSON that main prints carries advisory, which the orchestrator reads for the PR body."""
        with TemporaryDirectory() as tmp:
            code, out, _ = run_main([self.write(tmp, "r1.json", report(1, [finding("F1", "High"), finding("F2", "Medium")]))])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["advisory"], ["F2"])

    def test_contract_violation_exits_two_with_prefix(self):
        with TemporaryDirectory() as tmp:
            code, out, err = run_main([self.write(tmp, "r1.json", {})])
        self.assertEqual((code, out), (2, ""))
        self.assertTrue(err.startswith("review_gate: "))

    def test_missing_and_invalid_files_exit_two_naming_the_file(self):
        with TemporaryDirectory() as tmp:
            code, _, err = run_main(["/nonexistent/r1.json"])
            self.assertEqual(code, 2)
            self.assertIn("/nonexistent/r1.json", err)
            invalid = self.write(tmp, "r1.json", "{not json")
            code, _, err = run_main([invalid])
            self.assertEqual(code, 2)
            self.assertIn(f"{invalid}: Expecting", err)
            r2 = self.write(tmp, "r2.json", report(2, [finding("F1")], prior=[{"id": "F1", "status": "unresolved"}]))
            code, _, err = run_main([r2, "--prior", "/nonexistent/r1.json", "--fixes", "/nonexistent/f.json"])
            self.assertEqual(code, 2)
            self.assertIn("/nonexistent/r1.json", err)

    def test_gate_options_reach_the_decision(self):
        with TemporaryDirectory() as tmp:
            r1 = self.write(tmp, "r1.json", report(1, [finding("F1", "Medium"), finding("F2", "Low", title="Naming", location="src/b.py:1")]))
            code, out, _ = run_main([r1, "--max-rounds", "1", "--min-severity", "Medium", "--fix-floor", "Low"])
        decision = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(
            (decision["outcome"], decision["max_rounds"], decision["min_severity"], decision["blocking"], decision["fixable"]),
            ("EXHAUSTED", 1, "Medium", ["F1"], ["F1", "F2"]),
        )

    def test_fixes_without_prior_exits_two(self):
        with TemporaryDirectory() as tmp:
            r1 = self.write(tmp, "r1.json", report(1, [finding("F1")]))
            f1 = self.write(tmp, "f1.json", rejected("F1"))
            code, out, err = run_main([r1, "--fixes", f1])
        self.assertEqual((code, out), (2, ""))
        self.assertIn("--fixes without --prior", err)

    def test_script_entry_point_via_subprocess(self):
        with TemporaryDirectory() as tmp:
            r1 = self.write(tmp, "r1.json", report(1, []))
            done = subprocess.run([sys.executable, "-I", review_gate.__file__, r1, "--phase", "plan"], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(json.loads(done.stdout)["outcome"], "PASS")


if __name__ == "__main__":
    unittest.main()
