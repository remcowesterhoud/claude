"""Model IDs, defaults and paths for the swarm-implement skill."""
from pathlib import Path

WORKER_MODEL = "claude-haiku-5-5"
JUDGE_MODEL = "claude-opus-5-5"
COMPARATOR_MODEL = "claude-opus-5-5"

DEFAULT_WORKERS = 10
FINALISTS = 3

RUNS_ROOT = Path.home() / ".claude" / "swarm-runs"
PROJECTS_ROOT = Path.home() / ".claude" / "projects"
SKILL_DIR = Path(__file__).resolve().parent.parent
