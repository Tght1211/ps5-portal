#!/usr/bin/env python3
"""Bounded local health history, idle-only speed scheduling, bitrate suggestions.

This helper only writes its own network-health files. It never changes relay,
allowlist, interface, proxy, or address-watcher configuration.
"""
import contextlib
import datetime
import fcntl
import ipaddress
import json
import math
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid

import network_monitor as monitor
import relay_manager as manager
import relay_status

DEFAULTS = {"enabled": True, "healthIntervalSeconds": 60, "speedIntervalHours": 6,
            "friendDownloadMbps": None, "feedback": "none"}
ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, manager.Problem)


class Problem(Exception):
    pass


class Deferred(Problem):
    pass


def stamp(epoch=None):
    return datetime.datetime.fromtimestamp(time.time() if epoch is None else epoch,
                                          datetime.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def epoch(value):
    try:
        parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.timestamp() if parsed.tzinfo is not None else None
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def finite(value, *, positive=False):
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and math.isfinite(value) and (value > 0 if positive else value >= 0))


def validate_settings(changes):
    if not isinstance(changes, dict) or set(changes) - set(DEFAULTS):
        raise Problem("监测设置包含无法识别的选项。")
    for key, value in changes.items():
        valid = ((key == "enabled" and isinstance(value, bool))
                 or (key == "healthIntervalSeconds" and value == 60 and not isinstance(value, bool))
                 or (key == "speedIntervalHours" and finite(value, positive=True) and 1 <= value <= 24)
                 or (key == "friendDownloadMbps" and (value is None or (finite(value, positive=True) and value <= 100000)))
                 or (key == "feedback" and value in ("none", "stutter", "stable")))
        if not valid:
            raise Problem(f"监测设置 {key} 的值无效。")
    return changes


class Store:
    def __init__(self, root=manager.PROFILE.parent):
        self.root = Path(root)
        self.settings_path = self.root / "network-health-settings.json"
        self.state_path = self.root / "network-health-state.json"

    def read(self, path, default):
        if path.is_symlink():
            raise Problem("监测文件不能是符号链接。")
        try:
            if path.stat().st_size > 1024 * 1024:
                raise Problem("监测文件过大，暂未读取。")
            value = json.loads(path.read_bytes())
        except FileNotFoundError:
            return default
        except (OSError, ValueError):
            raise Problem("监测文件无法读取，原文件已保留。") from None
        if not isinstance(value, dict):
            raise Problem("监测文件格式无效，原文件已保留。")
        return value

    @contextlib.contextmanager
    def lock(self, kind="state", blocking=True):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self.root / ("network-health-" + kind + ".lock")
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a+b") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            except BlockingIOError:
                raise Deferred("已有测速或健康检查正在运行，请稍后重试。") from None
            yield

    def write(self, path, value):
        data = (json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode()
        with tempfile.NamedTemporaryFile(dir=self.root, prefix=".network-health-", delete=False) as output:
            stage = Path(output.name)
            try:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
                os.replace(stage, path)
            finally:
                stage.unlink(missing_ok=True)

    def settings(self):
        return {**DEFAULTS, **validate_settings(self.read(self.settings_path, {}))}

    def state(self):
        state = self.read(self.state_path, {})
        for name in ("history", "healthHistory"):
            if not isinstance(state.get(name, []), list):
                raise Problem("监测历史格式无效，原文件已保留。")
        if not isinstance(state.get("speedStatus", {}), dict):
            raise Problem("测速状态格式无效，原文件已保留。")
        return {"history": [], "healthHistory": [], "health": None, "speedStatus": {}, **state}

    def update(self, change):
        with self.lock():
            state = self.state()
            change(state)
            state["history"] = state["history"][-30:]
            state["healthHistory"] = state["healthHistory"][-60:]
            self.write(self.state_path, state)
        return state

    def configure(self, changes):
        validate_settings(changes)
        with self.lock():
            settings = {**self.settings(), **changes}
            self.write(self.settings_path, settings)
        return status(self)


def recommendation(history, settings, now=None):
    now = time.time() if now is None else now
    recent = []
    for item in history:
        when = epoch(item.get("completedAt")) if isinstance(item, dict) else None
        upload = item.get("uploadMbps") if isinstance(item, dict) else None
        if when is not None and now - 86400 <= when <= now + 60 and finite(upload, positive=True):
            recent.append((when, upload, item.get("provider", "系统测速")))
    # A fallback single-connection sample must not cap a later full speed test.
    full_tests = [item for item in recent if item[2] in
                  ("speedtest-go · Speedtest.net", "Apple networkQuality")]
    excluded_samples = bool(full_tests) and len(full_tests) != len(recent)
    recent = sorted(full_tests or recent, reverse=True)[:3]
    friend = settings.get("friendDownloadMbps")
    reasons = []
    if excluded_samples:
        reasons.append("已有完整测速结果，旧的 Cloudflare 等备用采样不参与本次码率计算。")
    budget = None
    if recent:
        capacity = min(item[1] for item in recent)
        if friend is not None:
            capacity = min(capacity, friend)
        budget = capacity * .60
        bitrate = min(40000, math.floor(budget * 1000 / 500) * 500)
        reasons.append(f"本程序的保守估算：取近 24 小时最近 {len(recent)} 次有效上传结果的最低值，再留出 40% 余量。")
        if any("Cloudflare" in item[2] for item in recent):
            reasons.append("Cloudflare 结果是单连接采样，可能低于宽带上限。")
    else:
        bitrate = 15000
        reasons.append("近 24 小时没有有效上传测速，暂用此前游玩采用的 15000 kbps；这是待验证的起点。")
        if friend is not None:
            budget = friend * .60
            bitrate = min(bitrate, math.floor(budget * 1000 / 500) * 500)
    if friend is not None:
        reasons.append("已把填写的朋友端下载速度作为额外上限。")
    else:
        reasons.append("尚未测得朋友端下载能力。")
    if settings.get("feedback") == "stutter":
        bitrate = math.floor(bitrate * .8 / 500) * 500
        reasons.append("按“有卡顿”反馈再降低 20%。")
    low = bitrate < 10000
    if low:
        reasons.append("预算不足以推荐 1080p60 高码率，建议先降低分辨率或帧率。")
    reasons.append("未测量朋友到 PS5 的完整路径；实际流量大小不用于推断带宽或丢包。")
    return {"bitrateKbps": bitrate if bitrate >= 500 else None, "resolution": "1080p", "fps": 60,
            "provisional": not bool(recent), "confidence": "medium" if recent and friend is not None else "low",
            "reason": " ".join(reasons), "budgetMbps": budget, "lowBudget": low}


def classify_activity(snapshot, traffic):
    sessions = snapshot.get("sessions")
    session_unknown = (not isinstance(sessions, list) or any("进程或连接" in w or "配置不可用" in w
                       for w in snapshot.get("warnings", [])))
    count = None if session_unknown else len(sessions)
    sent, received = traffic.get("sentMbps"), traffic.get("receivedMbps")
    measured = bool(traffic.get("available")) and finite(sent) and finite(received)
    if (count is not None and count > 0) or (measured and sent + received > .1):
        return "active", count
    known = (count is not None and measured and snapshot.get("running") is True
             and snapshot.get("addressValid") is True and snapshot.get("listenersValid") is True
             and traffic.get("running") is True)
    return ("idle" if known else "unknown"), count


def console_probe(host):
    """One local Sony discovery request; this never sends a wake-up packet."""
    try:
        address = ipaddress.IPv4Address(host)
        if not address.is_private:
            return None
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.settimeout(.6)
            client.connect((str(address), 9302))
            client.send(b"SRCH * HTTP/1.1\ndevice-discovery-protocol-version:00030010\n")
            data = client.recv(4096).decode("utf-8", "replace").strip("\0").splitlines()
        fields = {key.strip().lower(): value.strip() for key, _, value in
                  (line.partition(":") for line in data[1:])}
        return fields.get("host-type") == "PS5"
    except (OSError, ValueError):
        return False


def read_health(probe=True):
    try:
        snapshot = relay_status.status()
        traffic = monitor.sample()
        activity, count = classify_activity(snapshot, traffic)
        warnings = list(snapshot.get("warnings", []))
        if traffic.get("warning"):
            warnings.append(traffic["warning"])
        reachable = console_probe(snapshot.get("ps5", "")) if probe else None
        if reachable is False:
            warnings.append("PS5 暂未响应局域网发现，可能已关机、不可发现或网络不可达。")
        matched = (snapshot.get("addressValid") is True and snapshot.get("listenersValid") is True)
        if snapshot.get("addressValid") is None or snapshot.get("listenersValid") is None:
            matched = None
        if activity == "unknown":
            level, summary = "unknown", "暂时无法完整确认转发与流量，自动测速将等待。"
        elif not matched or not snapshot.get("running"):
            level, summary = "warning", "IPv6 地址或游戏端口需要检查。"
        elif activity == "active":
            level, summary = "ok", "转发正常，检测到游玩连接；自动测速将等待空闲。"
        else:
            level, summary = "ok", "转发正常，当前未检测到游玩活动。"
        if reachable is False and level == "ok":
            level, summary = "warning", "IPv6 转发正常，但 PS5 暂未响应局域网发现。"
        return {"checkedAt": stamp(), "level": level, "summary": summary,
                "relayRunning": snapshot.get("running"), "listenerMatchesIPv6": matched,
                "host": snapshot.get("host", ""), "preferredIPv6": snapshot.get("preferredHost", ""),
                "sessionCount": count, "sentMbps": traffic.get("sentMbps") if traffic.get("available") else None,
                "receivedMbps": traffic.get("receivedMbps") if traffic.get("available") else None,
                "activity": activity, "ps5Reachable": reachable, "warnings": warnings}
    except ERRORS as exc:
        return {"checkedAt": stamp(), "level": "unknown", "summary": "健康检查暂不可用，自动测速将等待。",
                "relayRunning": None, "listenerMatchesIPv6": None, "host": "", "preferredIPv6": "",
                "sessionCount": None, "sentMbps": None, "receivedMbps": None,
                "activity": "unknown", "ps5Reachable": None, "warnings": ["暂时无法读取转发健康状态。"]}


def save_health(store, health, history=True):
    def update(state):
        if health.get("ps5Reachable") is None and not history and state.get("health"):
            health["ps5Reachable"] = state["health"].get("ps5Reachable")
        state["health"] = health
        if history:
            state["healthHistory"].append(health)
    store.update(update)


def next_eligible(state, settings, now=None):
    now = time.time() if now is None else now
    speed = state.get("speedStatus", {})
    success = epoch(speed.get("lastSuccessAt"))
    attempted = epoch(speed.get("lastAttemptAt"))
    candidates = [now]
    if success is not None:
        candidates.append(success + settings["speedIntervalHours"] * 3600)
    if attempted is not None:
        candidates.append(attempted + 1800)
    return max(candidates)


def status(store=None):
    store = store or Store()
    settings, state = store.settings(), store.state()
    speed = {"state": "idle", "message": "等待下一次健康检查。", "lastAttemptAt": None,
             "lastSuccessAt": None, **state.get("speedStatus", {})}
    speed["nextEligibleAt"] = stamp(next_eligible(state, settings)) if settings["enabled"] else None
    cached = state.get("health")
    projected = dict(cached) if isinstance(cached, dict) else None
    if projected is not None:
        checked = epoch(projected.get("checkedAt"))
        age = time.time() - checked if checked is not None else None
        stale = age is None or age > 150 or age < -60
        historical = stale or not settings["enabled"]
        projected.update(historical=historical, stale=stale)
        if not settings["enabled"]:
            projected.update(level="paused", activity="unknown",
                             summary="自动监测已暂停；下列数据是上次检查的历史记录。")
        elif stale:
            projected.update(level="unknown", activity="unknown",
                             summary="健康数据已过期或检查时间异常；下列为历史记录，等待新检查。")
    return {"settings": settings, "health": projected,
            "lastResult": state["history"][-1] if state["history"] else None,
            "speedStatus": speed, "recommendation": recommendation(state["history"], settings),
            "history": state["history"]}


def set_speed_state(store, name, message, **fields):
    def update(state):
        state["speedStatus"].update(state=name, message=message, **fields)
    store.update(update)


def cancel_speed(store=None):
    """Request only the currently published run; never signal a PID or future run."""
    store = store or Store()
    def request(state):
        current = state["speedStatus"]
        run_id = current.get("runId")
        if current.get("state") == "running" and isinstance(run_id, str) and run_id:
            current.update(cancelRequestedId=run_id, message="已请求取消当前测速，正在停止采样。")
    store.update(request)
    return status(store)


def check_cancellation(store, run_id):
    if store.state()["speedStatus"].get("cancelRequestedId") == run_id:
        raise Deferred("当前测速已取消；自动重试将至少等待 30 分钟。")


def stop_speed(process):
    if process.poll() is not None:
        return
    process.terminate()  # Python helper stops its own child process group first.
    try:
        process.wait(timeout=4)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=2)


def perform_speed(store, scheduled=False):
    """Double-check idle, then continue observing game activity throughout the test."""
    process = None
    health = read_health(probe=False)
    save_health(store, health, history=False)
    if health["activity"] != "idle":
        raise Deferred("检测到游玩连接或状态未知，测速已延后。")
    if scheduled and not store.settings()["enabled"]:
        raise Deferred("自动监测已关闭，测速已延后。")
    run_id = uuid.uuid4().hex
    set_speed_state(store, "running", "正在空闲时测速；检测到游玩会自动停止。", lastAttemptAt=stamp(),
                    runId=run_id, cancelRequestedId=None)
    try:
        check_cancellation(store, run_id)
        monitor._cancel_requested = False
        monitor._creating_child = True
        try:
            process = subprocess.Popen([sys.executable, "-B", str(Path(monitor.__file__).resolve()), "speed"],
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       text=True, errors="replace", start_new_session=True)
        finally:
            monitor._creating_child = False
        if monitor._cancel_requested:
            raise monitor.Cancelled()
        deadline = time.monotonic() + 130
        while process.poll() is None:
            check_cancellation(store, run_id)
            if time.monotonic() > deadline:
                raise Problem("测速达到总时限，已停止。")
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                health = read_health(probe=False)  # approximately one second of sampled counters
                save_health(store, health, history=False)
                check_cancellation(store, run_id)
                if health["activity"] != "idle":
                    raise Deferred("检测到游玩开始或活动状态未知，已停止测速并等待至少 30 分钟。")
                if scheduled and not store.settings()["enabled"]:
                    raise Deferred("自动监测已关闭，正在进行的自动测速已停止。")
        check_cancellation(store, run_id)
        stdout, stderr = process.communicate()
        if process.returncode:
            raise Problem(stderr.strip() or "测速未完成。")
        try:
            result = json.loads(stdout)
        except ValueError:
            raise Problem("测速返回结果格式无效。") from None
        if not isinstance(result, dict) or not any(finite(result.get(k), positive=True) for k in ("uploadMbps", "downloadMbps")):
            raise Problem("本次测速没有可用的上传或下载结果。")
        result["completedAt"] = stamp()
        return result
    finally:
        monitor._cleaning_child = True
        try:
            if process is not None:
                stop_speed(process)
                if process.stdout:
                    process.stdout.close()
                if process.stderr:
                    process.stderr.close()
        finally:
            monitor._cleaning_child = False
        if monitor._cancel_requested:
            raise monitor.Cancelled()


def speed(store=None, scheduled=False):
    store = store or Store()
    with store.lock("speed", blocking=False):
        try:
            result = perform_speed(store, scheduled=scheduled)
        except monitor.Cancelled:
            set_speed_state(store, "deferred", "测速已取消，自动重试将至少等待 30 分钟。",
                            runId=None, cancelRequestedId=None)
            raise
        except Deferred as exc:
            set_speed_state(store, "deferred", str(exc), runId=None, cancelRequestedId=None)
            raise
        except (Problem, monitor.Problem) + ERRORS as exc:
            message = str(exc) if isinstance(exc, (Problem, monitor.Problem)) else "测速执行失败，请检查网络后重试。"
            set_speed_state(store, "failed", message, runId=None, cancelRequestedId=None)
            raise Problem(message) from None
        def complete(state):
            state["history"].append(result)
            state["speedStatus"].update(state="idle", message="测速完成，已更新码率建议。",
                                       lastSuccessAt=result["completedAt"], runId=None, cancelRequestedId=None)
        store.update(complete)
        return result


LOG_LIMITS = (
    ("connections.log", 10 * 1024 * 1024, 2 * 1024 * 1024),
    ("console-watch.log", 2 * 1024 * 1024, 512 * 1024),
    ("address-watch.log", 2 * 1024 * 1024, 512 * 1024),
)


def _trim_oversized_logs(root):
    """Trim oversized logs in-place so open O_APPEND descriptors stay valid."""
    for name, max_bytes, keep_bytes in LOG_LIMITS:
        path = Path(root) / name
        try:
            if path.is_symlink() or not path.is_file():
                continue
            size = path.stat().st_size
            if size <= max_bytes:
                continue
            with path.open("r+b") as handle:
                handle.seek(max(0, size - keep_bytes))
                tail = handle.read()
                newline = tail.find(b"\n")
                if newline != -1:
                    tail = tail[newline + 1:]
                handle.seek(0)
                handle.write(tail)
                handle.truncate()
        except OSError:
            continue


def tick(store=None, no_speed=False):
    store = store or Store()
    _trim_oversized_logs(store.root)
    try:
        with store.lock("tick", blocking=False):
            settings = store.settings()
            if not settings["enabled"]:
                return status(store)
            health = read_health()
            save_health(store, health)
            state = store.state()
            if no_speed:
                return status(store)
            if state["speedStatus"].get("state") == "running":
                # A lock is authoritative; a crashed former process must not block forever.
                try:
                    with store.lock("speed", blocking=False):
                        set_speed_state(store, "failed", "上次测速进程已退出，等待重试。")
                except Deferred:
                    return status(store)
            if next_eligible(state, settings) > time.time() + .01:
                return status(store)
            if health["activity"] != "idle":
                set_speed_state(store, "deferred", "检测到游玩连接或活动状态未知，等待空闲后再测速。")
                return status(store)
            try:
                speed(store, scheduled=True)
            except Problem:
                pass  # state already contains a readable deferral/failure
            return status(store)
    except Deferred:
        return status(store)


def main():
    signal.signal(signal.SIGTERM, monitor.cancel)
    signal.signal(signal.SIGINT, monitor.cancel)
    try:
        args = sys.argv[1:]
        if args == ["status"]:
            result = status()
        elif args and args[0] == "tick" and set(args[1:]).issubset({"--no-speed", "--quiet"}):
            result = tick(no_speed="--no-speed" in args)
        elif args == ["speed"]:
            result = speed()
        elif args == ["cancel-speed"]:
            result = cancel_speed()
        elif len(args) == 2 and args[0] == "configure":
            result = Store().configure(json.loads(args[1]))
        else:
            raise Problem("用法：status | tick [--no-speed] [--quiet] | speed | cancel-speed | configure JSON")
        if "--quiet" not in args:
            print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except monitor.Cancelled:
        print("操作已取消。", file=sys.stderr)
        return 130
    except (Problem, ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
