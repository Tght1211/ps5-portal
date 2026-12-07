#!/usr/bin/env python3
"""Private, sampled connection history for the PS5 relay (not gameplay activity).

The LaunchAgent calls tick every 30 seconds. status only reads saved data.
No earlier connection logs are promoted into invented start/end intervals.
"""
import argparse
import contextlib
import datetime as dt
import fcntl
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import uuid
from zoneinfo import ZoneInfo

APP = Path.home() / "Library/Application Support/local.console-remote.ps5-ipv6"
STORE = APP / "usage-history.json"
TIMEZONE = "Asia/Shanghai"
ZONE = ZoneInfo(TIMEZONE)
PRECISION = 30
MAX_GAP = 90
RETENTION_DAYS = 400
MAX_SESSIONS = 100000


def stamp(value):
    return dt.datetime.fromtimestamp(value, dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def canonical(address):
    return str(ipaddress.IPv6Address(address))


def fresh_state():
    return {"version": 1, "coverageStartedAt": None, "lastTickAt": None,
            "lastObservationKnown": False, "clockFloor": None,
            "warning": None, "devices": {}, "sessions": []}


def read_state(path):
    if not path.exists():
        return fresh_state()
    data = json.loads(path.read_bytes())
    if (not isinstance(data, dict) or data.get("version") != 1
            or not isinstance(data.get("devices"), dict)
            or not isinstance(data.get("sessions"), list)):
        raise ValueError("连接历史文件格式不正确；未覆盖已有记录。")
    return data


def atomic_write(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".usage-", suffix=".json", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


@contextlib.contextmanager
def locked(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(str(path) + ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def device_for(state, address, active_only=False):
    address = canonical(address)
    for device in state["devices"].values():
        if device["address"] == address and (not active_only or device["active"]):
            return device
    return None


def add_device(state, address, name, now):
    address = canonical(address)
    key = str(uuid.uuid4())
    device = {"id": key, "name": name, "address": address, "aliases": [address],
              "active": True, "createdAt": now}
    state["devices"][key] = device
    return device


def close_session(session, reason):
    session["endedAt"] = session["lastSeenAt"]
    session["endReason"] = reason
    if reason != "disconnected":
        session["uncertain"] = True


def identity_change(operation, old_address=None, new_address=None, name=None,
                    config=None, now=None):
    """Called after successful allowlist edits while its write lock is held.

    This function never calls relay_manager or touches relay configuration.
    The caller treats analytics errors separately from the successful edit.
    """
    path = Path(config).with_name(STORE.name) if config is not None else STORE
    now = time.time() if now is None else now
    with locked(path):
        state = read_state(path)
        old = device_for(state, old_address, active_only=True) if old_address else None
        if operation == "remove":
            if old:
                old["active"] = False
                for session in state["sessions"]:
                    if session["deviceId"] == old["id"] and session["endedAt"] is None:
                        close_session(session, "device_removed")
        elif operation == "update":
            address = canonical(new_address)
            device = old or add_device(state, old_address, name or "已授权设备", now)
            if address != device["address"]:
                for session in state["sessions"]:
                    if session["deviceId"] == device["id"] and session["endedAt"] is None:
                        close_session(session, "address_changed")
            if address not in device["aliases"]:
                device["aliases"].append(address)
            device.update(address=address, name=name or device["name"], active=True)
        elif operation in ("add", "rename"):
            address = canonical(new_address or old_address)
            device = old or device_for(state, address, active_only=True)
            if device is None:
                device = add_device(state, address, name or "已授权设备", now)
            device.update(name=name or device["name"], active=True)
        else:
            return
        prune(state, now)
        atomic_write(path, state)


def reconcile(state, inventory, now):
    current = set()
    for item in inventory:
        address = canonical(item["address"])
        device = device_for(state, address, active_only=True)
        if device is None:
            device = add_device(state, address, item["name"], now)
        device.update(name=item["name"], active=True)
        current.add(device["id"])
    for device in state["devices"].values():
        if device["id"] not in current:
            device["active"] = False


def observe(state, inventory, connected, known, now, warning=None):
    """Apply one observation. Missing samples never become fabricated activity."""
    if not math.isfinite(now) or now < 0:
        raise ValueError("采样时间无效。")
    previous_tick = state["lastTickAt"]
    if inventory is not None:
        reconcile(state, inventory, now)
    open_sessions = {s["deviceId"]: s for s in state["sessions"] if s["endedAt"] is None}
    floor = state.get("clockFloor")
    if previous_tick is not None and now < previous_tick:
        floor = max(floor or 0, previous_tick)
        state["clockFloor"] = floor
        for session in open_sessions.values():
            close_session(session, "clock_changed")
    if floor is not None and now < floor:
        state.update(lastObservationKnown=False,
                     warning="系统时间发生回退，暂停累计以避免重复计算。")
        return state
    state["clockFloor"] = None
    long_gap = previous_tick is not None and now - previous_tick > MAX_GAP
    if long_gap:
        for session in open_sessions.values():
            if session["endedAt"] is None:
                close_session(session, "sampling_gap")
        open_sessions = {}
    if not known:
        for session in open_sessions.values():
            session["uncertain"] = True
        state.update(lastTickAt=now, lastObservationKnown=False,
                     warning=warning or "暂时无法确认连接状态；缺失时段未计入时长。")
        prune(state, now)
        return state
    if state["coverageStartedAt"] is None:
        state["coverageStartedAt"] = now
    connected = {canonical(address) for address in connected}
    prior_known = state["lastObservationKnown"] and not long_gap
    for device in state["devices"].values():
        session = open_sessions.get(device["id"])
        present = device["active"] and device["address"] in connected
        if not present:
            if session is not None:
                close_session(session, "disconnected" if device["active"] else "device_removed")
            continue
        if session is None:
            state["sessions"].append({"id": str(uuid.uuid4()), "deviceId": device["id"],
                "address": device["address"], "startedAt": now, "endedAt": None,
                "lastSeenAt": now, "partialStart": not prior_known,
                "endReason": None, "uncertain": not prior_known,
                "segments": [[now, now]]})
        else:
            if prior_known and now - session["lastSeenAt"] <= MAX_GAP:
                session["segments"][-1][1] = now
            else:
                session["segments"].append([now, now])
                session["uncertain"] = True
            session["lastSeenAt"] = now
    state.update(lastTickAt=now, lastObservationKnown=True, warning=None)
    prune(state, now)
    return state


def prune(state, now):
    cutoff = now - RETENTION_DAYS * 86400
    kept = []
    for session in state["sessions"]:
        if session["lastSeenAt"] < cutoff and session["endedAt"] is not None:
            continue
        session["segments"] = [[max(a, cutoff), b] for a, b in session["segments"] if b >= cutoff]
        if session["startedAt"] < cutoff:
            session["startedAt"] = cutoff
            session["partialStart"] = True
        kept.append(session)
    # Preserve all active sessions; cap closed histories in the unlikely event
    # that a device creates thousands of reconnects within the retention period.
    opened = [s for s in kept if s["endedAt"] is None]
    closed = [s for s in kept if s["endedAt"] is not None]
    closed_limit = max(0, MAX_SESSIONS - len(opened))
    state["sessions"] = (closed[-closed_limit:] if closed_limit else []) + opened
    referenced = {s["deviceId"] for s in state["sessions"]}
    state["devices"] = {k: v for k, v in state["devices"].items()
                        if v["active"] or k in referenced or v["createdAt"] >= cutoff}


def connection_snapshot(snapshot):
    warnings = snapshot.get("warnings", [])
    known = not any("配置不可用" in w or "进程或连接状态" in w for w in warnings)
    if snapshot.get("connectionsKnown") is False:
        known = False
    connected = set()
    for item in snapshot.get("sessions", []):
        ports = item.get("ports")
        if (9295 in ports if isinstance(ports, list) else re.search(r"(?<!\d)9295(?!\d)", item.get("detail", ""))):
            connected.add(canonical(item["address"]))
    return connected, known


def open_inventory(state, saved, connected, now):
    """Keep observed addresses distinct; no PSN identity is inferred."""
    entries = {canonical(item["address"]): dict(item) for item in saved}
    recent = {session["deviceId"] for session in state["sessions"]
              if session["lastSeenAt"] >= now - RETENTION_DAYS * 86400}
    for device in state["devices"].values():
        if device["active"] and device["id"] in recent:
            entries.setdefault(device["address"], {"address": device["address"], "name": device["name"]})
    for address in sorted(connected):
        address = canonical(address)
        entries.setdefault(address, {"address": address, "name": "未命名连接"})
    return list(entries.values())


def tick(path=STORE, now=None):
    # Match the manager's lock order (config -> history) to prevent an old
    # inventory snapshot undoing an identity edit between reads and storage.
    import relay_manager
    import relay_status
    now = time.time() if now is None else now
    path = Path(path)
    inventory, connected, known, warning = None, set(), False, None
    open_access = False
    source_lock = os.open(str(relay_manager.PROFILE) + ".write.lock",
                          os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(source_lock, "r+b") as shared:
        fcntl.flock(shared, fcntl.LOCK_SH)
        try:
            listing = relay_manager.execute(["list"])
            inventory = listing["devices"]
            open_access = listing.get("openAccess") is True
            snapshot = relay_status.status()
            connected, known = connection_snapshot(snapshot)
        except (OSError, ValueError, KeyError, TypeError, relay_manager.Problem, subprocess.SubprocessError):
            warning = "连接采样暂不可用；缺失时段未计入时长。"
        with locked(path):
            state = read_state(path)
            if open_access and inventory is not None:
                inventory = open_inventory(state, inventory, connected if known else set(), now)
            observe(state, inventory, connected, known, now, warning)
            atomic_write(path, state)
    return summary(state, now)


def split_interval(start, end):
    """Split a sampled interval on Shanghai civil hour/day boundaries."""
    current = start
    while current < end:
        local = dt.datetime.fromtimestamp(current, ZONE)
        next_hour = (local.replace(minute=0, second=0, microsecond=0) + dt.timedelta(hours=1)).timestamp()
        boundary = min(end, next_hour)
        yield local.date().isoformat(), local.hour, boundary - current
        current = boundary


def summary(state, now=None):
    now = time.time() if now is None else now
    today = dt.datetime.fromtimestamp(now, ZONE).date()
    dates = [(today - dt.timedelta(days=i)).isoformat() for i in range(6, -1, -1)]
    week_start = dt.datetime.combine(today - dt.timedelta(days=6), dt.time(), ZONE).timestamp()
    daily, hourly = {}, {}
    durations = {}
    for session in state["sessions"]:
        total = 0.0
        for start, end in session["segments"]:
            end = min(end, now)
            if end <= start:
                continue
            total += end - start
            start = max(start, week_start)
            for day, hour, seconds in split_interval(start, end):
                key = session["deviceId"]
                daily[key, day] = daily.get((key, day), 0) + seconds
                hourly[key, hour] = hourly.get((key, hour), 0) + seconds
        durations[session["id"]] = total
    updated = state["lastTickAt"]
    stale = updated is not None and now - updated > MAX_GAP
    observation_known = state["lastObservationKnown"] and not stale
    tracking = "not_started" if state["coverageStartedAt"] is None else (
        "stale" if stale else "ok" if observation_known else "unknown")
    warning = "记录程序未按时取得新快照；缺失时段未计入时长。" if stale else state.get("warning")
    open_ids = {s["deviceId"] for s in state["sessions"] if s["endedAt"] is None}
    devices = []
    for device in state["devices"].values():
        key = device["id"]
        devices.append({"id": key, "name": device["name"], "address": device["address"],
                        "active": device["active"],
                        "connected": key in open_ids if observation_known else None,
                        "todaySeconds": daily.get((key, dates[-1]), 0),
                        "weekSeconds": sum(daily.get((key, d), 0) for d in dates),
                        "sessionCount": sum(s["deviceId"] == key and s["lastSeenAt"] >= week_start for s in state["sessions"])})
    devices.sort(key=lambda d: (not d["active"], d["name"], d["id"]))
    rows = []
    recent = sorted(state["sessions"], key=lambda s: s["startedAt"], reverse=True)[:100]
    for session in recent:
        rows.append({"id": session["id"], "deviceId": session["deviceId"],
                     "name": state["devices"][session["deviceId"]]["name"],
                     "address": session["address"], "startedAt": stamp(session["startedAt"]),
                     "endedAt": stamp(session["endedAt"]) if session["endedAt"] is not None else None,
                     "lastSeenAt": stamp(session["lastSeenAt"]), "durationSeconds": durations[session["id"]],
                     "ongoing": session["endedAt"] is None,
                     "partialStart": session["partialStart"], "endReason": session["endReason"],
                     "uncertain": session["uncertain"] or (session["endedAt"] is None and not observation_known)})
    return {"coverageStartedAt": stamp(state["coverageStartedAt"]) if state["coverageStartedAt"] is not None else None,
            "timezone": TIMEZONE, "precisionSeconds": PRECISION, "retentionDays": RETENTION_DAYS,
            "updatedAt": stamp(updated) if updated is not None else None,
            "trackingState": tracking, "warning": warning, "devices": devices,
            "daily": [{"date": day, "deviceId": d["id"], "seconds": daily.get((d["id"], day), 0)} for d in devices for day in dates],
            "hourly": [{"hour": hour, "deviceId": d["id"], "seconds": hourly.get((d["id"], hour), 0)} for d in devices for hour in range(24)],
            "sessions": rows, "totalSessionCount": len(state["sessions"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("tick", "status"))
    parser.add_argument("--quiet", action="store_true", help="suppress successful scheduler output")
    args = parser.parse_args()
    try:
        result = tick() if args.command == "tick" else summary(read_state(STORE))
        if not args.quiet:
            print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, "连接记录暂不可用：" + str(exc) + "\n")


if __name__ == "__main__":
    main()
