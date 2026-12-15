#!/usr/bin/env python
"""DSH Stop 钩子：把本仓未提交的改动交给 `scripts/git_autosync.py --hook`。

由 `~/.dsh/hooks.json` 的 `Stop` 段调用（`scripts/git_autosync.py --install`
写入，DSH 的 `dsh-hooks-claude-code` 桥负责触发）。桥会把事件 JSON 写到
stdin，并以会话工作区为 cwd 运行。

- 只在会话 cwd 位于本仓（且不在 `.worktrees/` 下）时触发，别的项目收尾不误碰。
- **恒 exit 0**：钩子失败绝不能打断用户会话；真实结果看
  `.dsh/autosync/autosync.log` 与 `git status`。
- 2026-12-15 从 WorkBuddy `~/.wb-switch/hook.sh` 的 Stop 段迁移而来；旧钩子
  仍可调用 `git_autosync.py --hook`，作为回退保留。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))


def _session_cwd(payload: dict) -> str:
    cwd = payload.get("cwd") or ""
    if not cwd:
        cwd = os.environ.get("CLAUDE_PROJECT_DIR") or os.environ.get("PWD") or ""
    return str(cwd)


def _is_this_repo(cwd: str) -> bool:
    if not cwd:
        return False
    try:
        cwd_path = Path(cwd).resolve()
        root = REPO_ROOT.resolve()
    except OSError:
        return False
    if cwd_path != root and root not in cwd_path.parents:
        return False
    # linked worktree 由主检出处理；它的 autosync 会主动拒绝提交
    return ".worktrees" not in cwd_path.parts


def main() -> int:
    try:
        raw = sys.stdin.read()
    except (OSError, ValueError):
        raw = ""
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    if not _is_this_repo(_session_cwd(payload)):
        return 0
    try:
        os.chdir(REPO_ROOT)
        import git_autosync

        git_autosync.main(["--hook"])
    except Exception:  # noqa: BLE001 — 钩子失败不能打断会话
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
