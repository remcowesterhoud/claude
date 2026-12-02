"""Targeted Gradle gate: re-verify a worker's change by compiling/running only new/changed tests."""
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from swarm import git_ops

DEFAULT_GRADLE = ["./gradlew", "-q", "--console=plain"]
_BUILD_FILES = ("build.gradle", "build.gradle.kts")
_TEST_FILE = re.compile(r"^(?:(?P<module>.*?)/)?src/test/java/(?P<path>.+)\.java$")
_TEST_SUFFIXES = ("Test", "Tests", "IT")
_LOG_TAIL_LINES = 50


@dataclass
class GateResult:
    passed: bool
    reason: str | None
    commands: list[list[str]]
    log_tail: str


def touched_modules(worktree: Path, files: list[str]) -> list[str]:
    """Nearest ancestor dir (relative; "." for root) holding a build.gradle[.kts], per changed .java file."""
    root = Path(worktree)
    modules: set[str] = set()
    for f in files:
        if not f.endswith(".java"):
            continue
        parent = Path(f).parent
        while True:
            if any((root / parent / b).is_file() for b in _BUILD_FILES):
                modules.add(parent.as_posix())
                break
            if parent == Path("."):
                break
            parent = parent.parent
    return sorted(modules)


def test_classes(files: list[str]) -> dict[str, list[str]]:
    """module -> FQNs of changed test classes under src/test/java (names ending Test/Tests/IT)."""
    result: dict[str, list[str]] = {}
    for f in files:
        m = _TEST_FILE.match(f)
        if not m:
            continue
        fqn = m.group("path").replace("/", ".")
        if not fqn.rsplit(".", 1)[-1].endswith(_TEST_SUFFIXES):
            continue
        result.setdefault(m.group("module") or ".", []).append(fqn)
    return {mod: sorted(fqns) for mod, fqns in sorted(result.items())}


def _tail(text: str) -> str:
    return "\n".join(text.splitlines()[-_LOG_TAIL_LINES:])


def run_gate(worktree: Path, base: str, gradle: list[str] | None = None, timeout_s: int = 1800) -> GateResult:
    gradle = list(gradle) if gradle is not None else list(DEFAULT_GRADLE)
    files = git_ops.changed_files(worktree, base)
    modules = touched_modules(worktree, files)
    if not modules:
        return GateResult(False, "no java changes", [], "")
    # A deleted test class can't be run; only consider files that still exist.
    present = [f for f in files if (Path(worktree) / f).exists()]
    tests = test_classes(present)
    if not tests:
        return GateResult(False, "no tests added", [], "")

    commands: list[list[str]] = []
    output = ""
    for module in modules:
        fqns = tests.get(module)
        if fqns:
            cmd = gradle + ["-p", module, "test"]
            for fqn in fqns:
                cmd += ["--tests", fqn]
        else:
            cmd = gradle + ["-p", module, "compileTestJava"]
        commands.append(cmd)
        try:
            proc = subprocess.run(
                cmd, cwd=worktree, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, timeout=timeout_s,
            )
            output += proc.stdout or ""
            ok = proc.returncode == 0
        except subprocess.TimeoutExpired as e:
            partial = e.stdout.decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            output += partial + f"\n[gate] timed out after {timeout_s}s\n"
            ok = False
        except OSError as e:
            output += f"[gate] could not run {cmd[0]}: {e}\n"
            ok = False
        if not ok:
            return GateResult(False, "command failed: " + " ".join(cmd), commands, _tail(output))
    return GateResult(True, None, commands, _tail(output))
