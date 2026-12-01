# hermes-gateway-health

Read-only health reporter for the Hermes Agent gateway (systemd user service).
Stdlib only, Python 3.10+.

It reports:
- whether `hermes-gateway.service` is active, its uptime (from `ActiveEnterTimestamp`) and MainPID
- every MCP server from `hermes mcp list`, with name, transport and enabled status; servers not enabled are flagged

It never restarts, stops, starts, enables or edits anything. Live mode runs exactly two
commands, allowlisted in `gwhealth/live.py`:

    systemctl --user show -p ActiveState,ActiveEnterTimestamp,MainPID <unit>
    hermes mcp list

Each runs with a 30 second timeout and no shell.

## Usage

    # report from captured output
    python -m gwhealth report --systemctl-file tests/fixtures/systemctl_active.txt \
        --mcp-file tests/fixtures/mcp_list_real.txt [--json]

    # live (runs the two read-only commands)
    python -m gwhealth live [--unit hermes-gateway.service] [--json]

Exit codes: `0` healthy, `1` unhealthy (service not active or a server not enabled), `2` usage or parse error.

## Tests

    python3 -m unittest discover -s tests -v

Tests use only the fixtures in `tests/fixtures/` (and an injected fake runner for the live path).
They never execute `systemctl` or `hermes`.

## Fixtures

- `systemctl_active.txt`, `systemctl_active_cest.txt`, `systemctl_inactive.txt`: captured from a real host
  (active and inactive `systemctl --user show` output). `systemctl_failed.txt` is synthetic.
- `mcp_list_real.txt`: captured from `hermes mcp list` on the reference host.
- `mcp_list_with_disabled.txt`, `mcp_list_no_servers.txt`: synthetic. The disabled-row marker (`✗ disabled`)
  and the no-servers layout are not confirmed against real Hermes output.

## Limits

- The `hermes mcp list` table format is parsed by column splitting on runs of 2+ spaces and expects 4 columns.
  Hermes changes to that layout will produce a parse error (exit 2), not a silent pass.
- Timezone abbreviations are limited to UTC, GMT, CET and CEST; anything else is a parse error.
- The disabled marker is matched by the word `disabled`; the real disabled text is unverified.
- No restart or stop support, by design.
