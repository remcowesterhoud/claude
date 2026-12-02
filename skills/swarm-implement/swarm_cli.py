#!/usr/bin/env python3
"""Entry point for the swarm-implement skill: init | mark | run | compare | report."""
import argparse
import os
import shlex
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from swarm import config  # noqa: E402


def _repo(arg: str | None) -> Path:
    if arg:
        return Path(arg)
    res = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError("not inside a git repository; pass --repo")
    return Path(res.stdout.strip())


def _gradle(args) -> list[str] | None:
    return shlex.split(args.gradle) if args.gradle else None


def _launch_detached(name: str, args) -> str:
    """Re-launch this command without --detach in its own session, logging to <run_dir>/<name>.log.

    Done in Python because macOS has no `setsid` binary."""
    run_dir = Path(args.run_dir)
    log_path, pid_path = run_dir / f"{name}.log", run_dir / f"{name}.pid"
    argv = [sys.executable, str(Path(__file__).resolve()), *(a for a in args.raw_argv if a != "--detach")]
    with log_path.open("ab") as log:
        proc = subprocess.Popen(argv, start_new_session=True, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT)
    pid_path.write_text(f"{proc.pid}\n")
    return f"started pid={proc.pid} log={log_path}"


def _cmd_init(args) -> str:
    from swarm import report
    session_id = os.environ.get("CLAUDE_CODE_SESSION_ID")
    if not session_id:
        raise RuntimeError("CLAUDE_CODE_SESSION_ID is not set; run this from inside a Claude Code session")
    return str(report.init_run(_repo(args.repo), args.issue, session_id))


def _cmd_mark(args) -> str:
    from swarm import report
    report.mark(Path(args.run_dir), args.name)
    return f"marked {args.name}"


def _cmd_run(args) -> str:
    if args.detach:
        return _launch_detached("run", args)
    from swarm import orchestrator
    res = orchestrator.run_swarm(Path(args.run_dir), workers=args.workers, parallel=args.parallel,
                                 budget_usd=args.budget_usd, gradle=_gradle(args))
    return (f"swarm {res.get('status')}: winner={res.get('winner')} branch={res.get('winner_branch')} "
            f"cost=${res.get('cost_usd', 0.0):.4f} calls={res.get('calls')}"
            + (f" reason={res['reason']}" if res.get("reason") else ""))


def _cmd_compare(args) -> str:
    if args.detach:
        return _launch_detached("compare", args)
    from swarm import compare
    res = compare.run_compare(Path(args.run_dir), args.normal_branch, gradle=_gradle(args))
    return f"verdict={res['verdict']} cost=${res['cost_usd']:.4f}"


def _cmd_report(args) -> str:
    from swarm import report
    return report.render_markdown(report.build_report(Path(args.run_dir)))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="swarm_cli.py", description=__doc__, allow_abbrev=False)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create a run directory; prints its path")
    s.add_argument("--issue", required=True, help="issue number or URL")
    s.add_argument("--repo", help="repo path (default: current git toplevel)")
    s.set_defaults(fn=_cmd_init)

    s = sub.add_parser("mark", help="record a timestamp mark")
    s.add_argument("--run-dir", required=True)
    s.add_argument("name", choices=["swarm_started", "ready"])
    s.set_defaults(fn=_cmd_mark)

    s = sub.add_parser("run", help="run the swarm arm", allow_abbrev=False)
    s.add_argument("--run-dir", required=True)
    s.add_argument("--workers", type=int, default=config.DEFAULT_WORKERS)
    s.add_argument("--parallel", type=int)
    s.add_argument("--budget-usd", type=float)
    s.add_argument("--detach", action="store_true",
                   help="start in the background (own session; log and pid in the run dir) and return at once")
    s.add_argument("--gradle", help='Gradle command override, space-separated (default: "./gradlew -q --console=plain -Pskip.fe.build=true")')
    s.set_defaults(fn=_cmd_run)

    s = sub.add_parser("compare", help="blind-compare the two arms", allow_abbrev=False)
    s.add_argument("--run-dir", required=True)
    s.add_argument("--normal-branch", required=True)
    s.add_argument("--detach", action="store_true",
                   help="start in the background (own session; log and pid in the run dir) and return at once")
    s.add_argument("--gradle", help="Gradle command override, space-separated (see `run --help`)")
    s.set_defaults(fn=_cmd_compare)

    s = sub.add_parser("report", help="print the cost report as Markdown")
    s.add_argument("--run-dir", required=True)
    s.set_defaults(fn=_cmd_report)

    raw_argv = list(sys.argv[1:] if argv is None else argv)
    args = p.parse_args(raw_argv)
    args.raw_argv = raw_argv
    try:
        print(args.fn(args))
    except Exception as e:  # noqa: BLE001 - CLI boundary: clear message, no traceback
        print(f"swarm_cli.py {args.cmd}: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
