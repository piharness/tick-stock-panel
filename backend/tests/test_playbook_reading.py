"""套路裁决（playbook）—— 读数口径与批量读的等价性。

这一层守的是「优化没有改读数」：
  1. 批量 scan 按**源文件**归属日期，涨停池文件里没有 date 列也必须分对；
  2. 日K只按 (日期, 代码) 取需要的组合，但取到的 open/close 与逐文件读一致；
  3. 四量、1进2、次日溢价、开源系席位溢价的口径不变；
  4. 指纹对新分区敏感（新数据必须导致缓存失效）。
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest

from app.services import data_fingerprint
from app.services import playbook as pb

D1 = date(2026, 11, 2)
D2 = date(2026, 11, 3)
D3 = date(2026, 11, 4)
D4 = date(2026, 11, 5)


def _kline(data_dir: Path, d: date, rows: list[tuple[str, float, float]]) -> None:
    part = data_dir / "kline_daily_enriched" / f"date={d.isoformat()}"
    part.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "symbol": [r[0] for r in rows],
            "date": [d] * len(rows),
            "open": [r[1] for r in rows],
            "close": [r[2] for r in rows],
        },
        schema={"symbol": pl.String, "date": pl.Date, "open": pl.Float64, "close": pl.Float64},
    ).write_parquet(part / "part.parquet")


def _pool(data_dir: Path, d: date, rows: list[dict]) -> None:
    base = data_dir / "limit_up_pool"
    base.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows).write_parquet(base / f"date={d.isoformat()}.parquet")


def _seat(data_dir: Path, d: date, rows: list[dict]) -> None:
    base = data_dir / "dragon_tiger_seats"
    base.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows).write_parquet(base / f"date={d.isoformat()}.parquet")


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """四天：D1 两只首板 → D2 一进二 + 开源系席位 → D3 → D4。"""
    dd = tmp_path / "data"
    _kline(dd, D1, [("A.SZ", 10.0, 10.0), ("B.SZ", 10.0, 16.0)])
    _kline(dd, D2, [("A.SZ", 11.0, 11.0), ("B.SZ", 17.0, 17.0), ("C.SZ", 5.0, 5.0)])
    _kline(dd, D3, [("A.SZ", 12.0, 12.0), ("C.SZ", 5.5, 5.5)])
    _kline(dd, D4, [("C.SZ", 6.0, 6.0)])

    _pool(dd, D1, [
        {"symbol": "A.SZ", "opens": 0, "boards": 1, "limit_type": "换手板"},
        {"symbol": "B.SZ", "opens": 1, "boards": 1, "limit_type": "一字板"},
    ])
    _pool(dd, D2, [
        {"symbol": "A.SZ", "opens": 0, "boards": 2, "limit_type": "换手板"},
        {"symbol": "B.SZ", "opens": 0, "boards": 1, "limit_type": "换手板"},
    ])
    _pool(dd, D3, [{"symbol": "C.SZ", "opens": 0, "boards": 1, "limit_type": "换手板"}])
    _pool(dd, D4, [{"symbol": "C.SZ", "opens": 0, "boards": 1, "limit_type": "换手板"}])

    _seat(dd, D2, [
        {"symbol": "A.SZ", "date": D2.isoformat(), "side": "buy", "dept_name": "开源证券西安西大街", "buy": 5e7},
        {"symbol": "A.SZ", "date": D2.isoformat(), "side": "buy", "dept_name": "开源证券西安西大街", "buy": 2e8},
        {"symbol": "B.SZ", "date": D2.isoformat(), "side": "sell", "dept_name": "开源证券西安西大街", "buy": 9e8},
        {"symbol": "B.SZ", "date": D2.isoformat(), "side": "buy", "dept_name": "中信证券总部", "buy": 9e8},
    ])
    return dd


# ----------------------------------------------------------------------
# 批量 scan：按源文件归属，而不是按不存在的 date 列
# ----------------------------------------------------------------------
def test_pool_stats_groups_by_source_file(data_dir: Path):
    """涨停池文件没有 date 列，日期只在目录名上——分组仍必须逐日。"""
    stats = pb._pool_stats(
        [data_dir / "limit_up_pool" / f"date={d.isoformat()}.parquet" for d in (D1, D2)]
    )
    assert set(stats) == {D1, D2}
    assert stats[D1]["n"] == 2
    assert stats[D1]["sealed"] == 1            # 只有 A 是一封到底
    assert sorted(stats[D1]["first"]) == ["A.SZ", "B.SZ"]
    assert stats[D1]["non_yz"] == ["A.SZ"]     # B 是一字板
    assert stats[D2]["second"] == ["A.SZ"]
    assert stats[D2]["max_board"] == 2


def test_seat_kx_dedupes_by_largest_buy(data_dir: Path):
    """同一天同一只票被同一席位多次买入，只留买入额最大的那条。"""
    kx = pb._seat_kx(data_dir, [D2])
    assert list(kx) == [D2]
    rows = kx[D2]
    assert rows["symbol"].to_list() == ["A.SZ"]   # B 是 side=sell，另一位是中信
    assert rows["buy"].to_list() == [2e8]


def test_daily_oc_only_loads_requested_pairs(data_dir: Path):
    """只按需要的 (日期, 代码) 取价，不做整表 load。"""
    oc = pb._daily_oc(data_dir, {(D1, "B.SZ"), (D2, "C.SZ")})
    assert set(oc) == {D1, D2}
    assert set(oc[D1]) == {"B.SZ"}
    assert oc[D1]["B.SZ"] == (10.0, 16.0)
    assert set(oc[D2]) == {"C.SZ"}


# ----------------------------------------------------------------------
# 读数口径
# ----------------------------------------------------------------------
def test_thermometer_and_seat_readings(data_dir: Path):
    import json
    payload = json.loads(json.dumps(pb.build(data_dir), default=str))

    assert payload["as_of"] == D4.isoformat()
    th = payload["thermometer"]
    assert th["n_days"] == 4
    series = {s["date"]: s for s in th["series"]}

    # D1：两票封一板，封板率 50%；次日溢价只看非一字的 A：11/10−1
    assert series[D1.isoformat()]["seal_rate"] == 50.0
    assert series[D1.isoformat()]["premium_next"] == 10.0
    # D2：一进二 1/2，封板率 100%
    assert series[D2.isoformat()]["prom_1to2"] == 50.0
    assert series[D2.isoformat()]["seal_rate"] == 100.0
    # D3：昨日首板 C 晋级失败 → 0%；次日（D4）6/5.5−1
    assert series[D3.isoformat()]["prom_1to2"] == 0.0
    assert series[D3.isoformat()]["premium_next"] == 9.09
    # D4 没有次日，溢价为空
    assert series[D4.isoformat()]["premium_next"] is None

    seat = payload["quant_seat"]
    assert seat["n"] == 1
    assert seat["ret_next_open"] == 9.09     # D3 开盘 12 / D2 收盘 11 − 1
    assert seat["win"] == 100.0
    assert seat["lhb_lag"] == 2              # 席位最新 D2，行情到 D4
    assert seat["latest_seat_date"] == D2.isoformat()


def test_fingerprint_tracks_new_partition(data_dir: Path):
    """新增一个交易日必须换指纹，否则页面会一直读旧缓存。"""
    before = pb._compute_fingerprint(data_dir, None)
    _kline(data_dir, D4 + timedelta(days=1), [("A.SZ", 13.0, 13.0)])
    assert pb._compute_fingerprint(data_dir, None) != before


def test_memory_cache_is_invalidated_by_data_change(data_dir: Path):
    """内存缓存按指纹失效：数据不变直接复用，新增一天必须重算（不靠时间过期）。"""
    import json

    raw1, _ = pb.get_playbook_serialized(data_dir, None)
    data_fingerprint.clear_cache()          # 绕过 20 秒记忆，逼它真的去比指纹
    raw2, _ = pb.get_playbook_serialized(data_dir, None)
    assert raw2 == raw1

    d5 = D4 + timedelta(days=1)
    _kline(data_dir, d5, [("C.SZ", 6.5, 6.5)])
    _pool(data_dir, d5, [{"symbol": "C.SZ", "opens": 0, "boards": 2, "limit_type": "换手板"}])
    data_fingerprint.clear_cache()
    raw3, _ = pb.get_playbook_serialized(data_dir, None)
    payload3 = json.loads(raw3)
    assert payload3["as_of"] == d5.isoformat()
    assert payload3["thermometer"]["n_days"] == 5


def test_build_is_serialized_and_repeatable(data_dir: Path):
    raw1, packed1 = pb.get_playbook_serialized(data_dir, None)
    pb._MEM_CACHE.clear()
    data_fingerprint.clear_cache()
    raw2, packed2 = pb.get_playbook_serialized(data_dir, None)
    assert raw1 == raw2
    assert packed1 == packed2
