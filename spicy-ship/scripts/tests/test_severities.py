"""Tests for the shared severity scale."""

import json
import unittest
from pathlib import Path

from severities import SEVERITIES

SCHEMA = Path(__file__).resolve().parents[2] / "skills" / "review-loop" / "references" / "findings.schema.json"


class SeveritiesTest(unittest.TestCase):
    """The findings schema and the scripts accept the same severities."""

    def test_findings_schema_lists_the_same_scale(self):
        schema = json.loads(SCHEMA.read_text())
        self.assertEqual(schema["$defs"]["finding"]["properties"]["severity"]["enum"], list(SEVERITIES))
