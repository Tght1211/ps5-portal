#!/usr/bin/env python3
"""Discover and follow one explicitly selected PS5 on the two home LANs."""
import concurrent.futures
import contextlib
import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys

import relay_manager as manager

PACKET = b"SRCH * HTTP/1.1\ndevice-discovery-protocol-version:00030010\n"
DEFAULT_ID = ""
DEFAULTS = {"automatic": True, "hostId": DEFAULT_ID, "name": "PlayStation 5"}
ERRORS = (OSError, ValueError, KeyError, TypeError, manager.Problem, subprocess.SubprocessError)


def parse_reply(data, address):
    lines = data.rstrip(b"\0").decode("utf-8", "replace").splitlines()
    if not lines or not lines[0].startswith(("HTTP/1.1 200 ", "HTTP/1.1 620 ")):
        return None
    fields = {k.strip().lower(): v.strip() for k, sep, v in
              (line.partition(":") for line in lines[1:]) if sep}
    identity = fields.get("host-id", "").upper()
    if fields.get("host-type") != "PS5" or not re.fullmatch(r"[0-9A-F]{12}", identity):
        return None
    return {"address": manager.console_address(address), "hostId": identity,
            "name": fields.get("host-name", "PS5")[:128],
            "state": "待机" if lines[0].startswith("HTTP/1.1 620 ") else "已开机"}


def local_ipv4_addresses():
    """Return IPv4 addresses assigned to this Mac so sing-box's 0.0.0.0:9302
    inbound never reflects discovery probes as phantom PS5 hosts."""
    ips = {"127.0.0.1"}
    try:
        out = subprocess.run(["/sbin/ifconfig"], capture_output=True, text=True, timeout=3).stdout
        ips.update(re.findall(r"\binet\s+(\d{1,3}(?:\.\d{1,3}){3})\b", out))
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            if info and info[4]:
                ips.add(info[4][0])
    except OSError:
        pass
    return ips


def probe(address, timeout=.6, local_ips=None):
    address = manager.console_address(address)
    if address in (local_ips if local_ips is not None else local_ipv4_addresses()):
        return None
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.settimeout(timeout)
            client.connect((address, 9302))
            client.send(PACKET)
            return parse_reply(client.recv(4096), address)
    except OSError:
        return None


def discover():
    # Unicast also works on networks that suppress broadcast discovery.
    # Exclude this Mac's own IPv4 interfaces (e.g. en1 / bridge100) to avoid
    # hitting local sing-box 0.0.0.0:9302 forwarding reflection.
    local_ips = local_ipv4_addresses()
    hosts = [str(ip) for net in manager.CONSOLE_NETWORKS for ip in net.hosts() if str(ip) not in local_ips]
    with concurrent.futures.ThreadPoolExecutor(max_workers=48) as pool:
        found = [item for item in pool.map(lambda ip: probe(ip, local_ips=local_ips), hosts) if item]
    return sorted(found, key=lambda item: tuple(map(int, item["address"].split("."))))


def settings(config):
    path = config.with_name("console-settings.json")
    data = json.loads(path.read_bytes()) if path.exists() else dict(DEFAULTS)
    if (not isinstance(data, dict) or type(data.get("automatic")) is not bool
            or not isinstance(data.get("hostId"), str)
            or not re.fullmatch(r"[0-9A-F]{12}", data["hostId"])
            or not isinstance(data.get("name"), str)):
        raise manager.Problem("PS5 主机设置损坏，请检查本机配置。")
    return data


@contextlib.contextmanager
def locked(config, exclusive=True):
    fd = os.open(str(config) + ".write.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield


def snapshot(config=manager.PROFILE):
    config = Path(config)
    with locked(config, False):
        profile = json.loads(config.read_bytes())
        manager.acl_rule(profile)
        result = {**settings(config), "address": manager.console_target(profile),
                  "networks": [str(net) for net in manager.CONSOLE_NETWORKS]}
    state = config.with_name("console-watch-state.json")
    if state.exists():
        try:
            result["watch"] = json.loads(state.read_bytes())
        except (OSError, ValueError):
            pass
    return result


def apply(address, identity, automatic, config=manager.PROFILE, runtime=None, expected=None):
    config = Path(config)
    address = manager.console_address(address)
    if address in local_ipv4_addresses():
        raise manager.Problem("此 IP 为本机 Mac 地址，不能设为 PS5 转发目标。")
    if type(automatic) is not bool or not re.fullmatch(r"[0-9A-F]{12}", identity):
        raise manager.Problem("主机设置参数不正确。")
    runtime = runtime or manager.Runtime(manager.BINARY, config)
    with locked(config):
        original = config.read_bytes()
        current_settings = settings(config)
        if expected is not None and (original, current_settings) != expected:
            raise manager.Problem("搜索期间主机设置已更改，请重试。")
        profile = json.loads(original)
        manager.acl_rule(profile)
        old_address = manager.console_target(profile)
        # Verify again immediately before applying, including manual entries.
        console = probe(address)
        if not console or console["hostId"] != identity:
            raise manager.Problem("此 IP 未响应为所选 PS5，未修改转发。请确认主机已开机或处于联网待机。")
        for inbound in profile["inbounds"]:
            inbound["override_address"] = address
        for route in profile["route"]["rules"]:
            if route.get("outbound") == "ps5-lan":
                route["ip_cidr"] = [address + "/32"]
        # Use the same system route as discovery. A fixed en0 binding breaks
        # consoles reached through Internet Sharing's bridge100 interface.
        profile["outbounds"][0].pop("bind_interface", None)
        manager.acl_rule(profile)
        updated = manager.json_bytes(profile)
        path = config.with_name("console-settings.json")
        old_settings = path.read_bytes() if path.exists() else None
        new_settings = {"automatic": automatic, "hostId": identity, "name": console["name"]}
        changed = profile != json.loads(original)
        pid = runtime.pid()
        if changed:
            with manager.staged(config, updated) as staged:
                runtime.check(staged)
                if config.read_bytes() != original:
                    raise manager.Problem("转发配置已变更，请重试。")
                os.replace(staged, config)
        try:
            if changed and pid is not None:
                runtime.reload(pid, profile)
            manager.atomic_write(path, manager.json_bytes(new_settings))
        except ERRORS as exc:
            if changed:
                if config.read_bytes() != updated:
                    raise manager.Problem("更新失败且配置已变动，停止自动回滚。") from exc
                manager.atomic_write(config, original)
            if old_settings is None:
                path.unlink(missing_ok=True)
            elif not path.exists() or path.read_bytes() != old_settings:
                manager.atomic_write(path, old_settings)
            try:
                active = runtime.pid()
                if changed and active is not None:
                    runtime.reload(active, json.loads(original))
            except ERRORS as rollback:
                raise manager.Problem("旧配置已恢复，但服务重载尚未确认。") from rollback
            raise manager.Problem("更新失败，已恢复旧配置。") from exc
    return {**new_settings, "address": address, "changed": changed, "running": pid is not None,
            "networks": [str(net) for net in manager.CONSOLE_NETWORKS]}


def set_mode(automatic, config=manager.PROFILE):
    if type(automatic) is not bool:
        raise manager.Problem("自动发现设置不正确。")
    config = Path(config)
    with locked(config):
        data = settings(config)
        data["automatic"] = automatic
        manager.atomic_write(config.with_name("console-settings.json"), manager.json_bytes(data))
    return snapshot(config)


def tick(config=manager.PROFILE, runtime=None):
    config = Path(config)
    with locked(config, False):
        original = config.read_bytes()
        data = settings(config)
        profile = json.loads(original)
        manager.acl_rule(profile)
        address = manager.console_target(profile)
    if not data["automatic"]:
        return {"status": "manual", "message": "手动模式，后台自动切换已关闭。"}
    current = probe(address)
    if current and current["hostId"] == data["hostId"]:
        if "bind_interface" in profile["outbounds"][0]:
            apply(address, data["hostId"], True, config, runtime, expected=(original, data))
            return {"status": "changed", "address": address, "message": "已更新转发，使其跟随 PS5 的实际网络路由。"}
        return {"status": "verified", "address": address, "message": "已验证所选 PS5，当前地址有效。"}
    candidates = [d for d in discover() if d["hostId"] == data["hostId"]]
    if len(candidates) != 1:
        return {"status": "ambiguous" if candidates else "not_found",
                "message": "发现多个相同设备 ID，保留原地址。" if candidates else "两个网段内未找到所选 PS5，保留原地址并继续检查。"}
    result = apply(candidates[0]["address"], data["hostId"], True, config, runtime,
                   expected=(original, data))
    return {"status": "changed", "address": result["address"], "message": "已发现所选 PS5 并更新转发地址。"}


def main(argv):
    config = manager.PROFILE
    if argv == ["status"]:
        result = snapshot(config)
    elif argv == ["discover"]:
        result = {"devices": discover()}
    elif argv == ["save"]:
        data = json.loads(sys.stdin.read(4096))
        result = apply(data["address"], data["hostId"], data["automatic"], config)
    elif len(argv) == 2 and argv[0] == "mode" and argv[1] in ("auto", "manual"):
        result = set_mode(argv[1] == "auto", config)
    elif argv == ["tick"]:
        # A second manual launch must not overlap the scheduled scan.
        fd = os.open(str(config) + ".console.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+b") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            try:
                result = tick(config)
            except ERRORS as exc:
                result = {"status": "error", "message": str(exc)}
            result["checkedAt"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
            manager.atomic_write(config.with_name("console-watch-state.json"), manager.json_bytes(result))
    else:
        raise manager.Problem("用法：status | discover | save | mode auto|manual | tick")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except ERRORS as exc:
        sys.exit(str(exc))
