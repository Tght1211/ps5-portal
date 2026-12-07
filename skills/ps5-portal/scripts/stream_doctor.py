#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
IPv6 Remote Stream Doctor (stream_doctor.py)
跨平台（Windows + macOS + Linux）零第三方依赖的 PS5 / 远程游戏串流网络诊断与 60fps UDP 仿真压测工具。

支持子命令:
  1. local       : 本机 IPv6、默认网关毛刺、Wi-Fi 信号/信道拥挤度与推荐信道、串流隐患体检（可选 --scan-lan 查找局域网 PS5 IPv6）
  2. diagnose    : 异地 -> 家里分段排障（时间同步多目标并发 Ping 相关性对比 + 免 Root 高速逐跳 IPv6 Mini-MTR）
  3. server      : 在家里电脑（如 Mac）启动带一次性口令保护的 60fps UDP 串流探针服务端
  4. stream-test : 在异地电脑（如 Windows）连接家里服务端，模拟真实 15~50Mbps 60fps 视频流 + Path MTU + Bufferbloat 压测
  5. pack        : 一键将整个 Skill 打包为 zip，方便直接复制到另一台电脑的 AI Agent skills 目录
"""

from __future__ import annotations

import argparse
import concurrent.futures
import ipaddress
import json
import locale
import math
import os
import platform
import random
import re
import secrets
import shutil
import socket
import statistics
import struct
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

IS_WINDOWS = platform.system().lower() == "windows"
IS_MAC = platform.system().lower() == "darwin"
IS_LINUX = platform.system().lower() == "linux"

# 常见 Sony Interactive Entertainment (PS5/PS4) MAC OUI 前缀（小写，标准两位十六进制冒号分隔）
SONY_MAC_OUIS = {
    "00:04:1f", "00:13:15", "00:15:c1", "00:19:c5", "00:1d:0d", "00:1f:a7",
    "00:24:8d", "00:d9:d1", "00:e4:21", "28:0d:fc", "2c:cc:44", "40:b8:9a",
    "5c:96:56", "70:9e:29", "78:c8:81", "80:69:1a", "90:cdd:3", "a8:e3:ee",
    "bc:60:a7", "c8:63:f1", "d4:4b:5e", "f8:46:1c", "f8:d0:ac", "fc:0f:e6",
    "1c:98:c1", "4c:aa:16", "7c:bb:8a", "ac:89:95", "b4:0a:d8", "e8:9e:b4",
}

# 国内高可用公共 IPv6 Anycast DNS（用于检测本机 IPv6 公网出口基线质量）
PUBLIC_IPV6_TARGETS = [
    ("阿里公共DNS-v6主", "2400:3200::1"),
    ("阿里公共DNS-v6备", "2400:3200:baba::1"),
]

# 5GHz 非 DFS 黄金信道组（80MHz 绑定组）
NON_DFS_5G_GROUPS = {
    "低频段组 (36/40/44/48)": [36, 40, 44, 48],
    "高频段组 (149/153/157/161)": [149, 153, 157, 161],
}
DFS_5G_CHANNELS = set(range(52, 145))

UDP_MAGIC_DATA = b"SDDT"
UDP_PROTO_VER = "SD01"


# ============================================================================
# 基础工具函数（跨平台编码、子进程执行、IPv6 解析、统计计算）
# ============================================================================

def decode_bytes(raw: bytes) -> str:
    if not raw:
        return ""
    for enc in ("utf-8", locale.getpreferredencoding(False) or "gbk", "gbk", "cp936", "latin-1"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", errors="replace")


def run_cmd(cmd: List[str], timeout: float = 10.0) -> Tuple[int, str, str]:
    kwargs: Dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "timeout": timeout,
    }
    if IS_WINDOWS:
        # 避免 Windows 下弹出子控制台窗口
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        kwargs["startupinfo"] = startupinfo
    try:
        proc = subprocess.run(cmd, **kwargs)
        return proc.returncode, decode_bytes(proc.stdout), decode_bytes(proc.stderr)
    except subprocess.TimeoutExpired as e:
        out = decode_bytes(e.stdout) if e.stdout else ""
        err = decode_bytes(e.stderr) if e.stderr else "Command timed out"
        return 124, out, err
    except FileNotFoundError:
        return 127, "", f"Command not found: {cmd[0]}"
    except Exception as e:
        return 1, "", str(e)


def run_powershell_json(ps_script: str, timeout: float = 10.0) -> Any:
    full_cmd = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$ErrorActionPreference = 'SilentlyContinue'; "
        + ps_script
    )
    for exe in ("powershell", "pwsh"):
        code, out, _ = run_cmd(
            [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", full_cmd],
            timeout=timeout,
        )
        if code != 127 and out.strip():
            try:
                return json.loads(out.strip())
            except Exception:
                return None
    return None


def clean_host(addr: str) -> str:
    s = addr.strip()
    if s.startswith("[") and "]" in s:
        s = s[1:s.index("]")]
    return s


def normalize_mac(mac: str) -> str:
    parts = re.split(r"[:-]", mac.strip().lower())
    if len(parts) == 6:
        try:
            return ":".join(f"{int(p, 16):02x}" for p in parts)
        except ValueError:
            pass
    return mac.strip().lower()


def classify_ipv6(addr: str) -> str:
    raw = addr.split("%")[0]
    try:
        ip = ipaddress.IPv6Address(raw)
    except ValueError:
        return "invalid"
    if ip.is_loopback:
        return "loopback"
    if ip.is_link_local:
        return "link_local"
    # 2000::/3 为全球单播公网 IPv6
    first_word = int(ip) >> 112
    if (first_word & 0xE000) == 0x2000:
        return "global_public"
    if ip.is_private:
        return "ula_private"
    return "other"


def calc_rtt_stats(samples: List[Optional[float]]) -> Dict[str, Any]:
    total = len(samples)
    valid = [x for x in samples if x is not None]
    lost = total - len(valid)
    loss_pct = (lost / total * 100.0) if total > 0 else 100.0
    if not valid:
        return {
            "sent": total,
            "received": 0,
            "loss_pct": round(loss_pct, 2),
            "min_ms": None,
            "avg_ms": None,
            "p95_ms": None,
            "max_ms": None,
            "stdev_ms": None,
            "jitter_ms": None,
        }
    sorted_v = sorted(valid)
    p95_idx = min(len(sorted_v) - 1, max(0, math.ceil(len(sorted_v) * 0.95) - 1))
    # 相邻有效包差值均值（RFC 3550 风格瞬时抖动近似）
    diffs = []
    prev = None
    for s in samples:
        if s is not None:
            if prev is not None:
                diffs.append(abs(s - prev))
            prev = s
    jitter = statistics.mean(diffs) if diffs else 0.0
    stdev = statistics.pstdev(valid) if len(valid) > 1 else 0.0
    return {
        "sent": total,
        "received": len(valid),
        "loss_pct": round(loss_pct, 2),
        "min_ms": round(sorted_v[0], 2),
        "avg_ms": round(statistics.mean(valid), 2),
        "p95_ms": round(sorted_v[p95_idx], 2),
        "max_ms": round(sorted_v[-1], 2),
        "stdev_ms": round(stdev, 2),
        "jitter_ms": round(jitter, 2),
    }


# ============================================================================
# 跨平台单包 / 节拍 Ping 引擎
# ============================================================================

PING_TIME_EQ_RE = re.compile(r"(?:time|时间|時間)\s*=\s*([\d.]+)\s*ms", re.IGNORECASE)
PING_TIME_LT_RE = re.compile(r"(?:time|时间|時間)\s*<\s*1\s*ms", re.IGNORECASE)


def ping_once(target: str, ipv6: Optional[bool] = None, timeout_ms: int = 1500) -> Optional[float]:
    host = clean_host(target)
    if ipv6 is None:
        ipv6 = ":" in host

    if IS_WINDOWS:
        flag = "-6" if ipv6 else "-4"
        cmd = ["ping", flag, "-n", "1", "-w", str(timeout_ms), host]
    elif IS_MAC:
        if ipv6:
            # macOS ping6 无 -W 参数，由 subprocess timeout 控制超时
            cmd = ["ping6", "-n", "-c", "1", host]
        else:
            cmd = ["ping", "-n", "-c", "1", "-W", str(timeout_ms), host]
    else:
        flag = "-6" if ipv6 else "-4"
        w_sec = max(1, int(math.ceil(timeout_ms / 1000.0)))
        cmd = ["ping", flag, "-n", "-c", "1", "-W", str(w_sec), host]

    code, out, _ = run_cmd(cmd, timeout=max(1.8, timeout_ms / 1000.0 + 0.8))
    m = PING_TIME_EQ_RE.search(out)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return None
    if PING_TIME_LT_RE.search(out):
        return 0.5
    if code == 0 and "ms" in out.lower():
        # 兜底解析
        m2 = re.search(r"([\d.]+)\s*ms", out)
        if m2:
            try:
                return float(m2.group(1))
            except ValueError:
                pass
    return None


def paced_multi_target_ping(
    targets: Dict[str, str],
    samples: int = 30,
    interval_sec: float = 0.12,
    timeout_ms: int = 1500,
) -> Dict[str, List[Optional[float]]]:
    """
    在同一时间轴上按固定节拍并发对多个目标发送单包 Ping。
    这样可以做时间序列毛刺相关性对比（区分本地 Wi-Fi 毛刺 vs 外网毛刺 vs 远端 PS5 内网毛刺）。
    """
    results: Dict[str, List[Optional[float]]] = {k: [None] * samples for k in targets}
    if not targets or samples <= 0:
        return results

    max_workers = min(64, max(8, len(targets) * 6))
    futures_map: Dict[concurrent.futures.Future, Tuple[str, int]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        start_t = time.perf_counter()
        for idx in range(samples):
            target_t = start_t + idx * interval_sec
            now = time.perf_counter()
            if target_t > now:
                time.sleep(target_t - now)
            for key, addr in targets.items():
                fut = pool.submit(ping_once, addr, None, timeout_ms)
                futures_map[fut] = (key, idx)

        for fut in concurrent.futures.as_completed(futures_map):
            key, idx = futures_map[fut]
            try:
                results[key][idx] = fut.result()
            except Exception:
                results[key][idx] = None
    return results


# ============================================================================
# 本机 IPv6 地址、默认网关与 Wi-Fi 物理层 / 信道扫描（Windows + macOS）
# ============================================================================

def get_local_network_info() -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "os": platform.system(),
        "os_release": platform.release(),
        "hostname": socket.gethostname(),
        "ipv6_addresses": [],
        "default_gateway_v6": None,
        "default_gateway_v4": None,
        "active_connection_type": "unknown",
    }

    if IS_MAC:
        code, out, _ = run_cmd(["ifconfig"])
        cur_iface = None
        if code == 0:
            for line in out.splitlines():
                m_if = re.match(r"^([a-zA-Z0-9_]+):\s+flags=", line)
                if m_if:
                    cur_iface = m_if.group(1)
                    continue
                if cur_iface and "inet6 " in line:
                    m_v6 = re.search(r"inet6\s+([0-9a-fA-F:%]+)\s+prefixlen\s+(\d+)(.*)", line)
                    if m_v6:
                        addr_raw = m_v6.group(1)
                        flags_str = m_v6.group(3).strip()
                        if "deprecated" in flags_str:
                            continue
                        scope = classify_ipv6(addr_raw)
                        if scope in ("global_public", "ula_private", "link_local"):
                            info["ipv6_addresses"].append({
                                "interface": cur_iface,
                                "address": addr_raw.split("%")[0] if scope == "global_public" else addr_raw,
                                "scope": scope,
                                "temporary": "temporary" in flags_str or "secured" in flags_str,
                                "flags": flags_str,
                            })
        # 默认 IPv6 网关
        _, r6_out, _ = run_cmd(["netstat", "-rn", "-f", "inet6"])
        for line in r6_out.splitlines():
            parts = line.split()
            if len(parts) >= 4 and parts[0] == "default" and not parts[3].startswith("utun"):
                gw = parts[1]
                iface = parts[3]
                if gw.startswith("fe80:") and "%" not in gw:
                    gw = f"{gw}%{iface}"
                info["default_gateway_v6"] = gw
                break
        # 默认 IPv4 网关
        _, r4_out, _ = run_cmd(["netstat", "-rn", "-f", "inet"])
        for line in r4_out.splitlines():
            parts = line.split()
            if len(parts) >= 4 and parts[0] == "default" and not parts[3].startswith("utun"):
                info["default_gateway_v4"] = parts[1]
                break

    elif IS_WINDOWS:
        # 使用 PowerShell 获取与语言无关的结构化网络信息
        ps_data = run_powershell_json(
            "$addrs = @(Get-NetIPAddress -AddressFamily IPv6 | Where-Object { $_.AddressState -eq 'Preferred' } | "
            "Select-Object InterfaceAlias,IPAddress,SuffixOrigin,PrefixOrigin); "
            "$gw6 = @(Get-NetRoute -AddressFamily IPv6 -DestinationPrefix '::/0' | Sort-Object RouteMetric | "
            "Select-Object -First 1 NextHop,InterfaceIndex,InterfaceAlias); "
            "$gw4 = @(Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' | Sort-Object RouteMetric | "
            "Select-Object -First 1 NextHop,InterfaceAlias); "
            "$nics = @(Get-NetAdapter | Where-Object { $_.Status -eq 'Up' } | "
            "Select-Object Name,InterfaceDescription,LinkSpeed,NdisPhysicalMedium,MediaType); "
            "@{addrs=$addrs; gw6=$gw6; gw4=$gw4; nics=$nics} | ConvertTo-Json -Depth 4 -Compress"
        )
        if isinstance(ps_data, dict):
            for item in ps_data.get("addrs") or []:
                addr = str(item.get("IPAddress", ""))
                scope = classify_ipv6(addr)
                if scope in ("global_public", "ula_private", "link_local"):
                    suffix_origin = str(item.get("SuffixOrigin", ""))
                    info["ipv6_addresses"].append({
                        "interface": item.get("InterfaceAlias", ""),
                        "address": addr.split("%")[0] if scope == "global_public" else addr,
                        "scope": scope,
                        "temporary": "Random" in suffix_origin or "Temporary" in suffix_origin,
                        "flags": suffix_origin,
                    })
            gw6_list = ps_data.get("gw6") or []
            if gw6_list:
                nh = gw6_list[0].get("NextHop")
                if_idx = gw6_list[0].get("InterfaceIndex")
                if nh and nh != "::":
                    if nh.lower().startswith("fe80:") and "%" not in nh and if_idx:
                        nh = f"{nh}%{if_idx}"
                    info["default_gateway_v6"] = nh
            gw4_list = ps_data.get("gw4") or []
            if gw4_list:
                nh4 = gw4_list[0].get("NextHop")
                if nh4 and nh4 != "0.0.0.0":
                    info["default_gateway_v4"] = nh4
            nics = ps_data.get("nics") or []
            has_eth = any(
                "802.3" in str(n.get("MediaType", "")) or "802.3" in str(n.get("NdisPhysicalMedium", ""))
                or ("wi-fi" not in str(n.get("Name", "")).lower() and "wlan" not in str(n.get("Name", "")).lower()
                    and "wireless" not in str(n.get("InterfaceDescription", "")).lower()
                    and "virtual" not in str(n.get("InterfaceDescription", "")).lower())
                for n in nics
            )
            has_wifi = any(
                "802.11" in str(n.get("NdisPhysicalMedium", "")) or "wi-fi" in str(n.get("Name", "")).lower()
                or "wireless" in str(n.get("InterfaceDescription", "")).lower()
                for n in nics
            )
            if has_eth and not has_wifi:
                info["active_connection_type"] = "ethernet"
            elif has_eth and has_wifi:
                info["active_connection_type"] = "ethernet_and_wifi"
            elif has_wifi:
                info["active_connection_type"] = "wifi"
        else:
            # PowerShell 不可用时退回 ipconfig 文本解析
            _, ip_out, _ = run_cmd(["ipconfig"])
            for m in re.finditer(r"IPv6[^:]*:\s*([0-9a-fA-F:%]+)", ip_out):
                addr = m.group(1)
                scope = classify_ipv6(addr)
                if scope in ("global_public", "ula_private"):
                    info["ipv6_addresses"].append({
                        "interface": "ipconfig",
                        "address": addr.split("%")[0],
                        "scope": scope,
                        "temporary": False,
                        "flags": "",
                    })
    else:
        # Linux 兜底
        _, out, _ = run_cmd(["ip", "-6", "addr", "show"])
        cur_if = "unknown"
        for line in out.splitlines():
            m_if = re.match(r"^\d+:\s+([^:@]+)", line)
            if m_if:
                cur_if = m_if.group(1)
            m_v6 = re.search(r"inet6\s+([0-9a-fA-F:]+)/\d+\s+scope\s+(\w+)(.*)", line)
            if m_v6 and "deprecated" not in m_v6.group(3):
                addr = m_v6.group(1)
                scope = classify_ipv6(addr)
                if scope in ("global_public", "ula_private"):
                    info["ipv6_addresses"].append({
                        "interface": cur_if,
                        "address": addr,
                        "scope": scope,
                        "temporary": "temporary" in m_v6.group(3) or "mngtmpaddr" in m_v6.group(3),
                        "flags": m_v6.group(3).strip(),
                    })

    return info


def recommend_5g_channels(scanned_aps: List[Dict[str, Any]], is_apple: bool = False) -> Dict[str, Any]:
    """
    基于周围 AP 的信道、频宽和信号强度计算信道拥挤度权重，推荐最佳 5GHz 非 DFS 信道（80MHz 组）。
    scanned_aps 每项格式: {"channel": int, "width_mhz": int, "rssi_dbm": int}
    """
    # 为所有常见 5GHz 20MHz 基础信道初始化拥挤度得分（越低越干净）
    all_5g = [36, 40, 44, 48, 52, 56, 60, 64, 100, 104, 108, 112, 116, 120, 124, 128, 132, 136, 140, 144, 149, 153, 157, 161, 165]
    ch_score: Dict[int, float] = {c: 0.0 for c in all_5g}
    ch_ap_count: Dict[int, int] = {c: 0 for c in all_5g}
    ch_24g_count: Dict[int, int] = {c: 0 for c in range(1, 15)}

    def sibling_channels(ch: int, width: int) -> List[int]:
        if ch < 36:
            return [ch]
        blocks_80 = [
            [36, 40, 44, 48],
            [52, 56, 60, 64],
            [100, 104, 108, 112],
            [116, 120, 124, 128],
            [132, 136, 140, 144],
            [149, 153, 157, 161],
        ]
        if width >= 80:
            for blk in blocks_80:
                if ch in blk:
                    return blk
        if width == 40:
            for blk in blocks_80:
                if ch in blk[:2]:
                    return blk[:2]
                if ch in blk[2:]:
                    return blk[2:]
        return [ch]

    for ap in scanned_aps:
        ch = ap.get("channel")
        if not isinstance(ch, int):
            continue
        rssi = ap.get("rssi_dbm", -75)
        width = ap.get("width_mhz", 20)
        # 信号越强干扰越大：-40dBm -> 权重 6.0，-85dBm -> 权重 1.5
        weight = max(0.5, (100.0 + max(-95, min(-30, rssi))) / 10.0)
        if 1 <= ch <= 14:
            ch_24g_count[ch] = ch_24g_count.get(ch, 0) + 1
        elif ch in ch_score:
            ch_ap_count[ch] += 1
            covered = sibling_channels(ch, width)
            for c in covered:
                if c in ch_score:
                    ch_score[c] += weight if c == ch else weight * 0.75

    group_scores = {}
    for g_name, chs in NON_DFS_5G_GROUPS.items():
        total_score = round(sum(ch_score.get(c, 0.0) for c in chs), 2)
        ap_cnt = sum(ch_ap_count.get(c, 0) for c in chs)
        best_primary = min(chs, key=lambda c: (ch_score.get(c, 0.0), 0 if c == 149 and is_apple else 1))
        group_scores[g_name] = {
            "channels": chs,
            "congestion_score": total_score,
            "ap_count": ap_cnt,
            "suggested_primary_channel": 149 if (is_apple and 149 in chs and ch_score.get(149, 0) <= total_score / 2 + 3) else best_primary,
        }

    # 选择推荐组
    low_g = group_scores["低频段组 (36/40/44/48)"]
    high_g = group_scores["高频段组 (149/153/157/161)"]
    if is_apple and high_g["congestion_score"] <= low_g["congestion_score"] + 4.0:
        best_group_name = "高频段组 (149/153/157/161)"
        reason = "149 信道是国行/美版苹果设备 AWDL(隔空投送) 原生工作信道，固定在 149 (80MHz) 可避免周期性切信道卡顿，且当前拥挤度良好"
    elif high_g["congestion_score"] < low_g["congestion_score"]:
        best_group_name = "高频段组 (149/153/157/161)"
        reason = f"高频段非 DFS 信道组当前干扰更低 (拥挤分 {high_g['congestion_score']} vs 低频组 {low_g['congestion_score']})"
    else:
        best_group_name = "低频段组 (36/40/44/48)"
        reason = f"低频段非 DFS 信道组当前最干净 (拥挤分 {low_g['congestion_score']} vs 高频组 {high_g['congestion_score']})"

    return {
        "total_scanned_aps": len(scanned_aps),
        "ap_count_24g": sum(ch_24g_count.values()),
        "ap_count_5g": sum(ch_ap_count.values()),
        "non_dfs_5g_groups": group_scores,
        "recommended_group": best_group_name,
        "recommended_primary_channel": group_scores[best_group_name]["suggested_primary_channel"],
        "recommended_width_mhz": 80,
        "reason": reason,
    }


def analyze_wifi() -> Dict[str, Any]:
    wifi: Dict[str, Any] = {
        "connected": False,
        "interface": None,
        "channel": None,
        "band": None,
        "width_mhz": None,
        "rssi_dbm": None,
        "noise_dbm": None,
        "snr_db": None,
        "signal_pct": None,
        "tx_rate_mbps": None,
        "rx_rate_mbps": None,
        "phy_mode": None,
        "warnings": [],
        "channel_recommendation": None,
    }

    if IS_MAC:
        code, out, _ = run_cmd(["system_profiler", "SPAirPortDataType", "-json"], timeout=12.0)
        scanned_aps: List[Dict[str, Any]] = []
        if code == 0 and out.strip():
            try:
                data = json.loads(out)
                ifaces = data.get("SPAirPortDataType", [{}])[0].get("spairport_airport_interfaces", [])
                for iface in ifaces:
                    if iface.get("_name") == "awdl0":
                        continue
                    cur = iface.get("spairport_current_network_information")
                    if cur and not wifi["connected"]:
                        wifi["connected"] = True
                        wifi["interface"] = iface.get("_name")
                        wifi["phy_mode"] = cur.get("spairport_network_phymode")
                        wifi["tx_rate_mbps"] = cur.get("spairport_network_rate")
                        ch_str = str(cur.get("spairport_network_channel", ""))
                        m_ch = re.match(r"(\d+)\s*\(([^,]+),\s*(\d+)MHz\)", ch_str)
                        if m_ch:
                            wifi["channel"] = int(m_ch.group(1))
                            wifi["band"] = m_ch.group(2).strip()
                            wifi["width_mhz"] = int(m_ch.group(3))
                        sn_str = str(cur.get("spairport_signal_noise", ""))
                        m_sn = re.match(r"(-?\d+)\s*dBm\s*/\s*(-?\d+)\s*dBm", sn_str)
                        if m_sn:
                            wifi["rssi_dbm"] = int(m_sn.group(1))
                            wifi["noise_dbm"] = int(m_sn.group(2))
                            wifi["snr_db"] = wifi["rssi_dbm"] - wifi["noise_dbm"]

                    for other in iface.get("spairport_airport_other_local_wireless_networks", []) or []:
                        och_str = str(other.get("spairport_network_channel", ""))
                        m_och = re.match(r"(\d+)\s*\(([^,]+),\s*(\d+)MHz\)", och_str)
                        osn_str = str(other.get("spairport_signal_noise", ""))
                        m_osn = re.match(r"(-?\d+)\s*dBm", osn_str)
                        if m_och:
                            scanned_aps.append({
                                "channel": int(m_och.group(1)),
                                "width_mhz": int(m_och.group(3)),
                                "rssi_dbm": int(m_osn.group(1)) if m_osn else -80,
                            })
            except Exception as e:
                wifi["warnings"].append(f"解析 SPAirPortDataType 失败: {e}")

        # 检查 macOS awdl0 状态
        _, awdl_out, _ = run_cmd(["ifconfig", "awdl0"])
        awdl_up = "<UP," in awdl_out and "RUNNING" in awdl_out
        if wifi["connected"] and awdl_up and wifi["channel"] not in (149, 44):
            wifi["warnings"].append(
                f"检测到 macOS awdl0 (AirDrop/接力) 处于开启状态，而当前 Wi-Fi 在信道 {wifi['channel']} (非 149)。"
                "若在这台 Mac 上串流出现每隔几秒一次的规律卡顿，建议将路由器 5GHz 信道改为 149，或串流时临时关闭蓝牙/隔空投送。"
            )
        if scanned_aps:
            wifi["channel_recommendation"] = recommend_5g_channels(scanned_aps, is_apple=True)

    elif IS_WINDOWS:
        _, if_out, _ = run_cmd(["netsh", "wlan", "show", "interfaces"])
        # 兼容中英文 Windows 状态判断: State: connected / 状态: 已连接
        if re.search(r"(?:State|状态|狀態)\s*:\s*(?:connected|已连接|已連線)", if_out, re.IGNORECASE):
            wifi["connected"] = True
            m_name = re.search(r"(?:Name|名称|名稱)\s*:\s*(.+)", if_out)
            if m_name:
                wifi["interface"] = m_name.group(1).strip()
            m_radio = re.search(r"(?:Radio type|无线电类型|無線電類型)\s*:\s*(.+)", if_out)
            if m_radio:
                wifi["phy_mode"] = m_radio.group(1).strip()
            m_ch = re.search(r"(?:Channel|信道|頻道)\s*:\s*(\d+)", if_out)
            if m_ch:
                ch_num = int(m_ch.group(1))
                wifi["channel"] = ch_num
                wifi["band"] = "2.4GHz" if ch_num <= 14 else ("5GHz" if ch_num <= 177 else "6GHz")
            m_sig = re.search(r"(?:Signal|信号|訊號)\s*:\s*(\d+)%", if_out)
            if m_sig:
                pct = int(m_sig.group(1))
                wifi["signal_pct"] = pct
                wifi["rssi_dbm"] = int(round(pct / 2.0 - 100))
            m_rx = re.search(r"(?:Receive rate|接收速率)[^:]*:\s*([\d.]+)", if_out)
            if m_rx:
                wifi["rx_rate_mbps"] = float(m_rx.group(1))
            m_tx = re.search(r"(?:Transmit rate|传输速率|傳輸速率)[^:]*:\s*([\d.]+)", if_out)
            if m_tx:
                wifi["tx_rate_mbps"] = float(m_tx.group(1))

        # 扫描周围 BSSID 信道拥挤度
        _, scan_out, scan_err = run_cmd(["netsh", "wlan", "show", "networks", "mode=bssid"])
        if "location" in (scan_out + scan_err).lower() or "位置" in (scan_out + scan_err):
            wifi["warnings"].append(
                "Windows 11 拦截了周边 Wi-Fi 信道扫描（需位置权限）。如需扫描周围信道拥挤度，请在 Windows『设置 -> 隐私和安全性 -> 位置』中开启位置服务。"
            )
        else:
            scanned_aps = []
            cur_sig_pct = 50
            for line in scan_out.splitlines():
                m_s = re.search(r"(?:Signal|信号|訊號)\s*:\s*(\d+)%", line)
                if m_s:
                    cur_sig_pct = int(m_s.group(1))
                m_c = re.search(r"(?:Channel|信道|頻道)\s*:\s*(\d+)", line)
                if m_c:
                    ch_val = int(m_c.group(1))
                    scanned_aps.append({
                        "channel": ch_val,
                        "width_mhz": 80 if ch_val >= 36 else 20,
                        "rssi_dbm": int(round(cur_sig_pct / 2.0 - 100)),
                    })
            if scanned_aps:
                wifi["channel_recommendation"] = recommend_5g_channels(scanned_aps, is_apple=False)

        # 检查 Windows 无线网卡漫游主动性等高级属性（只读）
        if wifi["connected"] and wifi["interface"]:
            adv = run_powershell_json(
                f"Get-NetAdapterAdvancedProperty -Name '{wifi['interface']}' | "
                "Select-Object DisplayName,DisplayValue,RegistryKeyword | ConvertTo-Json -Compress"
            )
            if isinstance(adv, dict):
                adv = [adv]
            if isinstance(adv, list):
                for prop in adv:
                    kw = str(prop.get("RegistryKeyword", "")).lower()
                    dname = str(prop.get("DisplayName", ""))
                    dval = str(prop.get("DisplayValue", ""))
                    if "roam" in kw or "漫游" in dname:
                        if any(x in dval.lower() for x in ("highest", "medium-high", "高", "最高")):
                            wifi["warnings"].append(
                                f"Windows 网卡『{dname}』当前为『{dval}』，可能导致后台频繁扫描漫游引发串流周期性跳帧，建议在设备管理器网卡高级属性中调低（如最低/中低）。"
                            )

    # 通用 Wi-Fi 串流规则检查
    if wifi["connected"]:
        ch = wifi["channel"]
        if ch is not None and 1 <= ch <= 14:
            wifi["warnings"].append(
                f"[高危] 当前连接在 2.4GHz 频段 (信道 {ch})！2.4GHz 干扰极重且抖动巨大，串流必卡，请务必切换到 5GHz Wi-Fi 或插网线。"
            )
        if ch in DFS_5G_CHANNELS:
            wifi["warnings"].append(
                f"当前连接在 5GHz DFS 雷达信道 ({ch})。DFS 信道遇到雷达信号退避时会导致瞬间断流切信道，建议自家路由器固定在 36~48 或 149~161 非 DFS 信道。"
            )
        if wifi["width_mhz"] == 160:
            wifi["warnings"].append(
                "当前 Wi-Fi 频宽为 160MHz，必然跨越 DFS 雷达频段且抗邻频干扰差，串流强烈建议将路由器 5GHz 频宽改为 80MHz。"
            )
        if wifi["rssi_dbm"] is not None and wifi["rssi_dbm"] < -68:
            wifi["warnings"].append(
                f"当前 Wi-Fi 信号偏弱 ({wifi['rssi_dbm']} dBm，理想值应优于 -65 dBm)，穿墙衰减会导致重传和延迟毛刺。"
            )
        if wifi["width_mhz"] == 20 and ch and ch >= 36:
            wifi["warnings"].append(
                "当前 5GHz 频宽仅为 20MHz，无线物理吞吐上限较低，若是自家路由器可调整为 80MHz。"
            )

    return wifi


# ============================================================================
# 局域网 IPv6 邻居扫描（家里电脑快速找回 PS5 的最新公网 IPv6 地址）
# ============================================================================

def probe_tcp_ports(ip: str, ports: List[int], timeout: float = 0.35) -> List[int]:
    open_ports = []
    for p in ports:
        try:
            infos = socket.getaddrinfo(ip, p, socket.AF_INET6, socket.SOCK_STREAM)
            if not infos:
                continue
            af, socktype, proto, _, sa = infos[0]
            s = socket.socket(af, socktype, proto)
            s.settimeout(timeout)
            rc = s.connect_ex(sa)
            s.close()
            # 0=开放，ECONNREFUSED 也说明主机在线，但这里记录开放端口
            if rc == 0:
                open_ports.append(p)
        except Exception:
            pass
    return open_ports


def scan_lan_ipv6_neighbors(net_info: Dict[str, Any]) -> List[Dict[str, Any]]:
    # 先对主活动网卡发 2 个多播唤醒包触发邻居通告
    ifaces = sorted({a["interface"] for a in net_info.get("ipv6_addresses", []) if a.get("interface")})
    for iface in ifaces[:3]:
        if IS_MAC:
            run_cmd(["ping6", "-c", "2", "-i", "0.2", f"ff02::1%{iface}"], timeout=2.0)
        elif IS_WINDOWS:
            run_cmd(["ping", "-6", "-n", "1", "-w", "500", "ff02::1"], timeout=2.0)

    neighbors_by_mac: Dict[str, Dict[str, Any]] = {}

    if IS_MAC:
        _, out, _ = run_cmd(["ndp", "-an"])
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 3 and ":" in parts[0] and parts[1] != "(incomplete)":
                ip_addr = parts[0]
                if ip_addr.startswith("ff02:") or ip_addr == "::1":
                    continue
                mac = normalize_mac(parts[1])
                iface = parts[2]
                entry = neighbors_by_mac.setdefault(mac, {
                    "mac": mac,
                    "interface": iface,
                    "global_ipv6": [],
                    "other_ipv6": [],
                    "is_likely_sony_ps": mac[:8] in SONY_MAC_OUIS,
                    "open_ps_ports": [],
                })
                scope = classify_ipv6(ip_addr)
                if scope == "global_public":
                    clean = ip_addr.split("%")[0]
                    if clean not in entry["global_ipv6"]:
                        entry["global_ipv6"].append(clean)
                else:
                    if ip_addr not in entry["other_ipv6"]:
                        entry["other_ipv6"].append(ip_addr)

    elif IS_WINDOWS:
        nb = run_powershell_json(
            "Get-NetNeighbor -AddressFamily IPv6 | "
            "Where-Object { $_.State -in @('Reachable','Stale','Delay','Probe','Permanent') -and $_.LinkLayerAddress } | "
            "Select-Object IPAddress,LinkLayerAddress,InterfaceAlias | ConvertTo-Json -Compress"
        )
        if isinstance(nb, dict):
            nb = [nb]
        for item in nb or []:
            ip_addr = str(item.get("IPAddress", ""))
            raw_mac = str(item.get("LinkLayerAddress", ""))
            if not ip_addr or ip_addr.startswith("ff") or not raw_mac or raw_mac.startswith("33-33"):
                continue
            mac = normalize_mac(raw_mac)
            entry = neighbors_by_mac.setdefault(mac, {
                "mac": mac,
                "interface": item.get("InterfaceAlias", ""),
                "global_ipv6": [],
                "other_ipv6": [],
                "is_likely_sony_ps": mac[:8] in SONY_MAC_OUIS,
                "open_ps_ports": [],
            })
            scope = classify_ipv6(ip_addr)
            if scope == "global_public":
                clean = ip_addr.split("%")[0]
                if clean not in entry["global_ipv6"]:
                    entry["global_ipv6"].append(clean)
            else:
                if ip_addr not in entry["other_ipv6"]:
                    entry["other_ipv6"].append(ip_addr)

    # 对拥有 IPv6 的邻居合并 IPv4 ARP 表（方便识别仅开启 IPv4 响应或核对路由器后台设备）并探测 PS5 端口 & 内网延迟
    if IS_MAC:
        _, arp_out, _ = run_cmd(["arp", "-an"])
        for line in arp_out.splitlines():
            m_arp = re.search(r"\(([\d.]+)\)\s+at\s+([0-9a-fA-F:]+)\s+on\s+(\w+)", line)
            if m_arp and m_arp.group(2) != "(incomplete)":
                ip4, raw_m, ifc = m_arp.group(1), m_arp.group(2), m_arp.group(3)
                mac = normalize_mac(raw_m)
                if mac in ("ff:ff:ff:ff:ff:ff", "00:00:00:00:00:00"):
                    continue
                entry = neighbors_by_mac.setdefault(mac, {
                    "mac": mac,
                    "interface": ifc,
                    "ipv4": [],
                    "global_ipv6": [],
                    "other_ipv6": [],
                    "is_likely_sony_ps": mac[:8] in SONY_MAC_OUIS,
                    "open_ps_ports": [],
                    "lan_ping_stats": None,
                })
                entry.setdefault("ipv4", [])
                if ip4 not in entry["ipv4"]:
                    entry["ipv4"].append(ip4)

    for entry in neighbors_by_mac.values():
        entry.setdefault("ipv4", [])
        entry.setdefault("lan_ping_stats", None)
        for gip in entry["global_ipv6"][:2]:
            ports = probe_tcp_ports(gip, [9295], timeout=0.25)
            if ports:
                entry["open_ps_ports"] = ports
                entry["is_likely_sony_ps"] = True
        # 若疑似 Sony PS5，自动顺手测 15 个局域网包看 PS5 内网 Wi-Fi/有线抖动
        if entry["is_likely_sony_ps"]:
            probe_ip = (entry["global_ipv6"] or entry["ipv4"] or entry["other_ipv6"] or [None])[0]
            if probe_ip:
                s_map = paced_multi_target_ping({"ps": probe_ip}, samples=15, interval_sec=0.08, timeout_ms=800)
                entry["lan_ping_stats"] = calc_rtt_stats(s_map["ps"])

    result = sorted(
        neighbors_by_mac.values(),
        key=lambda x: (0 if x["is_likely_sony_ps"] else 1, 0 if x["global_ipv6"] else 1, x["mac"]),
    )
    return result


def check_macos_uplink_quality(max_sec: int = 10) -> Optional[Dict[str, Any]]:
    """在家里 Mac 上调用原生 networkQuality 实测真实宽带上行带宽与满载 Bufferbloat 延迟膨胀。"""
    if not IS_MAC or not shutil.which("networkQuality"):
        return None
    code, out, _ = run_cmd(["networkQuality", "-c", "-M", str(max_sec)], timeout=max_sec + 8.0)
    if code != 0 or not out.strip():
        return None
    try:
        d = json.loads(out)
        ul_bps = float(d.get("ul_throughput", 0.0))
        dl_bps = float(d.get("dl_throughput", 0.0))
        base_rtt = float(d.get("base_rtt", 0.0)) if d.get("base_rtt") is not None else None
        rpm = float(d.get("responsiveness", 0.0)) if d.get("responsiveness") else None
        loaded_rtt = round(60000.0 / rpm, 2) if (rpm and rpm > 0) else None
        bloat_delta = round(max(0.0, loaded_rtt - base_rtt), 2) if (loaded_rtt is not None and base_rtt is not None) else None
        ul_mbps = round(ul_bps / 1_000_000.0, 2)
        dl_mbps = round(dl_bps / 1_000_000.0, 2)
        # 推荐安全串流码率：实测上行的 65%，且最高不超过 25Mbps (1080p60 HDR HEVC 足够)
        rec_stream_mbps = max(6, min(25, int(ul_mbps * 0.65)))
        return {
            "upload_mbps": ul_mbps,
            "download_mbps": dl_mbps,
            "base_rtt_ms": round(base_rtt, 2) if base_rtt is not None else None,
            "responsiveness_rpm": round(rpm, 1) if rpm is not None else None,
            "loaded_rtt_est_ms": loaded_rtt,
            "bufferbloat_delta_ms": bloat_delta,
            "recommended_max_stream_mbps": rec_stream_mbps,
            "interface": d.get("interface_name"),
        }
    except Exception:
        return None


# ============================================================================
# 免 Root 跨平台高速 IPv6 Mini-MTR（路径追踪 + 全跳并发丢包/抖动画像）
# ============================================================================

def trace_ipv6_hops(target: str, max_hops: int = 22) -> List[Dict[str, Any]]:
    host = clean_host(target)
    hops: List[Dict[str, Any]] = []

    if IS_WINDOWS:
        cmd = ["tracert", "-d", "-6", "-h", str(max_hops), "-w", "1000", host]
        _, out, _ = run_cmd(cmd, timeout=35.0)
        for line in out.splitlines():
            m = re.match(r"^\s*(\d+)\s+(.+)$", line)
            if not m:
                continue
            hop_num = int(m.group(1))
            rest = m.group(2).strip()
            hop_ip = None
            for tok in reversed(rest.split()):
                cand = tok.strip("[]")
                if ":" in cand:
                    try:
                        ipaddress.IPv6Address(cand.split("%")[0])
                        hop_ip = cand
                        break
                    except ValueError:
                        continue
            hops.append({"hop": hop_num, "ip": hop_ip})
            if hop_ip and hop_ip.split("%")[0].lower() == host.split("%")[0].lower():
                break
    else:
        tracer = "traceroute6" if shutil.which("traceroute6") else "traceroute"
        cmd = [tracer, "-n", "-m", str(max_hops), "-q", "1", "-w", "1", host]
        if tracer == "traceroute":
            cmd.insert(1, "-6")
        _, out, _ = run_cmd(cmd, timeout=28.0)
        for line in out.splitlines():
            m = re.match(r"^\s*(\d+)\s+(.+)$", line)
            if not m:
                continue
            hop_num = int(m.group(1))
            rest = m.group(2).strip()
            hop_ip = None
            for tok in rest.split():
                cand = tok.strip("[]()")
                if ":" in cand:
                    try:
                        ipaddress.IPv6Address(cand.split("%")[0])
                        hop_ip = cand
                        break
                    except ValueError:
                        continue
            hops.append({"hop": hop_num, "ip": hop_ip})
            if hop_ip and hop_ip.split("%")[0].lower() == host.split("%")[0].lower():
                break

    return hops


def run_mini_mtr_v6(target: str, samples: int = 20) -> Dict[str, Any]:
    raw_hops = trace_ipv6_hops(target)
    host = clean_host(target)
    if not raw_hops or (raw_hops[-1].get("ip") or "").split("%")[0].lower() != host.split("%")[0].lower():
        raw_hops.append({"hop": len(raw_hops) + 1, "ip": host, "synthetic_final": True})

    # 收集去重可测跳点并发抽样
    ping_targets: Dict[str, str] = {}
    for h in raw_hops:
        ip = h.get("ip")
        if ip:
            ping_targets[f"hop_{h['hop']}"] = ip

    series = paced_multi_target_ping(ping_targets, samples=samples, interval_sec=0.12, timeout_ms=1300)
    final_key = f"hop_{raw_hops[-1]['hop']}"
    final_stats = calc_rtt_stats(series.get(final_key, []))
    final_loss = final_stats["loss_pct"]

    enriched_hops = []
    bottleneck_hop = None
    prev_avg = 0.0

    for idx, h in enumerate(raw_hops):
        key = f"hop_{h['hop']}"
        ip = h.get("ip")
        if not ip:
            enriched_hops.append({
                "hop": h["hop"],
                "ip": "*",
                "note": "不回ICMP/隐藏跳",
                "stats": None,
            })
            continue

        st = calc_rtt_stats(series.get(key, []))
        note = ""
        # 假丢包判定：中间跳丢包明显高于终点跳（终点丢包 <= 2%）
        if idx < len(raw_hops) - 1 and st["loss_pct"] >= 10.0 and final_loss <= 2.0:
            note = "运营商节点ICMP限速(假丢包，可忽略)"
        else:
            # 查找真实恶化起点
            jump = (st["avg_ms"] - prev_avg) if (st["avg_ms"] is not None and prev_avg is not None) else 0.0
            is_real_loss = st["loss_pct"] >= 3.0 and final_loss >= 3.0
            is_big_spike = (st["p95_ms"] is not None and st["avg_ms"] is not None and (st["p95_ms"] - st["avg_ms"] >= 25.0))
            if bottleneck_hop is None and (is_real_loss or is_big_spike or jump >= 45.0):
                bottleneck_hop = {
                    "hop": h["hop"],
                    "ip": ip,
                    "reason": (
                        f"从第 {h['hop']} 跳 ({ip}) 开始出现真实异常: "
                        f"丢包 {st['loss_pct']}%, 平均 {st['avg_ms']}ms, P95 {st['p95_ms']}ms, 最大毛刺 {st['max_ms']}ms"
                    ),
                }
                note = "<<< 疑似抖动/拥塞起始跳"

        if st["avg_ms"] is not None:
            prev_avg = st["avg_ms"]

        enriched_hops.append({
            "hop": h["hop"],
            "ip": ip,
            "note": note,
            "stats": st,
        })

    return {
        "target": host,
        "total_hops": len(enriched_hops),
        "final_hop_stats": final_stats,
        "suspected_bottleneck": bottleneck_hop,
        "hops": enriched_hops,
    }


# ============================================================================
# 双端 60fps UDP 串流仿真器（Server & Client）
# ============================================================================

def resolve_udp6_sockaddr(host: str, port: int) -> Tuple[Any, ...]:
    cleaned = clean_host(host)
    infos = socket.getaddrinfo(cleaned, port, socket.AF_INET6, socket.SOCK_DGRAM)
    if not infos:
        raise RuntimeError(f"无法解析 IPv6 地址: {host}")
    return infos[0][4]


def cmd_server(args: argparse.Namespace) -> int:
    token = args.token or secrets.token_hex(3)
    port = args.port
    duration = args.duration

    net_info = get_local_network_info()
    pub_v6 = [a["address"] for a in net_info["ipv6_addresses"] if a["scope"] == "global_public"]

    sock = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 * 1024 * 1024)
    except Exception:
        pass
    sock.bind(("::", port))
    sock.settimeout(0.5)

    print("=" * 72)
    print("  IPv6 Remote Stream Doctor - 60fps 串流仿真探针服务端已启动")
    print("=" * 72)
    print(f"监听端口 : UDP [::]:{port}")
    print(f"安全口令 : {token}")
    print(f"自动关闭 : {duration} 秒后自动退出（防止后台残留）")
    if pub_v6:
        print("\n检测到本机公网 IPv6 地址:")
        for ip in pub_v6:
            print(f"  - {ip}")
        sample_ip = pub_v6[0]
        print("\n请在【异地电脑】运行以下命令（或直接把下面这行发给异地的 AI Agent）:")
        print(f"  python stream_doctor.py stream-test --target {sample_ip} --port {port} --token {token} --mbps 20")
    else:
        print("\n[警告] 未检测到本机 2xxx:/3xxx: 全球单播公网 IPv6 地址，请检查光猫/路由器 IPv6 配置！")
    print("=" * 72, flush=True)

    deadline = time.time() + duration
    while time.time() < deadline:
        try:
            data, client_addr = sock.recvfrom(4096)
        except socket.timeout:
            continue
        except KeyboardInterrupt:
            break

        # 处理 JSON 控制信令
        if data.startswith(b"{"):
            try:
                msg = json.loads(data.decode("utf-8"))
            except Exception:
                continue
            if msg.get("ver") != UDP_PROTO_VER or msg.get("token") != token:
                resp = json.dumps({"ver": UDP_PROTO_VER, "type": "error", "error": "invalid_token"}).encode("utf-8")
                sock.sendto(resp, client_addr)
                continue

            mtype = msg.get("type")
            if mtype == "ping":
                resp = json.dumps({
                    "ver": UDP_PROTO_VER,
                    "type": "pong",
                    "seq": msg.get("seq"),
                    "client_ts": msg.get("client_ts"),
                    "echo_len": len(data),
                }).encode("utf-8")
                # 如请求了指定回包大小（用于双向 Path MTU 测试），填充 padding
                pad_size = min(1450, int(msg.get("reply_size", 0)))
                if pad_size > len(resp):
                    resp = resp[:-1] + b',"p":"' + (b"x" * max(0, pad_size - len(resp) - 7)) + b'"}'
                sock.sendto(resp, client_addr)

            elif mtype == "start_stream":
                mbps = max(1.0, min(80.0, float(msg.get("mbps", 20.0))))
                fps = max(30, min(120, int(msg.get("fps", 60))))
                seconds = max(3, min(30, int(msg.get("seconds", 10))))
                pkt_size = max(500, min(1420, int(msg.get("pkt_size", 1200))))
                session_id = int(msg.get("session_id", random.randint(1, 1_000_000)))

                ack = json.dumps({
                    "ver": UDP_PROTO_VER,
                    "type": "stream_started",
                    "session_id": session_id,
                    "mbps": mbps,
                    "fps": fps,
                    "seconds": seconds,
                    "pkt_size": pkt_size,
                }).encode("utf-8")
                sock.sendto(ack, client_addr)
                print(f"[会话 {session_id}] 开始向 {client_addr[0]} 推送 {mbps} Mbps @ {fps}fps 仿真视频流 ({seconds}s)...", flush=True)

                _serve_udp_video_stream(sock, client_addr, session_id, mbps, fps, seconds, pkt_size, token)
                print(f"[会话 {session_id}] 推送完成。", flush=True)
                # 每次测试后顺延一点超时时间，方便连续测不同码率
                deadline = max(deadline, time.time() + 180)

    sock.close()
    print("服务端已正常退出。")
    return 0


def _serve_udp_video_stream(
    sock: socket.socket,
    client_addr: Tuple[Any, ...],
    session_id: int,
    mbps: float,
    fps: int,
    seconds: int,
    pkt_size: int,
    token: str,
) -> None:
    """
    按 60fps 帧周期向异地客户端平滑推送仿真视频流，同时非阻塞响应客户端发来的 Loaded RTT 探测包。
    包头格式 (24 bytes): !4sIIIQ -> magic(4s), session_id(I), seq(I), frame_id(I), send_ts_us(Q)
    """
    header_size = 24
    payload_fill = b"\x5a" * max(0, pkt_size - header_size)
    total_frames = int(fps * seconds)
    bytes_per_sec = mbps * 1_000_000 / 8.0
    frame_interval = 1.0 / fps

    seq = 0
    bytes_credit = 0.0
    bytes_per_frame = bytes_per_sec / fps
    sock.setblocking(False)

    t0 = time.perf_counter()
    try:
        for frame_id in range(total_frames):
            frame_start = t0 + frame_id * frame_interval
            bytes_credit += bytes_per_frame
            pkts_this_frame = max(1, int(bytes_credit // pkt_size))
            bytes_credit -= pkts_this_frame * pkt_size

            # 将一帧内的包拆成 4 个子批次在帧周期的前 70% 时间内均匀发出，模拟硬件编码器真实发包并避免瞬间撑爆本地 socket 队列
            sub_batches = min(4, pkts_this_frame)
            per_batch = math.ceil(pkts_this_frame / sub_batches)
            sent_in_frame = 0

            for b_idx in range(sub_batches):
                target_t = frame_start + (frame_interval * 0.70) * (b_idx / sub_batches)
                while True:
                    # 顺便响应客户端的控制探测包（Loaded RTT）
                    try:
                        cdata, caddr = sock.recvfrom(2048)
                        if cdata.startswith(b"{"):
                            cmsg = json.loads(cdata.decode("utf-8"))
                            if cmsg.get("token") == token and cmsg.get("type") == "ping":
                                pong = json.dumps({
                                    "ver": UDP_PROTO_VER,
                                    "type": "pong",
                                    "seq": cmsg.get("seq"),
                                    "client_ts": cmsg.get("client_ts"),
                                }).encode("utf-8")
                                sock.sendto(pong, caddr)
                    except (BlockingIOError, socket.error, ValueError):
                        pass

                    now = time.perf_counter()
                    if now >= target_t:
                        break
                    if target_t - now > 0.0015:
                        time.sleep(0.0008)

                batch_cnt = min(per_batch, pkts_this_frame - sent_in_frame)
                for _ in range(batch_cnt):
                    ts_us = int((time.perf_counter() - t0) * 1_000_000)
                    pkt = struct.pack("!4sIIIQ", UDP_MAGIC_DATA, session_id, seq, frame_id, ts_us) + payload_fill
                    try:
                        sock.sendto(pkt, client_addr)
                    except (BlockingIOError, socket.error):
                        pass
                    seq += 1
                    sent_in_frame += 1

            # 等待下一帧
            next_frame_t = t0 + (frame_id + 1) * frame_interval
            while True:
                try:
                    cdata, caddr = sock.recvfrom(2048)
                    if cdata.startswith(b"{"):
                        cmsg = json.loads(cdata.decode("utf-8"))
                        if cmsg.get("token") == token and cmsg.get("type") == "ping":
                            pong = json.dumps({
                                "ver": UDP_PROTO_VER,
                                "type": "pong",
                                "seq": cmsg.get("seq"),
                                "client_ts": cmsg.get("client_ts"),
                            }).encode("utf-8")
                            sock.sendto(pong, caddr)
                except (BlockingIOError, socket.error, ValueError):
                    pass
                now = time.perf_counter()
                if now >= next_frame_t:
                    break
                if next_frame_t - now > 0.002:
                    time.sleep(0.001)

        # 发送流结束信令（连发 3 次防丢）
        fin = json.dumps({
            "ver": UDP_PROTO_VER,
            "type": "stream_fin",
            "session_id": session_id,
            "total_packets_sent": seq,
            "total_frames_sent": total_frames,
        }).encode("utf-8")
        for _ in range(3):
            try:
                sock.sendto(fin, client_addr)
            except Exception:
                pass
            time.sleep(0.02)
    finally:
        sock.settimeout(0.5)


def run_udp_stream_test(
    target: str,
    port: int,
    token: str,
    mbps: float,
    fps: int,
    seconds: int,
    pkt_size: int = 1200,
) -> Dict[str, Any]:
    server_sa = resolve_udp6_sockaddr(target, port)
    sock = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
    except Exception:
        pass
    sock.settimeout(1.5)

    # 1. 握手 + Path MTU 大包探测 + 空载 Idle RTT 采样
    mtu_results = {}
    for test_sz in (1200, 1380, 1420):
        ok = False
        for _ in range(2):
            req = json.dumps({
                "ver": UDP_PROTO_VER,
                "token": token,
                "type": "ping",
                "seq": test_sz,
                "client_ts": time.perf_counter(),
                "reply_size": test_sz,
            }).encode("utf-8")
            if test_sz > len(req):
                req = req[:-1] + b',"p":"' + (b"y" * max(0, test_sz - len(req) - 7)) + b'"}'
            sock.sendto(req, server_sa)
            try:
                resp_raw, _ = sock.recvfrom(4096)
                resp = json.loads(resp_raw.decode("utf-8"))
                if resp.get("type") == "error":
                    sock.close()
                    raise RuntimeError(f"服务端拒绝连接: {resp.get('error')}（请检查 --token 口令是否正确）")
                if resp.get("type") == "pong" and resp.get("seq") == test_sz:
                    ok = True
                    break
            except socket.timeout:
                continue
        mtu_results[f"udp_payload_{test_sz}B"] = ok

    if not mtu_results.get("udp_payload_1200B"):
        sock.close()
        raise RuntimeError(
            f"无法连上家里探针服务端 [{clean_host(target)}]:{port}！请确认：\n"
            "1) 家里电脑已启动 `stream_doctor.py server` 且未超时退出；\n"
            "2) 家里路由器/系统防火墙未拦截该 UDP 端口；\n"
            "3) 本机与家里均有正常的 IPv6 连接。"
        )

    idle_rtts: List[Optional[float]] = []
    for i in range(20):
        t_send = time.perf_counter()
        req = json.dumps({
            "ver": UDP_PROTO_VER,
            "token": token,
            "type": "ping",
            "seq": i,
            "client_ts": t_send,
        }).encode("utf-8")
        sock.sendto(req, server_sa)
        try:
            raw, _ = sock.recvfrom(2048)
            msg = json.loads(raw.decode("utf-8"))
            if msg.get("type") == "pong" and msg.get("seq") == i:
                idle_rtts.append((time.perf_counter() - t_send) * 1000.0)
            else:
                idle_rtts.append(None)
        except socket.timeout:
            idle_rtts.append(None)
        time.sleep(0.05)

    # 2. 请求开启 60fps 下行视频仿真流（家里 -> 异地）
    session_id = random.randint(10000, 999999)
    start_req = json.dumps({
        "ver": UDP_PROTO_VER,
        "token": token,
        "type": "start_stream",
        "session_id": session_id,
        "mbps": mbps,
        "fps": fps,
        "seconds": seconds,
        "pkt_size": pkt_size,
    }).encode("utf-8")
    sock.sendto(start_req, server_sa)

    sock.settimeout(0.05)
    t_stream_begin = time.perf_counter()
    hard_deadline = t_stream_begin + seconds + 4.0
    next_loaded_ping_t = t_stream_begin + 0.1
    loaded_ping_seq = 10000
    pending_pings: Dict[int, float] = {}
    loaded_rtts: List[Optional[float]] = []

    recv_bytes = 0
    recv_pkts = 0
    max_seq_seen = -1
    out_of_order = 0
    received_seqs = set()
    one_way_transit_us: List[int] = []
    frame_first_arrival: Dict[int, float] = {}
    server_reported_sent: Optional[int] = None
    first_pkt_t: Optional[float] = None
    last_pkt_t: Optional[float] = None

    while time.perf_counter() < hard_deadline:
        now = time.perf_counter()
        if now >= next_loaded_ping_t and (now - t_stream_begin) <= seconds:
            pending_pings[loaded_ping_seq] = now
            preq = json.dumps({
                "ver": UDP_PROTO_VER,
                "token": token,
                "type": "ping",
                "seq": loaded_ping_seq,
                "client_ts": now,
            }).encode("utf-8")
            try:
                sock.sendto(preq, server_sa)
            except Exception:
                pass
            loaded_ping_seq += 1
            next_loaded_ping_t = now + 0.10

        try:
            pkt, _ = sock.recvfrom(2048)
        except socket.timeout:
            continue

        arr_t = time.perf_counter()
        if len(pkt) >= 24 and pkt[:4] == UDP_MAGIC_DATA:
            _, sid, seq, frame_id, send_ts_us = struct.unpack("!4sIIIQ", pkt[:24])
            if sid != session_id:
                continue
            if first_pkt_t is None:
                first_pkt_t = arr_t
            last_pkt_t = arr_t
            recv_pkts += 1
            recv_bytes += len(pkt)
            if seq < max_seq_seen:
                out_of_order += 1
            else:
                max_seq_seen = seq
            received_seqs.add(seq)
            local_us = int((arr_t - t_stream_begin) * 1_000_000)
            one_way_transit_us.append(local_us - send_ts_us)
            if frame_id not in frame_first_arrival:
                frame_first_arrival[frame_id] = arr_t

        elif pkt.startswith(b"{"):
            try:
                cmsg = json.loads(pkt.decode("utf-8"))
            except Exception:
                continue
            ctype = cmsg.get("type")
            if ctype == "pong":
                pseq = cmsg.get("seq")
                if pseq in pending_pings:
                    loaded_rtts.append((arr_t - pending_pings.pop(pseq)) * 1000.0)
            elif ctype == "stream_fin" and cmsg.get("session_id") == session_id:
                server_reported_sent = int(cmsg.get("total_packets_sent", 0))
                break

    for _ in pending_pings:
        loaded_rtts.append(None)
    sock.close()

    total_sent = server_reported_sent if server_reported_sent else (max_seq_seen + 1 if max_seq_seen >= 0 else 0)
    lost_pkts = max(0, total_sent - len(received_seqs))
    loss_pct = (lost_pkts / total_sent * 100.0) if total_sent > 0 else 100.0

    # 计算最大连续丢包簇（Burst Loss：连续丢 >=5 个包必触发视频关键帧撕裂/花屏）
    max_burst_loss = 0
    cur_burst = 0
    burst_events = 0
    for s in range(total_sent):
        if s not in received_seqs:
            cur_burst += 1
            if cur_burst > max_burst_loss:
                max_burst_loss = cur_burst
        else:
            if cur_burst >= 3:
                burst_events += 1
            cur_burst = 0
    if cur_burst >= 3:
        burst_events += 1

    # 计算 RFC 3550 包级抖动 & 帧到达间隔抖动
    pkt_jitter_ms = 0.0
    if len(one_way_transit_us) > 2:
        diffs_ms = [abs(one_way_transit_us[i] - one_way_transit_us[i - 1]) / 1000.0 for i in range(1, len(one_way_transit_us))]
        pkt_jitter_ms = round(statistics.mean(diffs_ms), 2)

    expected_frame_ms = 1000.0 / fps
    frame_ids = sorted(frame_first_arrival.keys())
    frame_jitters = []
    for i in range(1, len(frame_ids)):
        if frame_ids[i] == frame_ids[i - 1] + 1:
            dt_ms = (frame_first_arrival[frame_ids[i]] - frame_first_arrival[frame_ids[i - 1]]) * 1000.0
            frame_jitters.append(abs(dt_ms - expected_frame_ms))
    frame_jitter_avg = round(statistics.mean(frame_jitters), 2) if frame_jitters else None
    frame_jitter_p95 = round(sorted(frame_jitters)[min(len(frame_jitters) - 1, int(len(frame_jitters) * 0.95))], 2) if frame_jitters else None
    frame_jitter_max = round(max(frame_jitters), 2) if frame_jitters else None

    elapsed = (last_pkt_t - first_pkt_t) if (first_pkt_t and last_pkt_t and last_pkt_t > first_pkt_t) else seconds
    goodput_mbps = round((recv_bytes * 8.0) / elapsed / 1_000_000.0, 2) if elapsed > 0 else 0.0

    idle_stats = calc_rtt_stats(idle_rtts)
    loaded_stats = calc_rtt_stats(loaded_rtts)
    bloat_ms = None
    if idle_stats["avg_ms"] is not None and loaded_stats["avg_ms"] is not None:
        bloat_ms = round(max(0.0, loaded_stats["avg_ms"] - idle_stats["avg_ms"]), 2)

    # 综合串流体验评级与处方
    grade, advice = _grade_stream_result(mbps, goodput_mbps, loss_pct, max_burst_loss, frame_jitter_p95, bloat_ms, mtu_results)

    return {
        "target": clean_host(target),
        "port": port,
        "requested_mbps": mbps,
        "achieved_goodput_mbps": goodput_mbps,
        "fps": fps,
        "duration_sec": round(elapsed, 2),
        "path_mtu_check": mtu_results,
        "packets": {
            "sent": total_sent,
            "received": len(received_seqs),
            "lost": lost_pkts,
            "loss_pct": round(loss_pct, 2),
            "max_consecutive_lost_pkts": max_burst_loss,
            "burst_loss_events_ge3": burst_events,
            "out_of_order_pkts": out_of_order,
            "packet_jitter_avg_ms": pkt_jitter_ms,
        },
        "frame_pacing": {
            "frames_observed": len(frame_ids),
            "frame_jitter_avg_ms": frame_jitter_avg,
            "frame_jitter_p95_ms": frame_jitter_p95,
            "frame_jitter_max_ms": frame_jitter_max,
        },
        "idle_rtt": idle_stats,
        "loaded_rtt": loaded_stats,
        "bufferbloat_delta_ms": bloat_ms,
        "grade": grade,
        "advice": advice,
    }


def _grade_stream_result(
    req_mbps: float,
    goodput_mbps: float,
    loss_pct: float,
    max_burst: int,
    fj_p95: Optional[float],
    bloat_ms: Optional[float],
    mtu_res: Dict[str, bool],
) -> Tuple[str, List[str]]:
    advice: List[str] = []
    if not mtu_res.get("udp_payload_1420B") and mtu_res.get("udp_payload_1200B"):
        advice.append(
            "检测到 IPv6 大包 (>1400B) 丢弃！家里 PPPoE 拨号/桥接链路的 Path MTU 较小（通常 1492 或更低），建议将家里路由器 WAN 口 MTU 设为 1480~1492 并开启 MSS Clamping。"
        )

    if loss_pct >= 3.0 or goodput_mbps < req_mbps * 0.80 or (bloat_ms is not None and bloat_ms >= 50.0):
        safe_mbps = max(8, int(goodput_mbps * 0.75))
        grade = "D (卡顿高发 / 带宽或队列过载)"
        if bloat_ms is not None and bloat_ms >= 40.0:
            advice.append(
                f"严重缓冲区膨胀 (Bufferbloat +{bloat_ms}ms)！说明 {req_mbps}Mbps 已打满家里宽带上行上限或光猫队列。请将串流客户端码率下调至 {safe_mbps}Mbps (开启 HEVC/H.265)，并在家里主路由开启 QoS/SQM 限速。"
            )
        else:
            advice.append(
                f"在 {req_mbps}Mbps 下实测有效吞吐仅 {goodput_mbps}Mbps，UDP 丢包率达 {loss_pct}%（最大连续丢包 {max_burst} 个）。建议用 `--mbps {safe_mbps}` 重测以确认是带宽上限还是链路无线/跨网随机丢包。"
            )
    elif loss_pct >= 0.8 or max_burst >= 6 or (fj_p95 is not None and fj_p95 >= 15.0) or (bloat_ms is not None and bloat_ms >= 20.0):
        grade = "B (偶发掉帧 / 存在微抖动)"
        if max_burst >= 6 or (fj_p95 is not None and fj_p95 >= 15.0):
            advice.append(
                f"平均带宽足够 ({goodput_mbps}Mbps)，但存在突发帧抖动 (P95 帧抖动 {fj_p95}ms，最大连续丢包 {max_burst} 包)，典型由任意一端 Wi-Fi 同频竞争或网卡后台扫描导致。请运行 `local` 和 `diagnose` 检查两端 Wi-Fi。"
            )
        if bloat_ms is not None and bloat_ms >= 20.0:
            advice.append(f"串流负载下延迟上升了 +{bloat_ms}ms，建议串流码率保留 20% 余量（如设为 {max(10, int(req_mbps * 0.85))}Mbps）。")
    elif loss_pct <= 0.15 and (fj_p95 is None or fj_p95 < 8.0) and (bloat_ms is None or bloat_ms < 10.0):
        grade = "S (电竞级丝滑)"
        advice.append(f"当前链路在 {req_mbps}Mbps 60fps 下零瓶颈（丢包 {loss_pct}%，负载延迟仅增加 +{bloat_ms or 0}ms）！如果玩 PS5 依然卡，100% 是家里路由器到 PS5 那一段连接（如 PS5 连了 Wi-Fi）的问题！")
    else:
        grade = "A (流畅可用)"
        advice.append(f"当前链路可稳定承载 {req_mbps}Mbps 60fps 串流（丢包 {loss_pct}%）。")

    return grade, advice


# ============================================================================
# 子命令入口与人类可读 + JSON 双模输出
# ============================================================================

def cmd_local(args: argparse.Namespace) -> int:
    net_info = get_local_network_info()
    wifi_info = analyze_wifi()

    # 1. 本地默认网关毛刺采样
    gw = net_info["default_gateway_v6"] or net_info["default_gateway_v4"]
    gw_stats = None
    if gw:
        gw_series = paced_multi_target_ping({"gw": gw}, samples=args.samples, interval_sec=0.10, timeout_ms=1200)
        gw_stats = calc_rtt_stats(gw_series["gw"])

    # 2. 公网 IPv6 出口连通性采样
    pub_targets = {name: ip for name, ip in PUBLIC_IPV6_TARGETS}
    pub_series = paced_multi_target_ping(pub_targets, samples=10, interval_sec=0.12, timeout_ms=1500)
    pub_checks = {name: {"target": dict(PUBLIC_IPV6_TARGETS)[name], "stats": calc_rtt_stats(s)} for name, s in pub_series.items()}

    # 3. 可选局域网邻居扫描（家里找 PS5 IPv6 并测 PS5 局域网延迟）
    lan_neighbors = scan_lan_ipv6_neighbors(net_info) if args.scan_lan else None

    # 4. 可选宽带上行与 Bufferbloat 实测（macOS 原生 networkQuality，非常适合家里 Mac 单机体检）
    uplink_quality = check_macos_uplink_quality(max_sec=10) if getattr(args, "check_uplink", False) else None

    # 综合本地结论
    findings: List[str] = []
    pub_addrs = [a["address"] for a in net_info["ipv6_addresses"] if a["scope"] == "global_public"]
    if pub_addrs:
        findings.append(f"[OK] 本机拥有全球单播公网 IPv6 地址: {', '.join(pub_addrs[:3])}")
    else:
        findings.append("[错误] 本机未获取到 2xxx:/3xxx: 公网 IPv6 地址，无法进行 IPv6 直连串流。")

    any_pub_ok = any(v["stats"]["received"] > 0 for v in pub_checks.values())
    if not any_pub_ok:
        findings.append("[错误] 公网 IPv6 DNS 探测全部超时，本机当前 IPv6 外网路由不通！")

    if gw_stats and gw_stats["received"] > 0:
        if gw_stats["loss_pct"] > 0 or (gw_stats["max_ms"] or 0) > 25.0 or (gw_stats["jitter_ms"] or 0) > 5.0:
            findings.append(
                f"[警告] 本机到自家路由器网关 ({gw}) 存在局域网抖动/毛刺！平均 {gw_stats['avg_ms']}ms, 最大毛刺 {gw_stats['max_ms']}ms, 丢包 {gw_stats['loss_pct']}% —— 说明本机 Wi-Fi 信号或路由器内网不稳定。"
            )
        else:
            findings.append(
                f"[OK] 本机到路由器网关 ({gw}) 极稳: 平均 {gw_stats['avg_ms']}ms, P95 {gw_stats['p95_ms']}ms, 最大 {gw_stats['max_ms']}ms, 丢包 0%。"
            )

    findings.extend(wifi_info.get("warnings", []))

    if uplink_quality:
        ul = uplink_quality["upload_mbps"]
        bloat = uplink_quality["bufferbloat_delta_ms"]
        rec_m = uplink_quality["recommended_max_stream_mbps"]
        if ul < 12.0:
            findings.append(f"[高危] 实测宽带上行仅 {ul} Mbps！低于 1080p60 串流推荐门槛 (15Mbps)，建议排查家里后台上传或将串流降为 720p/540p ({rec_m} Mbps)。")
        else:
            findings.append(f"[OK] 实测宽带上行 {ul} Mbps (下行 {uplink_quality['download_mbps']} Mbps)，建议串流客户端最大码率设为 {rec_m} Mbps (留足 35% 突发帧余量)。")
        if bloat is not None and bloat > 60.0:
            findings.append(f"[警告] 检测到宽带满载延迟膨胀较大 (Bufferbloat +{bloat}ms, RPM={uplink_quality['responsiveness_rpm']})，家里有人上传文件时串流易卡顿，建议开启路由器 QoS/SQM。")

    report = {
        "network": net_info,
        "gateway_ping": {"gateway": gw, "stats": gw_stats},
        "public_ipv6_baseline": pub_checks,
        "wifi": wifi_info,
        "uplink_quality": uplink_quality,
        "lan_ipv6_neighbors": lan_neighbors,
        "summary_findings": findings,
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    print("=" * 72)
    print(f"  IPv6 Remote Stream Doctor - 本机环境体检 ({net_info['os']} {net_info['os_release']})")
    print("=" * 72)
    print("\n[1] IPv6 地址与网关:")
    if net_info["ipv6_addresses"]:
        for a in net_info["ipv6_addresses"]:
            if a["scope"] in ("global_public", "ula_private"):
                tag = "公网IPv6" if a["scope"] == "global_public" else "内网ULA"
                tmp = " (临时隐私地址)" if a["temporary"] else " (固定接口地址)"
                print(f"  - [{tag}] {a['address']}  (网卡: {a['interface']}){tmp}")
    else:
        print("  - 未检测到有效 IPv6 地址")
    print(f"  - 默认网关: {gw or '未检测到'}")
    if gw_stats and gw_stats["received"] > 0:
        print(f"  - 网关延迟: avg={gw_stats['avg_ms']}ms | p95={gw_stats['p95_ms']}ms | max={gw_stats['max_ms']}ms | jitter={gw_stats['jitter_ms']}ms | loss={gw_stats['loss_pct']}%")

    print("\n[2] 公网 IPv6 骨干连通性:")
    for name, item in pub_checks.items():
        st = item["stats"]
        if st["received"] > 0:
            print(f"  - {name} ({item['target']}): avg={st['avg_ms']}ms | max={st['max_ms']}ms | loss={st['loss_pct']}%")
        else:
            print(f"  - {name} ({item['target']}): 超时不通 (100% 丢包)")

    print("\n[3] Wi-Fi 物理层与信道分析:")
    if wifi_info["connected"]:
        sig_desc = f"{wifi_info['rssi_dbm']} dBm"
        if wifi_info["noise_dbm"] is not None:
            sig_desc += f" / 底噪 {wifi_info['noise_dbm']} dBm (SNR {wifi_info['snr_db']} dB)"
        elif wifi_info["signal_pct"] is not None:
            sig_desc += f" (信号 {wifi_info['signal_pct']}%)"
        print(f"  - 接口/协议 : {wifi_info['interface']} | {wifi_info['phy_mode'] or '未知'}")
        print(f"  - 信道/频宽 : 信道 {wifi_info['channel']} ({wifi_info['band'] or '?'}, {wifi_info['width_mhz'] or '?'}MHz)")
        print(f"  - 信号质量  : {sig_desc}")
        print(f"  - 协商速率  : Tx {wifi_info['tx_rate_mbps'] or '?'} Mbps / Rx {wifi_info['rx_rate_mbps'] or '?'} Mbps")
        rec = wifi_info.get("channel_recommendation")
        if rec:
            print(f"  - 周边扫描  : 共发现 {rec['total_scanned_aps']} 个无线信号 (2.4G: {rec['ap_count_24g']}, 5G: {rec['ap_count_5g']})")
            print(f"  - 推荐信道  : 5GHz 信道 {rec['recommended_primary_channel']} (频宽 {rec['recommended_width_mhz']}MHz, {rec['recommended_group']})")
            print(f"  - 推荐理由  : {rec['reason']}")
    else:
        print("  - 当前未连接 Wi-Fi（若正在使用有线网线连接，这是串流最理想的状态！）")

    if uplink_quality:
        print("\n[3.5] 宽带真实上下行与满载膨胀测试 (macOS networkQuality):")
        print(f"  - 实测带宽  : 上行 {uplink_quality['upload_mbps']} Mbps | 下行 {uplink_quality['download_mbps']} Mbps")
        print(f"  - 负载响应  : 空载 {uplink_quality['base_rtt_ms']}ms -> 满载 {uplink_quality['loaded_rtt_est_ms']}ms (膨胀 +{uplink_quality['bufferbloat_delta_ms']}ms, RPM {uplink_quality['responsiveness_rpm']})")
        print(f"  - 串流建议  : 家里上行可稳妥支撑最高约 {uplink_quality['recommended_max_stream_mbps']} Mbps 串流码率")

    if lan_neighbors is not None:
        print("\n[4] 局域网活跃设备扫描 (辅助定位 PS5 最新公网 IPv6 与内网抖动):")
        if not lan_neighbors:
            print("  - 未在邻居缓存中发现拥有 IPv6 的其他设备（请确认 PS5 已开机或处于待机联网状态）")
        for nb in lan_neighbors[:25]:
            if not nb["global_ipv6"] and not nb["is_likely_sony_ps"] and not nb.get("ipv4"):
                continue
            mark = " <<< [疑似 Sony PS5!]" if nb["is_likely_sony_ps"] else ""
            v4_str = f" | IPv4: {','.join(nb['ipv4'])}" if nb.get("ipv4") else ""
            g_str = ", ".join(nb["global_ipv6"]) if nb["global_ipv6"] else ("(暂未见公网IPv6" + (f", 本地 {nb['other_ipv6'][0]}" if nb["other_ipv6"] else "") + ")")
            print(f"  - MAC: {nb['mac']}{v4_str} | 公网IPv6: {g_str}{mark}")
            if nb.get("lan_ping_stats") and nb["lan_ping_stats"]["received"] > 0:
                pst = nb["lan_ping_stats"]
                print(f"      └─ 局域网直测延迟: avg={pst['avg_ms']}ms | p95={pst['p95_ms']}ms | max={pst['max_ms']}ms | loss={pst['loss_pct']}%")

    print("\n[5] 体检结论与告警:")
    for f in findings:
        print(f"  * {f}")
    return 0


def cmd_diagnose(args: argparse.Namespace) -> int:
    net_info = get_local_network_info()
    gw = net_info["default_gateway_v6"] or net_info["default_gateway_v4"]
    ps5_ip = clean_host(args.target)
    peer_ip = clean_host(args.home_peer) if args.home_peer else None
    client_dev_ip = clean_host(args.client_device) if getattr(args, "client_device", None) else None

    targets: Dict[str, str] = {"target_ps5": ps5_ip}
    if gw:
        targets["local_gateway"] = gw
    if client_dev_ip:
        targets["client_device"] = client_dev_ip
    if peer_ip:
        targets["home_peer"] = peer_ip

    # 1. 时间对齐并发采样
    series = paced_multi_target_ping(targets, samples=args.samples, interval_sec=0.12, timeout_ms=1500)
    stats_map = {k: calc_rtt_stats(v) for k, v in series.items()}

    # 2. 逐跳 IPv6 Mini-MTR (仅当目标是 IPv6 且未跳过时执行)
    mtr_report = None if (args.skip_mtr or ":" not in ps5_ip) else run_mini_mtr_v6(ps5_ip, samples=min(25, max(12, args.samples // 2)))

    # 3. 时间序列毛刺归因分析（结合跳数判断是家里同网直测还是异地远程测）
    is_same_lan = (mtr_report is not None and mtr_report["total_hops"] <= 2) or (ps5_st_min := stats_map["target_ps5"].get("min_ms")) is not None and ps5_st_min < 6.0
    verdict = _attribute_fault_segment(series, stats_map, is_same_lan=bool(is_same_lan))

    report = {
        "targets": targets,
        "is_same_lan_test": bool(is_same_lan),
        "concurrent_ping_stats": stats_map,
        "fault_attribution": verdict,
        "mini_mtr": mtr_report,
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    print("=" * 76)
    print("  IPv6 Remote Stream Doctor - 分段链路与终端抖动诊断报告")
    print("=" * 76)
    print("\n[1] 同时间轴并发采样对比:")
    labels = {
        "local_gateway": f"① 本机路由器网关   ({gw})",
        "client_device": f"② 同网游玩终端iPad ({client_dev_ip}) [需保持亮屏打开串流App测]",
        "home_peer": f"③ 家里参照设备     ({peer_ip})",
        "target_ps5": f"④ 目标设备/PS5     ({ps5_ip})",
    }
    for k in ("local_gateway", "client_device", "home_peer", "target_ps5"):
        if k not in stats_map:
            continue
        st = stats_map[k]
        if st["received"] > 0:
            print(
                f"  {labels[k]}:\n"
                f"     丢包={st['loss_pct']}% | 平均={st['avg_ms']}ms | P95={st['p95_ms']}ms | 最大毛刺={st['max_ms']}ms | 抖动={st['jitter_ms']}ms"
            )
        else:
            print(f"  {labels[k]}: 100% 超时不通！(请确认设备已亮屏/开机且防火墙未禁 Ping)")

    if mtr_report:
        print("\n[2] 跨平台 IPv6 逐跳质量追踪 (Mini-MTR):")
        print(f"  {'跳数':<4} {'节点 IPv6 地址':<40} {'丢包%':>6} {'平均ms':>8} {'P95ms':>8} {'最大ms':>8}  备注")
        print("  " + "-" * 88)
        for h in mtr_report["hops"]:
            st = h["stats"]
            if st is None or st["received"] == 0:
                loss_s = "100.0" if st else "-"
                print(f"  {h['hop']:<4} {h['ip']:<40} {loss_s:>6} {'-':>8} {'-':>8} {'-':>8}  {h['note']}")
            else:
                print(
                    f"  {h['hop']:<4} {h['ip']:<40} {st['loss_pct']:>6.1f} "
                    f"{st['avg_ms']:>8.1f} {st['p95_ms']:>8.1f} {st['max_ms']:>8.1f}  {h['note']}"
                )

    print("\n[3] 智能分段归因结论:")
    print(f"  >>> 判定位置: {verdict['location']}")
    print(f"  >>> 详细依据: {verdict['explanation']}")
    for act in verdict["next_actions"]:
        print(f"  * 建议操作: {act}")
    return 0


def _attribute_fault_segment(
    series: Dict[str, List[Optional[float]]],
    stats_map: Dict[str, Dict[str, Any]],
    is_same_lan: bool = False,
) -> Dict[str, Any]:
    ps5_st = stats_map["target_ps5"]
    gw_st = stats_map.get("local_gateway")
    peer_st = stats_map.get("home_peer")
    cdev_st = stats_map.get("client_device")
    side_label = "【本机所在局域网】" if is_same_lan else "【异地本端局域网】"

    if ps5_st["received"] == 0:
        if peer_st and peer_st["received"] > 0:
            return {
                "location": "家里内网 / PS5 本身未响应",
                "explanation": "家里参照设备 IPv6 可正常 Ping 通，但目标 PS5 完全无响应（可能 PS5 处于待机未唤醒、IPv6 地址已变更，或 PS5 禁用了 ICMP 回显）。",
                "next_actions": ["在家里电脑运行 `python3 stream_doctor.py local --scan-lan` 确认 PS5 最新公网 IPv6 地址。"],
            }
        return {
            "location": "端到端 IPv6 链路不通",
            "explanation": "无法收到目标 IPv6 响应。请先在两端分别运行 `local` 子命令确认两端公网 IPv6 均正常。",
            "next_actions": ["先在本机和家里电脑分别运行 `local` 子命令检查公网 IPv6 连通性。"],
        }

    # 检查本地网关是否抖动并与 PS5 毛刺同步
    if gw_st and gw_st["received"] > 0:
        gw_bad = gw_st["loss_pct"] >= 2.0 or (gw_st["p95_ms"] or 0) >= 20.0 or (gw_st["max_ms"] or 0) >= 35.0
        if gw_bad:
            gw_s = series["local_gateway"]
            ps_s = series["target_ps5"]
            ps_base = ps5_st["min_ms"] or ps5_st["avg_ms"] or 20.0
            co_spikes = sum(
                1 for g, p in zip(gw_s, ps_s)
                if (g is None or g >= 18.0) and (p is None or p >= ps_base + 18.0)
            )
            return {
                "location": f"{side_label} 本机 Wi-Fi 或当前路由器第一跳抖动",
                "explanation": (
                    f"运行测试的这台电脑到当前路由器网关第一跳就出现了明显毛刺/丢包 (网关 P95={gw_st['p95_ms']}ms, 最大={gw_st['max_ms']}ms, 丢包={gw_st['loss_pct']}%, "
                    f"与目标延迟毛刺同帧重合 {co_spikes} 次)。第一跳 Wi-Fi 不稳，后面所有测试都会跟着抖！"
                ),
                "next_actions": [
                    "先运行 `local` 子命令检查当前电脑的 Wi-Fi 信号、是否误连 2.4GHz/DFS 信道、信道拥挤度及网卡设置。",
                    "优先给当前电脑插网线，或把路由器切换到推荐的干净 5GHz 非 DFS 信道（如 149 或 36~48，80MHz）。",
                ],
            }

    ps5_bad = ps5_st["loss_pct"] >= 1.5 or ((ps5_st["p95_ms"] or 0) - (ps5_st["min_ms"] or 0) >= 20.0) or ((ps5_st["max_ms"] or 0) - (ps5_st["min_ms"] or 0) >= 35.0)

    # 若传入了旁边的游玩终端（如异地 iPad），且到 PS5 很稳、唯独 iPad 无线毛刺巨大（例如 AWDL 100ms 切信道）
    if cdev_st and cdev_st["received"] > 0 and not ps5_bad:
        cdev_bad = cdev_st["loss_pct"] >= 2.0 or (cdev_st["p95_ms"] or 0) >= 35.0 or (cdev_st["max_ms"] or 0) >= 65.0
        if cdev_bad:
            return {
                "location": "【游玩终端自身无线抖动】（如 iPad AirDrop/AWDL 100ms 切信道或 2.4G 蓝牙手柄干扰）",
                "explanation": (
                    f"当前网络到家里 PS5 非常稳定 (平均 {ps5_st['avg_ms']}ms, P95 {ps5_st['p95_ms']}ms, 丢包 {ps5_st['loss_pct']}%)，说明家里网络和外网完全没问题！"
                    f"但同局域网内的游玩终端却出现了高达 {cdev_st['max_ms']}ms (P95={cdev_st['p95_ms']}ms) 的无线延迟毛刺！"
                ),
                "next_actions": [
                    "若游玩终端是 iPad/iPhone：进入系统『设置 -> 通用 -> 隔空投送 -> 接收关闭』，关闭『接力』，并关闭『设置 -> 隐私与安全性 -> 定位服务 -> 系统服务 -> 网络与无线』。",
                    "确保 iPad 连在独立的 5GHz Wi-Fi（最好信道 149），切勿连 2.4GHz Wi-Fi 与蓝牙手柄同频干扰；或给 iPad 接 USB-C 有线网卡。",
                ],
            }

    # 若是在家里同一局域网内直测家里 PS5：本机到网关很稳，但本机到家里 PS5 很抖 -> 100% PS5 的 Wi-Fi 在抖！
    if is_same_lan and ps5_bad:
        return {
            "location": "【家里内网】家里路由器 <-> PS5 连接抖动（大概率 PS5 在用 Wi-Fi）",
            "explanation": (
                f"家里电脑到家里路由器网关很稳，但同一局域网内到家里 PS5 却出现明显延迟毛刺或丢包 "
                f"(最小 {ps5_st['min_ms']}ms, P95 {ps5_st['p95_ms']}ms, 最大 {ps5_st['max_ms']}ms, 丢包 {ps5_st['loss_pct']}%)！"
            ),
            "next_actions": [
                "给家里 PS5 插网线，并务必进入 PS5『设定 -> 网络 -> 设定互联网连接』手动切换为『有线 LAN』（PS5 插网线不会自动切换！）。",
                "若实在无法插网线，在 PS5 搜索 Wi-Fi 界面按手柄 Options 键将频段锁死为『仅 5 GHz』，家里路由器 5GHz 设为 80MHz 非 DFS 信道。",
            ],
        }

    if peer_st and peer_st["received"] > 0:
        peer_bad = peer_st["loss_pct"] >= 1.5 or ((peer_st["p95_ms"] or 0) - (peer_st["min_ms"] or 0) >= 20.0)
        if ps5_bad and not peer_bad:
            return {
                "location": "【家里内网】家里路由器 <-> PS5 连接抖动（大概率 PS5 在用 Wi-Fi）",
                "explanation": (
                    f"异地网关极稳，且同一时刻家里参照电脑 IPv6 极稳 (丢包 {peer_st['loss_pct']}%, P95={peer_st['p95_ms']}ms)，"
                    f"唯独家里 PS5 出现抖动/丢包 (丢包 {ps5_st['loss_pct']}%, P95={ps5_st['p95_ms']}ms, 最大={ps5_st['max_ms']}ms)！"
                ),
                "next_actions": [
                    "给家里 PS5 插网线，并进入 PS5『设定 -> 网络 -> 设定互联网连接』手动切换为『有线 LAN』（插线不会自动切换！）。",
                    "若只能用 Wi-Fi，在 PS5 Wi-Fi 搜索界面按手柄 Options 键强制锁定『仅 5 GHz』，并将家里路由器 5GHz 设为非 DFS 信道 + 80MHz 频宽。",
                ],
            }
        if ps5_bad and peer_bad:
            return {
                "location": "【家里宽带上行拥塞】或【跨运营商 IPv6 骨干网晚高峰拥塞】",
                "explanation": (
                    f"异地第一跳网关很稳，但家里参照电脑和家里 PS5 同时出现丢包或高抖动 "
                    f"(参照设备 P95={peer_st['p95_ms']}ms/丢包{peer_st['loss_pct']}%, PS5 P95={ps5_st['p95_ms']}ms/丢包{ps5_st['loss_pct']}%)。"
                ),
                "next_actions": [
                    "结合上方 Mini-MTR 表查看：若从中间跨省/跨运营商跳开始丢包，可尝试异地连接与家里同运营商的手机 5G 热点对比。",
                    "若仅最后 1~2 跳飙升，说明家里宽带上行 (通常仅 30~50Mbps) 被后台上传/网盘/电视 PCDN 占满，请排查上传设备并在家里 Mac 启动 `server` 跑 `stream-test` 测真实可用上行码率。",
                ],
            }

    if ps5_bad:
        return {
            "location": "【外网跨运营商链路】或【家里端网络/PS5 Wi-Fi】（建议加测 --home-peer 进一步二分）",
            "explanation": (
                f"异地本地网关平稳，但到家里 PS5 存在延迟毛刺或丢包 (最小 {ps5_st['min_ms']}ms, P95 {ps5_st['p95_ms']}ms, 最大 {ps5_st['max_ms']}ms, 丢包 {ps5_st['loss_pct']}%)。"
            ),
            "next_actions": [
                "查看 Mini-MTR 表的『疑似抖动/拥塞起始跳』定位是中间运营商骨干网还是最后一跳家里端。",
                "把家里 Mac 的公网 IPv6 作为 `--home-peer <家里Mac_IPv6>` 一起传入重跑，即可 100% 区分是『家里宽带/外网』还是『PS5 自身 Wi-Fi』！",
            ],
        }

    return {
        "location": "当前 ICMP 轻载链路健康（无明显丢包与抖动）",
        "explanation": (
            f"当前小包探测下端到端延迟稳定 (平均 {ps5_st['avg_ms']}ms, P95 {ps5_st['p95_ms']}ms, 丢包 {ps5_st['loss_pct']}%)。"
            "若此时打开游戏串流仍然卡顿，通常是高码率大流量引发的『家里上行带宽不足 / Bufferbloat 缓冲区膨胀』或『Path MTU 分片黑洞』！"
        ),
        "next_actions": [
            "在家里 Mac 运行 `python stream_doctor.py server`，然后在异地 Windows 运行 `python stream_doctor.py stream-test` 进行真实 20Mbps 60fps 视频流满载压测，一测便知！",
        ],
    }


def cmd_stream_test(args: argparse.Namespace) -> int:
    try:
        res = run_udp_stream_test(
            target=args.target,
            port=args.port,
            token=args.token,
            mbps=args.mbps,
            fps=args.fps,
            seconds=args.seconds,
            pkt_size=args.pkt_size,
        )
    except Exception as e:
        if args.json:
            print(json.dumps({"error": str(e)}, ensure_ascii=False, indent=2))
        else:
            print(f"\n[测试失败] {e}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    pk = res["packets"]
    fp = res["frame_pacing"]
    idle = res["idle_rtt"]
    load = res["loaded_rtt"]
    mtu = res["path_mtu_check"]

    print("=" * 76)
    print(f"  IPv6 Remote Stream Doctor - 真实 {res['fps']}fps UDP 视频串流压测报告")
    print("=" * 76)
    print(f"综合串流评级 : {res['grade']}")
    print(f"测试方向     : 家里服务端 [{res['target']}]:{res['port']}  ==({res['requested_mbps']} Mbps 视频流)==>  异地本机")
    print(f"有效接收码率 : {res['achieved_goodput_mbps']} Mbps  (目标 {res['requested_mbps']} Mbps, 时长 {res['duration_sec']}s)")
    print(f"Path MTU检测 : 1200B={'通过' if mtu['udp_payload_1200B'] else '失败'} | "
          f"1380B={'通过' if mtu['udp_payload_1380B'] else '失败'} | "
          f"1420B={'通过' if mtu['udp_payload_1420B'] else '丢包(注意MTU!)'}")
    print("\n[UDP 视频流包统计]")
    print(f"  - 发送/接收/丢失 : {pk['sent']} / {pk['received']} / {pk['lost']}  (丢包率: {pk['loss_pct']}%)")
    print(f"  - 连续丢包特征   : 最大连续丢 {pk['max_consecutive_lost_pkts']} 包 | >=3包突发丢包事件 {pk['burst_loss_events_ge3']} 次 | 乱序 {pk['out_of_order_pkts']} 包")
    print(f"  - 帧到达抖动     : 平均 {fp['frame_jitter_avg_ms']}ms | P95 {fp['frame_jitter_p95_ms']}ms | 最大毛刺 {fp['frame_jitter_max_ms']}ms")
    print("\n[Bufferbloat 缓冲区膨胀与延迟对比]")
    print(f"  - 空载延迟 (Idle RTT)   : avg={idle['avg_ms']}ms | p95={idle['p95_ms']}ms | max={idle['max_ms']}ms")
    print(f"  - 满载延迟 (Loaded RTT) : avg={load['avg_ms']}ms | p95={load['p95_ms']}ms | max={load['max_ms']}ms")
    print(f"  - 满载延迟膨胀量        : +{res['bufferbloat_delta_ms']} ms")
    print("\n[诊断处方与调优建议]")
    for item in res["advice"]:
        print(f"  * {item}")
    return 0


def cmd_pack(args: argparse.Namespace) -> int:
    skill_root = Path(__file__).resolve().parent.parent
    out_path = Path(args.out).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(skill_root.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts and not p.name.startswith(".") and p.resolve() != out_path:
                arcname = Path(skill_root.name) / p.relative_to(skill_root)
                zf.write(p, arcname.as_posix())
    print(f"已成功打包跨平台 Skill: {out_path}")
    print("将此 zip 发到另一台电脑，解压放入该电脑 AI Agent 的 skills 目录（如 ~/.agents/skills/ 或 ~/.gemini/config/skills/）即可直接使用！")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="stream_doctor.py",
        description="跨平台 (Windows + macOS) PS5 IPv6 远程串流网络体检、分段排障与 60fps UDP 压测工具",
    )
    sub = p.add_subparsers(dest="command", required=True)

    p_local = sub.add_parser("local", help="体检本机 IPv6、路由器第一跳毛刺、Wi-Fi 信道拥挤度与推荐信道")
    p_local.add_argument("--samples", type=int, default=30, help="网关抖动采样包数 (默认 30)")
    p_local.add_argument("--scan-lan", action="store_true", help="扫描局域网设备并测 PS5 内网延迟（辅助找回家里 PS5 最新公网 IPv6）")
    p_local.add_argument("--check-uplink", action="store_true", help="在 macOS 上调用原生 networkQuality 实测家里宽带真实上行 Mbps 与满载 Bufferbloat")
    p_local.add_argument("--json", action="store_true", help="输出结构化 JSON 供 AI Agent 解析")
    p_local.set_defaults(func=cmd_local)

    p_diag = sub.add_parser("diagnose", help="分段链路与游玩终端排障（时间同步多目标 Ping + 免 Root IPv6 Mini-MTR）")
    p_diag.add_argument("--target", required=True, help="家里 PS5（或目标主机）的 IPv6/IPv4 地址")
    p_diag.add_argument("--home-peer", help="可选：家里另一台设备（如家里 Mac 或路由器）的公网 IPv6，用于一秒区分家里宽带问题 vs PS5 Wi-Fi 问题")
    p_diag.add_argument("--client-device", help="可选：异地同局域网内实际运行串流的 iPad/手机/掌机 IP（测试时保持设备亮屏打开串流App），用于抓出 iPad AWDL 100ms 切信道毛刺")
    p_diag.add_argument("--samples", type=int, default=35, help="并发采样轮数 (默认 35)")
    p_diag.add_argument("--skip-mtr", action="store_true", help="跳过逐跳 Mini-MTR 追踪")
    p_diag.add_argument("--json", action="store_true", help="输出结构化 JSON 供 AI Agent 解析")
    p_diag.set_defaults(func=cmd_diagnose)

    p_srv = sub.add_parser("server", help="在家里电脑启动带安全口令的 60fps UDP 串流探针服务端")
    p_srv.add_argument("--port", type=int, default=9309, help="监听 UDP 端口 (默认 9309，不与 PS5 冲突)")
    p_srv.add_argument("--token", help="自定义握手安全口令 (默认随机生成 6 位十六进制)")
    p_srv.add_argument("--duration", type=int, default=600, help="自动退出秒数 (默认 600 秒)")
    p_srv.set_defaults(func=cmd_server)

    p_st = sub.add_parser("stream-test", help="在异地电脑连接家里服务端，模拟真实 60fps UDP 视频流 + Bufferbloat 压测")
    p_st.add_argument("--target", required=True, help="家里运行 server 的电脑公网 IPv6 地址")
    p_st.add_argument("--token", required=True, help="家里 server 启动时显示的安全口令")
    p_st.add_argument("--port", type=int, default=9309, help="服务端 UDP 端口 (默认 9309)")
    p_st.add_argument("--mbps", type=float, default=20.0, help="模拟串流目标码率 Mbps (默认 20，建议测 15 / 20 / 30)")
    p_st.add_argument("--fps", type=int, default=60, help="模拟帧率 (默认 60)")
    p_st.add_argument("--seconds", type=int, default=10, help="压测持续秒数 (默认 10)")
    p_st.add_argument("--pkt-size", type=int, default=1200, help="单包 UDP 载荷字节数 (默认 1200)")
    p_st.add_argument("--json", action="store_true", help="输出结构化 JSON 供 AI Agent 解析")
    p_st.set_defaults(func=cmd_stream_test)

    p_pack = sub.add_parser("pack", help="将本 Skill 打包为 zip 以便拷贝到异地电脑的 AI Agent")
    p_pack.add_argument("--out", default="./ipv6-stream-doctor.zip", help="输出 zip 路径")
    p_pack.set_defaults(func=cmd_pack)

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
