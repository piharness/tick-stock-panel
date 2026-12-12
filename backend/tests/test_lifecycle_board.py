"""盘后预计算面板：命中、失效、以及「命中时真的没重算」。

这三条覆盖面板的三种命运：
  1. 算完能读回来，且 payload 与现场算一致（只差 breadth）；
  2. index parquet 变了 ⇒ 整块作废，回落到现场算（不许拿旧面板冒充当前）；
  3. 命中时不构造任何 `Lifecycle`（否则「预计算」只是多了一次 IO）。
"""
from __future__ import annotations

import json
from datetime import date, timedelta

import numpy as np
import polars as pl
import pytest

from app.services import lifecycle_board as lb
from app.services import market_breadth
from app.services import market_lifecycle as ml


def _prices() -> list[float]:
    return (
        [100.0] * 10
        + list(np.linspace(100, 200, 400))
        + list(np.linspace(200, 120, 150))
        + list(np.linspace(120, 190, 250))
        + list(np.linspace(190, 185, 60))
    )


def _write_index(root, symbol: str, prices: list[float]) -> None:
    target = root / "index_history"
    target.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "date": [date(2015, 1, 1) + timedelta(days=i) for i in range(len(prices))],
        "close": prices,
    }).write_parquet(target / f"{symbol}.parquet")


@pytest.fixture()
def board_dir(tmp_path):
    """两个指数（互为对照）——面板只需要它们就能覆盖 10 个组合。"""
    _write_index(tmp_path, "000001.SH", _prices())
    _write_index(tmp_path, "000905.SH", list(np.array(_prices()) * 0.6))
    ml._CACHE.clear()
    lb._MEMO.clear()
    yield tmp_path
    ml._CACHE.clear()
    lb._MEMO.clear()


def test_board_covers_symbols_and_roundtrips(board_dir):
    out = lb.build(board_dir)
    assert out["entries"] == 2 * len(lb.BOARD_THRESHOLDS)
    doc = lb.load(board_dir)
    assert doc is not None and doc["version"] == lb.SCHEMA_VERSION
    assert len(doc["boards"]) == out["entries"]
    # 每个指数都用自己的对照指数（上证 ↔ 中证500），不能自己比自己
    for key, entry in doc["boards"].items():
        assert entry["peer"] != entry["symbol"]
        assert key == lb.entry_key(entry["symbol"], entry["peer"], entry["threshold"])
    # breadth 不进面板（它跟着 enriched 分区走，不能跟 index parquet 一起冻住）
    assert all(e["payload"]["breadth"] is None for e in doc["boards"].values())


def test_board_hit_serves_from_disk_without_rebuilding(board_dir, monkeypatch):
    lb.build(board_dir)
    lb._MEMO.clear()
    ml._CACHE.clear()

    # 命中就不许再进构造器：一次 Lifecycle 都不该建（连对照指数那次也不该）
    def _boom(*_a, **_k):
        raise AssertionError("面板命中却还在构造 Lifecycle")

    monkeypatch.setattr(ml, "Lifecycle", _boom)
    monkeypatch.setattr(market_breadth, "snapshot", lambda _d: {"as_of": "sentinel"})

    payload = ml.build(board_dir, "000001.SH", peer="000905.SH", threshold=0.25)
    assert payload["available"] is True
    assert payload["symbol"] == "000001.SH"
    # breadth 不在面板里，必须在请求时补上
    assert payload["breadth"] == {"as_of": "sentinel"}


def test_board_is_invalidated_when_the_parquet_changes(board_dir):
    lb.build(board_dir)
    assert lb.lookup(board_dir, "000001.SH", "000905.SH", 0.25) is not None

    _write_index(board_dir, "000001.SH", _prices() + [185.0] * 5)  # size 变 ⇒ stat 变

    assert lb.lookup(board_dir, "000001.SH", "000905.SH", 0.25) is None
    # 回落现场算，结果仍然可用（面板只是加速，不是唯一来源）
    lb._MEMO.clear()
    ml._CACHE.clear()
    payload = ml.build(board_dir, "000001.SH", peer="000905.SH", threshold=0.25)
    assert payload["available"] is True


def test_board_rejects_other_schema_versions(board_dir):
    lb.build(board_dir)
    path = lb.board_path(board_dir)
    # 用 json 改写而不是字符串替换：版本号会变（v1→v2 加过 inputs.code），
    # 写死 '"version":1' 的替换在升版当天就变成空操作，测试反而看不出东西。
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["version"] = lb.SCHEMA_VERSION + 1
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    lb._MEMO.clear()
    assert lb.load(board_dir) is None
