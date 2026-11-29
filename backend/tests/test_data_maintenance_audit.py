"""`scripts/data_maintenance_audit.py` 的不变量。

这份脚本的价值全在「它敢说自己的表是错的」上，所以它自己也得被测。
下面四条对应四种真实的错法：

1. key 与 path 写反（`Asset(".backtest_matrix_cache", "backtest_matrix_cache", ...)`）——
   脚本会报「登记了但盘上不存在」，但那句话混在 44 行里很容易被略过。
2. 月分区读不出 `date` 时不能拿旧日分区当最新日 —— 否则「本月已入库」被判成落后一整月。
3. 容量声明与实测分叉（512 MB 的 cap，盘上 950 MB）不能仍然是绿的。
4. 覆盖率必须来自磁盘枚举，而不是遍历登记表自己。
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import data_maintenance_audit as dma  # noqa: E402


def test_registry_keys_and_paths_are_unique_and_path_like():
    keys = [a.key for a in dma.REGISTRY]
    paths = [a.path for a in dma.REGISTRY]
    assert len(keys) == len(set(keys)), "key 重名：--only 过滤与 API_MAP 会串"
    assert len(paths) == len(set(paths)), "同一个目录被登记两次 = 两个真相点"
    for a in dma.REGISTRY:
        # 点号前缀属于「盘上的名字」，不属于 key：写反了 coverage() 就会双报一次
        assert not a.key.startswith("."), f"{a.key}: key 不该带点号前缀"
        assert "/" not in a.path and "\\" not in a.path, f"{a.path}: 只登记 data/ 下一层"
        assert a.retention_kind in {"prune", "cap", "overwrite", "none"}
        assert a.cadence in {"session", "session_lag1", "weekly", "monthly",
                             "ondemand", "runtime"}


def test_partition_day_recognizes_day_and_one_file_layouts(tmp_path):
    day = tmp_path / "day"
    (day / "date=2026-11-25").mkdir(parents=True)
    (day / "date=2026-11-27").mkdir()
    assert dma._partition_day(day) == date(2026, 11, 27)

    one_file = tmp_path / "one"
    one_file.mkdir()
    (one_file / "date=2026-11-26.json").write_text("{}", encoding="utf-8")
    assert dma._partition_day(one_file) == date(2026, 11, 26)


def test_month_partition_it_cannot_read_falls_back_to_none(tmp_path):
    """月分区比日分区新、又读不出里面的 date ⇒ 必须返回 None（弱证据），
    不能退回旧日分区 —— 那会把「本月已入库」报成落后一整月（实测 20 个交易日）。"""
    root = tmp_path / "monthly"
    (root / "date=2026-11-05").mkdir(parents=True)
    (root / "date=2026-11").mkdir()
    (root / "date=2026-11" / "part.parquet").write_bytes(b"not a parquet")
    assert dma._partition_day(root) is None


def test_cap_violation_is_not_green():
    asset = dma.Asset(
        "k", "k", "容量越界样本", "runtime", "x", dma.LAZY,
        "无", "none", "无", "none", "cap", "cap", "", cap_mb=512,
    )
    obs = dma.Observed(asset=asset, exists=True, files=3, size_mb=949.6)
    level, reason = dma.verdict(obs)
    assert level == "橙", f"绿着满盘是最贵的一种绿，实际 {level}"
    assert "512" in reason and "950" in reason


def test_cap_within_limit_keeps_base_level():
    asset = dma.Asset(
        "k", "k", "容量合规样本", "runtime", "x", dma.LAZY,
        "无", "none", "无", "none", "cap", "cap", "", cap_mb=512,
    )
    obs = dma.Observed(asset=asset, exists=True, files=3, size_mb=400.0)
    assert dma.verdict(obs)[0] == "灰"


def test_coverage_comes_from_disk_not_from_registry(tmp_path, monkeypatch):
    """盘上多一个没人认识的目录，必须被算成「待决策」，而不是不存在。"""
    (tmp_path / "kline_daily").mkdir()
    (tmp_path / "kline_daily" / "x.txt").write_text("x", encoding="utf-8")
    (tmp_path / "mystery_asset").mkdir()
    (tmp_path / "mystery_asset" / "big.bin").write_bytes(b"0" * (2 * 1048576))
    (tmp_path / "_diag_scratch").mkdir()
    (tmp_path / "_diag_scratch" / "big.bin").write_bytes(b"0" * (2 * 1048576))
    (tmp_path / "empty_dir").mkdir()

    fake = dma.Asset("kline_daily", "kline_daily", "日K", "session",
                     "x", dma.PIPELINE, "无", "none", "无", "none", "x", "none", "")
    monkeypatch.setattr(dma, "REGISTRY", (fake,))
    monkeypatch.setattr(dma, "DATA", tmp_path)

    cov = dma.coverage()
    assert cov["registered"] == 1
    assert cov["on_disk"] == 4
    assert [t[0] for t in cov["unknown"]] == ["mystery_asset"]
    assert cov["scratch_n"] == 1
    assert cov["empty"] == ["empty_dir"]


def _obs(key, level, cap_mb=None, holes=(), update=dma.PIPELINE, behind=0):
    asset = dma.Asset(key, key, key, "session", "x", update,
                      "无", "none", "无", "none", "x", "none", "", cap_mb=cap_mb)
    size = (cap_mb * 2) if cap_mb else 1.0
    return (level, f"reason-{key}"), dma.Observed(
        asset=asset, exists=True, files=1, size_mb=size,
        behind=behind, holes=list(holes))


def test_breaches_separate_contract_from_warning():
    scored = [
        _obs("red", "红"),
        _obs("cap", "橙", cap_mb=512),
        _obs("holed_auto", "黄", holes=[date(2026, 11, 24)]),
        _obs("holed_manual", "黄", holes=[date(2026, 11, 24)],
             update=dma.MANUAL),
        _obs("holed_behind", "红", holes=[date(2026, 11, 24)], behind=2),
        _obs("green", "绿"),
    ]
    b = dma.breaches(scored, [("mystery", 1, 2.0)])
    assert b["red"] == ["red", "holed_behind"]
    assert b["cap"] == ["cap"]
    assert b["unregistered"] == ["mystery"]
    # 只有「自动链路 + 落后=0 + 有洞」才进警示：手动的不算，已落后(红)的不重复算
    assert b["holed"] == ["holed_auto"]

