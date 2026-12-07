#!/usr/bin/env bash
# 将仓库中的 Web 与 Relay 源码部署到本地运行时目录（完整保留个人账号、配置、SQLite 与历史数据）
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PORTAL_DIR="${PS5_PORTAL_DIR:-$HOME/Library/Application Support/local.console-remote.ps5-portal}"
RELAY_DIR="${PS5_RELAY_DIR:-$HOME/Library/Application Support/local.console-remote.ps5-ipv6}"

mkdir -p "$PORTAL_DIR/static" "$RELAY_DIR"

echo "[1/3] 同步 Web Portal 源码到 $PORTAL_DIR ..."
cp "$REPO_ROOT/portal/portal.py" "$PORTAL_DIR/portal.py"
cp "$REPO_ROOT/portal/static/"* "$PORTAL_DIR/static/"

echo "[2/3] 同步 Relay 辅助脚本与 Stream Doctor 诊断引擎到 $RELAY_DIR ..."
for f in console_target.py ddns_manager.py ipv6_interface.py ipv6-watch.py network_health.py network_monitor.py relay_manager.py relay_status.py usage_tracker.py portal_account.py; do
  cp "$REPO_ROOT/relay/$f" "$RELAY_DIR/$f"
done
cp "$REPO_ROOT/skills/ps5-portal/scripts/stream_doctor.py" "$RELAY_DIR/stream_doctor.py"
chmod +x "$RELAY_DIR/stream_doctor.py"

echo "[3/3] 重启本地 ps5-portal LaunchAgent ..."
UID_NUM="$(id -u)"
if launchctl list local.console-remote.ps5-portal >/dev/null 2>&1; then
  launchctl kickstart -k "gui/$UID_NUM/local.console-remote.ps5-portal"
  echo "[✓] 已重启 local.console-remote.ps5-portal"
else
  echo "[!] 未检测到运行中的 local.console-remote.ps5-portal LaunchAgent，已跳过重启"
fi
