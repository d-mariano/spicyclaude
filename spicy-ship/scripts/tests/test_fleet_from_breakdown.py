"""Tests for fleet_from_breakdown: a design-breakdown folder becomes a fleet manifest."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

import fleet_from_breakdown
from fleet_from_breakdown import BreakdownError, build, unordered
from fleet_plan import decide


class BreakdownTestCase(unittest.TestCase):
    """A temporary breakdown folder and helpers to fill it."""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def ticket(self, sid, blocks_on=(), coordinates_with=(), kind="story"):
        """Write a ticket file the way design-breakdown does."""
        text = (
            "---\n"
            f'breakdown_id: "{sid}"\n'
            f"type: {kind}            # epic | story | task | spike | bug\n"
            "size: M\n"
            f"blocks_on: {json.dumps(list(blocks_on))}      # merged first\n"
            f"coordinates_with: {json.dumps(list(coordinates_with))}\n"
            "---\n"
            f"# Ticket {sid}\n"
        )
        (self.folder / f"{sid}-ticket.md").write_text(text)

    def manifest(self):
        """Return the manifest the build wrote."""
        return json.loads((self.folder / "fleet.json").read_text())

    def deps(self):
        """Return each story's dependencies by id, in manifest order."""
        return {story["id"]: story["depends_on"] for story in self.manifest()["stories"]}


class BuildTest(BreakdownTestCase):
    """Tickets become pending stories with their stated dependencies."""

    def test_writes_a_manifest_the_planner_accepts(self):
        self.ticket("01")
        self.ticket("02", blocks_on=["01"])
        self.ticket("03")
        result = build(self.folder, "main")
        manifest = self.manifest()
        self.assertEqual(manifest["trunk"], "main")
        self.assertEqual(
            manifest["stories"][1],
            {"id": "02", "story": "02-ticket.md", "depends_on": ["01"], "status": "pending"},
        )
        self.assertEqual(result["stories"], 3)
        self.assertEqual(result["added"], [])
        self.assertEqual([run["story"] for run in decide(manifest, max_parallel=5)["start"]], ["01", "03"])

    def test_lists_a_story_after_what_it_depends_on(self):
        self.ticket("01", blocks_on=["02"])
        self.ticket("02")
        build(self.folder, "main")
        self.assertEqual(list(self.deps()), ["02", "01"])

    def test_leaves_out_the_epic_and_files_without_frontmatter(self):
        self.ticket("01")
        (self.folder / "epic.md").write_text("---\ntype: epic\n---\n# Epic\n")
        (self.folder / "jira-keys.md").write_text("# Keys\n")
        result = build(self.folder, "main")
        self.assertEqual(list(self.deps()), ["01"])
        self.assertEqual(result["skipped"], [])

    def test_skips_a_spike_and_reports_it(self):
        self.ticket("01")
        self.ticket("02", kind="spike")
        result = build(self.folder, "main")
        self.assertEqual(list(self.deps()), ["01"])
        self.assertEqual(result["skipped"], ["02"])


class AddedDependencyTest(BreakdownTestCase):
    """Dependencies the fleet needs and the breakdown did not state."""

    def test_coordinating_tickets_run_one_after_the_other(self):
        self.ticket("01", coordinates_with=["02"])
        self.ticket("02", coordinates_with=["01"])
        result = build(self.folder, "main")
        self.assertEqual(self.deps(), {"01": [], "02": ["01"]})
        self.assertEqual(result["added"], [{"story": "02", "depends_on": "01", "why": "they touch the same code"}])

    def test_coordinating_tickets_already_in_a_chain_gain_nothing(self):
        self.ticket("01")
        self.ticket("02", blocks_on=["01"])
        self.ticket("03", blocks_on=["02"], coordinates_with=["01"])
        self.assertEqual(build(self.folder, "main")["added"], [])

    def test_unrelated_dependencies_are_chained_onto_one_branch(self):
        self.ticket("01")
        self.ticket("02")
        self.ticket("03", blocks_on=["01", "02"])
        result = build(self.folder, "main")
        self.assertEqual(self.deps()["02"], ["01"])
        self.assertEqual(result["added"], [{"story": "02", "depends_on": "01", "why": "03 builds on both"}])

    def test_chaining_repairs_a_story_it_gave_a_second_dependency(self):
        self.ticket("01")
        self.ticket("02")
        self.ticket("03", blocks_on=["01"])
        self.ticket("04", blocks_on=["02", "03"])
        build(self.folder, "main")
        decide(self.manifest())
        self.assertIn("02", self.deps()["03"])
        self.assertIn("01", self.deps()["02"])


class SyncTest(BreakdownTestCase):
    """A sync rebuilds the manifest from the tickets and keeps what the fleet has done."""

    def setUp(self):
        super().setUp()
        self.ticket("01")
        self.ticket("02", blocks_on=["01"])
        self.ticket("03")
        build(self.folder, "main")
        manifest = self.manifest()
        manifest["stories"][0].update(status="done", branch="ship/001-one", pr="https://example/1")
        (self.folder / "fleet.json").write_text(json.dumps(manifest))
        self.done = manifest["stories"][0]

    def test_keeps_a_started_story_and_the_trunk(self):
        self.ticket("01", blocks_on=["03"])
        build(self.folder, sync=True)
        self.assertEqual(self.manifest()["trunk"], "main")
        self.assertEqual(self.manifest()["stories"][0], self.done)

    def test_adds_a_new_ticket_and_updates_a_pending_one(self):
        self.ticket("02", blocks_on=["01", "04"])
        self.ticket("04", blocks_on=["01"])
        result = build(self.folder, sync=True)
        self.assertEqual(result["new"], ["04"])
        self.assertEqual(self.deps()["02"], ["01", "04"])
        decide(self.manifest())

    def test_drops_a_pending_story_whose_ticket_is_gone(self):
        (self.folder / "03-ticket.md").unlink()
        result = build(self.folder, sync=True)
        self.assertEqual(result["removed"], ["03"])
        self.assertEqual(list(self.deps()), ["01", "02"])

    def test_keeps_a_started_story_whose_ticket_is_gone(self):
        (self.folder / "01-ticket.md").unlink()
        build(self.folder, sync=True)
        self.assertEqual(self.manifest()["stories"][0], self.done)
        self.assertEqual(self.deps()["02"], ["01"])

    def test_a_new_ticket_waits_for_the_started_story_it_coordinates_with(self):
        self.ticket("00", coordinates_with=["01"])
        result = build(self.folder, sync=True)
        self.assertEqual(self.deps()["00"], ["01"])
        self.assertEqual(result["added"][0]["story"], "00")

    def finish(self, *ids, **extra):
        """Mark stories done in the manifest, each on its own branch."""
        manifest = self.manifest()
        for entry in manifest["stories"]:
            if entry["id"] in ids:
                entry.update(status="done", branch=f"ship/{entry['id']}", **extra)
        (self.folder / "fleet.json").write_text(json.dumps(manifest))

    def test_a_ticket_that_touches_two_separate_started_stories_waits_for_one(self):
        self.finish("01", "03")
        self.ticket("04", coordinates_with=["01", "03"])
        result = build(self.folder, sync=True)
        self.assertEqual(self.deps()["04"], ["01"])
        self.assertEqual(result["conflicts"], [{"story": "04", "with": "03"}])

    def test_blocking_on_two_separate_started_stories_needs_them_merged(self):
        self.finish("01", "03")
        self.ticket("04", blocks_on=["01", "03"])
        with self.assertRaisesRegex(BreakdownError, "04-ticket.md: builds on '01' and '03'.*merge their pull requests"):
            build(self.folder, sync=True)
        self.finish("01", "03", merged=True)
        build(self.folder, sync=True)
        self.assertEqual(self.deps()["04"], ["01", "03"])

    def test_a_ticket_is_not_chained_behind_a_merged_story_it_touches(self):
        self.finish("01", "03", merged=True)
        self.ticket("04", coordinates_with=["01", "03"])
        result = build(self.folder, sync=True)
        self.assertEqual((self.deps()["04"], result["conflicts"]), ([], []))

    def test_needs_a_manifest(self):
        (self.folder / "fleet.json").unlink()
        with self.assertRaisesRegex(BreakdownError, "cannot read the manifest"):
            build(self.folder, sync=True)


class RefusalTest(BreakdownTestCase):
    """A folder that cannot become a fleet is refused with the reason."""

    def refused(self, pattern):
        """Assert the build fails with a message matching the pattern and writes nothing."""
        with self.assertRaisesRegex(BreakdownError, pattern):
            build(self.folder, "main")
        self.assertFalse((self.folder / "fleet.json").exists())

    def test_no_tickets(self):
        self.refused("no story, task or bug")

    def test_unknown_dependency(self):
        self.ticket("01", blocks_on=["09"])
        self.refused("unknown ticket '09'")

    def test_blocking_on_a_spike(self):
        self.ticket("01", kind="spike")
        self.ticket("02", blocks_on=["01"])
        self.refused("blocks on '01'")

    def test_cycle(self):
        self.ticket("01", blocks_on=["02"])
        self.ticket("02", blocks_on=["01"])
        self.refused("cycle among 01, 02")

    def test_duplicate_id(self):
        self.ticket("01")
        (self.folder / "01b-copy.md").write_text((self.folder / "01-ticket.md").read_text())
        self.refused("also in")

    def test_missing_list(self):
        (self.folder / "01-ticket.md").write_text('---\nbreakdown_id: "01"\ntype: story\nblocks_on: []\n---\n')
        self.refused("coordinates_with must be a list")

    def test_unquoted_ids(self):
        (self.folder / "01-ticket.md").write_text(
            '---\nbreakdown_id: "01"\ntype: story\nblocks_on: [02x]\ncoordinates_with: []\n---\n'
        )
        self.refused("cannot read blocks_on")

    def test_existing_manifest_is_never_overwritten(self):
        self.ticket("01")
        (self.folder / "fleet.json").write_text("{}")
        with self.assertRaisesRegex(BreakdownError, "already exists"):
            build(self.folder, "main")
        self.assertEqual((self.folder / "fleet.json").read_text(), "{}")


class UnorderedTest(BreakdownTestCase):
    """A hand-written manifest that runs related tickets side by side is caught."""

    def hand_written(self, *stories):
        """Write a manifest of (id, dependencies, extra keys) and return its path."""
        entries = [
            {"id": sid, "story": f"{sid}-ticket.md", "depends_on": list(deps), "status": "pending", **extra}
            for sid, deps, extra in stories
        ]
        path = self.folder / "night-1.json"
        path.write_text(json.dumps({"trunk": "main", "stories": entries}))
        return path

    def test_related_tickets_without_an_order_are_listed_once(self):
        self.ticket("01", coordinates_with=["02"])
        self.ticket("02", coordinates_with=["01"])
        self.ticket("03", blocks_on=["01"])
        path = self.hand_written(("01", [], {}), ("02", [], {}), ("03", [], {}))
        self.assertEqual(unordered(path), [
            {"story": "02", "with": "01", "why": "01 coordinates with 02"},
            {"story": "03", "with": "01", "why": "03 blocks on 01"},
        ])

    def test_an_order_through_another_story_is_enough(self):
        self.ticket("01")
        self.ticket("02")
        self.ticket("03", blocks_on=["01"])
        self.assertEqual(unordered(self.hand_written(("01", [], {}), ("02", ["01"], {}), ("03", ["02"], {}))), [])

    def test_stories_that_can_no_longer_be_ordered_are_passed_over(self):
        self.ticket("01")
        self.ticket("02", coordinates_with=["01"])
        done = {"status": "done", "branch": "ship/001-a"}
        for first, second in ((done | {"merged": True}, {}), (done, done)):
            with self.subTest(first):
                self.assertEqual(unordered(self.hand_written(("01", [], first), ("02", [], second))), [])

    def test_a_story_without_frontmatter_and_tickets_outside_the_fleet_are_ignored(self):
        (self.folder / "01-ticket.md").write_text("# Plain story\n")
        self.ticket("02", blocks_on=["99"], coordinates_with=["01"])
        self.assertEqual(unordered(self.hand_written(("01", [], {}), ("02", [], {}))), [])


class CliTest(BreakdownTestCase):
    """The command prints the result, or exits 2 with the reason."""

    def run_cli(self, *argv):
        """Run main and return its exit code, stdout and stderr."""
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = fleet_from_breakdown.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_prints_the_result(self):
        self.ticket("01")
        code, out, _ = self.run_cli(str(self.folder), "--trunk", "main")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["stories"], 1)

    def test_sync_prints_what_changed(self):
        self.ticket("01")
        self.run_cli(str(self.folder), "--trunk", "main")
        self.ticket("02")
        code, out, _ = self.run_cli(str(self.folder), "--sync")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["new"], ["02"])

    def test_check_prints_the_pairs_and_writes_nothing(self):
        self.ticket("01")
        self.run_cli(str(self.folder), "--trunk", "main")
        before = (self.folder / "fleet.json").read_text()
        self.assertEqual(self.run_cli(str(self.folder / "fleet.json"), "--check")[:2], (0, "[]\n"))
        self.assertEqual((self.folder / "fleet.json").read_text(), before)

    def test_refusal_exits_2(self):
        code, out, err = self.run_cli(str(self.folder), "--trunk", "main")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("fleet_from_breakdown:", err)


if __name__ == "__main__":
    unittest.main()
