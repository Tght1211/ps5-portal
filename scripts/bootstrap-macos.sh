#!/usr/bin/env bash
# PS5 Portal macOS 从零一键初始化与启动脚本（幂等安全：不会覆盖已有账号、配置与历史数据）
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SUPPORT="$HOME/Library/Application Support"
PORTAL_DIR="${PS5_PORTAL_DIR:-$SUPPORT/local.console-remote.ps5-portal}"
RELAY_DIR="${PS5_RELAY_DIR:-$SUPPORT/local.console-remote.ps5-ipv6}"
CLOUD_DIR="${PS5_CLOUD_DIR:-$SUPPORT/local.console-remote.ps5-cloud}"
AGENTS_DIR="$HOME/Library/LaunchAgents"
UID_NUM="$(id -u)"

WITH_DDNS=0
for arg in "$@"; do
  case "$arg" in
    --with-ddns) WITH_DDNS=1 ;;
    -h|--help)
      echo "用法: bash scripts/bootstrap-macos.sh [--with-ddns]"
      echo "  --with-ddns  同时安装官方 ddns-go 组件，供动态域名高级功能使用"
      exit 0
      ;;
  esac
done

echo "=========================================="
echo "  PS5 Portal · macOS 一键初始化与部署"
echo "=========================================="
echo

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "[错误] 本安装脚本仅适用于 macOS 家里端主机。" >&2
  exit 1
fi

mkdir -p "$PORTAL_DIR/static" "$RELAY_DIR" "$CLOUD_DIR" "$AGENTS_DIR"
chmod 700 "$PORTAL_DIR" "$RELAY_DIR" "$CLOUD_DIR"

echo "[1/7] 运行环境与公网 IPv6 开箱自检..."
python3 "$REPO_ROOT/scripts/preflight-check.py" || true
echo

echo "[2/7] 初始化 Portal Python 虚拟环境 (.venv)..."
if [[ ! -x "$PORTAL_DIR/.venv/bin/python" ]]; then
  python3 -m venv "$PORTAL_DIR/.venv"
fi
"$PORTAL_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$PORTAL_DIR/.venv/bin/pip" install --quiet -r "$REPO_ROOT/portal/requirements.txt"
echo "      [OK] Flask & Waitress 已就绪"

echo "[3/7] 检查并安装 sing-box 转发内核..."
if [[ ! -x "$CLOUD_DIR/sing-box" ]]; then
  ARCH="$(uname -m)"
  case "$ARCH" in
    arm64|aarch64) SB_ARCH="darwin-arm64" ;;
    x86_64|amd64) SB_ARCH="darwin-amd64" ;;
    *) echo "[错误] 不支持的架构: $ARCH" >&2; exit 1 ;;
  esac
  TMP_SB="$(mktemp -d)"
  trap 'rm -rf "$TMP_SB"' EXIT
  SB_JSON="$(/usr/bin/curl -fsSL https://api.github.com/repos/SagerNet/sing-box/releases/latest)"
  SB_URL="$(python3 - "$SB_ARCH" <<'PY' <<< "$SB_JSON"
import json, sys
arch = sys.argv[1]
data = json.loads(sys.stdin.read())
for a in data.get("assets", []):
    if arch in a["name"] and a["name"].endswith(".tar.gz"):
        print(a["browser_download_url"])
        sys.exit(0)
sys.exit(1)
PY
)"
  echo "      下载 sing-box ($SB_ARCH)..."
  /usr/bin/curl -fsSL -o "$TMP_SB/sing-box.tar.gz" "$SB_URL"
  tar -xzf "$TMP_SB/sing-box.tar.gz" -C "$TMP_SB"
  SB_BIN="$(find "$TMP_SB" -type f -name sing-box | head -n 1)"
  install -m 0755 "$SB_BIN" "$CLOUD_DIR/sing-box"
  rm -rf "$TMP_SB"
  trap - EXIT
fi
echo "      [OK] sing-box: $("$CLOUD_DIR/sing-box" version | head -n 1)"

if [[ "$WITH_DDNS" -eq 1 && ! -x "$PORTAL_DIR/bin/ddns-go" ]]; then
  echo "[3.5/7] 安装可选 ddns-go 组件..."
  bash "$REPO_ROOT/scripts/install-ddns-go.sh"
fi

echo "[4/7] 同步 Portal、Relay 与 Stream Doctor 源码..."
cp "$REPO_ROOT/portal/portal.py" "$PORTAL_DIR/portal.py"
cp "$REPO_ROOT/portal/static/"* "$PORTAL_DIR/static/"
for f in console_target.py ddns_manager.py ipv6_interface.py ipv6-watch.py network_health.py network_monitor.py relay_manager.py relay_status.py usage_tracker.py portal_account.py; do
  cp "$REPO_ROOT/relay/$f" "$RELAY_DIR/$f"
done
cp "$REPO_ROOT/skills/ps5-portal/scripts/stream_doctor.py" "$RELAY_DIR/stream_doctor.py"
chmod +x "$RELAY_DIR/stream_doctor.py" "$RELAY_DIR/ddns_manager.py"

echo "[5/7] 初始化转发配置 (direct.json) 与网页账号 (config.json)..."
if [[ ! -f "$RELAY_DIR/direct.json" ]]; then
  python3 - "$RELAY_DIR" <<'PY'
import json, os, sys
from pathlib import Path
relay = Path(sys.argv[1])
sys.path.insert(0, str(relay))
import ipv6_interface, console_target

_, text = ipv6_interface.active_ipv6_interface()
addrs = list(ipv6_interface._addresses(text))
if not addrs:
    raise SystemExit("[错误] 本机未检测到可用公网 IPv6，请先根据 docs/SETUP_GUIDE.md 检查光猫桥接与路由器 IPv6 设置。")
host_v6 = addrs[0]

devices = console_target.discover()
if devices:
    dev = devices[0]
    ps5_ip, host_id, ps5_name = dev["address"], dev["hostId"], dev["name"]
    print(f"      [OK] 自动发现 PS5: {ps5_name} ({ps5_ip}, ID {host_id})")
else:
    print("      [!] 未在局域网自动发现开机/待机的 PS5，将写入占位配置；")
    print("          请在打开 PS5 远程游玩后，进入网页「设置 → 扫描局域网 PS5」一键绑定。")
    ps5_ip, host_id, ps5_name = "192.168.12.50", "000000000000", "PlayStation 5"

ports = [9295, 9296, 9297, 9302]
inbounds = []
for p in ports:
    inbounds.append({
        "type": "direct",
        "tag": f"ps5-{p}",
        "listen": host_v6,
        "listen_port": p,
        "override_address": ps5_ip,
        "override_port": p,
    })

profile = {
    "log": {"level": "info", "output": str(relay / "connections.log"), "timestamp": True},
    "inbounds": inbounds,
    "outbounds": [{"type": "direct", "tag": "ps5-lan"}],
    "route": {
        "rules": [
            {
                "inbound": [f"ps5-{p}" for p in ports],
                "network": ["tcp", "udp"],
                "ip_cidr": [f"{ps5_ip}/32"],
                "port": ports,
                "source_ip_cidr": ["::/0"],
                "action": "route",
                "outbound": "ps5-lan",
            },
            {"action": "reject", "method": "drop"},
        ]
    },
}
(relay / "direct.json").write_text(json.dumps(profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
os.chmod(relay / "direct.json", 0o600)

settings_path = relay / "console-settings.json"
if not settings_path.exists():
    settings_path.write_text(
        json.dumps({"automatic": True, "hostId": host_id, "name": ps5_name}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.chmod(settings_path, 0o600)
print(f"      [OK] 已生成 {relay / 'direct.json'} (监听公网 IPv6: {host_v6})")
PY
else
  echo "      [跳过] 已存在 $RELAY_DIR/direct.json，保留原配置"
fi

if [[ ! -f "$PORTAL_DIR/config.json" ]]; then
  CRED_FILE="$PORTAL_DIR/initial-credentials.txt"
  "$PORTAL_DIR/.venv/bin/python" -B "$PORTAL_DIR/portal.py" init --root "$PORTAL_DIR" --relay "$RELAY_DIR" --credentials "$CRED_FILE"
  echo "      [重要] 初始网页登录凭据已保存到: $CRED_FILE (权限 0600，登录后建议在网页设置里改密)"
else
  echo "      [跳过] 已存在 $PORTAL_DIR/config.json，保留原网页账号"
fi

echo "[6/7] 注册并启动 macOS 后台 LaunchAgents..."
python3 - "$PORTAL_DIR" "$RELAY_DIR" "$CLOUD_DIR" "$AGENTS_DIR" <<'PY'
import os, plistlib, subprocess, sys
from pathlib import Path

portal_dir, relay_dir, cloud_dir, agents_dir = map(Path, sys.argv[1:5])
py_sys = "/usr/bin/python3"
py_venv = str(portal_dir / ".venv" / "bin" / "python")
uid = os.getuid()

jobs = [
    ("local.console-remote.ps5-ipv6", {
        "Label": "local.console-remote.ps5-ipv6",
        "ProgramArguments": [str(cloud_dir / "sing-box"), "run", "-c", str(relay_dir / "direct.json")],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 15,
        "Umask": 63,
        "WorkingDirectory": str(relay_dir),
        "StandardOutPath": str(relay_dir / "service.log"),
        "StandardErrorPath": str(relay_dir / "service.log"),
    }),
    ("local.console-remote.ps5-ipv6.address-watch", {
        "Label": "local.console-remote.ps5-ipv6.address-watch",
        "ProgramArguments": [py_sys, "-B", str(relay_dir / "ipv6-watch.py")],
        "RunAtLoad": True,
        "StartInterval": 60,
        "Umask": 63,
        "WorkingDirectory": str(relay_dir),
        "StandardOutPath": str(relay_dir / "address-watch.log"),
        "StandardErrorPath": str(relay_dir / "address-watch.log"),
    }),
    ("local.console-remote.ps5-ipv6.console-watch", {
        "Label": "local.console-remote.ps5-ipv6.console-watch",
        "ProgramArguments": [py_sys, "-B", str(relay_dir / "console_target.py"), "tick"],
        "RunAtLoad": True,
        "StartInterval": 30,
        "Umask": 63,
        "WorkingDirectory": str(relay_dir),
        "StandardOutPath": str(relay_dir / "console-watch.log"),
        "StandardErrorPath": str(relay_dir / "console-watch.log"),
    }),
    ("local.console-remote.ps5-ipv6.usage-tracker", {
        "Label": "local.console-remote.ps5-ipv6.usage-tracker",
        "ProgramArguments": [py_sys, "-B", str(relay_dir / "usage_tracker.py"), "tick"],
        "RunAtLoad": True,
        "StartInterval": 30,
        "Umask": 63,
        "WorkingDirectory": str(relay_dir),
        "StandardOutPath": str(relay_dir / "usage-tracker.log"),
        "StandardErrorPath": str(relay_dir / "usage-tracker.log"),
    }),
    ("local.console-remote.ps5-ipv6.network-health", {
        "Label": "local.console-remote.ps5-ipv6.network-health",
        "ProgramArguments": [py_sys, "-B", str(relay_dir / "network_health.py"), "tick"],
        "RunAtLoad": True,
        "StartInterval": 300,
        "Umask": 63,
        "WorkingDirectory": str(relay_dir),
        "StandardOutPath": str(relay_dir / "network-health.log"),
        "StandardErrorPath": str(relay_dir / "network-health.log"),
    }),
    ("local.console-remote.ps5-portal", {
        "Label": "local.console-remote.ps5-portal",
        "ProgramArguments": [py_venv, "-B", str(portal_dir / "portal.py"), "serve"],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "Umask": 63,
        "WorkingDirectory": str(portal_dir),
        "StandardOutPath": str(portal_dir / "service.log"),
        "StandardErrorPath": str(portal_dir / "service.log"),
    }),
]

for label, cfg in jobs:
    plist = agents_dir / f"{label}.plist"
    if not plist.exists():
        plist.write_bytes(plistlib.dumps(cfg, fmt=plistlib.FMT_XML))
        os.chmod(plist, 0o600)
        subprocess.run(["/bin/launchctl", "bootstrap", f"gui/{uid}", str(plist)], capture_output=True)
        print(f"      [新装并启动] {label}")
    else:
        subprocess.run(["/bin/launchctl", "kickstart", "-k", f"gui/{uid}/{label}"], capture_output=True)
        print(f"      [已存在，已重载] {label}")
PY

echo "[7/7] 验收 Web 控制台与转发状态..."
sleep 2
HTTP_CODE="$(/usr/bin/curl --noproxy "*" -sS -o /dev/null -w "%{http_code}" http://127.0.0.1:8785/ || echo 000)"
if [[ "$HTTP_CODE" == "200" ]]; then
  echo "      [OK] Web 控制台已就绪: http://127.0.0.1:8785/"
else
  echo "      [!!] Web 控制台暂未返回 200 (HTTP $HTTP_CODE)，请查看日志: $PORTAL_DIR/service.log" >&2
  exit 1
fi

echo
echo "安装与启动完成！接下来请按顺序完成："
echo "  1. 浏览器打开 http://127.0.0.1:8785/（查看右上角「? 连接指南」了解 PS5 / PXPlay / Chiaki-ng 填法）"
echo "  2. 如需给 AI Agent 安装本 Skill，运行: bash scripts/install-skills.sh"
echo "  3. 完整图文/排障指南见: docs/SETUP_GUIDE.md"
