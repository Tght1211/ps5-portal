#!/usr/bin/env bash
# 将本仓库内的 Skill 软链安装到本地各 AI Agent 目录
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SKILL_SRC="$REPO_ROOT/skills/ps5-portal"

for target_dir in "$HOME/.agents/skills" "$HOME/.claude/skills" "$HOME/.codex/skills"; do
  if [ -d "$target_dir" ]; then
    ln -sfn "$SKILL_SRC" "$target_dir/ps5-portal"
    echo "[✓] Linked $target_dir/ps5-portal -> $SKILL_SRC"
  fi
done
