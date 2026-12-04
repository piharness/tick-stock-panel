"""意向表状态机。

这张表要说清「主张挂了几天、执行没有、执行到第几天」，而它出错的方式都很安静：
多建一条意向、漏记一次失效、把换载体当成撤销、把「行业那天没扫描到」当成条件不再满足。
每一条都用最小数据根钉住，同时留一个负控证明测试没碰生产。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import polars as pl
import pytest

REPO = Path(__file__).resolve().parents[2]
ANALYSIS = REPO / "analysis"
if str(ANALYSIS) not in sys.path:
    sys.path.insert(0, str(ANALYSIS))

import etf_intents as EI  # noqa: E402


# ---------- 夹具 ----------

@pytest.fixture(autouse=True)
def _isolate(tmp_path):
    """所有读写落到 tmp_path，生产 intents.json 不参与。"""
    EI.configure(tmp_path / "data")
    yield
    EI.configure(None)


def make_data(tmp_path: Path, closes: dict[str, dict[str, float]]) -> Path:
    """造最小数据根：日期 → {symbol: close}。分区名即交易日历。"""
    root = tmp_path / "data"
    for day, px in closes.items():
        p = root / "kline_etf_daily" / f"date={day}"
        p.mkdir(parents=True, exist_ok=True)
        pl.DataFrame(dict(symbol=list(px), date=[day] * len(px), close=list(px.values()))) \
          .with_columns(pl.col("date").str.to_date()) \
          .write_parquet(p / "part.parquet")
    (root / "paper" / "accounts").mkdir(parents=True, exist_ok=True)
    return root


def add_fill(tmp_path: Path, day: str, symbol: str, price: float, qty: int = 1000,
             account: str = "default") -> None:
    acc = tmp_path / "data" / "paper" / "accounts" / account
    acc.mkdir(parents=True, exist_ok=True)
    with (acc / "fills.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(dict(kind="fill", side="buy", symbol=symbol, date=day,
                                price=price, qty=qty,
                                ts=f"{day}T10:00:00+08:00"), ensure_ascii=False) + "\n")


def add_position(tmp_path: Path, symbol: str, qty: int = 1000,
                 account: str = "default") -> None:
    acc = tmp_path / "data" / "paper" / "accounts" / account
    acc.mkdir(parents=True, exist_ok=True)
    f = acc / "positions.json"
    d = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"positions": {}}
    d.setdefault("positions", {})[symbol] = dict(asset_type="etf", qty=qty, avg_cost=1.0,
                                                 available_qty=qty, lots=[])
    f.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


def layer(asof: str, rows: list[dict]) -> dict:
    return dict(asof=asof, rows=rows)


def row(industry: str = "军工", carrier: str = "512710.SH", verdict: str = "核心",
        dd: float = -42.9, hold: str = "200 日", pos: float = 0.6) -> dict:
    return dict(industry=industry, carrier=carrier, carrier_name=f"{industry}ETF",
                verdict=verdict, reason=f"{verdict}理由", dd=dd, vol_pct=92.0, amt_yi=3.3,
                quad="趋势↑·周期小", trend=1.5, cyc=16.3, hold=hold, pos=pos)


# ---------- 建立与幂等 ----------

def test_open_intent_is_created_once_and_idempotent(tmp_path):
    """同一天跑两次：意向数、事件数、seen_days 都不许变。"""
    make_data(tmp_path, {"2026-12-02": {"512710.SH": 0.569}})
    lay = layer("2026-12-02", [row()])

    first = EI.sync(lay)
    assert len(first["intents"]) == 1
    it = first["intents"][0]
    assert (it["state"], it["tier"], it["hold_days"], it["pos"]) == ("open", "核心", 200, 0.6)
    assert it["id"] == "2026-12-02-军工"
    assert it["first_snapshot"]["close"] == pytest.approx(0.569)
    assert len(it["events"]) == 1

    second = EI.sync(lay)
    it2 = second["intents"][0]
    assert len(second["intents"]) == 1
    assert it2["seen_days"] == 1
    assert len(it2["events"]) == 1
    assert it2["first_snapshot"] == it["first_snapshot"]


def test_observation_tier_never_enters_table(tmp_path):
    """「观察」是 0–10% 的博弈，不是主张；进表会让意向数虚高到 20 行。"""
    make_data(tmp_path, {"2026-12-02": {"512710.SH": 0.569}})
    d = EI.sync(layer("2026-12-02", [row(verdict="观察", pos=0.1)]))
    assert d["intents"] == []


def test_first_snapshot_frozen_latest_tracks(tmp_path):
    """第一天 dd −42.9、第二天 −45.0：first 不动，latest 跟走。"""
    make_data(tmp_path, {"2026-12-02": {"512710.SH": 0.569},
                         "2026-12-03": {"512710.SH": 0.550}})
    EI.sync(layer("2026-12-02", [row(dd=-42.9)]))
    d = EI.sync(layer("2026-12-03", [row(dd=-45.0)]))

    it = d["intents"][0]
    assert it["first_snapshot"]["dd"] == -42.9
    assert it["latest_snapshot"]["dd"] == -45.0
    assert it["first_snapshot"]["close"] == pytest.approx(0.569)
    assert it["latest_snapshot"]["close"] == pytest.approx(0.550)
    assert it["seen_days"] == 2
    assert it["last_seen"] == "2026-12-03"


def test_seen_days_counts_calendar_not_runs(tmp_path):
    """漏跑两天：已挂 4 个交易日、只确认 2 次。

    `etf_intraday.py` 是按需跑的。若 seen_days 按「跑了几次」算，漏跑会让页面上的
    「已挂 12 日」变成「已挂 8 日」，读的人会以为主张刚提出来。两个数的差就是漏跑量。
    """
    days = ["2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05"]
    make_data(tmp_path, {d: {"512710.SH": 0.569} for d in days})
    EI.sync(layer(days[0], [row()]))
    d = EI.sync(layer(days[-1], [row()]))

    it = d["intents"][0]
    assert it["seen_days"] == 4
    assert it["scan_count"] == 2


# ---------- 载体迁移 ----------

def test_carrier_switch_keeps_intent(tmp_path):
    """F6 判「同行业最大一只」，今天 512710、明天换 512711 —— 主张没变，不许当撤销。"""
    make_data(tmp_path, {"2026-12-02": {"512710.SH": 0.569, "512711.SH": 0.600},
                         "2026-12-03": {"512710.SH": 0.560, "512711.SH": 0.610}})
    EI.sync(layer("2026-12-02", [row(carrier="512710.SH")]))
    d = EI.sync(layer("2026-12-03", [row(carrier="512711.SH")]))

    assert len(d["intents"]) == 1
    it = d["intents"][0]
    assert it["state"] == "open"
    assert it["symbol"] == "512711.SH"
    assert it["carrier_history"][0]["from"] == "512710.SH"
    assert it["carrier_history"][0]["to"] == "512711.SH"


# ---------- 失效 ----------

def test_invalidated_when_verdict_drops(tmp_path):
    make_data(tmp_path, {"2026-12-02": {"512710.SH": 0.569},
                         "2026-12-03": {"512710.SH": 0.560}})
    EI.sync(layer("2026-12-02", [row()]))
    d = EI.sync(layer("2026-12-03", [row(verdict="形态不够", dd=-42.0)]))

    it = d["intents"][0]
    assert it["state"] == "invalidated"
    assert it["invalidated"]["verdict"] == "形态不够"
    assert any(e["state"] == "invalidated" for e in it["events"])


def test_missing_industry_row_does_not_invalidate(tmp_path):
    """行业那天整行缺失 = 数据没跑到，不是条件不满足。不许误杀。"""
    make_data(tmp_path, {"2026-12-02": {"512710.SH": 0.569},
                         "2026-12-03": {"512710.SH": 0.560}})
    EI.sync(layer("2026-12-02", [row()]))
    d = EI.sync(layer("2026-12-03", []))

    assert d["intents"][0]["state"] == "open"


def test_expire_after_60_trading_days(tmp_path):
    days = [f"2026-{m:02d}-{d:02d}" for m in (1, 2, 3) for d in range(1, 29)][:61]
    make_data(tmp_path, {x: {"512710.SH": 0.569} for x in days})
    EI.sync(layer(days[0], [row()]))
    d = EI.sync(layer(days[-1], [row()]))

    assert d["intents"][0]["state"] == "expired"


# ---------- 成交与结案 ----------

def test_fill_matched_from_paper(tmp_path):
    make_data(tmp_path, {"2026-12-02": {"512710.SH": 0.569},
                         "2026-12-03": {"512710.SH": 0.575}})
    add_fill(tmp_path, "2026-12-03", "512710.SH", 0.571)
    EI.sync(layer("2026-12-02", [row()]))
    d = EI.sync(layer("2026-12-03", [row()]))

    it = d["intents"][0]
    assert it["state"] == "filled"
    assert it["fill"]["date"] == "2026-12-03"
    assert it["fill"]["price"] == pytest.approx(0.571)


def test_fill_before_intent_is_not_matched(tmp_path):
    """成交日早于意向日 → 那是上一轮的仓，不许当成本轮执行。"""
    make_data(tmp_path, {"2026-12-02": {"512710.SH": 0.569},
                         "2026-12-03": {"512710.SH": 0.575}})
    add_fill(tmp_path, "2026-11-20", "512710.SH", 0.540)
    EI.sync(layer("2026-12-02", [row()]))
    d = EI.sync(layer("2026-12-03", [row()]))

    assert d["intents"][0]["state"] == "open"
    assert d["intents"][0]["fill"] is None


def test_close_on_target(tmp_path):
    """fill 0.500、现价 0.600 → +20% ≥ 15%，按 target 结案。"""
    make_data(tmp_path, {"2026-12-02": {"512710.SH": 0.500},
                         "2026-12-03": {"512710.SH": 0.600}})
    add_fill(tmp_path, "2026-12-02", "512710.SH", 0.500)
    EI.sync(layer("2026-12-02", [row()]))
    d = EI.sync(layer("2026-12-03", [row()]))

    it = d["intents"][0]
    assert it["state"] == "closed"
    assert it["close"]["reason"] == "target"
    assert it["close"]["ret_pct"] == pytest.approx(20.0)


def test_close_on_timeout(tmp_path):
    """持有 20 日的卫星，第 21 个交易日仍未达标 → timeout。"""
    days = ["2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06",
            "2026-11-09", "2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13",
            "2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20",
            "2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27",
            "2026-11-30"]
    make_data(tmp_path, {x: {"512400.SH": 0.500} for x in days})
    add_fill(tmp_path, days[0], "512400.SH", 0.500)

    sat = row(industry="有色", carrier="512400.SH", verdict="卫星", hold="20 日", pos=0.3)
    EI.sync(layer(days[0], [sat]))
    d = EI.sync(layer(days[-1], [sat]))

    it = d["intents"][0]
    assert it["state"] == "closed"
    assert it["close"]["reason"] == "timeout"


def test_paper_still_held_flagged_after_close(tmp_path):
    """决策侧结案，但模拟盘还有仓 → 标超期未平；不许替 paper 平仓。"""
    make_data(tmp_path, {"2026-12-02": {"512710.SH": 0.500},
                         "2026-12-03": {"512710.SH": 0.600}})
    add_fill(tmp_path, "2026-12-02", "512710.SH", 0.500)
    add_position(tmp_path, "512710.SH", qty=1000)
    EI.sync(layer("2026-12-02", [row()]))
    d = EI.sync(layer("2026-12-03", [row()]))

    it = d["intents"][0]
    assert it["state"] == "closed"
    assert it["paper_still_held"] is True
    # 负控：positions.json 原样不动
    pos = json.loads((tmp_path / "data" / "paper" / "accounts" / "default"
                      / "positions.json").read_text(encoding="utf-8"))
    assert pos["positions"]["512710.SH"]["qty"] == 1000


def test_orphan_position_reported(tmp_path):
    """paper 有 ETF 仓、决策台没有意向 → 列进 orphans，不假装是策略的成交。"""
    make_data(tmp_path, {"2026-12-02": {"512710.SH": 0.569, "510300.SH": 4.0}})
    add_position(tmp_path, "510300.SH", qty=500)
    d = EI.sync(layer("2026-12-02", [row()]))

    assert [o["symbol"] for o in d["orphans"]] == ["510300.SH"]
    assert d["orphans"][0]["accounts"] == ["default"]


# ---------- 出单回写：主张 ≠ 下过单 ----------

def test_mark_ordered_records_date_and_event(tmp_path):
    make_data(tmp_path, {"2026-12-02": {"512710.SH": 0.569}})
    EI.sync(layer("2026-12-02", [row()]))

    d = EI.mark_ordered(["军工"], "2026-12-02")
    it = d["intents"][0]
    assert it["ordered_date"] == "2026-12-02"
    assert any(e["by"] == "order" for e in it["events"])

    on_disk = json.loads((tmp_path / "data" / "etf_intraday" / "intents.json")
                         .read_text(encoding="utf-8"))
    assert on_disk["intents"][0]["ordered_date"] == "2026-12-02"


def test_mark_ordered_is_idempotent(tmp_path):
    """同一天重复回写：不重复记事件。"""
    make_data(tmp_path, {"2026-12-02": {"512710.SH": 0.569}})
    EI.sync(layer("2026-12-02", [row()]))
    EI.mark_ordered(["军工"], "2026-12-02")
    d = EI.mark_ordered(["军工"], "2026-12-02")

    it = d["intents"][0]
    assert len([e for e in it["events"] if e["by"] == "order"]) == 1


def test_summary_exposes_ordered_date(tmp_path):
    """plan 读的是 summary，不是原始表；字段必须透出。"""
    make_data(tmp_path, {"2026-12-02": {"512710.SH": 0.569}})
    EI.sync(layer("2026-12-02", [row()]))
    EI.mark_ordered(["军工"], "2026-12-02")
    s = EI.summary(EI._read())
    assert s["rows"][0]["ordered_date"] == "2026-12-02"


def test_mark_ordered_dry_run_writes_nothing(tmp_path):
    make_data(tmp_path, {"2026-12-02": {"512710.SH": 0.569}})
    EI.sync(layer("2026-12-02", [row()]))
    EI.mark_ordered(["军工"], "2026-12-02", dry_run=True)
    d = json.loads((tmp_path / "data" / "etf_intraday" / "intents.json")
                   .read_text(encoding="utf-8"))
    assert d["intents"][0]["ordered_date"] is None


# ---------- 负控 ----------

def test_production_table_untouched(tmp_path):
    """跑完整个状态机，生产的 intents.json 一个字节都没变。"""
    prod = REPO / "data" / "etf_intraday" / "intents.json"
    before = prod.stat().st_mtime_ns if prod.exists() else None

    make_data(tmp_path, {"2026-12-02": {"512710.SH": 0.569}})
    add_fill(tmp_path, "2026-12-02", "512710.SH", 0.500)
    EI.sync(layer("2026-12-02", [row()]))

    after = prod.stat().st_mtime_ns if prod.exists() else None
    assert after == before
    assert (tmp_path / "data" / "etf_intraday" / "intents.json").exists()


def test_dry_run_writes_nothing(tmp_path):
    make_data(tmp_path, {"2026-12-02": {"512710.SH": 0.569}})
    EI.sync(layer("2026-12-02", [row()]), dry_run=True)
    assert not (tmp_path / "data" / "etf_intraday" / "intents.json").exists()
