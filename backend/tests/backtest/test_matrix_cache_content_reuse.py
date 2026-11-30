"""矩阵缓存: 发布代际变了但内容没变时, 不该重建 90 秒。

背景: 缓存 key 里带 enriched 发布代际, 而它是每次写盘换的一个 UUID —— 收盘后重启
会重发布一次同日分区 (价格没变, quote_ts 变了), 代际照样变, 于是每次重启都全量重建。
判定改成"变更起点不早于缓存末日 + 末日分区在矩阵用列上内容一致"。
"""
from __future__ import annotations

from datetime import date

import polars as pl

from app.backtest.matrix import load_market_data_matrix_from_parquet

DAYS = (date(2026, 11, 26), date(2026, 11, 27), date(2026, 11, 30))
FIELDS = frozenset({"amount", "raw_close"})


def _rows(closes: dict[str, list[float]]) -> pl.DataFrame:
    rows = []
    for symbol, values in closes.items():
        for day, close in zip(DAYS, values, strict=True):
            rows.append({
                "symbol": symbol, "date": day,
                "open": close, "high": close, "low": close, "close": close,
                "volume": 1000.0, "amount": close * 1000.0,
                "raw_close": close, "raw_high": close, "raw_low": close,
                "quote_ts": 1764500000000,      # 每次都变: 不该影响内容指纹
            })
    return pl.DataFrame(rows).sort(["symbol", "date"])


def _write(root, panel: pl.DataFrame) -> None:
    for day in DAYS:
        folder = root / f"date={day.isoformat()}"
        folder.mkdir(parents=True, exist_ok=True)
        panel.filter(pl.col("date") == day).write_parquet(folder / "part.parquet")


def _load(root, cache_root, *, generation: str, changed_from: date | None):
    return load_market_data_matrix_from_parquet(
        root, DAYS[0], DAYS[-1],
        field_columns=FIELDS,
        cache_root=cache_root,
        source_generation=generation,
        source_changed_from=changed_from,
    )


def _prepare(tmp_path):
    root = tmp_path / "kline_daily_enriched"
    _write(root, _rows({"000001.SZ": [10.0, 10.5, 11.0], "600000.SH": [20.0, 20.2, 20.5]}))
    return root, tmp_path / "matrix_cache"


def test_generation_bump_with_unchanged_content_reuses_cache(tmp_path):
    """收盘重发布: 代际换了, 但矩阵用列一个值没变 ⇒ 复用, 不重建。"""
    root, cache_root = _prepare(tmp_path)

    first = _load(root, cache_root, generation="g1", changed_from=DAYS[-1])
    assert first.cache_status == "built"

    second = _load(root, cache_root, generation="g2", changed_from=DAYS[-1])

    assert second.cache_status == "exact", "内容相同不应重建"
    assert str(second.cache_path) == str(first.cache_path)


def test_generation_bump_without_changed_from_rebuilds(tmp_path):
    """拿不到变更起点时必须重建 (fail-closed), 不能假设"只有末日变了"。"""
    root, cache_root = _prepare(tmp_path)
    _load(root, cache_root, generation="g1", changed_from=DAYS[-1])

    again = _load(root, cache_root, generation="g2", changed_from=None)

    assert again.cache_status == "built"


def test_generation_bump_touching_history_rebuilds(tmp_path):
    """变更起点早于缓存末日 ⇒ 历史分区可能被重写, 即使末日内容一致也要重建。"""
    root, cache_root = _prepare(tmp_path)
    _load(root, cache_root, generation="g1", changed_from=DAYS[-1])

    again = _load(root, cache_root, generation="g2", changed_from=DAYS[0])

    assert again.cache_status == "built"


def test_generation_bump_with_changed_close_rebuilds(tmp_path):
    """末日收盘价真的变了 ⇒ 必须重建, 否则矩阵会拿旧价跑回测。"""
    root, cache_root = _prepare(tmp_path)
    _load(root, cache_root, generation="g1", changed_from=DAYS[-1])

    # 同一批日期重写, 只把最后一天 000001.SZ 的收盘改掉
    panel = _rows({"000001.SZ": [10.0, 10.5, 11.8], "600000.SH": [20.0, 20.2, 20.5]})
    _write(root, panel)

    again = _load(root, cache_root, generation="g2", changed_from=DAYS[-1])

    assert again.cache_status == "built"
    assert tuple(again.symbols) == ("000001.SZ", "600000.SH")
    index = again.symbols.index("000001.SZ")
    time_id = list(again.timestamp_labels).index(DAYS[-1].isoformat())
    assert again.close[time_id, index] == 11.8
