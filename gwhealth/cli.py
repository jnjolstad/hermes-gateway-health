"""gwhealth command line.

Exit codes: 0 healthy, 1 unhealthy (service not active or a server not enabled),
2 usage or parse/collection error.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Sequence, TextIO

from .live import LiveError, Runner, collect_live
from .parsers import ParseError, build_report, format_text

DEFAULT_UNIT = "hermes-gateway.service"


def _emit(report: dict, as_json: bool, out: TextIO) -> None:
    if as_json:
        out.write(json.dumps(report, indent=2) + "\n")
    else:
        out.write(format_text(report))


def _exit_code(report: dict) -> int:
    return 0 if report["healthy"] else 1


def main(
    argv: Optional[Sequence[str]] = None,
    out: TextIO = sys.stdout,
    err: TextIO = sys.stderr,
    runner: Runner = None,  # type: ignore[assignment]
    now: Optional[datetime] = None,
) -> int:
    parser = argparse.ArgumentParser(
        prog="gwhealth",
        description="Read-only health report for the Hermes gateway systemd user service.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    rep = sub.add_parser("report", help="parse captured command output from files")
    rep.add_argument("--unit", default=DEFAULT_UNIT)
    rep.add_argument("--systemctl-file", required=True, type=Path,
                     help="captured output of: systemctl --user show -p ActiveState,ActiveEnterTimestamp,MainPID <unit>")
    rep.add_argument("--mcp-file", required=True, type=Path,
                     help="captured output of: hermes mcp list")
    rep.add_argument("--json", action="store_true")

    live = sub.add_parser("live", help="run the two read-only commands and report")
    live.add_argument("--unit", default=DEFAULT_UNIT)
    live.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)

    try:
        if args.command == "report":
            systemctl_text = args.systemctl_file.read_text(encoding="utf-8")
            mcp_text = args.mcp_file.read_text(encoding="utf-8")
            report = build_report(args.unit, systemctl_text, mcp_text,
                                  now or datetime.now(timezone.utc))
        else:
            kwargs = {"now": now}
            if runner is not None:
                kwargs["runner"] = runner
            report = collect_live(args.unit, **kwargs)
    except (ParseError, ValueError, OSError, LiveError) as exc:
        err.write(f"gwhealth: error: {exc}\n")
        return 2

    _emit(report, args.json, out)
    return _exit_code(report)


def console_main() -> None:  # pragma: no cover - entry point wrapper
    sys.exit(main())


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
