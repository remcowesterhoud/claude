import glob
import unittest
from pathlib import Path

SKILL_MD = Path(__file__).resolve().parent.parent / "SKILL.md"


def split_frontmatter(text):
    lines = text.splitlines()
    assert lines[0] == "---", "SKILL.md must start with frontmatter"
    end = lines.index("---", 1)
    fm = {}
    for line in lines[1:end]:
        key, _, value = line.partition(":")
        fm[key.strip()] = value.strip()
    return fm, "\n".join(lines[end + 1:])


class SkillTest(unittest.TestCase):
    def test_skill_frontmatter(self):
        fm, body = split_frontmatter(SKILL_MD.read_text())
        self.assertEqual(fm["name"], "swarm-implement")
        self.assertEqual(fm["disable-model-invocation"], "true")
        i_started = body.index("swarm_started")
        i_bg = body.index("run_in_background", i_started)
        i_ready = body.index("ready", i_bg)
        self.assertLess(i_started, i_bg)
        self.assertLess(i_bg, i_ready)

    def test_no_global_agent_files(self):
        self.assertEqual(glob.glob(str(Path.home() / ".claude/agents/swarm*")), [])


if __name__ == "__main__":
    unittest.main()
