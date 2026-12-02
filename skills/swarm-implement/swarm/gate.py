"""Targeted Gradle gate: re-verify a worker's change by compiling/running only new/changed tests."""
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from swarm import config, git_ops

DEFAULT_GRADLE = ["./gradlew", "-q", "--console=plain", "-Pskip.fe.build=true"]
_DAEMON_IDLE_OPT = "-Dorg.gradle.daemon.idletimeout=600000"
_BUILD_FILES = ("build.gradle", "build.gradle.kts")
_TEST_FILE = re.compile(r"^(?:(?P<module>.*?)/)?src/test/java/(?P<path>.+)\.java$")
_TEST_SUFFIXES = ("Test", "Tests", "IT", "ITCase")
_IT_SUFFIXES = ("IT", "ITCase")
_IT_PREFIX = "IT"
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


def _is_test_name(simple: str) -> bool:
    return simple.endswith(_TEST_SUFFIXES) or simple.startswith(_IT_PREFIX)


def is_it_class(fqn: str) -> bool:
    """Integration-test naming: *IT, IT* or *ITCase (run by the `it` task, not `test`)."""
    simple = fqn.rsplit(".", 1)[-1]
    return simple.endswith(_IT_SUFFIXES) or simple.startswith(_IT_PREFIX)


def test_classes(files: list[str]) -> dict[str, list[str]]:
    """module -> FQNs of changed test classes under src/test/java (*Test, *Tests, *IT, IT*, *ITCase)."""
    result: dict[str, list[str]] = {}
    for f in files:
        m = _TEST_FILE.match(f)
        if not m:
            continue
        fqn = m.group("path").replace("/", ".")
        if not _is_test_name(fqn.rsplit(".", 1)[-1]):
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

    plan: list[list[str]] = []
    for module in modules:
        fqns = tests.get(module)
        if not fqns:
            plan.append(gradle + ["-p", module, "compileTestJava"])
            continue
        for task, group in ((config.UNIT_TASK, [f for f in fqns if not is_it_class(f)]),
                            (config.IT_TASK, [f for f in fqns if is_it_class(f)])):
            if group:
                cmd = gradle + ["-p", module, task]
                for fqn in group:
                    cmd += ["--tests", fqn]
                plan.append(cmd)

    env = dict(os.environ)
    env["GRADLE_OPTS"] = (env.get("GRADLE_OPTS", "") + " " + _DAEMON_IDLE_OPT).strip()
    commands: list[list[str]] = []
    output = ""
    for cmd in plan:
        commands.append(cmd)
        try:
            proc = subprocess.run(
                cmd, cwd=worktree, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, errors="replace", timeout=timeout_s, env=env,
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
