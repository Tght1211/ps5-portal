#!/usr/bin/env python3
"""Unified CLI for PS5 Portal, IPv6 Relay Management, and Stream Doctor diagnostics.

Zero third-party dependencies (Python 3 stdlib only). Keeps code completely
separate from personal runtime state under ~/Library/Application Support/.
"""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys


DEFAULT_RELAY_DIR = Path(
    os.environ.get(
        "PS5_RELAY_DIR",
        str(Path.home() / "Library/Application Support/local.console-remote.ps5-ipv6"),
    )
)
DEFAULT_PORTAL_DIR = Path(
    os.environ.get(
        "PS5_PORTAL_DIR",
        str(Path.home() / "Library/Application Support/local.console-remote.ps5-portal"),
    )
)
SCRIPT_DIR = Path(__file__).resolve().parent
STREAM_DOCTOR = SCRIPT_DIR / "stream_doctor.py"


def _add_relay_path(relay_dir: Path):
    for candidate in (relay_dir, SCRIPT_DIR.parent.parent.parent / "relay"):
        if candidate.is_dir() and str(candidate) not in sys.path:
            sys.path.insert(0, str(candidate))


def _read_json(path: Path, default=None):
    try:
        return json.loads(path.read_bytes())
    except (FileNotFoundError, ValueError, OSError):
        return default


def _check_port(host: str, port: int, timeout: float = 0.8) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _print_json(data):
    print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_status(args):
    relay_dir = Path(args.relay_dir)
    portal_dir = Path(args.portal_dir)
    _add_relay_path(relay_dir)

    import console_target
    import relay_manager
    import relay_status

    config_path = relay_dir / "direct.json"
    summary = {"relay_dir": str(relay_dir), "portal_dir": str(portal_dir)}

    try:
        summary["console"] = console_target.snapshot(config_path)
    except Exception as exc:
        summary["console_error"] = str(exc)

    try:
        summary["access"] = relay_manager.execute(["list"], config=config_path)
    except Exception as exc:
        summary["access_error"] = str(exc)

    try:
        summary["relay"] = relay_status.status()
    except Exception as exc:
        summary["relay_error"] = str(exc)

    health_state = _read_json(relay_dir / "network-health-state.json", {})
    history = health_state.get("history") or []
    summary["health"] = health_state.get("health")
    summary["speed_status"] = health_state.get("speedStatus")
    summary["latest_speed"] = history[-1] if history else None
    try:
        import ddns_manager
        dstat = ddns_manager.status(relay_dir, check_dns=False)
        summary["ddns"] = {
            k: dstat.get(k)
            for k in ("installed", "version", "enabled", "running", "domain", "providerName", "syncState", "syncMessage")
        }
    except Exception:
        summary["ddns"] = None
    summary["portal_listening"] = _check_port("127.0.0.1", args.portal_port)
    summary["logs"] = {
        name: (relay_dir / name).stat().st_size
        for name in ("connections.log", "console-watch.log", "address-watch.log")
        if (relay_dir / name).is_file()
    }
    _print_json(summary)


def cmd_console(args):
    relay_dir = Path(args.relay_dir)
    _add_relay_path(relay_dir)
    import console_target

    config_path = relay_dir / "direct.json"
    if args.action == "status":
        _print_json(console_target.snapshot(config_path))
    elif args.action == "discover":
        _print_json({"devices": console_target.discover()})
    elif args.action == "mode":
        _print_json(console_target.set_mode(args.mode == "auto", config=config_path))
    elif args.action == "apply":
        _print_json(
            console_target.apply(
                args.ip, args.host_id, not args.manual, config=config_path
            )
        )


def cmd_access(args):
    relay_dir = Path(args.relay_dir)
    _add_relay_path(relay_dir)
    import relay_manager

    config_path = relay_dir / "direct.json"
    if args.action == "list":
        argv = ["list"]
    elif args.action == "mode":
        argv = ["access", args.mode]
    elif args.action == "add":
        argv = ["add", args.name, args.ipv6]
    elif args.action == "remove":
        argv = ["remove", args.ipv6]
    elif args.action == "rename":
        argv = ["rename", args.ipv6, args.name]
    else:
        raise SystemExit(f"Unsupported access action: {args.action}")
    _print_json(relay_manager.execute(argv, config=config_path))


def cmd_events(args):
    relay_dir = Path(args.relay_dir)
    _add_relay_path(relay_dir)
    import relay_status

    events = relay_status.event_log()
    _print_json({"events": events[: args.limit]})


def cmd_speed(args):
    relay_dir = Path(args.relay_dir)
    _add_relay_path(relay_dir)
    import network_health

    result = network_health.speed(network_health.Store(relay_dir))
    _print_json(result)


def cmd_refresh_ipv6(args):
    relay_dir = Path(args.relay_dir)
    script = relay_dir / "ipv6-watch.py"
    if not script.is_file():
        script = SCRIPT_DIR.parent.parent.parent / "relay" / "ipv6-watch.py"
    res = subprocess.run([sys.executable, "-B", str(script)], capture_output=True, text=True)
    if res.stdout.strip():
        print(res.stdout.strip())
    if res.stderr.strip():
        print(res.stderr.strip(), file=sys.stderr)
    raise SystemExit(res.returncode)


def cmd_trim_logs(args):
    relay_dir = Path(args.relay_dir)
    _add_relay_path(relay_dir)
    import network_health

    before = {
        name: (relay_dir / name).stat().st_size
        for name in ("connections.log", "console-watch.log", "address-watch.log")
        if (relay_dir / name).is_file()
    }
    network_health._trim_oversized_logs(relay_dir)
    after = {
        name: (relay_dir / name).stat().st_size
        for name in ("connections.log", "console-watch.log", "address-watch.log")
        if (relay_dir / name).is_file()
    }
    _print_json({"before_bytes": before, "after_bytes": after})


def cmd_service(args):
    uid = os.getuid()
    if args.action == "status":
        res = subprocess.run(["launchctl", "list"], capture_output=True, text=True)
        jobs = [
            line
            for line in res.stdout.splitlines()
            if any(k in line for k in ("console-remote", "ps5-", "frp-switch-ps5"))
        ]
        _print_json(
            {
                "portal_listening": _check_port("127.0.0.1", args.portal_port),
                "launchd_jobs": jobs,
            }
        )
    elif args.action == "restart-portal":
        target = f"gui/{uid}/local.console-remote.ps5-portal"
        res = subprocess.run(
            ["launchctl", "kickstart", "-k", target], capture_output=True, text=True
        )
        if res.returncode != 0:
            raise SystemExit(res.stderr.strip() or f"Failed to restart {target}")
        _print_json({"restarted": target, "ok": True})


def cmd_ddns(args):
    relay_dir = Path(args.relay_dir)
    _add_relay_path(relay_dir)
    import ddns_manager

    if args.action == "status":
        _print_json(ddns_manager.status(relay_dir, check_dns=True))
    elif args.action == "sync":
        _print_json(ddns_manager.sync_now(relay_dir))
    elif args.action == "stop":
        _print_json(ddns_manager.save_config({"enabled": False}, relay_dir))


def cmd_preflight(args):
    script = SCRIPT_DIR.parent.parent.parent / "scripts" / "preflight-check.py"
    if not script.is_file():
        raise SystemExit(f"preflight-check.py not found at {script}")
    cmd = [sys.executable, "-B", str(script)]
    if args.json:
        cmd.append("--json")
    if args.skip_ps5_scan:
        cmd.append("--skip-ps5-scan")
    raise SystemExit(subprocess.call(cmd))


def cmd_doctor(args):
    if not STREAM_DOCTOR.is_file():
        raise SystemExit(f"stream_doctor.py not found at {STREAM_DOCTOR}")
    cmd = [sys.executable, "-B", str(STREAM_DOCTOR)] + args.doctor_args
    raise SystemExit(subprocess.call(cmd))


def build_parser():
    p = argparse.ArgumentParser(
        prog="ps5_ctl.py",
        description="Unified CLI for PS5 IPv6 Relay, Web Portal, and Stream Doctor.",
    )
    p.add_argument("--relay-dir", default=str(DEFAULT_RELAY_DIR))
    p.add_argument("--portal-dir", default=str(DEFAULT_PORTAL_DIR))
    p.add_argument("--portal-port", type=int, default=8785)
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="Show unified relay, PS5, ACL, speed, and portal status").set_defaults(func=cmd_status)

    p_con = sub.add_parser("console", help="Inspect, discover, or switch target PS5")
    csub = p_con.add_subparsers(dest="action", required=True)
    csub.add_parser("status").set_defaults(func=cmd_console)
    csub.add_parser("discover").set_defaults(func=cmd_console)
    c_mode = csub.add_parser("mode")
    c_mode.add_argument("mode", choices=("auto", "manual"))
    c_mode.set_defaults(func=cmd_console)
    c_apply = csub.add_parser("apply")
    c_apply.add_argument("--ip", required=True)
    c_apply.add_argument("--host-id", required=True)
    c_apply.add_argument("--manual", action="store_true")
    c_apply.set_defaults(func=cmd_console)

    p_acc = sub.add_parser("access", help="Manage public IPv6 access mode and allowlist")
    asub = p_acc.add_subparsers(dest="action", required=True)
    asub.add_parser("list").set_defaults(func=cmd_access)
    a_mode = asub.add_parser("mode")
    a_mode.add_argument("mode", choices=("open", "restricted"))
    a_mode.set_defaults(func=cmd_access)
    a_add = asub.add_parser("add")
    a_add.add_argument("--name", required=True)
    a_add.add_argument("--ipv6", required=True)
    a_add.set_defaults(func=cmd_access)
    a_rm = asub.add_parser("remove")
    a_rm.add_argument("--ipv6", required=True)
    a_rm.set_defaults(func=cmd_access)
    a_ren = asub.add_parser("rename")
    a_ren.add_argument("--ipv6", required=True)
    a_ren.add_argument("--name", required=True)
    a_ren.set_defaults(func=cmd_access)

    p_ev = sub.add_parser("events", help="Show recent relay connection events")
    p_ev.add_argument("--limit", type=int, default=30)
    p_ev.set_defaults(func=cmd_events)

    sub.add_parser("speed", help="Run direct home broadband speedtest and update portal state").set_defaults(func=cmd_speed)
    sub.add_parser("refresh-ipv6", help="Refresh sing-box IPv6 listener on prefix change").set_defaults(func=cmd_refresh_ipv6)
    sub.add_parser("trim-logs", help="Trim oversized relay logs safely in-place").set_defaults(func=cmd_trim_logs)

    p_svc = sub.add_parser("service", help="Inspect launchd jobs or restart the Web portal")
    ssub = p_svc.add_subparsers(dest="action", required=True)
    ssub.add_parser("status").set_defaults(func=cmd_service)
    ssub.add_parser("restart-portal").set_defaults(func=cmd_service)

    p_ddns = sub.add_parser("ddns", help="Inspect, sync, or stop optional ddns-go Dynamic DNS")
    dsub = p_ddns.add_subparsers(dest="action", required=True)
    dsub.add_parser("status").set_defaults(func=cmd_ddns)
    dsub.add_parser("sync").set_defaults(func=cmd_ddns)
    dsub.add_parser("stop").set_defaults(func=cmd_ddns)

    p_pre = sub.add_parser("preflight", help="Run IPv6, gateway bridge, and PS5 setup pre-flight check")
    p_pre.add_argument("--json", action="store_true")
    p_pre.add_argument("--skip-ps5-scan", action="store_true")
    p_pre.set_defaults(func=cmd_preflight)

    p_doc = sub.add_parser("doctor", help="Forward directly to integrated stream_doctor.py")
    p_doc.add_argument("doctor_args", nargs=argparse.REMAINDER)
    p_doc.set_defaults(func=cmd_doctor)

    return p


if __name__ == "__main__":
    parser = build_parser()
    ns = parser.parse_args()
    ns.func(ns)
