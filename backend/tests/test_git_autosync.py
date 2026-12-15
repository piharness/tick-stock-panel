"""回归测试：`scripts/git_autosync.py` 的提交/推送/快照判据。

背景（2026-11-28）：这台机器的 WorkBuddy 要频繁切换账号，切换后会话与账号配置
重置，于是"要不要提交"这个判断每次都要重做，而且**没人在场时不会被做**
（2026-11-28 11:52 的 FinalStop 记录里，最后一条助手消息的结尾就是「要提交吗？」）。
本仓提交者只有 AI agent；2026-12-15 起主 agent 从 WorkBuddy 切换为 DSH，
状态目录改为 `.dsh/autosync`，Stop 钩子改为 `~/.dsh/hooks.json`。

判据：
  1. 有改动 → 提交，消息优先取 `.dsh/autosync/commit-msg.txt`，取完即消费；
  2. 无改动 → 不制造空提交（Stop 与 FinalStop 背靠背触发，靠签名去重）；
  3. 合并/变基/冲突/游离 HEAD → **不提交**，但**要写快照**（守卫拦的是 main 的
     整洁，不该连内容留存也拦掉）；
  4. 命中密钥 → 不提交、快照仍在、文件原样留在盘上；
  5. 超过 20 MB 的未跟踪文件 → 跳过并点名，不拖累其余改动；
  6. 无远端 → 仍提交，只是不推送；
  7. DSH hooks 安装器幂等，`--uninstall` 只摘自己那段，不动 PreToolUse 等别人的条目；
  8. **本仓的 post-commit 必须已安装** —— `.git/hooks/` 不随仓库分发，这是唯一
     的"换机器后忘了装"检测点。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import git_autosync as autosync  # noqa: E402
import install_git_hooks as installer  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]

#: 运行时拼出来，避免测试文件自己命中密钥规则（它会被 autosync 扫描并拒绝提交）。
AWS_LIKE = "AKIA" + "ABCDEFGHIJKLMNOP"


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True,
        text=True, encoding="utf-8", errors="replace",
    )
    return res.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "r"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "t")
    # 真实仓库里 `.dsh/` 已被忽略；临时仓库必须同样处理，否则状态文件自己会被提交
    (root / ".gitignore").write_text(".dsh/\n", encoding="utf-8")
    (root / "seed.txt").write_text("seed\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "init")
    monkeypatch.chdir(root)
    return root


def _sync(repo: Path, **kwargs) -> autosync.Outcome:
    kwargs.setdefault("push_enabled", False)
    found = autosync.discover()
    assert found is not None
    return autosync.sync(found, **kwargs)


def test_clean_repo_makes_no_commit(repo: Path):
    before = _git(repo, "rev-parse", "HEAD")

    outcome = _sync(repo)

    assert outcome.state == "clean"
    assert _git(repo, "rev-parse", "HEAD") == before, "干净工作区不该制造空提交"


def test_dirty_tree_is_committed(repo: Path):
    (repo / "notes.md").write_text("结论\n", encoding="utf-8")

    outcome = _sync(repo)

    assert outcome.state == "committed"
    assert outcome.commit and len(outcome.commit) == 40
    assert _git(repo, "status", "--porcelain") == ""
    assert _git(repo, "log", "-1", "--pretty=%s").startswith("chore(autosync):")
    assert "Signed-off-by" in _git(repo, "log", "-1", "--pretty=%B")


def test_intent_message_is_used_and_consumed(repo: Path):
    (repo / "notes.md").write_text("x\n", encoding="utf-8")
    intent = repo / ".dsh" / "autosync" / "commit-msg.txt"
    intent.parent.mkdir(parents=True)
    intent.write_text("feat(probe): 换成同列口径\n\n正文\n", encoding="utf-8")

    outcome = _sync(repo)

    assert outcome.state == "committed"
    assert _git(repo, "log", "-1", "--pretty=%s") == "feat(probe): 换成同列口径"
    assert not intent.exists(), "消息用过就该消费掉，否则下次会重复挂在别的提交上"


def test_second_sync_is_noop(repo: Path):
    (repo / "notes.md").write_text("x\n", encoding="utf-8")
    _sync(repo)
    head = _git(repo, "rev-parse", "HEAD")

    outcome = _sync(repo)

    assert outcome.state == "clean"
    assert _git(repo, "rev-parse", "HEAD") == head


def test_dedupe_skips_back_to_back_hook_runs(repo: Path):
    """Stop 与 FinalStop 会在同一秒各触发一次，第二次必须是空转。"""
    (repo / "notes.md").write_text("x\n", encoding="utf-8")
    first = _sync(repo, dedupe=True)
    assert first.state == "committed"

    second = _sync(repo, dedupe=True)

    assert second.state == "deduped"
    assert second.commit is None


def test_secret_blocks_commit_but_still_snapshots(repo: Path):
    (repo / "leak.py").write_text(f'KEY = "{AWS_LIKE}"\n', encoding="utf-8")
    head = _git(repo, "rev-parse", "HEAD")

    outcome = _sync(repo)

    assert outcome.blocked and outcome.state == "blocked:commit"
    assert any("密钥" in note for note in outcome.notes)
    assert _git(repo, "rev-parse", "HEAD") == head, "命中密钥绝不能进历史"
    assert (repo / "leak.py").exists(), "也不许为了干净而删文件"
    assert autosync.git(repo, "rev-parse", "-q", "--verify", autosync.CHECKPOINT_REF), (
        "被守卫拦下时，内容仍必须落到快照里"
    )


def test_oversized_untracked_is_skipped_not_fatal(repo: Path):
    (repo / "notes.md").write_text("x\n", encoding="utf-8")
    big = repo / "blob.bin"
    with big.open("wb") as fh:
        fh.truncate(autosync.MAX_FILE_BYTES + 1)

    outcome = _sync(repo)

    assert outcome.state == "committed:partial"
    assert "blob.bin" in outcome.skipped
    tracked = _git(repo, "ls-files")
    assert "blob.bin" not in tracked
    assert "notes.md" in tracked, "大文件只该拖累自己"


def test_merge_in_progress_blocks_but_snapshots(repo: Path):
    (repo / ".git" / "MERGE_HEAD").write_text(_git(repo, "rev-parse", "HEAD") + "\n", encoding="utf-8")
    (repo / "notes.md").write_text("x\n", encoding="utf-8")
    head = _git(repo, "rev-parse", "HEAD")

    outcome = _sync(repo)

    assert outcome.blocked and "合并" in outcome.state
    assert _git(repo, "rev-parse", "HEAD") == head
    assert outcome.checkpoint, "合并中不提交，但快照必须写"


def test_checkpoint_does_not_touch_index_or_head(repo: Path):
    (repo / "notes.md").write_text("x\n", encoding="utf-8")
    before_status = _git(repo, "status", "--porcelain")
    before_head = _git(repo, "rev-parse", "HEAD")

    sha = autosync.checkpoint(autosync.discover(), reason="test")

    assert sha
    assert _git(repo, "rev-parse", "HEAD") == before_head
    assert _git(repo, "status", "--porcelain") == before_status, (
        "快照用临时 index，绝不能把工作区的东西顺手暂存了"
    )


def test_checkpoint_chain_holds_only_snapshots(repo: Path):
    """快照的父提交必须是上一个快照 —— 挂到 HEAD 上会把 main 的历史串进来。"""
    (repo / "a.txt").write_text("1\n", encoding="utf-8")
    first = autosync.checkpoint(autosync.discover(), reason="t1")
    (repo / "b.txt").write_text("2\n", encoding="utf-8")
    second = autosync.checkpoint(autosync.discover(), reason="t2")

    assert first and second
    assert _git(repo, "rev-parse", f"{second}^") == first
    assert int(_git(repo, "rev-list", "--count", autosync.CHECKPOINT_REF)) == 2, (
        "链里只能有快照，不能带主线历史"
    )


def test_prune_keeps_the_newest_not_the_oldest(repo: Path):
    root = autosync.discover()
    for index in range(5):
        (repo / "n.txt").write_text(f"{index}\n", encoding="utf-8")
        assert autosync.checkpoint(root, reason=f"t{index}")

    autosync._prune(root, keep=2)

    assert int(_git(repo, "rev-list", "--count", autosync.CHECKPOINT_REF)) == 2
    assert _git(repo, "show", f"{autosync.CHECKPOINT_REF}:n.txt").strip() == "4", (
        "裁剪必须丢旧的、留新的"
    )


def test_push_is_skipped_without_remote(repo: Path):
    (repo / "notes.md").write_text("x\n", encoding="utf-8")

    outcome = _sync(repo, push_enabled=True)

    assert outcome.state == "committed"
    assert outcome.pushed is None
    assert any("无远端" in note for note in outcome.notes)


def test_linked_worktree_is_refused(repo: Path, tmp_path: Path, monkeypatch):
    other = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", str(other), "-b", "side")
    monkeypatch.chdir(other)

    outcome = autosync.sync(autosync.discover(), push_enabled=False)

    assert outcome.state == "blocked:linked-worktree"
    assert not outcome.checkpoint, "别在别人的检出里写快照"


def test_install_writes_both_hooks_and_is_idempotent(repo: Path):
    ok, message = installer.install(repo)
    assert ok, message
    assert (repo / ".git" / "hooks" / "pre-commit").is_file()
    assert (repo / ".git" / "hooks" / "post-commit").is_file()
    assert installer.install(repo)[1] == installer.UP_TO_DATE


def test_post_commit_hook_pushes_quietly_when_nothing_to_do(repo: Path):
    """没有远端时 post-commit 必须静默成功 —— 钩子失败绝不能打断提交。"""
    installer.install(repo)
    hook = repo / ".git" / "hooks" / "post-commit"

    completed = subprocess.run(
        ["sh", str(hook)], cwd=repo, capture_output=True, text=True,
        env={"PATH": "/nonexistent"},
    )

    assert completed.returncode == 0
    assert completed.stdout == ""


def test_dsh_hook_install_is_idempotent_and_reversible(repo: Path, monkeypatch, tmp_path: Path):
    hooks = tmp_path / "hooks.json"
    hooks.write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {"matcher": "", "hooks": [{"type": "command", "command": "echo browser-guard"}]}
                    ],
                    "Stop": [
                        {"matcher": "", "hooks": [{"type": "command", "command": "echo other-stop"}]}
                    ],
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(autosync, "DSH_HOOKS_PATH", hooks)

    ok, message = autosync.install_dsh_hook(autosync.discover())
    assert ok, message
    first = hooks.read_text(encoding="utf-8")
    data = json.loads(first)
    assert "browser-guard" in first and "other-stop" in first, "别人的条目必须原样保留"
    ours = [g for g in data["hooks"]["Stop"] if autosync._ours(g)]
    assert len(ours) == 1
    assert autosync.DSH_HOOK_MARKER in ours[0]["hooks"][0]["command"]
    assert "python.exe" in ours[0]["hooks"][0]["command"]

    ok, message = autosync.install_dsh_hook(autosync.discover())
    assert ok and "已是最新" in message
    assert hooks.read_text(encoding="utf-8") == first

    ok, message = autosync.uninstall_dsh_hook()
    assert ok, message
    after = json.loads(hooks.read_text(encoding="utf-8"))
    assert not any(autosync._ours(g) for g in after["hooks"].get("Stop", []))
    assert "other-stop" in hooks.read_text(encoding="utf-8")
    assert "browser-guard" in hooks.read_text(encoding="utf-8")


def test_dsh_hook_refuses_to_overwrite_broken_json(repo: Path, monkeypatch, tmp_path: Path):
    hooks = tmp_path / "hooks.json"
    hooks.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(autosync, "DSH_HOOKS_PATH", hooks)

    ok, message = autosync.install_dsh_hook(autosync.discover())

    assert not ok and "hooks.json" in message
    assert hooks.read_text(encoding="utf-8") == "{not json", "坏配置必须原样保留，不能静默覆盖"


def test_dsh_stop_hook_scopes_to_this_repo():
    sys.path.insert(0, str(REPO_ROOT / "scripts" / "dsh_hooks"))
    import stop_autosync  # noqa: E402

    root = autosync.discover()
    assert root is not None
    assert stop_autosync._is_this_repo(str(root.root)) is True
    assert stop_autosync._is_this_repo(str(root.root / "backend")) is True
    assert stop_autosync._is_this_repo(str(root.root / ".worktrees" / "x")) is False
    assert stop_autosync._is_this_repo("C:/some/other/project") is False
    assert stop_autosync._is_this_repo("") is False


# ── 换机器后忘了装钩子：靠这条测试抓 ────────────────────────────────


def test_this_repos_hooks_are_installed_and_current():
    if not (REPO_ROOT / ".git").exists():
        pytest.skip("不是 git 工作区")
    for name, template in (("pre-commit", installer.HOOK_TEMPLATE),
                           ("post-commit", installer.POST_COMMIT_TEMPLATE)):
        hook = REPO_ROOT / ".git" / "hooks" / name
        if not hook.is_file():
            pytest.fail(f"{name} 钩子未安装：运行 `python scripts/git_autosync.py --install`")
        if hook.read_text(encoding="utf-8") != template.format(marker=installer.MARKER):
            pytest.fail(f"{name} 钩子已过期：运行 `python scripts/git_autosync.py --install`")
