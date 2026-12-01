"""Read-only live collection. Runs exactly two commands, never anything else.

Allowed commands:
  systemctl --user show -p ActiveState,ActiveEnterTimestamp,MainPID <unit>
  hermes mcp list

There is deliberately no restart, stop, start, enable or edit path.
"""

from __future__ import annotations

import re
import subprocess
from datetime import datetime, timezone
from typing import Callable, List, Optional

from .parsers import build_report

TIMEOUT_S = 30
SHOW_PROPS = "ActiveState,ActiveEnterTimestamp,MainPID"
MCP_ARGV: List[str] = ["hermes", "mcp", "list"]
_UNIT_RE = re.compile(r"^[A-Za-z0-9:_.@\\-]+$")

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


class LiveError(RuntimeError):
    """A live command could not be run or exited non-zero."""


def systemctl_argv(unit: str) -> List[str]:
    if not _UNIT_RE.match(unit) or unit.startswith("-"):
        raise ValueError(f"invalid unit name: {unit!r}")
    return ["systemctl", "--user", "show", "-p", SHOW_PROPS, unit]


def assert_read_only(argv: List[str]) -> None:
    """Refuse any argv that is not one of the two permitted read-only commands."""
    if argv == MCP_ARGV:
        return
    if (
        len(argv) == 6
        and argv[:5] == ["systemctl", "--user", "show", "-p", SHOW_PROPS]
        and _UNIT_RE.match(argv[5])
        and not argv[5].startswith("-")
    ):
        return
    raise ValueError(f"command not on the read-only allowlist: {argv!r}")


def run_readonly(argv: List[str], runner: Runner = subprocess.run) -> str:
    assert_read_only(argv)
    try:
        proc = runner(
            argv,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise LiveError(f"{argv[0]} timed out after {TIMEOUT_S}s") from exc
    except FileNotFoundError as exc:
        raise LiveError(f"command not found: {argv[0]}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip()
        raise LiveError(f"{' '.join(argv)} exited {proc.returncode}: {detail}")
    return proc.stdout


def collect_live(
    unit: str,
    runner: Runner = subprocess.run,
    now: Optional[datetime] = None,
) -> dict:
    systemctl_out = run_readonly(systemctl_argv(unit), runner)
    mcp_out = run_readonly(list(MCP_ARGV), runner)
    return build_report(unit, systemctl_out, mcp_out, now or datetime.now(timezone.utc))
