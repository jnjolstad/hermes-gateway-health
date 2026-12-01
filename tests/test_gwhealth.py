import io
import os
import subprocess
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gwhealth import cli  # noqa: E402
from gwhealth.live import (  # noqa: E402
    LiveError,
    assert_read_only,
    collect_live,
    run_readonly,
    systemctl_argv,
)
from gwhealth.parsers import (  # noqa: E402
    ParseError,
    build_report,
    format_uptime,
    parse_mcp_list,
    parse_systemctl_show,
    parse_systemd_timestamp,
)

FIX = ROOT / "tests" / "fixtures"
CET = timezone(timedelta(hours=1))
NOW_CET = datetime(2026, 12, 1, 10, 25, 56, tzinfo=CET)  # 25h after 2026-11-30 09:25:56 CET


def fixture(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


class SystemctlParseTests(unittest.TestCase):
    def test_active_props(self):
        props = parse_systemctl_show(fixture("systemctl_active.txt"))
        self.assertEqual(props["ActiveState"], "active")
        self.assertEqual(props["MainPID"], "187823")

    def test_timestamp_cet(self):
        ts = parse_systemd_timestamp("Mon 2026-11-30 09:25:56 CET")
        self.assertEqual(ts, datetime(2026, 11, 30, 9, 25, 56, tzinfo=CET))

    def test_timestamp_cest(self):
        ts = parse_systemd_timestamp("Tue 2026-12-01 08:00:00 CEST")
        self.assertEqual(ts.utcoffset(), timedelta(hours=2))

    def test_empty_timestamp_is_none(self):
        self.assertIsNone(parse_systemd_timestamp(""))

    def test_unknown_timezone_rejected(self):
        with self.assertRaises(ParseError):
            parse_systemd_timestamp("Mon 2026-11-30 09:25:56 XYZ")

    def test_garbage_line_rejected(self):
        with self.assertRaises(ParseError):
            parse_systemctl_show("this is not a property\n")


class McpParseTests(unittest.TestCase):
    def test_real_capture(self):
        servers = parse_mcp_list(fixture("mcp_list_real.txt"))
        self.assertEqual([s.name for s in servers], ["composio", "api-anything"])
        self.assertEqual(servers[0].transport, "https://connect.composio....")
        self.assertEqual(servers[0].tools, "2 selected")
        self.assertEqual(servers[1].transport, "/usr/bin/npx -y api-anyth...")
        self.assertTrue(all(s.enabled for s in servers))

    def test_disabled_flagged(self):
        servers = parse_mcp_list(fixture("mcp_list_with_disabled.txt"))
        self.assertEqual(len(servers), 4)
        self.assertEqual([s.enabled for s in servers], [True, True, False, False])
        self.assertEqual(servers[3].tools, "12 selected")

    def test_header_only_means_no_servers(self):
        self.assertEqual(parse_mcp_list(fixture("mcp_list_no_servers.txt")), [])

    def test_missing_header_rejected(self):
        with self.assertRaises(ParseError):
            parse_mcp_list("some other tool output\n")

    def test_empty_rejected(self):
        with self.assertRaises(ParseError):
            parse_mcp_list("   \n")


class ReportTests(unittest.TestCase):
    def test_uptime_format(self):
        self.assertEqual(format_uptime(timedelta(seconds=90000)), "1d 1h 0m")
        self.assertEqual(format_uptime(timedelta(hours=3, minutes=5)), "3h 5m")
        self.assertEqual(format_uptime(timedelta(minutes=2, seconds=7)), "2m 7s")
        self.assertEqual(format_uptime(timedelta(seconds=9)), "9s")

    def test_healthy_report(self):
        r = build_report("hermes-gateway.service", fixture("systemctl_active.txt"),
                         fixture("mcp_list_real.txt"), NOW_CET)
        self.assertTrue(r["healthy"])
        self.assertEqual(r["issues"], [])
        self.assertTrue(r["service"]["active"])
        self.assertEqual(r["service"]["uptime"], "1d 1h 0m")
        self.assertEqual(r["service"]["main_pid"], 187823)

    def test_inactive_service_unhealthy(self):
        r = build_report("hermes-gateway.service", fixture("systemctl_inactive.txt"),
                         fixture("mcp_list_real.txt"), NOW_CET)
        self.assertFalse(r["healthy"])
        self.assertIsNone(r["service"]["uptime"])
        self.assertIn("service hermes-gateway.service is inactive, not active", r["issues"])

    def test_failed_service_unhealthy(self):
        r = build_report("hermes-gateway.service", fixture("systemctl_failed.txt"),
                         fixture("mcp_list_real.txt"), NOW_CET)
        self.assertEqual(r["service"]["active_state"], "failed")
        self.assertFalse(r["healthy"])

    def test_disabled_servers_flagged(self):
        r = build_report("hermes-gateway.service", fixture("systemctl_active.txt"),
                         fixture("mcp_list_with_disabled.txt"), NOW_CET)
        flagged = [i for i in r["issues"] if "not enabled" in i]
        self.assertEqual(len(flagged), 2)
        self.assertIn("filesystem", flagged[0])
        self.assertFalse(r["healthy"])

    def test_cest_uptime(self):
        # 08:00 CEST == 07:00 CET, so 09:30 CET is 2h30m later.
        now = datetime(2026, 12, 1, 9, 30, 0, tzinfo=CET)
        r = build_report("hermes-gateway.service", fixture("systemctl_active_cest.txt"),
                         fixture("mcp_list_real.txt"), now)
        self.assertEqual(r["service"]["uptime"], "2h 30m")

    def test_naive_now_rejected(self):
        with self.assertRaises(ValueError):
            build_report("u", fixture("systemctl_active.txt"), fixture("mcp_list_real.txt"),
                         datetime(2026, 12, 1))


class LiveSafetyTests(unittest.TestCase):
    def test_allowlist_accepts_only_two_commands(self):
        assert_read_only(["hermes", "mcp", "list"])
        assert_read_only(systemctl_argv("hermes-gateway.service"))
        for bad in (
            ["systemctl", "--user", "restart", "hermes-gateway.service"],
            ["systemctl", "--user", "stop", "hermes-gateway.service"],
            ["systemctl", "--user", "show", "-p", "ActiveState", "x.service"],
            ["hermes", "mcp", "add", "x"],
            ["sh", "-c", "hermes mcp list"],
        ):
            with self.subTest(argv=bad), self.assertRaises(ValueError):
                assert_read_only(bad)

    def test_unit_names_cannot_inject_options(self):
        with self.assertRaises(ValueError):
            systemctl_argv("--user")
        with self.assertRaises(ValueError):
            systemctl_argv("a b.service")

    def test_runner_gets_timeout_and_no_shell(self):
        seen = {}

        def fake_runner(argv, **kwargs):
            seen.setdefault("calls", []).append((argv, kwargs))
            if argv[0] == "systemctl":
                out = fixture("systemctl_active.txt")
            else:
                out = fixture("mcp_list_real.txt")
            return types.SimpleNamespace(returncode=0, stdout=out, stderr="")

        report = collect_live("hermes-gateway.service", runner=fake_runner, now=NOW_CET)
        self.assertTrue(report["healthy"])
        self.assertEqual(len(seen["calls"]), 2)
        for argv, kwargs in seen["calls"]:
            self.assertEqual(kwargs["timeout"], 30)
            self.assertNotIn("shell", kwargs)
            self.assertIs(kwargs["check"], False)

    def test_timeout_becomes_live_error(self):
        def slow(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, 30)

        with self.assertRaises(LiveError):
            run_readonly(["hermes", "mcp", "list"], runner=slow)

    def test_nonzero_exit_becomes_live_error(self):
        def failing(argv, **kwargs):
            return types.SimpleNamespace(returncode=1, stdout="", stderr="boom")

        with self.assertRaises(LiveError):
            run_readonly(["hermes", "mcp", "list"], runner=failing)


class CliTests(unittest.TestCase):
    def run_cli(self, argv, **kw):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(argv, out=out, err=err, **kw)
        return code, out.getvalue(), err.getvalue()

    def test_report_healthy_exit_0(self):
        code, out, _ = self.run_cli([
            "report",
            "--systemctl-file", str(FIX / "systemctl_active.txt"),
            "--mcp-file", str(FIX / "mcp_list_real.txt"),
        ], now=NOW_CET)
        self.assertEqual(code, 0)
        self.assertIn("Overall: HEALTHY", out)
        self.assertIn("uptime 1d 1h 0m", out)

    def test_report_unhealthy_exit_1_json(self):
        import json
        code, out, _ = self.run_cli([
            "report", "--json",
            "--systemctl-file", str(FIX / "systemctl_active.txt"),
            "--mcp-file", str(FIX / "mcp_list_with_disabled.txt"),
        ], now=NOW_CET)
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertFalse(data["healthy"])
        self.assertEqual(len(data["mcp_servers"]), 4)

    def test_parse_error_exit_2(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
            fh.write("garbage\n")
            path = fh.name
        try:
            code, _, err = self.run_cli([
                "report",
                "--systemctl-file", str(FIX / "systemctl_active.txt"),
                "--mcp-file", path,
            ], now=NOW_CET)
        finally:
            os.unlink(path)
        self.assertEqual(code, 2)
        self.assertIn("gwhealth: error", err)

    def test_live_uses_injected_runner(self):
        def fake(argv, **kwargs):
            out = fixture("systemctl_inactive.txt") if argv[0] == "systemctl" else fixture("mcp_list_real.txt")
            return types.SimpleNamespace(returncode=0, stdout=out, stderr="")

        code, out, _ = self.run_cli(["live"], runner=fake, now=NOW_CET)
        self.assertEqual(code, 1)
        self.assertIn("NOT ACTIVE", out)

    def test_no_restart_or_stop_subcommands(self):
        with self.assertRaises(SystemExit):
            with mock.patch("sys.stderr", io.StringIO()):
                cli.main(["restart"], out=io.StringIO(), err=io.StringIO())


if __name__ == "__main__":
    unittest.main()
