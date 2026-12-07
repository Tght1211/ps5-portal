#!/usr/bin/env python3
"""Manage a single user's PS5 IPv6 allowlist. Each name and address is one argv item."""
import contextlib
import ctypes
import errno
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import tempfile
import time

SUPPORT = Path.home() / "Library" / "Application Support"
PROFILE = SUPPORT / "local.console-remote.ps5-ipv6" / "direct.json"
BINARY = SUPPORT / "local.console-remote.ps5-cloud" / "sing-box"
PORTS = {9295, 9296, 9297, 9302}
PS5 = ""
CONSOLE_NETWORKS = tuple(map(ipaddress.IPv4Network, ("192.168.12.0/24", "192.168.2.0/24")))
DENY = {"action": "reject", "method": "drop"}
USAGE = "用法：list | add 名称 IPv6 | remove IPv6 | rename IPv6 名称 | update 旧IPv6 新IPv6 名称 | access open|restricted"


class Problem(Exception):
    pass


def address(value):
    raw, sep, prefix = value.strip().partition("/")
    try:
        ip = ipaddress.IPv6Address(raw)
    except ValueError:
        raise Problem("请输入一台设备的公网 IPv6 地址。") from None
    if (sep and prefix != "128") or "%" in raw or not ip.is_global or ip not in ipaddress.IPv6Network("2000::/3"):
        raise Problem("只允许单个公网 IPv6 地址（/128）。")
    return str(ip)


def name(value):
    value = value.strip()
    if not 1 <= len(value) <= 64 or any(not ch.isprintable() for ch in value):
        raise Problem("设备名称需为 1 至 64 个可显示字符。")
    return value


def console_address(value):
    try:
        ip = ipaddress.IPv4Address(value)
        if any(ip in net and ip not in (net.network_address, net.broadcast_address) for net in CONSOLE_NETWORKS):
            return str(ip)
    except (ValueError, TypeError):
        pass
    raise Problem("PS5 地址须在 192.168.12.1–254 或 192.168.2.1–254 内。")


def console_target(profile):
    targets = {console_address(i["override_address"]) for i in profile["inbounds"]}
    if len(targets) != 1:
        raise Problem("PS5 转发目标不一致。")
    return targets.pop()


def public_inbounds(profile):
    return [item for item in profile["inbounds"] if not item["tag"].startswith("ipv4-ps5-")]


def acl_rule(profile):
    try:
        rules = profile["route"]["rules"]
        ins = public_inbounds(profile)
        ipv4 = [item for item in profile["inbounds"] if item not in ins]
        lan, = profile["outbounds"]
        target = console_target(profile)
        if not (len(ins) == 4 and {i["listen_port"] for i in ins} == PORTS
                and len({i["tag"] for i in ins}) == len(ins)
                and lan["type"] == "direct" and lan["tag"] == "ps5-lan"
                and all(i["type"] == "direct" and i["override_address"] == target
                        and i["override_port"] == i["listen_port"] for i in ins)):
            raise ValueError
        if ipv4:
            target_rule = {"inbound": [item["tag"] for item in ipv4], "network": ["tcp", "udp"],
                           "ip_cidr": [target + "/32"], "port": sorted(PORTS), "action": "route",
                           "outbound": "ps5-lan", "source_ip_cidr": ["0.0.0.0/0"]}
            if (len(ipv4) != len(PORTS) or {item["listen_port"] for item in ipv4} != PORTS
                    or not all(item["type"] == "direct" and item["listen"] == "0.0.0.0"
                               and item["tag"] == f"ipv4-ps5-{item['listen_port']}"
                               and item["override_port"] == item["listen_port"] for item in ipv4)
                    or len({item["listen"] for item in ins}) != 1
                    or ipaddress.ip_address(ins[0]["listen"]).version != 6
                    or rules[-2] != target_rule):
                raise ValueError
            rules = rules[:-2] + rules[-1:]
        if rules == [DENY]:
            return None
        allow, deny = rules
        if not (set(allow["inbound"]) == {i["tag"] for i in ins}
                and allow["ip_cidr"] == [target + "/32"] and set(allow["port"]) == PORTS
                and allow["action"] == "route" and allow["outbound"] == "ps5-lan"
                and set(allow["network"]) == {"tcp", "udp"} and not allow.get("invert")
                and deny == DENY
                and isinstance(allow["source_ip_cidr"], list) and allow["source_ip_cidr"]):
            raise ValueError
        if allow["source_ip_cidr"] != ["::/0"] and not (all(i["listen"] == "0.0.0.0" for i in ins) and allow["source_ip_cidr"] == ["0.0.0.0/0"]):
            for item in allow["source_ip_cidr"]:
                address(item)
    except (AttributeError, KeyError, TypeError, ValueError, Problem):
        raise Problem("未找到预期的 PS5 IPv6 转发白名单。") from None
    return allow


def json_bytes(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode()


@contextlib.contextmanager
def staged(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".json", delete=False) as f:
        temp = Path(f.name)
    try:
        with temp.open("wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        yield temp
    finally:
        temp.unlink(missing_ok=True)


def atomic_write(path, data):
    with staged(path, data) as temp:
        os.replace(temp, path)


def exact_process(pid, binary, config):
    # Darwin KERN_PROCARGS2 returns the executable path and NUL-delimited argv.
    # Compare argv boundaries; never print the buffer (environment follows argv).
    libc = ctypes.CDLL(None, use_errno=True)
    mib = (ctypes.c_int * 3)(1, 49, pid)
    size = ctypes.c_size_t()
    for buf in (None, True):
        data = ctypes.create_string_buffer(size.value) if buf else None
        if libc.sysctl(mib, 3, data, ctypes.byref(size), None, 0) != 0:
            if ctypes.get_errno() in (errno.ESRCH, errno.ENOENT):
                return False
            raise Problem("无法核对转发进程身份。")
    raw = data.raw[:size.value]
    if len(raw) < 5 or struct.unpack_from("=i", raw)[0] != 4:
        return False
    executable, _, tail = raw[4:].partition(b"\0")
    argv = tail.lstrip(b"\0").split(b"\0", 4)[:4]
    return executable == os.fsencode(binary) and argv == [os.fsencode(binary), b"run", b"-c", os.fsencode(config)]


class Runtime:
    def __init__(self, binary, config):
        self.binary, self.config = binary, config

    def pid(self):
        result = subprocess.run(["/usr/bin/pgrep", "-x", "-u", str(os.getuid()), self.binary.name],
                                capture_output=True, text=True, timeout=3)
        if result.returncode == 1:
            return None
        result.check_returncode()
        found = [n for n in map(int, result.stdout.split()) if exact_process(n, self.binary, self.config)]
        if len(found) > 1:
            raise Problem("发现多个相同的 IPv6 转发进程，请先检查服务。")
        return found[0] if found else None

    def check(self, path):
        result = subprocess.run([str(self.binary), "check", "-c", str(path)],
                                capture_output=True, timeout=8)
        if result.returncode != 0:
            raise Problem("sing-box 配置校验未通过。")

    def reload(self, pid, profile):
        # The installed profile writes an INFO startup marker after binding its ports.
        log = self.config.with_name("connections.log")
        if profile.get("log", {}).get("output") != str(log):
            raise Problem("无法通过此配置的连接日志确认重载。")
        with log.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            if not exact_process(pid, self.binary, self.config):
                raise Problem("转发进程已变化。")
            os.kill(pid, signal.SIGHUP)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if not exact_process(pid, self.binary, self.config):
                    raise Problem("转发进程在重载期间退出。")
                if any(b"INFO sing-box started (" in line for line in stream.readlines()):
                    return
                time.sleep(0.08)
        raise Problem("未收到转发服务的重载确认。")


def execute(argv, config=PROFILE, binary=BINARY, runtime=None):
    if not argv or {"list": 1, "add": 3, "remove": 2, "rename": 3, "update": 4, "access": 2}.get(argv[0]) != len(argv):
        raise Problem(USAGE)
    op = argv[0]
    if op == "access" and argv[1] not in ("open", "restricted"):
        raise Problem(USAGE)
    target = address(argv[2] if op == "add" else argv[1]) if op not in ("list", "access") else None
    new_address = address(argv[2]) if op == "update" else None
    label = name(argv[1] if op == "add" else argv[-1]) if op in ("add", "rename", "update") else None
    runtime = runtime or Runtime(binary, config)
    meta = config.with_name("devices.json")
    lock = os.open(str(config) + ".write.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock, "r+b") as writer_lock:
        fcntl.flock(writer_lock, fcntl.LOCK_SH if op == "list" else fcntl.LOCK_EX)
        original = config.read_bytes()
        profile = json.loads(original)
        rule = acl_rule(profile)
        open_access = rule is not None and rule["source_ip_cidr"] == ["::/0"]
        next_open = argv[1] == "open" if op == "access" else open_access
        raw_names = meta.read_bytes() if meta.exists() else None
        names = json.loads(raw_names) if raw_names is not None else {}
        if not isinstance(names, dict) or any(not isinstance(v, str) for v in names.values()):
            raise Problem("设备名称文件格式不正确。")
        current = ([address(a) for a in names] if open_access else
                   list(dict.fromkeys(address(a) for a in rule["source_ip_cidr"])) if rule is not None else [])
        devices = {a: names.get(a) or ("朋友的 iPad" if len(current) == 1 else "已授权设备")
                   for a in current}
        if op in ("remove", "rename", "update") and target not in devices:
            raise Problem("该地址不在白名单中。")
        if op == "add" and target in devices and devices[target] != label:
            raise Problem("该 IPv6 已在白名单中，请编辑现有设备。")
        if op in ("add", "rename"):
            devices[target] = label
        elif op == "update":
            if new_address != target and new_address in devices:
                raise Problem("新地址已属于另一台设备。")
            devices = {new_address if a == target else a: label if a == target else n
                       for a, n in devices.items()}
        elif op == "remove":
            del devices[target]
        if (next_open != open_access or
                (op not in ("list", "access") and not open_access and list(devices) != current)):
            rules = [r for r in profile["route"]["rules"] if r is not rule and r != DENY] + [DENY.copy()]
            if next_open or devices:
                if rule is None:
                    rule = {"inbound": [i["tag"] for i in public_inbounds(profile)], "network": ["tcp", "udp"],
                            "ip_cidr": [console_target(profile) + "/32"], "port": sorted(PORTS),
                            "action": "route", "outbound": "ps5-lan"}
                rule["source_ip_cidr"] = ["::/0"] if next_open else [a + "/128" for a in devices]
                rules.insert(0, rule)
            profile["route"]["rules"] = rules
            acl_rule(profile)
            updated = json_bytes(profile)
            with staged(config, updated) as temp:
                runtime.check(temp)
                if config.read_bytes() != original:
                    raise Problem("配置已被其他程序更改，请重试。")
                os.replace(temp, config)
            # The sing-box ACL is authoritative. Metadata can never authorize a host.
            try:
                pid = runtime.pid()
                if pid is not None:
                    runtime.reload(pid, profile)
                atomic_write(meta, json_bytes(devices))
            except (OSError, Problem, subprocess.SubprocessError) as exc:
                if config.read_bytes() != updated:
                    raise Problem("应用失败且配置已变动，已停止自动回滚，请检查服务。") from exc
                atomic_write(config, original)
                try:
                    active = runtime.pid()
                    if active is not None:
                        runtime.reload(active, json.loads(original))
                except (OSError, Problem, subprocess.SubprocessError):
                    raise Problem("旧配置已恢复到磁盘，尚未确认服务已重新加载。") from exc
                state = "服务已恢复旧配置。" if active is not None else "旧配置已恢复，服务下次启动时生效。"
                raise Problem(f"白名单更改未应用。{state}") from exc
        else:
            pid = runtime.pid()
            if op != "list" and devices != names:
                atomic_write(meta, json_bytes(devices))
        usage_warning = None
        if op not in ("list", "access"):
            # Analytics follows a successful allowlist edit and can never undo
            # it or turn its result into a false failure. Same lock order as the
            # tracker: profile lock first, then the private history lock.
            try:
                from usage_tracker import identity_change
                identity_change(op, old_address=target,
                                new_address=new_address if op == "update" else target,
                                name=label, config=config)
            except Exception:
                usage_warning = "设备权限已更新，但连接历史身份记录暂未同步。"
        return {"devices": [{"name": n, "address": a} for a, n in devices.items()],
                "running": pid is not None, "usageWarning": usage_warning, "openAccess": next_open}


if __name__ == "__main__":
    try:
        print(json.dumps(execute(sys.argv[1:]), ensure_ascii=False))
    except Problem as exc:
        sys.exit(str(exc))
    except FileNotFoundError:
        sys.exit("找不到 IPv6 服务配置、连接日志或 sing-box。")
    except (PermissionError, subprocess.SubprocessError):
        sys.exit("无法访问或验证 IPv6 转发服务。")
    except (OSError, ValueError, TypeError):
        sys.exit("无法读取或安全写入 IPv6 服务配置。")
