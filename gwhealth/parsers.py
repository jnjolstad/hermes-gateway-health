"""Pure parsers for captured `systemctl --user show` and `hermes mcp list` output.

No I/O happens here; every function takes text and returns data.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional


class ParseError(ValueError):
    """Raised when captured command output does not have the expected shape."""


# Fixed offsets for the timezone abbreviations systemd prints. Anything else is
# rejected rather than guessed.
_TZ_OFFSET_HOURS = {"UTC": 0, "GMT": 0, "CET": 1, "CEST": 2}

_TS_RE = re.compile(
    r"^(?:[A-Za-z]{3}\s+)?(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2}:\d{2})(?:\s+([A-Za-z]{1,5}))?$"
)
_ENABLED_RE = re.compile(r"\benabled\b", re.IGNORECASE)
_DISABLED_RE = re.compile(r"\bdisabled\b", re.IGNORECASE)
_COLUMN_SPLIT_RE = re.compile(r"\s{2,}")


@dataclass(frozen=True)
class McpServer:
    name: str
    transport: str
    tools: str
    status: str
    enabled: bool


def parse_systemctl_show(text: str) -> Dict[str, str]:
    """Parse `key=value` lines from `systemctl show -p ...` output."""
    props: Dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if "=" not in line:
            raise ParseError(f"unexpected systemctl line: {line!r}")
        key, value = line.split("=", 1)
        props[key.strip()] = value.strip()
    return props


def parse_systemd_timestamp(value: str) -> Optional[datetime]:
    """Parse systemd timestamps such as 'Mon 2026-11-30 09:25:56 CET'.

    Returns an aware datetime, or None when the value is empty (unit never
    became active). Unknown timezone abbreviations raise ParseError.
    """
    value = value.strip()
    if not value:
        return None
    match = _TS_RE.match(value)
    if not match:
        raise ParseError(f"unrecognised ActiveEnterTimestamp: {value!r}")
    naive = datetime.strptime(f"{match.group(1)} {match.group(2)}", "%Y-%m-%d %H:%M:%S")
    zone = match.group(3)
    if zone is None:
        # No zone printed: interpret as the local time of the machine running the tool.
        return naive.astimezone()
    if zone not in _TZ_OFFSET_HOURS:
        raise ParseError(f"unknown timezone abbreviation in timestamp: {zone!r}")
    return naive.replace(tzinfo=timezone(timedelta(hours=_TZ_OFFSET_HOURS[zone])))


def parse_mcp_list(text: str) -> List[McpServer]:
    """Parse the table printed by `hermes mcp list`.

    Columns are separated by runs of two or more spaces, so single spaces
    inside a cell (e.g. '2 selected', '/usr/bin/npx -y ...') are preserved.
    """
    lines = text.splitlines()
    header_idx = None
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("Name") and "Transport" in stripped and "Status" in stripped:
            header_idx = idx
            break
    if header_idx is None:
        if not text.strip():
            raise ParseError("empty output from `hermes mcp list`")
        raise ParseError("no MCP table header (expected 'Name ... Transport ... Status')")

    servers: List[McpServer] = []
    for line in lines[header_idx + 1:]:
        stripped = line.strip()
        if not stripped:
            break  # blank line ends the table
        if set(stripped) <= set("\u2500- "):
            continue  # separator rule under the header
        fields = _COLUMN_SPLIT_RE.split(stripped)
        if len(fields) != 4:
            raise ParseError(f"unexpected MCP row with {len(fields)} columns: {stripped!r}")
        name, transport, tools, status = fields
        enabled = bool(_ENABLED_RE.search(status)) and not _DISABLED_RE.search(status)
        servers.append(McpServer(name, transport, tools, status, enabled))
    return servers


def format_uptime(delta: timedelta) -> str:
    total = int(delta.total_seconds())
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, seconds = divmod(rem, 60)
    if days:
        return f"{days}d {hours}h {minutes}m"
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {seconds}s"
    return f"{seconds}s"


def build_report(
    unit: str,
    systemctl_text: str,
    mcp_text: str,
    now: datetime,
) -> dict:
    """Combine both captures into one report dict. `now` must be timezone-aware."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")

    props = parse_systemctl_show(systemctl_text)
    state = props.get("ActiveState", "unknown") or "unknown"
    since = parse_systemd_timestamp(props.get("ActiveEnterTimestamp", ""))
    pid_text = props.get("MainPID", "")
    main_pid = int(pid_text) if pid_text.isdigit() else None
    active = state == "active"
    uptime = None
    if active and since is not None:
        uptime = max(now - since, timedelta(0))

    servers = parse_mcp_list(mcp_text)

    issues: List[str] = []
    if not active:
        issues.append(f"service {unit} is {state}, not active")
    for server in servers:
        if not server.enabled:
            issues.append(f"MCP server {server.name} is not enabled (status: {server.status})")

    return {
        "unit": unit,
        "service": {
            "active": active,
            "active_state": state,
            "active_since": since.isoformat() if since else None,
            "uptime": format_uptime(uptime) if uptime is not None else None,
            "uptime_seconds": int(uptime.total_seconds()) if uptime is not None else None,
            "main_pid": main_pid,
        },
        "mcp_servers": [asdict(s) for s in servers],
        "issues": issues,
        "healthy": not issues,
    }


def format_text(report: dict) -> str:
    svc = report["service"]
    lines = [f"Unit: {report['unit']}"]
    if svc["active"]:
        lines.append(
            f"Service: ACTIVE since {svc['active_since']} "
            f"(uptime {svc['uptime']}, MainPID {svc['main_pid']})"
        )
    else:
        lines.append(f"Service: NOT ACTIVE (state: {svc['active_state']})")

    servers = report["mcp_servers"]
    disabled = sum(1 for s in servers if not s["enabled"])
    lines.append(f"MCP servers: {len(servers)} total, {disabled} not enabled")
    for server in servers:
        mark = "ok  " if server["enabled"] else "FLAG"
        lines.append(
            f"  [{mark}] {server['name']:<16} {server['transport']:<30} {server['status']}"
        )
    lines.append("Overall: HEALTHY" if report["healthy"] else "Overall: UNHEALTHY")
    for issue in report["issues"]:
        lines.append(f"  - {issue}")
    return "\n".join(lines) + "\n"
