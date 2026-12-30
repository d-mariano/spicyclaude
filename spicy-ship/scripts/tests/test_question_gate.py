"""Tests for question_gate: which open questions the mode decides, and which go to the user."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

import question_gate
from question_gate import GateError, apply, decide

DEFER = "Defer — file under Stakeholder decisions needed before merge"


def question(qid, recommended=True, reversibility="reversible", impact="local"):
    """Build a question with two options and a deferral; recommended marks the first option."""
    first = "Hash (Recommended)" if recommended else "Hash"
    built = {
        "id": qid, "phase": "planner", "header": "Token store", "question": f"{qid}: hash or\nencrypt?",
        "options": [
            {"label": first, "description": "Leaked rows are useless · Counter: no recovery"},
            {"label": "Encrypt", "description": "Reversible · Counter: a leaked key leaks all"},
            {"label": DEFER, "description": "Keep plaintext · Counter: AC-3 stays unmet"},
        ],
        "reversibility": reversibility, "impact": impact,
    }
    if recommended:
        built["recommended"] = first
    return built


def config(mode="auto", escalate=("irreversible",)):
    return {"questions": {"mode": mode, "escalate": list(escalate)}}


def asked(*questions, phase="planner"):
    return {"phase": phase, "questions": list(questions)}


class DecideTest(unittest.TestCase):
    """In auto mode only a question with an escalated property goes to the user, lean or no lean."""

    def outcome(self, *questions, answers=None, **settings):
        result = decide(asked(*questions), config(**settings), answers or {})
        return result["outcome"], [each["id"] for each in result["ask"]], [each["chosen"] for each in result["decided"]]

    def test_a_recommended_question_is_decided(self):
        self.assertEqual(self.outcome(question("Q1")), ("DECIDED", [], ["Hash (Recommended)"]))

    def test_a_question_that_cannot_be_undone_goes_to_the_user_even_with_a_recommendation(self):
        self.assertEqual(self.outcome(question("Q1", reversibility="irreversible")), ("ASK", ["Q1"], []))

    def test_an_external_question_with_a_recommendation_goes_to_the_user_when_external_is_escalated(self):
        external = question("Q1", impact="external")
        self.assertEqual(self.outcome(external), ("DECIDED", [], ["Hash (Recommended)"]))
        self.assertEqual(self.outcome(external, escalate=("irreversible", "external")), ("ASK", ["Q1"], []))

    def test_a_costly_question_with_a_recommendation_is_decided(self):
        self.assertEqual(self.outcome(question("Q1", reversibility="costly")), ("DECIDED", [], ["Hash (Recommended)"]))

    def test_no_lean_on_something_that_can_be_undone_takes_the_first_option(self):
        for reversibility in ("reversible", "costly"):
            with self.subTest(reversibility):
                self.assertEqual(self.outcome(question("Q1", False, reversibility)), ("DECIDED", [], ["Hash"]))

    def test_no_lean_on_something_that_cannot_be_undone_goes_to_the_user(self):
        self.assertEqual(self.outcome(question("Q1", False, "irreversible")), ("ASK", ["Q1"], []))

    def test_the_external_guard_applies_only_when_configured(self):
        external = question("Q1", False, impact="external")
        self.assertEqual(self.outcome(external)[0], "DECIDED")
        self.assertEqual(self.outcome(external, escalate=("irreversible", "external")), ("ASK", ["Q1"], []))

    def test_without_guards_everything_is_decided(self):
        self.assertEqual(self.outcome(question("Q1", False, "irreversible"), escalate=()), ("DECIDED", [], ["Hash"]))

    def test_raise_mode_decides_nothing(self):
        self.assertEqual(self.outcome(question("Q1"), question("Q2", False), mode="raise"), ("ASK", ["Q1", "Q2"], []))

    def test_an_answered_question_is_neither_asked_nor_decided(self):
        found = self.outcome(question("Q1", False, "irreversible"), question("Q2"), answers={"planner:Q1": "Encrypt"})
        self.assertEqual(found, ("DECIDED", [], ["Hash (Recommended)"]))

    def test_one_guarded_question_does_not_hold_back_the_decisions_on_the_others(self):
        found = self.outcome(question("Q1"), question("Q2", False, "irreversible"), question("Q3"))
        self.assertEqual(found, ("ASK", ["Q2"], ["Hash (Recommended)", "Hash (Recommended)"]))

    def test_a_deferral_is_never_the_choice(self):
        only_defer = question("Q1", False)
        only_defer["options"] = only_defer["options"][2:]
        with self.assertRaisesRegex(GateError, "Q1: no option but a deferral"):
            decide(asked(only_defer), config(), {})

    def test_contract_violations_raise(self):
        wrong_label = question("Q1") | {"recommended": "Something else"}
        cases = {
            "must be": ({"questions": []}, config()),
            "questions.mode": (asked(question("Q1")), {"questions": {"mode": "ask", "escalate": []}}),
            "questions.escalate": (asked(question("Q1")), {"questions": {"mode": "auto"}}),
            "every question needs": (asked({"id": "Q1"}), config()),
            "is not one of its options": (asked(wrong_label), config()),
        }
        for message, (questions, settings) in cases.items():
            with self.subTest(message), self.assertRaisesRegex(GateError, message):
                decide(questions, settings, {})


class ApplyTest(unittest.TestCase):
    """The gate's answers land in answers.json and in the decisions log, where the pull request reads them."""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.write("ship-config.json", config())
        self.write("questions.json", asked(question("Q4"), question("Q5", False), question("Q6", False, "irreversible")))

    def write(self, name, content):
        (self.folder / name).write_text(json.dumps(content))

    def read(self, name):
        return (self.folder / name).read_text()

    def test_decisions_are_answered_and_logged_and_the_guarded_one_is_left_open(self):
        result = apply(self.folder)
        self.assertEqual((result["outcome"], [each["id"] for each in result["ask"]]), ("ASK", ["Q6"]))
        self.assertEqual(json.loads(self.read("answers.json")), {"planner:Q4": "Hash (Recommended)", "planner:Q5": "Hash"})
        self.assertEqual(self.read("decisions.md").splitlines(), [
            "- D1 · planner · Q4: Q4: hash or encrypt? → Hash · reversible · auto: the planner's recommendation",
            "- D2 · planner · Q5: Q5: hash or encrypt? → Hash · reversible · auto: the inputs gave no lean; took the first option",
        ])

    def test_the_log_and_the_answers_already_there_are_kept(self):
        (self.folder / "decisions.md").write_text("- D7 · explorer · Earlier? → yes · reversible · it was clear")
        self.write("answers.json", {"explorer:Q1": "Kept"})
        apply(self.folder)
        log = self.read("decisions.md").splitlines()
        self.assertEqual((log[0][:5], log[1][:5], log[2][:5]), ("- D7 ", "- D8 ", "- D9 "))
        self.assertEqual(json.loads(self.read("answers.json"))["explorer:Q1"], "Kept")

    def test_a_second_run_decides_nothing_twice(self):
        apply(self.folder)
        before = self.read("decisions.md"), self.read("answers.json")
        self.assertEqual(apply(self.folder)["decided"], [])
        self.assertEqual((self.read("decisions.md"), self.read("answers.json")), before)

    def test_raise_mode_writes_nothing(self):
        self.write("ship-config.json", config(mode="raise"))
        self.assertEqual(len(apply(self.folder)["ask"]), 3)
        self.assertFalse((self.folder / "answers.json").exists() or (self.folder / "decisions.md").exists())

    def test_the_cli_prints_json_and_exits_2_on_a_contract_violation(self):
        for name, expected in (("questions.json", 0), ("absent.json", 2)):
            out, err = io.StringIO(), io.StringIO()
            if expected:
                (self.folder / "questions.json").unlink()
            with self.subTest(name), redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(question_gate.main([str(self.folder)]), expected)
            self.assertEqual(bool(out.getvalue()), expected == 0)
            self.assertEqual(err.getvalue().startswith("question_gate: "), expected == 2)
