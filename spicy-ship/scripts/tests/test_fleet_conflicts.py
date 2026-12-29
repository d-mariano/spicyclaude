"""Tests for fleet_conflicts: which open pull requests of a fleet touch each other."""

import io
import json
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

import fleet_conflicts
from fleet_conflicts import compare


def git(cwd, *args):
    """Run git in cwd with an identity and return its output."""
    command = ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip()


class CompareTest(unittest.TestCase):
    """Stories that finished on branches of their own, each with the files it wrote."""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        git(self.repo, "init", "-q", "-b", "main")
        self.commit({"README.md": "".join(f"line {n}\n" for n in range(20)), "notes.md": "x\n"})
        self.stories = []

    def commit(self, files):
        for name, text in files.items():
            (self.repo / name).write_text(text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "work")

    def readme(self, line, text):
        """Return the current README with one line replaced."""
        lines = (self.repo / "README.md").read_text().splitlines(keepends=True)
        lines[line] = text + "\n"
        return "".join(lines)

    def finish(self, sid, files, deps=(), **extra):
        """Commit files on the story's branch, stacked on its last dependency; files maps a name to text or (line, text)."""
        git(self.repo, "checkout", "-q", "-b", f"ship/{sid}", f"ship/{deps[-1]}" if deps else "main")
        self.commit({name: self.readme(*text) if isinstance(text, tuple) else text for name, text in files.items()})
        self.stories.append({
            "id": sid, "story": f"{sid}.md", "depends_on": list(deps), "status": "done", "branch": f"ship/{sid}", **extra,
        })

    def pairs(self):
        return compare({"trunk": "main", "stories": self.stories}, self.repo)

    def test_the_same_line_is_a_conflict(self):
        self.finish("A", {"README.md": (3, "a")})
        self.finish("B", {"README.md": (3, "b")})
        self.assertEqual(self.pairs(), [{"stories": ["A", "B"], "conflicts": ["README.md"], "shared": []}])

    def test_distant_lines_of_one_file_are_shared_and_not_a_conflict(self):
        self.finish("A", {"README.md": (1, "a")})
        self.finish("B", {"README.md": (18, "b")})
        self.assertEqual(self.pairs(), [{"stories": ["A", "B"], "conflicts": [], "shared": ["README.md"]}])

    def test_stories_that_touch_different_files_are_left_out(self):
        self.finish("A", {"a.txt": "a"})
        self.finish("B", {"b.txt": "b"})
        self.assertEqual(self.pairs(), [])

    def test_stacked_merged_and_unfinished_stories_are_not_compared(self):
        self.finish("A", {"notes.md": "a"})
        self.finish("B", {"notes.md": "b"}, deps=["A"])
        self.finish("C", {"notes.md": "c"}, merged=True)
        self.finish("D", {"notes.md": "d"})
        self.stories[-1]["status"] = "running"
        self.assertEqual(self.pairs(), [])

    def test_a_file_told_for_the_stories_below_is_not_repeated(self):
        self.finish("A", {"notes.md": "a"})
        self.finish("B", {"notes.md": "b"})
        self.finish("C", {"other.md": "c"}, deps=["B"])
        self.assertEqual([pair["stories"] for pair in self.pairs()], [["A", "B"]])

    def test_a_branch_known_only_from_origin_is_compared(self):
        self.finish("A", {"notes.md": "a"})
        self.finish("B", {"notes.md": "b"})
        git(self.repo, "update-ref", "refs/remotes/origin/ship/A", "ship/A")
        git(self.repo, "branch", "-D", "ship/A")
        self.assertEqual(self.pairs()[0]["conflicts"], ["notes.md"])

    def test_the_repository_is_left_as_it_was(self):
        self.finish("A", {"notes.md": "a"})
        self.finish("B", {"notes.md": "b"})
        before = git(self.repo, "for-each-ref"), git(self.repo, "status", "--porcelain")
        self.pairs()
        self.assertEqual((git(self.repo, "for-each-ref"), git(self.repo, "status", "--porcelain")), before)

    def test_the_cli_prints_json_and_a_missing_branch_exits_1(self):
        self.finish("A", {"notes.md": "a"})
        self.finish("B", {"notes.md": "b"})
        manifest = self.repo / "fleet.json"
        for branch, expected in (("ship/B", 0), ("ship/gone", 1)):
            self.stories[1]["branch"] = branch
            manifest.write_text(json.dumps({"trunk": "main", "stories": self.stories}))
            out, err = io.StringIO(), io.StringIO()
            with self.subTest(branch), redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(fleet_conflicts.main([str(manifest), "--repo", str(self.repo)]), expected)
            self.assertEqual(bool(out.getvalue()), expected == 0)
