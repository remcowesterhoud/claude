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
        i_detach = body.index("--detach", i_started)
        i_ready = body.index("ready", i_detach)
        self.assertLess(i_started, i_detach)
        self.assertLess(i_detach, i_ready)

    def test_skill_waits_with_monitor_not_background_bash(self):
        _, body = split_frontmatter(SKILL_MD.read_text())
        for needle in ("Monitor", "test -f D/swarm_result.json", "test -f D/compare_result.json",
                       "compare --run-dir D --normal-branch <normal branch> --detach",
                       "--parallel", "winner_branch", "/clear", "soft cap"):
            self.assertIn(needle, body)
        # run_in_background may only appear as a prohibition
        for line in body.splitlines():
            if "run_in_background" in line:
                self.assertIn("Do not use `run_in_background`", line)

    def test_no_global_agent_files(self):
        self.assertEqual(glob.glob(str(Path.home() / ".claude/agents/swarm*")), [])


if __name__ == "__main__":
    unittest.main()
