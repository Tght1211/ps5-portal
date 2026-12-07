#!/usr/bin/env python3
"""Refresh only the PS5 relay's listener addresses after an IPv6 prefix change.

Run once per invocation. The existing login service remains responsible for
starting the relay; this helper never starts or kills a relay process.
"""
import argparse
import datetime
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys

try:
    import relay_manager as manager
except ModuleNotFoundError as exc:
    if exc.name != "relay_manager":
        raise
    # Source checkout layout. Installed copies keep relay_manager alongside us.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "manager"))
    import relay_manager as manager
try:
    import ipv6_interface
except ModuleNotFoundError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ipv6_interface

GLOBAL = ipaddress.IPv6Network("2000::/3")
INVALID = {"temporary", "deprecated", "tentative", "duplicated", "detached", "optimistic"}
ERRORS = (OSError, ValueError, KeyError, TypeError, manager.Problem, subprocess.SubprocessError)


def timestamp():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def select_address(interface, previous):
    if "status: active" not in interface:
        raise manager.Problem("当前活动网络接口未连接，暂不更改转发地址。")
    candidates = []
    for line in interface.splitlines():
        words = line.split()
        if len(words) < 2 or words[0] != "inet6" or INVALID.intersection(words):
            continue
        invalid_lifetime = False
        for flag in ("pltime", "vltime"):
            if flag in words:
                i = words.index(flag) + 1
                if i >= len(words) or words[i] in {"0", "0s"}:
                    invalid_lifetime = True
        if invalid_lifetime:
            continue
        try:
            address = ipaddress.IPv6Address(words[1].split("%")[0])
        except ValueError:
            continue
        if address.is_global and address in GLOBAL:
            candidates.append(str(address))
    if not candidates:
        raise manager.Problem("当前活动网络接口暂未取得可用的稳定公网 IPv6，保留现有转发配置。")
    current = str(ipaddress.IPv6Address(previous))
    return current if current in candidates else candidates[0]


def update(config=manager.PROFILE, binary=manager.BINARY, interface=None, runtime=None):
    """Return unchanged/busy or a confirmed address-change event.

    The lock is shared with allowlist edits and the login starter. A deprecated
    address is replaced even if TCP sockets linger; those sockets do not prove
    the old public route still works.
    """
    config = Path(config)
    runtime = runtime or manager.Runtime(binary, config)
    lock = os.open(str(config) + ".write.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock, "r+b") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "busy"}
        original = config.read_bytes()
        profile = json.loads(original)
        manager.acl_rule(profile)
        addresses = {str(ipaddress.IPv6Address(i["listen"])) for i in manager.public_inbounds(profile)}
        if len(addresses) != 1:
            raise manager.Problem("转发监听地址不一致，未自动修改配置。")
        previous = addresses.pop()
        if interface is None:
            try:
                _interface_name, interface = ipv6_interface.active_ipv6_interface()
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                raise manager.Problem(str(exc)) from exc
        selected = select_address(interface, previous)
        if selected == previous:
            return {"status": "unchanged", "host": selected}
        for inbound in manager.public_inbounds(profile):
            inbound["listen"] = selected
        manager.acl_rule(profile)
        updated = manager.json_bytes(profile)
        with manager.staged(config, updated) as stage:
            runtime.check(stage)
            if config.read_bytes() != original:
                raise manager.Problem("配置在检查期间发生变化，稍后重试。")
            os.replace(stage, config)
        try:
            pid = runtime.pid()
            if pid is not None:
                runtime.reload(pid, profile)
        except ERRORS as exc:
            if config.read_bytes() != updated:
                raise manager.Problem("IPv6 更新失败且配置已变动，停止自动回滚。") from exc
            manager.atomic_write(config, original)
            try:
                active = runtime.pid()
                if active is not None:
                    runtime.reload(active, json.loads(original))
            except ERRORS as rollback:
                raise manager.Problem("IPv6 更新失败；旧配置已恢复，服务重载尚未确认。") from rollback
            restored = "已恢复旧配置和原转发服务。" if active is not None else "旧配置已恢复，下次启动时生效。"
            raise manager.Problem("IPv6 更新失败，" + restored) from exc
        event = {"oldHost": previous, "newHost": selected, "changedAt": timestamp(),
                 "reason": "ipv6_changed", "running": pid is not None}
        # A notification failure must not roll back an already working relay.
        try:
            manager.atomic_write(config.with_name("address-change.json"), manager.json_bytes(event))
        except OSError as exc:
            raise manager.Problem("IPv6 转发地址已更新，但地址变化提示无法保存。") from exc
        return {"status": "changed", **event}


def report_error(config, message):
    """Keep one current error and log only transitions, avoiding a 30s log flood."""
    state = config.with_name("address-watch-error.txt")
    try:
        previous = state.read_text() if state.exists() else ""
        if previous == message:
            return
        manager.atomic_write(state, message.encode())
    except OSError:
        pass
    print(f"{timestamp()} {message}", file=sys.stderr, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=manager.PROFILE)
    parser.add_argument("--binary", type=Path, default=manager.BINARY)
    args = parser.parse_args()
    try:
        result = update(args.config, args.binary)
    except ERRORS as exc:
        detail = str(exc) if isinstance(exc, manager.Problem) else "IPv6 地址自动检查失败，稍后重试。"
        report_error(args.config, detail)
        return 1
    if result["status"] == "busy":
        return 0
    error_file = args.config.with_name("address-watch-error.txt")
    if error_file.exists():
        try:
            error_file.unlink()
        except OSError:
            pass
    if result["status"] == "changed":
        print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
