#!/usr/bin/env python3
"""Report the dedicated IPv6 PS5 relay. All operations are read-only."""
import datetime
import console_target
import ipaddress
import json
import math
import os
from pathlib import Path
import plistlib
import re
import socket
import subprocess
import time
try:
    import ipv6_interface
except ModuleNotFoundError:
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ipv6_interface

LABEL = "local.console-remote.ps5-ipv6"
LIB = Path.home() / "Library"
APP = LIB / "Application Support" / LABEL
CONFIG = APP / "direct.json"
PLIST = LIB / "LaunchAgents" / (LABEL + ".plist")
DOMAIN = "gui/" + str(os.getuid())
PORTS = {9295, 9296, 9297, 9302}
READ_LIMIT = 128 * 1024
USAGE_READ_LIMIT = 8 * 1024 * 1024
CONFIRM_SECONDS = 30
EVENT = re.compile(r"^[+-]\d{4} ([\d-]{10} [\d:]{8}) (\w+) (?:\[(\d+) [^\]]{1,40}\] )?(.*)$")
INBOUND = re.compile(r"inbound/direct\[ps5-(\d+)\]: inbound (packet )?connection from \[([\da-fA-F:]+)\]:(\d+)$")
OUTBOUND = re.compile(r"outbound/direct\[ps5-lan\]: outbound (?:packet )?connection(?: to |$)")
SOCKET = re.compile(r"^n(?:\[([^]]+)\]|([^:]+)):(\d+)->(?:\[([^]]+)\]|([^:]+)):(\d+)$")


def command(args, *, no_matches=False):
    result = subprocess.run(args, capture_output=True, text=True, timeout=2,
                            errors="replace", env={**os.environ, "LC_ALL": "C"})
    if result.returncode and not (no_matches and result.returncode == 1 and not result.stderr):
        raise ValueError("工具返回异常")
    return result.stdout


def relay_pid():
    found = command(["/usr/bin/pgrep", "-x", "-u", str(os.getuid()), "sing-box"],
                    no_matches=True).split()
    if not found:
        return None
    lines = command(["/bin/ps", "-ww", "-p", ",".join(found), "-o", "pid=,command="],
                    no_matches=True).splitlines()
    for line in lines:
        pid, cmd = line.strip().split(None, 1)
        if cmd.endswith("/sing-box run -c " + str(CONFIG)):
            return pid
    return None


def enabled():
    if not PLIST.is_file():
        return False
    with PLIST.open("rb") as f:
        plist = plistlib.load(f)
    if plist.get("Label") != LABEL or str(CONFIG) not in plist.get("ProgramArguments", []):
        return False
    flags = command(["/bin/launchctl", "print-disabled", DOMAIN])
    match = re.search(r'^\s*"' + re.escape(LABEL) + r'"\s*=>\s*(enabled|disabled)', flags, re.M)
    return (match.group(1) == "enabled") if match else not plist.get("Disabled", False)


def connections(pid, host, networks):
    lines = command(["/usr/sbin/lsof", "-nP", "-a", "-p", pid, "-iTCP",
                     "-sTCP:ESTABLISHED", "-Fn"], no_matches=True).splitlines()
    clients = {}
    for line in lines:
        m = SOCKET.match(line)
        if not m:
            continue
        local, local_plain, local_port, peer, peer_plain, _peer_port = m.groups()
        local = local or local_plain
        peer = peer or peer_plain
        if int(local_port) not in PORTS or ipaddress.ip_address(local) != host:
            continue
        peer_ip = ipaddress.ip_address(peer)
        if any(peer_ip in net for net in networks):
            clients.setdefault(str(peer_ip), set()).add(int(local_port))
    return [{"address": peer, "state": "已连接", "ports": sorted(ports),
             "detail": "TCP 已建立 · 本地端口 " + "、".join(map(str, sorted(ports)))}
            for peer, ports in sorted(clients.items())]


def address_diagnostics(interface, configured):
    """Validate a configured listener address for IPv4/Tailscale or public IPv6."""
    if configured.version == 4 and str(configured) in ("0.0.0.0", "127.0.0.1"):
        return True, str(configured), None
    if not re.search(r"^\s*status:\s+active\s*$", interface, re.M):
        return False, "", "当前活动网络接口没有可用的公网 IPv6"
    preferred = []
    present = {}
    invalid = {"temporary", "deprecated", "tentative", "duplicated", "detached", "optimistic"}
    for line in interface.splitlines():
        words = line.split()
        if len(words) < 2 or words[0] != "inet6":
            continue
        try:
            address = ipaddress.IPv6Address(words[1].split("%")[0])
        except ValueError:
            continue
        if not address.is_global or address not in ipaddress.IPv6Network("2000::/3"):
            continue
        expired = any(flag in words and words.index(flag) + 1 < len(words)
                      and words[words.index(flag) + 1] in {"0", "0s"}
                      for flag in ("pltime", "vltime"))
        flags = invalid.intersection(words)
        present[address] = flags, expired
        if not flags and not expired:
            preferred.append(address)
    if configured in preferred:
        return True, str(configured), None
    current = str(preferred[0]) if preferred else ""
    if configured in present and ("deprecated" in present[configured][0] or present[configured][1]):
        warning = "主机 IP 已过期，当前转发仍配置为旧 IPv6；等待地址更新后再连接"
    elif configured in present:
        warning = "主机 IP 当前不是可用的稳定公网 IPv6；等待地址更新后再连接"
    else:
        warning = "主机 IP 已从当前活动网络接口消失，当前转发仍配置为旧 IPv6；等待地址更新后再连接"
    if not preferred:
        warning += "；当前活动网络接口暂无可用的稳定公网 IPv6"
    return False, current, warning


def listeners_valid(pid, host):
    expected_host = str(host)
    if expected_host == "0.0.0.0":
        expected_host = "*"
    elif host.version == 6:
        expected_host = f"[{host}]"
    required = {("TCP", 9295)} | {("UDP", port) for port in PORTS}
    output = command(["/usr/sbin/lsof", "-nP", "-a", "-p", pid, "-i", "-FPnT"], no_matches=True)
    found = set()
    for record in re.split(r"(?m)^f", output):
        fields = record.splitlines()
        proto = next((f[1:] for f in fields if f.startswith("P")), "")
        name = next((f[1:] for f in fields if f.startswith("n")), "")
        addr, _, port = name.rpartition(":")
        if addr == expected_host and port.isdigit() and (proto == "UDP" or "TST=LISTEN" in fields):
            found.add((proto, int(port)))
    return required.issubset(found)


def observed_confirmation(change, host, networks, now=None):
    """Infer use from a post-change, contiguous TCP 9295 observation interval.

usage_tracker version 1 records only TCP 9295 sessions. Read its atomic file
directly to avoid importing the tracker (whose tick imports this module).
confirmedAt is an observed interval endpoint that supplies 30 seconds of
evidence; it is not a claimed pairing time or proof of gameplay quality.
"""
    now = time.time() if now is None else now

    def number(value):
        try:
            return (not isinstance(value, bool) and isinstance(value, (int, float))
                    and math.isfinite(value) and value >= 0)
        except OverflowError:
            return False

    try:
        if not number(now) or host != ipaddress.IPv6Address(change["newHost"]) or not networks:
            return None
        changed = datetime.datetime.fromisoformat(change["changedAt"].replace("Z", "+00:00")).timestamp()
        if not number(changed) or changed > now:
            return None
        path = APP / "usage-history.json"
        if path.is_symlink():
            return None
        with path.open("rb") as stream:
            if os.fstat(stream.fileno()).st_size > USAGE_READ_LIMIT:
                return None
            raw = stream.read(USAGE_READ_LIMIT + 1)
        if len(raw) > USAGE_READ_LIMIT:
            return None
        usage = json.loads(raw)
        if (not isinstance(usage, dict) or usage.get("version") != 1
                or not isinstance(usage.get("devices"), dict)
                or not isinstance(usage.get("sessions"), list)
                or len(usage["sessions"]) > 10000):
            return None
        coverage, tick = usage.get("coverageStartedAt"), usage.get("lastTickAt")
        if not number(coverage) or not number(tick) or not coverage <= tick <= now:
            return None
        confirmed = []
        for session in usage["sessions"]:
            if not isinstance(session, dict) or session.get("deviceId") not in usage["devices"]:
                continue
            try:
                peer = ipaddress.IPv6Address(session["address"])
                if not any(peer in network for network in networks):
                    continue
                started, seen, ended = (session.get(key) for key in ("startedAt", "lastSeenAt", "endedAt"))
                if (not number(started) or not number(seen) or not max(changed, coverage) <= started <= seen <= tick
                        or (ended is not None and (not number(ended) or ended != seen))):
                    continue
                segments = session.get("segments")
                if not isinstance(segments, list) or not segments or len(segments) > 10000:
                    continue
                valid, prior_end, endpoints = True, started, []
                for segment in segments:
                    if (not isinstance(segment, list) or len(segment) != 2
                            or not all(number(value) for value in segment)):
                        valid = False
                        break
                    begin, end = segment
                    if not prior_end <= begin <= end <= seen:
                        valid = False
                        break
                    if end - begin >= CONFIRM_SECONDS:
                        endpoints.append(end)
                    prior_end = end
                if valid and endpoints:
                    confirmed.append(min(endpoints))
            except (ValueError, KeyError, TypeError):
                continue
        if confirmed:
            return datetime.datetime.fromtimestamp(min(confirmed), datetime.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        pass  # Missing/invalid history cannot acknowledge an address change.
    return None


def address_change(host=None, networks=(), *, valid_address=False, valid_listener=False, now=None):
    path = APP / "address-change.json"
    if not path.is_file():
        return None
    if path.stat().st_size > 8192:
        raise ValueError("address change file too large")
    value = json.loads(path.read_bytes())
    old, new = (ipaddress.IPv6Address(value[key]) for key in ("oldHost", "newHost"))
    if (old == new or any(not address.is_global or address not in ipaddress.IPv6Network("2000::/3")
                         for address in (old, new))):
        raise ValueError("invalid address change")
    stamp = value["changedAt"]
    if not isinstance(stamp, str) or len(stamp) > 64:
        raise ValueError("invalid change timestamp")
    parsed = datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("change timestamp needs timezone")
    result = {"oldHost": str(old), "newHost": str(new), "changedAt": stamp}
    if valid_address is True and valid_listener is True:
        confirmed = observed_confirmation(result, host, networks, now=now)
        if confirmed is not None:
            result["confirmedAt"] = confirmed
    return result


def event_log():
    log = APP / "connections.log"
    if not log.is_file():
        return []
    with log.open("rb") as f:
        start = max(0, os.fstat(f.fileno()).st_size - READ_LIMIT)
        f.seek(start)
        raw = f.read(READ_LIMIT)
    lines = raw.decode(errors="replace").splitlines()[int(start != 0):]
    events = []
    pending = {}
    for line in lines:
        match = EVENT.match(line)
        if not match:
            continue
        stamp, level, conn, message = match.groups()
        if message.startswith("sing-box started"):
            pending.clear()
            events.append(f"{stamp}  转发服务已启动")
            continue
        origin = INBOUND.match(message)
        if origin and conn and int(origin[1]) in PORTS:
            try:
                peer = str(ipaddress.IPv6Address(origin[3]))
            except ValueError:
                continue
            detail = f"{'UDP' if origin[2] else 'TCP'}  [{peer}]:{origin[4]} → {origin[1]}"
            pending[conn] = len(events), detail
            events.append(f"{stamp}  收到请求  {detail}")
        elif conn in pending and OUTBOUND.match(message):
            i, detail = pending[conn]
            events[i] = f"{stamp}  发起转发  {detail}"
        elif conn in pending and (level == "ERROR" or "reject" in message):
            _, detail = pending[conn]
            verdict = "请求被拒绝" if "reject" in message else "转发出现错误"
            events.append(f"{stamp}  {verdict}  {detail}")
    return events[-60:][::-1]


def console_valid(host):
    """Verify the selected hardware identity without waking the console."""
    try:
        console = console_target.probe(host)
        return bool(console and console["hostId"] == console_target.settings(CONFIG)["hostId"])
    except (OSError, ValueError, console_target.manager.Problem):
        return False


def status():
    state = {"running": False, "host": "", "ps5": "", "sessions": [], "logs": [],
             "autoStart": False, "warnings": [], "addressValid": None, "listenersValid": None,
             "preferredHost": "", "addressChange": None, "ps5Valid": None}
    errors = (OSError, ValueError, IndexError, KeyError, TypeError, subprocess.SubprocessError)
    host = None
    networks = []
    try:
        config = json.loads(CONFIG.read_bytes())
        inbound = config["inbounds"][0]
        host = ipaddress.ip_address(inbound["listen"])
        state.update(host=str(host), ps5=str(ipaddress.IPv4Address(inbound["override_address"])))
        networks = [ipaddress.ip_network(net) for rule in config["route"]["rules"]
                    if rule.get("action") == "route" and rule.get("outbound") == "ps5-lan"
                    for net in rule.get("source_ip_cidr", [])]
    except errors:
        state["warnings"].append("IPv6 转发配置不可用")
    if state["ps5"]:
        state["ps5Valid"] = console_valid(state["ps5"])
        if not state["ps5Valid"]:
            state["warnings"].append("配置的 PS5 地址未通过主机身份检查；请核对主机电源和当前局域网 IP。")
    if host is not None:
        try:
            if host.version == 4:
                valid, preferred, warning = address_diagnostics("", host)
            else:
                try:
                    _interface_name, interface = ipv6_interface.active_ipv6_interface()
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    interface = ""
                    valid, preferred, warning = False, "", str(exc)
                else:
                    valid, preferred, warning = address_diagnostics(interface, host)
            state.update(addressValid=valid, preferredHost=preferred)
            if warning:
                state["warnings"].append(warning)
        except errors:
            state["warnings"].append("暂时无法核对转发监听地址是否仍有效")
    try:
        pid = relay_pid()
        state["running"] = bool(pid)
        if pid and host:
            try:
                state["listenersValid"] = listeners_valid(pid, host)
                if not state["listenersValid"]:
                    state["warnings"].append("转发进程正在运行，但未在当前主机 IP 上完整监听游戏端口")
            except errors:
                state["warnings"].append("暂时无法核对游戏端口监听状态")
        if pid and host and networks:
            state["sessions"] = connections(pid, host, networks)
    except errors:
        state["warnings"].append("暂时无法读取进程或连接状态")
    try:
        state["addressChange"] = address_change(host, networks, valid_address=state["addressValid"],
                                                valid_listener=state["listenersValid"])
    except errors:
        state["warnings"].append("最近的主机地址变更记录不可用")
    try:
        state["logs"] = event_log()
    except errors:
        state["warnings"].append("最近访问记录不可用")
    try:
        state["autoStart"] = enabled()
    except errors + (plistlib.InvalidFileException,):
        state["warnings"].append("暂时无法读取登录启动状态")
    return state


if __name__ == "__main__":
    print(json.dumps(status(), ensure_ascii=False))
