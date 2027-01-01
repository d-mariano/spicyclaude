"""Every skill an agent preloads exists: Claude Code skips a name it cannot find without a word."""
import pathlib
import unittest

REPO = pathlib.Path(__file__).resolve().parents[3]


def preloaded(agent: pathlib.Path) -> list[str]:
    """The skills named on the `skills:` line of an agent's header."""
    header = agent.read_text().split("---")[1]
    for line in header.splitlines():
        if line.startswith("skills:"):
            return [name.strip() for name in line.removeprefix("skills:").split(",")]
    return []


class AgentSkillsTest(unittest.TestCase):
    def test_every_preloaded_skill_is_a_skill_of_a_plugin_here(self):
        agents = sorted(REPO.glob("spicy-*/agents/**/*.md"))
        named = {agent: preloaded(agent) for agent in agents}
        self.assertTrue(any(named.values()), "no agent preloads a skill, so this test reads nothing")
        for agent, skills in named.items():
            for skill in skills:
                plugin, _, name = skill.partition(":")
                with self.subTest(agent=agent.name, skill=skill):
                    self.assertTrue((REPO / plugin / "skills" / name / "SKILL.md").is_file())

    def test_every_reviewer_preloads_the_principles(self):
        reviewers = sorted(REPO.glob("spicy-review/agents/*.md")) + sorted(REPO.glob("spicy-ship/agents/phase/*-reviewer.md"))
        self.assertEqual(len(reviewers), 12)
        for agent in reviewers:
            with self.subTest(agent=agent.name):
                self.assertIn("spicy-skills:engineering-principles", preloaded(agent))
