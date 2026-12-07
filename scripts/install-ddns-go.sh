#!/usr/bin/env bash
# 安装官方最新版 jeessy2/ddns-go 二进制到 ps5-portal 本地运行目录（无需 Homebrew）
set -euo pipefail

PORTAL_DIR="${PS5_PORTAL_DIR:-$HOME/Library/Application Support/local.console-remote.ps5-portal}"
DEST_DIR="$PORTAL_DIR/bin"
mkdir -p "$DEST_DIR"

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

ARCH="$(uname -m)"
case "$ARCH" in
  arm64|aarch64) TARGET_ARCH="arm64" ;;
  x86_64|amd64) TARGET_ARCH="x86_64" ;;
  *) echo "不支持的 CPU 架构: $ARCH" >&2; exit 1 ;;
esac

echo "[1/3] 查询 jeessy2/ddns-go 最新 Release ($TARGET_ARCH)..."
RELEASE_JSON="$(/usr/bin/curl -fsSL https://api.github.com/repos/jeessy2/ddns-go/releases/latest)"
ASSET_LINE="$(python3 - "$TARGET_ARCH" <<'PY' <<< "$RELEASE_JSON"
import json, sys
arch = sys.argv[1]
data = json.loads(sys.stdin.read())
for a in data.get("assets", []):
    name = a["name"].lower()
    if "darwin" in name and arch in name and name.endswith(".tar.gz"):
        print(data["tag_name"], a["browser_download_url"])
        sys.exit(0)
sys.exit(1)
PY
)"

TAG="$(echo "$ASSET_LINE" | awk '{print $1}')"
URL="$(echo "$ASSET_LINE" | awk '{print $2}')"

echo "[2/3] 下载 ddns-go $TAG ..."
/usr/bin/curl -fsSL -o "$TMP_DIR/ddns-go.tar.gz" "$URL"
tar -xzf "$TMP_DIR/ddns-go.tar.gz" -C "$TMP_DIR"

echo "[3/3] 安装到 $DEST_DIR/ddns-go ..."
install -m 0755 "$TMP_DIR/ddns-go" "$DEST_DIR/ddns-go"
"$DEST_DIR/ddns-go" -v
echo "[✓] ddns-go 安装完成"
