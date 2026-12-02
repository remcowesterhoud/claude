"""Shared test helpers."""
import os
import shutil
import subprocess
from pathlib import Path

FAKE_GRADLEW = Path(__file__).parent / "fakes" / "fake_gradlew"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def head_sha(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD").strip()


def make_repo(tmp: Path) -> Path:
    """Git repo (branch main, local identity, one commit) with build.gradle at the root and in
    mod-a/, and fake_gradlew copied in as an executable ./gradlew."""
    repo = Path(tmp) / "repo"
    (repo / "mod-a").mkdir(parents=True)
    subprocess.run(["git", "-c", "init.defaultBranch=main", "init", "-q", str(repo)], check=True)
    git(repo, "config", "user.name", "Swarm Test")
    git(repo, "config", "user.email", "swarm-test@example.com")
    git(repo, "config", "commit.gpgsign", "false")
    (repo / "build.gradle").write_text("// root\n")
    (repo / "mod-a" / "build.gradle").write_text("// mod-a\n")
    gradlew = repo / "gradlew"
    shutil.copy(FAKE_GRADLEW, gradlew)
    gradlew.chmod(gradlew.stat().st_mode | 0o111)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "initial")
    return repo
