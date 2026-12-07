#!/usr/bin/env python3
"""Zero-dependency pre-flight checker for PS5 Portal on macOS.

Checks:
  1. Active macOS network interface & global IPv6 (2000::/3)
  2. Direct IPv6 Internet reachability (bypassing HTTP/SOCKS proxies)
  3. Optical modem bridge / IPv6 gateway & privacy/temporary address hints
  4. Local LAN PS5 discovery via UDP 9302 (excluding this Mac's own IPs)
  5. Required local tools & runtime status (python3, sing-box, ddns-go, portal)
"""
import argparse
import concurrent.futures
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
SUPPORT = Path.home() / "Library" / "Application Support"
PORTAL_DIR = SUPPORT / "local.console-remote.ps5-portal"
RELAY_DIR = SUPPORT / "local.console-remote.ps5-ipv6"
CLOUD_DIR = SUPPORT / "local.console-remote.ps5-cloud"

GLOBAL_V6 = ipaddress.IPv6Network("2000::/3")
BAD_V6_FLAGS = {"temporary", "deprecated", "tentative", "duplicated", "detached", "optimistic"}
SKIP_PREFIXES = ("lo", "utun", "awdl", "llw", "anpi", "gif", "stf", "bridge", "ap", "feth", "vmenet", "iptap", "pktap", "XHC")
PS5_SRCH = b"SRCH * HTTP/1.1\ndevice-discovery-protocol-version:00030010\n"


def _run(cmd, timeout=5):
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env={**os.environ, "LC_ALL": "C"})
        return res.returncode, res.stdout, res.stderr
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, "", str(exc)


def check_ipv6_local():
    rc, route_out, _ = _run(["/sbin/route", "-n", "get", "-inet6", "default"])
    default_if = None
    default_gw = None
    if rc == 0:
        for line in route_out.splitlines():
            s = line.strip()
            if s.startswith("interface:"):
                default_if = s.split(":", 1)[1].strip()
            elif s.startswith("gateway:"):
                default_gw = s.split(":", 1)[1].strip()

    _, if_list, _ = _run(["/sbin/ifconfig", "-l"])
    names = [n for n in if_list.split() if not n.startswith(SKIP_PREFIXES)]
    if default_if and default_if in names:
        names = [default_if] + [n for n in names if n != default_if]

    stable_addrs = []
    temp_addrs = []
    ula_addrs = []
    active_if = None

    for name in names:
        rc, out, _ = _run(["/sbin/ifconfig", "-L", name])
        if rc != 0 or "status: active" not in out:
            continue
        for line in out.splitlines():
            w = line.split()
            if len(w) < 2 or w[0] != "inet6":
                continue
            raw_ip = w[1].split("%")[0]
            try:
                ip = ipaddress.IPv6Address(raw_ip)
            except ValueError:
                continue
            if ip.is_link_local or ip.is_loopback:
                continue
            if ip in ipaddress.IPv6Network("fc00::/7"):
                ula_addrs.append({"interface": name, "address": str(ip)})
                continue
            if ip.is_global and ip in GLOBAL_V6:
                if BAD_V6_FLAGS.intersection(w):
                    temp_addrs.append({"interface": name, "address": str(ip)})
                else:
                    if active_if is None:
                        active_if = name
                    stable_addrs.append({"interface": name, "address": str(ip)})

    prefix_hint = "unknown"
    if stable_addrs:
        first = stable_addrs[0]["address"]
        if first.startswith("240e:"):
            prefix_hint = "中国电信公网 IPv6 (240e::/16)"
        elif first.startswith("2409:"):
            prefix_hint = "中国移动公网 IPv6 (2409::/16)"
        elif first.startswith("2408:"):
            prefix_hint = "中国联通公网 IPv6 (2408::/16)"
        elif first.startswith("240a:") or first.startswith("240c:"):
            prefix_hint = "中国广电/教育网公网 IPv6"
        else:
            prefix_hint = "公网 IPv6 (2000::/3)"

    return {
        "ok": bool(stable_addrs),
        "defaultInterface": default_if,
        "defaultGateway": default_gw,
        "activeInterface": active_if,
        "stableGlobalIpv6": stable_addrs,
        "temporaryGlobalIpv6Count": len(temp_addrs),
        "ulaOnly": bool(ula_addrs) and not bool(stable_addrs),
        "prefixHint": prefix_hint,
    }


def check_ipv6_internet(source_ipv6=None):
    """Verify real outbound IPv6 connectivity bypassing any local HTTP/SOCKS proxy."""
    targets = [
        ("2400:3200::1", "阿里公共 DNS IPv6"),
        ("240c::6666", "下一代互联网中心 DNS IPv6"),
        ("2606:4700:4700::1111", "Cloudflare DNS IPv6"),
    ]
    for ip, label in targets:
        cmd = ["/sbin/ping6", "-c", "2", "-i", "0.3"]
        if source_ipv6:
            cmd += ["-S", source_ipv6]
        cmd.append(ip)
        rc, out, _ = _run(cmd, timeout=5)
        if rc == 0:
            m = re.search(r"min/avg/max(?:/std-?dev)?\s*=\s*[\d.]+/([\d.]+)/", out)
            avg_ms = float(m.group(1)) if m else None
            return {"ok": True, "target": ip, "label": label, "avgMs": avg_ms}
    return {"ok": False, "target": None, "label": None, "avgMs": None}


def check_ipv4_gateway_hint():
    """Check local IPv4 private subnet and detect common double-NAT hints."""
    rc, out, _ = _run(["/sbin/route", "-n", "get", "default"])
    gw = None
    iface = None
    if rc == 0:
        for line in out.splitlines():
            s = line.strip()
            if s.startswith("gateway:"):
                gw = s.split(":", 1)[1].strip()
            elif s.startswith("interface:"):
                iface = s.split(":", 1)[1].strip()
    # Quick 2-hop traceroute (numeric, 1 probe per hop, fast) to hint modem routing vs bridge
    hops = []
    if gw:
        rc_t, out_t, _ = _run(["/usr/sbin/traceroute", "-n", "-m", "3", "-q", "1", "-w", "1", "223.5.5.5"], timeout=6)
        if rc_t == 0:
            for line in out_t.splitlines():
                m = re.match(r"^\s*(\d+)\s+([0-9.]+|\*)", line)
                if m:
                    hops.append({"hop": int(m.group(1)), "ip": m.group(2)})
    private_hops = []
    for h in hops:
        ip = h["ip"]
        if ip == "*":
            continue
        try:
            addr = ipaddress.IPv4Address(ip)
            if addr.is_private and not (addr in ipaddress.IPv4Network("100.64.0.0/10")):
                private_hops.append(ip)
        except ValueError:
            pass
    likely_double_nat = len(private_hops) >= 2
    return {
        "interface": iface,
        "gateway": gw,
        "firstHops": hops,
        "privateHopCount": len(private_hops),
        "likelyDoubleNat": likely_double_nat,
    }


def _local_ipv4s():
    ips = {"127.0.0.1"}
    _, out, _ = _run(["/sbin/ifconfig"])
    ips.update(re.findall(r"\binet\s+(\d{1,3}(?:\.\d{1,3}){3})\b", out))
    return ips


def _local_ipv4_subnets():
    _, out, _ = _run(["/sbin/ifconfig"])
    nets = []
    cur = None
    for line in out.splitlines():
        if not line.startswith(("\t", " ")) and ":" in line:
            cur = line.split(":", 1)[0]
            continue
        if not cur or cur.startswith(("lo", "utun", "awdl", "llw", "anpi", "gif", "stf", "ap")):
            continue
        m = re.search(r"\binet\s+(\d+\.\d+\.\d+\.\d+)\s+netmask\s+0x([0-9a-fA-F]+)", line)
        if not m:
            continue
        ip_str, mask_hex = m.group(1), m.group(2)
        try:
            mask_int = int(mask_hex, 16)
            prefix = bin(mask_int).count("1")
            net = ipaddress.IPv4Network(f"{ip_str}/{prefix}", strict=False)
            if net.prefixlen >= 24 and net not in nets:
                nets.append(net)
        except ValueError:
            continue
    return nets


def scan_ps5_lan():
    local_ips = _local_ipv4s()
    nets = _local_ipv4_subnets()
    hosts = [str(ip) for net in nets for ip in net.hosts() if str(ip) not in local_ips]

    def probe(addr):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.settimeout(0.45)
                sock.connect((addr, 9302))
                sock.send(PS5_SRCH)
                data = sock.recv(4096).rstrip(b"\0").decode("utf-8", "replace").splitlines()
                if not data or not data[0].startswith(("HTTP/1.1 200 ", "HTTP/1.1 620 ")):
                    return None
                fields = {k.strip().lower(): v.strip() for k, sep, v in (l.partition(":") for l in data[1:]) if sep}
                hid = fields.get("host-id", "").upper()
                if fields.get("host-type") != "PS5" or not re.fullmatch(r"[0-9A-F]{12}", hid):
                    return None
                return {
                    "address": addr,
                    "hostId": hid,
                    "name": fields.get("host-name", "PS5"),
                    "state": "待机" if data[0].startswith("HTTP/1.1 620 ") else "已开机",
                }
        except OSError:
            return None

    found = []
    if hosts:
        with concurrent.futures.ThreadPoolExecutor(max_workers=48) as pool:
            found = [x for x in pool.map(probe, hosts) if x]
    found.sort(key=lambda x: tuple(map(int, x["address"].split("."))))
    return {"scannedSubnets": [str(n) for n in nets], "devices": found}


def check_components():
    sing_box = next(
        (str(p) for p in (CLOUD_DIR / "sing-box", PORTAL_DIR / "bin" / "sing-box", Path("/opt/homebrew/bin/sing-box"), Path("/usr/local/bin/sing-box")) if p.is_file()),
        shutil.which("sing-box"),
    )
    ddns_go = next(
        (str(p) for p in (PORTAL_DIR / "bin" / "ddns-go", Path("/opt/homebrew/bin/ddns-go"), Path("/usr/local/bin/ddns-go")) if p.is_file()),
        shutil.which("ddns-go"),
    )
    portal_up = False
    try:
        with socket.create_connection(("127.0.0.1", 8785), timeout=0.6):
            portal_up = True
    except OSError:
        pass
    return {
        "python3": sys.version.split()[0],
        "singBox": sing_box,
        "ddnsGo": ddns_go,
        "relayConfigured": (RELAY_DIR / "direct.json").is_file(),
        "portalConfigured": (PORTAL_DIR / "config.json").is_file(),
        "portalListening": portal_up,
    }


def build_recommendations(v6_local, v6_net, v4_gw, ps5, comp):
    tips = []
    if not v6_local["ok"]:
        if v6_local["ulaOnly"]:
            tips.append("本机只拿到内网 ULA IPv6 (fc00::/7)，说明路由器开启了内网 IPv6 但未拿到运营商公网前缀：请将光猫改为桥接模式，并在主路由器中开启 IPv6（Native / SLAAC + PD）。")
        else:
            tips.append("本机未获取到公网 IPv6 地址：1) 检查光猫是否改桥接（或光猫路由模式下是否下发 PD 前缀）；2) 在主路由器开启 IPv6（Native / 自动获取）；3) 确认 macOS 系统设置 → 网络 → TCP/IP 中「配置 IPv6」为「自动」。")
    elif not v6_net["ok"]:
        tips.append("本机已有公网 IPv6 地址，但直连外网 IPv6 不通：请检查主路由器 IPv6 网关/防火墙是否拦截了 ICMPv6/出站流量，或重启光猫拨号重新获取前缀。")
    else:
        tips.append("本机公网 IPv6 获取与出站连通正常。请额外确认主路由器已关闭「IPv6 防火墙」或已放行到本机 Mac 的 TCP 9295 与 UDP 9295-9297、9302 端口（可用手机 5G 热点直连验证入站）。")

    if v4_gw["likelyDoubleNat"]:
        hop_str = " -> ".join(h["ip"] for h in v4_gw["firstHops"] if h["ip"] != "*")
        tips.append(f"检测到多层内网跃点（{hop_str}）：若上级设备是路由模式光猫，建议改为「桥接模式」由主路由器拨号，或确保光猫与路由器均已关闭 IPv6 防火墙（若你已经能用 5G 手机异地 IPv6 正常连入，则可忽略此提醒）。")

    if not ps5["devices"]:
        tips.append("当前局域网未扫描到 PS5：请确认 PS5 已开机或处于「联网待机」，且已在 PS5「设定 → 系统 → 远程游玩」中开启远程游玩，并与本机 Mac 位于同一局域网或 Mac 互联网共享网段。")

    if not comp["singBox"] or not comp["relayConfigured"] or not comp["portalConfigured"]:
        tips.append("本地转发/网页服务尚未初始化：可运行 `bash scripts/bootstrap-macos.sh` 一键完成依赖安装、PS5 绑定与后台服务启动。")
    return tips


def main():
    parser = argparse.ArgumentParser(description="Pre-flight IPv6 & PS5 setup checker for PS5 Portal.")
    parser.add_argument("--json", action="store_true", help="Print structured JSON output.")
    parser.add_argument("--skip-ps5-scan", action="store_true", help="Skip LAN UDP 9302 PS5 scan.")
    args = parser.parse_args()

    v6_local = check_ipv6_local()
    src_v6 = v6_local["stableGlobalIpv6"][0]["address"] if v6_local["stableGlobalIpv6"] else None
    v6_net = check_ipv6_internet(src_v6) if v6_local["ok"] else {"ok": False, "target": None, "label": None, "avgMs": None}
    v4_gw = check_ipv4_gateway_hint()
    ps5 = {"scannedSubnets": [], "devices": []} if args.skip_ps5_scan else scan_ps5_lan()
    comp = check_components()
    tips = build_recommendations(v6_local, v6_net, v4_gw, ps5, comp)

    report = {
        "ipv6Local": v6_local,
        "ipv6Internet": v6_net,
        "gatewayTopology": v4_gw,
        "ps5Lan": ps5,
        "components": comp,
        "recommendations": tips,
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return

    def mark(ok):
        return "[OK]" if ok else "[!!]"

    print("=== PS5 Portal 环境与 IPv6 开箱自检 ===\n")
    addrs = [a["address"] for a in v6_local["stableGlobalIpv6"]]
    print(f"{mark(v6_local['ok'])} 本机公网 IPv6: {addrs[0] if addrs else '未获取到'}  ({v6_local['prefixHint']})")
    if v6_local["activeInterface"]:
        print(f"     活动网卡: {v6_local['activeInterface']}  |  IPv6 默认网关: {v6_local['defaultGateway'] or '—'}")
    print(f"{mark(v6_net['ok'])} IPv6 外网直连: " + (f"畅通 ({v6_net['label']}, 平均 {v6_net['avgMs']:.1f} ms)" if v6_net["ok"] and v6_net["avgMs"] else ("畅通" if v6_net["ok"] else "未通过")))
    print(f"{mark(not v4_gw['likelyDoubleNat'])} 路由层级检测: " + (f"疑似双层 NAT（发现 {v4_gw['privateHopCount']} 个内网跳，建议检查光猫是否已改桥接）" if v4_gw["likelyDoubleNat"] else f"单层路由正常（网关 {v4_gw['gateway'] or '—'}）"))
    print(f"{mark(bool(ps5['devices']))} 局域网 PS5 发现 (网段 {', '.join(ps5['scannedSubnets']) or '—'}): 找到 {len(ps5['devices'])} 台")
    for d in ps5["devices"]:
        print(f"     - {d['name']} · {d['address']} · ID {d['hostId']} ({d['state']})")
    print(f"{mark(bool(comp['singBox']))} sing-box 转发内核: {comp['singBox'] or '未安装'}")
    print(f"{mark(bool(comp['ddnsGo']))} ddns-go 动态域名(可选): {comp['ddnsGo'] or '未安装'}")
    print(f"{mark(comp['portalListening'])} Web 控制台 (127.0.0.1:8785): {'运行中' if comp['portalListening'] else '未启动'}")

    print("\n--- 建议与下一步 ---")
    for idx, tip in enumerate(tips, 1):
        print(f"{idx}. {tip}")


if __name__ == "__main__":
    main()
