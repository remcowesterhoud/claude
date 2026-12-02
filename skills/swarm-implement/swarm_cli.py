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
    from swarm import orchestrator
    res = orchestrator.run_swarm(Path(args.run_dir), workers=args.workers, parallel=args.parallel,
                                 budget_usd=args.budget_usd, gradle=_gradle(args))
    return (f"swarm {res.get('status')}: winner={res.get('winner')} branch={res.get('winner_branch')} "
            f"cost=${res.get('cost_usd', 0.0):.4f} calls={res.get('calls')}"
            + (f" reason={res['reason']}" if res.get("reason") else ""))


def _cmd_compare(args) -> str:
    from swarm import compare
    res = compare.run_compare(Path(args.run_dir), args.normal_branch, gradle=_gradle(args))
    return f"verdict={res['verdict']} cost=${res['cost_usd']:.4f}"


def _cmd_report(args) -> str:
    from swarm import report
    return report.render_markdown(report.build_report(Path(args.run_dir)))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="swarm_cli.py", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create a run directory; prints its path")
    s.add_argument("--issue", required=True, help="issue number or URL")
    s.add_argument("--repo", help="repo path (default: current git toplevel)")
    s.set_defaults(fn=_cmd_init)

    s = sub.add_parser("mark", help="record a timestamp mark")
    s.add_argument("--run-dir", required=True)
    s.add_argument("name", choices=["swarm_started", "ready"])
    s.set_defaults(fn=_cmd_mark)

    s = sub.add_parser("run", help="run the swarm arm")
    s.add_argument("--run-dir", required=True)
    s.add_argument("--workers", type=int, default=config.DEFAULT_WORKERS)
    s.add_argument("--parallel", type=int)
    s.add_argument("--budget-usd", type=float)
    s.add_argument("--gradle", help='Gradle command override, space-separated (default: "./gradlew -q --console=plain -Pskip.fe.build=true")')
    s.set_defaults(fn=_cmd_run)

    s = sub.add_parser("compare", help="blind-compare the two arms")
    s.add_argument("--run-dir", required=True)
    s.add_argument("--normal-branch", required=True)
    s.add_argument("--gradle", help="Gradle command override, space-separated (see `run --help`)")
    s.set_defaults(fn=_cmd_compare)

    s = sub.add_parser("report", help="print the cost report as Markdown")
    s.add_argument("--run-dir", required=True)
    s.set_defaults(fn=_cmd_report)

    args = p.parse_args(argv)
    try:
        print(args.fn(args))
    except Exception as e:  # noqa: BLE001 - CLI boundary: clear message, no traceback
        print(f"swarm_cli.py {args.cmd}: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
