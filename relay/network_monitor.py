#!/usr/bin/env python3
"""Read-only PS5 relay counters and an explicitly requested macOS speed test.

nettop counters are bytes; networkQuality's dl/ul_throughput fields are bits/s,
base_rtt is milliseconds, and responsiveness is RPM (installed macOS manuals).
"""
import csv
import datetime
import io
import ipaddress
import json
import math
import os
import re
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import relay_manager as manager

INTERFACE = "en0"


def active_uplink_interface():
    """Return the active macOS uplink interface carrying a valid IPv4 address."""
    candidates = []
    try:
        route = subprocess.run(["/sbin/route", "-n", "get", "default"],
                               capture_output=True, text=True, timeout=3,
                               env={**os.environ, "LC_ALL": "C"})
        if route.returncode == 0:
            for line in route.stdout.splitlines():
                if line.strip().startswith("interface:"):
                    iface = line.split(":", 1)[1].strip()
                    if iface and not iface.startswith(("lo", "utun", "bridge", "awdl", "llw")):
                        candidates.append(iface)
                    break
    except (OSError, subprocess.TimeoutExpired):
        pass
    for fallback in (INTERFACE, "en1", "en0"):
        if fallback not in candidates:
            candidates.append(fallback)
    for iface in candidates:
        try:
            found = subprocess.run(["/usr/sbin/ipconfig", "getifaddr", iface],
                                   capture_output=True, text=True, timeout=3)
            if found.returncode == 0 and found.stdout.strip():
                addr = ipaddress.IPv4Address(found.stdout.strip())
                if not (addr.is_unspecified or addr.is_loopback or addr.is_link_local or addr.is_multicast):
                    return iface
        except (ValueError, OSError, subprocess.TimeoutExpired):
            continue
    return candidates[0] if candidates else INTERFACE
CF_ORIGIN = "https://speed.cloudflare.com"
SPEEDTEST_GO = Path(__file__).resolve().with_name("speedtest-go")
if not SPEEDTEST_GO.is_file():
    SPEEDTEST_GO = Path(__file__).resolve().parent.parent / "bin" / "darwin-arm64" / "speedtest-go"
SOCKET = re.compile(r"^(tcp[46]|udp[46]) (.+)\.(\d+)<->(.+)$")
_creating_child = False
_cleaning_child = False
_cancel_requested = False


class Problem(Exception):
    pass


class Cancelled(BaseException):
    pass


def timestamp():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def cancel(_signal, _frame):
    global _cancel_requested
    if _cancel_requested:
        return
    _cancel_requested = True
    if _creating_child or _cleaning_child:
        return
    raise Cancelled()


def stop(process):
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=2)


def run_command(args, timeout, direct=False):
    """Own a child process group; cancellation and timeout cannot leave it running."""
    global _creating_child, _cleaning_child, _cancel_requested
    process = None
    try:
        # This helper is single-threaded. Defer cancellation only while acquiring
        # the child handle, without passing a blocked signal mask to the child.
        _cancel_requested = False
        _creating_child = True
        try:
            environment = {**os.environ, "LC_ALL": "C"}
            if direct:
                environment = {k: v for k, v in environment.items()
                               if k.lower() not in {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}}
                environment.update(NO_PROXY="*", no_proxy="*")
            process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True, errors="replace",
                                       start_new_session=True, env=environment)
        finally:
            _creating_child = False
        if _cancel_requested:
            raise Cancelled()
        out, err = process.communicate(timeout=timeout)
        return subprocess.CompletedProcess(args, process.returncode, out, err)
    finally:
        # Repeated Stop/Quit signals must not interrupt the bounded cleanup.
        _cleaning_child = True
        try:
            if process is not None:
                stop(process)
                if process.stdout:
                    process.stdout.close()
                if process.stderr:
                    process.stderr.close()
        finally:
            _cleaning_child = False
        if _cancel_requested:
            raise Cancelled()


def parse_counters(raw, host, pid):
    """Exclude process totals, IPv4 LAN sockets, and TCP listening sockets."""
    rows = list(csv.reader(io.StringIO(raw)))
    if not rows or not {"bytes_in", "bytes_out"}.issubset(rows[0]):
        raise Problem("系统流量计数格式无法识别。")
    header = rows[0]
    incoming, outgoing = header.index("bytes_in"), header.index("bytes_out")
    counts = {}
    seen_process = False
    for row in rows[1:]:
        if not row:
            continue
        key = row[0].strip()
        if key == "sing-box." + str(pid):
            seen_process = True
            continue
        match = SOCKET.fullmatch(key)
        if not match or int(match[3]) not in manager.PORTS:
            continue
        try:
            local = ipaddress.IPv6Address(match[2])
        except ValueError:
            continue
        if local != host:
            continue
        if len(row) <= max(incoming, outgoing):
            raise Problem("系统返回了不完整的流量计数。")
        values = row[incoming].strip(), row[outgoing].strip()
        if values == ("", "") and match[1] == "tcp6" and match[4] == "*.*":
            continue  # TCP LISTEN rows have no counters; established flows do.
        if not all(re.fullmatch(r"\d+", v) for v in values):
            raise Problem("系统暂未提供完整的 IPv6 流量计数。")
        canonical = (match[1], str(local), int(match[3]), match[4])
        if canonical in counts:
            raise Problem("系统返回了重复的连接计数，等待下一次采样。")
        counts[canonical] = tuple(map(int, values))
    if not seen_process or not counts:
        raise Problem("暂未读取到转发服务的 IPv6 流量计数。")
    return counts


def delta(before, after, seconds):
    if not math.isfinite(seconds) or seconds <= 0:
        raise Problem("采样时间无效，等待下一次采样。")
    if before.keys() != after.keys():
        raise Problem("连接正在变化，等待下一次完整采样。")
    received, sent = 0, 0
    for key, previous in before.items():
        current = after[key]
        if any(now < old for old, now in zip(previous, current)):
            raise Problem("连接计数已重置，等待下一次采样。")
        received += current[0] - previous[0]
        sent += current[1] - previous[1]
    return sent * 8 / seconds / 1_000_000, received * 8 / seconds / 1_000_000


def sample(config=manager.PROFILE, binary=manager.BINARY):
    result = {"running": False, "available": False, "sentMbps": None,
              "receivedMbps": None, "sampleSeconds": 0.0, "sampledAt": timestamp(),
              "warning": None}
    try:
        original = config.read_bytes()
        profile = json.loads(original)
        manager.acl_rule(profile)
        hosts = {ipaddress.IPv6Address(i["listen"]) for i in manager.public_inbounds(profile)}
        if len(hosts) != 1:
            raise Problem("转发服务的 IPv6 监听地址不一致。")
        host = hosts.pop()
        runtime = manager.Runtime(binary, config)
        pid = runtime.pid()
        result["running"] = pid is not None
        if pid is None:
            result["warning"] = "IPv6 转发未运行。"
            return result

        def snapshot():
            response = run_command(["/usr/bin/nettop", "-n", "-L", "1", "-x", "-p", str(pid),
                                    "-J", "bytes_in,bytes_out"], timeout=3)
            sampled = time.monotonic()
            if response.returncode:
                raise Problem("系统流量读取失败，请稍后重试。")
            return parse_counters(response.stdout, host, pid), sampled

        before, started = snapshot()
        time.sleep(1)
        after, ended = snapshot()
        result["sampleSeconds"] = ended - started
        if not manager.exact_process(pid, binary, config) or config.read_bytes() != original:
            raise Problem("转发服务或配置已变化，等待下一次采样。")
        sent, received = delta(before, after, ended - started)
        result.update(available=True, sentMbps=sent, receivedMbps=received)
    except (OSError, ValueError, KeyError, TypeError, IndexError,
            manager.Problem, Problem, subprocess.SubprocessError) as exc:
        if isinstance(exc, (Problem, manager.Problem)):
            result["warning"] = str(exc)
        elif isinstance(exc, subprocess.TimeoutExpired):
            result["warning"] = "系统流量读取超时，请稍后重试。"
        else:
            result["warning"] = "暂时无法读取 IPv6 转发流量。"
    result["sampledAt"] = timestamp()
    return result


def metric(data, key, divisor=1):
    value = data.get(key)
    # bool is a subclass of int, but not a numeric measurement.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return value / divisor


def apple_error(data):
    domain = str(data.get("error_domain") or "未知错误域")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", domain):
        domain = "未知错误域"
    code = str(data.get("error_code", "未知"))
    if not re.fullmatch(r"-?\d{1,10}", code):
        code = "未知"
    reason = {"-1009": "无法联网", "-1001": "请求超时", "-1003": "无法解析测速服务器",
              "-1004": "无法连接测速服务器", "-1200": "TLS 安全连接失败",
              "-1202": "服务器证书验证失败"}.get(code, "测试未完成")
    return f"Apple 系统测速报告“{reason}”（{domain}，错误 {code}）。"


def speed_result(raw, interface=INTERFACE):
    try:
        data = json.loads(raw)
    except ValueError:
        raise Problem("测速未返回有效结果，请检查网络后重试。") from None
    if not isinstance(data, dict):
        raise Problem("测速结果格式无法识别。")
    if data.get("error_code") not in (None, 0, "0") or data.get("error_domain"):
        raise Problem(apple_error(data))
    returned_interface = data.get("interface_name")
    if returned_interface is not None and returned_interface != interface:
        raise Problem("测速使用了其他网卡，本次结果未采用。")
    result = {"downloadMbps": metric(data, "dl_throughput", 1_000_000),
              "uploadMbps": metric(data, "ul_throughput", 1_000_000),
              "idleLatencyMs": metric(data, "base_rtt"),
              "responsivenessRPM": metric(data, "responsiveness"),
              "interface": interface, "completedAt": timestamp(), "warning": None,
              "provider": "Apple networkQuality", "latencyLabel": "空载延迟"}
    values = [result[k] for k in ("downloadMbps", "uploadMbps", "idleLatencyMs", "responsivenessRPM")]
    if all(v is None for v in values):
        raise Problem("系统测速没有取得可用指标，请稍后重试。")
    if any(v is None for v in values):
        result["warning"] = "部分指标未测得；空缺项不代表零。"
    return result


def apple_speed():
    iface = active_uplink_interface()
    try:
        response = run_command(["/usr/bin/networkQuality", "-c", "-I", iface, "-M", "60"], timeout=75)
    except subprocess.TimeoutExpired:
        raise Problem("测速超时，已停止。请检查网络后重试。") from None
    except OSError:
        raise Problem("无法启动 macOS 系统测速工具。") from None
    if response.returncode:
        try:
            details = json.loads(response.stdout)
        except ValueError:
            details = None
        if isinstance(details, dict) and (details.get("error_code") or details.get("error_domain")):
            raise Problem(apple_error(details))
        raise Problem(f"Apple 系统测速退出异常（退出码 {response.returncode}）。")
    return speed_result(response.stdout, interface=iface)


def curl_error(code, status=None, interface=None):
    iface_label = interface or INTERFACE
    reason = {6: "无法解析 Cloudflare 测速服务器", 7: "无法连接 Cloudflare 测速服务器",
              22: "测速服务器拒绝请求", 28: "请求超时", 35: "TLS 安全连接失败",
              45: f"无法绑定 {iface_label} 网卡", 51: "证书验证失败", 60: "证书验证失败",
              52: "服务器未返回数据", 56: "接收数据中断"}.get(code, "HTTPS 请求未完成")
    http = f"，HTTP {status}" if status else ""
    return f"Cloudflare 直连采样：{reason}（curl {code}{http}）。"


def parse_transfer(response, direction, expected_size):
    """curl reports average bytes/s; a timed-out download can yield a partial sample."""
    try:
        data = json.loads(response.stdout)
    except ValueError:
        raise Problem(curl_error(response.returncode) if response.returncode else
                      "Cloudflare 直连采样没有返回有效统计。") from None
    if not isinstance(data, dict):
        raise Problem("Cloudflare 直连采样的统计格式无法识别。")
    status = data.get("http_code")
    valid_status = isinstance(status, int) and not isinstance(status, bool) and 200 <= status < 300
    size = metric(data, "size_download" if direction == "down" else "size_upload")
    rate = metric(data, "speed_download" if direction == "down" else "speed_upload")
    elapsed = metric(data, "time_total")
    first_byte = metric(data, "time_starttransfer")
    partial = (direction == "down" and response.returncode == 28 and valid_status
               and size is not None and 0 < size < expected_size)
    if response.returncode and not partial:
        raise Problem(curl_error(response.returncode, status))
    if not valid_status:
        raise Problem(f"Cloudflare 直连采样返回 HTTP {status or '未知'}，结果未采用。")
    if (size is None or size <= 0 or size > expected_size or (not partial and size != expected_size)
            or rate is None or rate <= 0 or elapsed is None or elapsed <= 0):
        raise Problem("Cloudflare 直连采样的传输量或速率不完整，结果未采用。")
    return {"bytesPerSecond": rate, "megabitsPerSecond": rate * 8 / 1_000_000,
            "firstByteMs": first_byte * 1000 if first_byte is not None and first_byte > 0 else None,
            "bytes": size, "seconds": elapsed, "partial": partial}


def transfer(direction, size, deadline, folder, max_time=12, interface=None):
    iface = interface or active_uplink_interface()
    remaining = deadline - time.monotonic()
    if remaining < 1:
        raise Problem("Cloudflare 直连采样达到总时限，已停止。")
    limit = min(max_time, remaining)
    args = ["/usr/bin/curl", "-q", "--silent", "--show-error", "--fail", "--noproxy", "*",
            "--interface", iface, "--proto", "=https", "--connect-timeout", "5",
            "--max-time", str(round(limit, 2)), "--output", "/dev/null", "--write-out", "%{json}"]
    if direction == "down":
        args += [CF_ORIGIN + "/__down?bytes=" + str(size)]
    else:
        payload = Path(folder) / "upload.bin"
        with payload.open("wb") as output:
            left = size
            while left:
                chunk = min(left, 64 * 1024)
                output.write(os.urandom(chunk))
                left -= chunk
        args += ["--request", "POST", "--header", "Content-Type: application/octet-stream",
                 "--header", "Expect:", "--data-binary", "@" + str(payload), CF_ORIGIN + "/__up"]
    try:
        response = run_command(args, timeout=limit + 2)
    except subprocess.TimeoutExpired:
        raise Problem("Cloudflare 直连采样超时，已停止。") from None
    except OSError:
        raise Problem("无法启动系统 HTTPS 采样工具 curl。") from None
    return parse_transfer(response, direction, size)


def cloudflare_speed(cause):
    """A bounded single-transfer sample, not a broadband-capacity or game-path test."""
    iface = active_uplink_interface()
    deadline = time.monotonic() + 45
    notices = [cause, f"已通过 {iface} 直连 Cloudflare；结果是单连接传输采样，不代表宽带上限或朋友到 PS5 的速度。"]
    latencies = []
    rates = {"down": None, "up": None}
    with tempfile.TemporaryDirectory(prefix="ps5-speed-") as folder:
        # Small fresh HTTPS requests include DNS/TLS/server work, not just network RTT.
        for index in range(3):
            try:
                probe = transfer("down", 64, deadline, folder, max_time=5, interface=iface)
            except Problem as exc:
                if index == 0:
                    raise Problem(cause + " " + str(exc)) from None
                notices.append(str(exc))
                break
            if probe["firstByteMs"] is not None:
                latencies.append(probe["firstByteMs"])
        for direction, initial, cap in (("down", 1_000_000, 25_000_000), ("up", 256_000, 8_000_000)):
            try:
                measured = transfer(direction, initial, deadline, folder, interface=iface)
                rates[direction] = measured["megabitsPerSecond"]
                if measured["partial"]:
                    notices.append("下载采样达到单次时限，速率按已传输部分计算。")
                    continue
                target = min(cap, max(initial, int(measured["bytesPerSecond"] * 3)))
                if target > initial * 1.5:
                    measured = transfer(direction, target, deadline, folder, interface=iface)
                    rates[direction] = measured["megabitsPerSecond"]
                    if measured["partial"]:
                        notices.append("下载采样达到单次时限，速率按已传输部分计算。")
            except Problem as exc:
                notices.append(str(exc))
                if rates[direction] is not None:
                    notices.append(("下载" if direction == "down" else "上传") + "保留此前较小数据量的采样结果。")
        if rates["down"] is None and rates["up"] is None:
            raise Problem(" ".join(dict.fromkeys(notices)))
    if rates["down"] is None or rates["up"] is None:
        notices.append("部分传输指标未测得；空缺项不代表零。")
    return {"downloadMbps": rates["down"], "uploadMbps": rates["up"],
            "idleLatencyMs": statistics.median(latencies) if latencies else None,
            "responsivenessRPM": None, "interface": iface, "completedAt": timestamp(),
            "provider": "Cloudflare HTTPS 采样", "latencyLabel": "HTTPS 首字节耗时",
            "warning": " ".join(dict.fromkeys(notices))}


def speedtest_go_result(raw, interface=None):
    """v1.8.3 JSON ByteRate is bytes/s; time.Duration is nanoseconds."""
    iface = interface or active_uplink_interface()
    try:
        data = json.loads(raw)
        servers = data["servers"]
        if not isinstance(servers, list) or len(servers) != 1:
            raise ValueError
        server = servers[0]
        if server.get("cc") != "CN":
            raise ValueError
        duration = server["test_duration"]
        if any(metric(duration, key) in (None, 0) for key in ("download", "upload")):
            raise ValueError
        down, up = (metric(server, key, 125000) for key in ("dl_speed", "ul_speed"))
        if down in (None, 0) or up in (None, 0):
            raise ValueError
        node = " · ".join(server.get(key, "") for key in ("name", "sponsor"))
        node = "".join(ch for ch in node if ch.isprintable())[:160]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Problem("国内节点测速结果不完整或节点不匹配，未采用。") from None
    return {"downloadMbps": down, "uploadMbps": up,
            "idleLatencyMs": metric(server, "latency", 1_000_000),
            "jitterMs": metric(server, "jitter", 1_000_000),
            "responsivenessRPM": None, "interface": iface, "completedAt": timestamp(),
            "provider": "speedtest-go · Speedtest.net", "latencyLabel": "测速节点延迟",
            "serverName": node, "serverId": str(server.get("id", ""))[:32],
            "measurementKind": "multi-connection", "warning": None}


def speedtest_go():
    if not SPEEDTEST_GO.is_file():
        raise Problem("国内节点测速组件尚未安装。")
    iface = active_uplink_interface()
    try:
        found = run_command(["/usr/sbin/ipconfig", "getifaddr", iface], timeout=3)
        source = ipaddress.IPv4Address(found.stdout.strip())
        if found.returncode or source.is_unspecified or source.is_loopback or source.is_link_local or source.is_multicast:
            raise ValueError
    except (ValueError, OSError, subprocess.TimeoutExpired):
        raise Problem(f"无法获取 {iface} 当前有效的 IPv4 地址。") from None
    try:
        response = run_command([str(SPEEDTEST_GO), "--json", "--filter-cc", "CN",
                                "--source", str(source), "--thread", "8", "--ping-mode", "http"],
                               timeout=65, direct=True)
    except subprocess.TimeoutExpired:
        raise Problem("国内节点测速超过 65 秒，已停止。") from None
    except OSError:
        raise Problem("无法启动国内节点测速组件。") from None
    if response.returncode:
        raise Problem(f"国内节点测速未完成（退出码 {response.returncode}），可能是节点或线路暂不可用。")
    return speedtest_go_result(response.stdout, interface=iface)


def speed():
    try:
        return speedtest_go()
    except Problem as exc:
        return cloudflare_speed(str(exc))


def main():
    signal.signal(signal.SIGTERM, cancel)
    signal.signal(signal.SIGINT, cancel)
    try:
        if sys.argv[1:] == ["sample"]:
            output = sample()
        elif sys.argv[1:] == ["speed"]:
            output = speed()
        else:
            raise Problem("用法：sample | speed")
        print(json.dumps(output, ensure_ascii=False, allow_nan=False))
    except Cancelled:
        print("操作已取消。", file=sys.stderr)
        return 130
    except Problem as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
