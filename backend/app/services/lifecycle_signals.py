"""五条跟踪信号 —— 判断在什么条件下该被推翻，而不是再给一组统计。

## 为什么单独一个模块

这五条里有三条不在生命周期自己的数据域里（成交额、行业换手、ETF 份额）。
塞进 `market_lifecycle.build()` 会让那条纯价格链依赖四个 parquet，冷启从 2.4s
涨到 4s+，而且 board 的 25 个组合会把同一份全市场数据重算 25 次。

这里独立成端点，自带 300s 缓存；页面并行取，lifecycle 本身不受影响。

## 每条信号必须回答三件事

1. **触发线是多少** —— 一个能写进代码的收盘价/比例，不是形容词；
2. **现在离它多远** —— `distance`，页面按它排序（近的先看）；
3. **数据从哪来** —— `source`，缺数据时 `state="unknown"` 而不是假装 0。

## 不做的事

不在这里判断「该不该改判断」。信号只描述条件，概率与路径是页面上的人工判断，
两者分开写，才不会让一次调参悄悄改掉一个结论。
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

import numpy as np
import polars as pl

#: TMT 口径（同花顺二级行业）。与 `analysis` 里那套一致，改这里要同步改页面文案。
TMT_INDS: tuple[str, ...] = (
    "半导体", "软件开发", "IT服务", "光学光电子", "消费电子", "通信设备",
    "计算机设备", "元件", "电子化学品", "其他电子", "通信服务", "游戏",
    "文化传媒", "影视院线", "互联网电商",
)
#: 宽基 ETF：国家队/配置盘的代理。只取 5 只最大的，避免小 ETF 的申赎噪声。
BROAD_ETFS: tuple[str, ...] = ("510300.SH", "510050.SH", "510500.SH", "159915.SZ", "588000.SH")
#: 地量线（元）。1.2 万亿是全市场日成交额，不是上证单市场。
AMOUNT_FLOOR = 1.2e12
#: 科技相对换手的地量线（TMT 中位换手 ÷ 非TMT 中位换手）。
TMT_RATIO_FLOOR = 1.30
#: 「接近」的带宽：距触发线 5% 以内标 near，页面先看这几条。
NEAR_BAND = 0.05

_TTL = 300.0
#: 与指数无关的四条（换手/银行/成交额/份额）。切指数时复用，不然 5 个指数
#: 要把同一份全市场数据读 5 遍——冷启 8.7s 里有 7s 花在这里。
_MARKET: dict[str, tuple[float, dict]] = {}
_CACHE: dict[tuple[str, str, float], tuple[float, dict]] = {}
_LOCK = threading.Lock()


def _industry_map(data_dir: Path) -> dict[str, str]:
    p = Path(data_dir) / "ext_data" / "ext_hy_ths" / "part.parquet"
    try:
        df = pl.read_parquet(p, columns=["symbol", "所属同花顺行业"])
    except (OSError, pl.exceptions.PolarsError):
        return {}
    out: dict[str, str] = {}
    for sym, ind in zip(df["symbol"].to_list(), df["所属同花顺行业"].to_list()):
        if sym and ind:
            out[str(sym)] = str(ind).split("-")[0]
    return out


def _recent_enriched(data_dir: Path, days: int = 40) -> pl.DataFrame | None:
    """最近 N 个分区。整树 walk 在挂载盘上要 2ms/次，这里按目录名排序取尾部。"""
    root = Path(data_dir) / "kline_daily_enriched"
    try:
        parts = sorted(p for p in root.iterdir() if p.is_dir() and p.name.startswith("date="))
    except OSError:
        return None
    if not parts:
        return None
    files = [str(p / "part.parquet") for p in parts[-days:]]
    try:
        return pl.read_parquet(files, columns=["symbol", "date", "change_pct", "turnover_rate"])
    except (OSError, pl.exceptions.PolarsError):
        return None


def _tmt_ratio(df: pl.DataFrame | None, ind: dict[str, str]) -> float | None:
    """TMT 中位换手 ÷ 非TMT 中位换手。>1.3 = 科技还在高频换手，没出清。"""
    if df is None or df.is_empty() or not ind:
        return None
    tmt = set(TMT_INDS)
    df = df.with_columns(
        pl.col("symbol").replace_strict(ind, default=None).alias("ind")
    ).filter(pl.col("ind").is_not_null() & pl.col("turnover_rate").is_not_null())
    if df.is_empty():
        return None
    df = df.with_columns(pl.col("ind").is_in(list(tmt)).alias("is_tmt"))
    med = df.group_by("is_tmt").agg(pl.col("turnover_rate").median().alias("m"))
    if med.height < 2:
        return None
    vals = {bool(r["is_tmt"]): float(r["m"]) for r in med.iter_rows(named=True)}
    if not vals.get(True) or not vals.get(False):
        return None
    return vals[True] / vals[False]


def _bank_month(df: pl.DataFrame | None, ind: dict[str, str]) -> float | None:
    """银行等权近 20 日收益。熊末最后一跌通常由最强的抱团品种完成。"""
    if df is None or df.is_empty() or not ind:
        return None
    df = df.with_columns(
        pl.col("symbol").replace_strict(ind, default=None).alias("ind")
    ).filter(pl.col("ind") == "银行")
    if df.is_empty():
        return None
    # 共用的是 40 天窗口，这里只取最近 20 个交易日：信号说的是「近一个月」。
    days = sorted(df["date"].unique())[-20:]
    if len(days) < 5:
        return None
    df = df.filter(pl.col("date") >= days[0])
    # 每只银行股在窗口内的累计收益，再取中位（等权，不被大行吞掉）。
    g = (
        df.sort("date")
        .group_by("symbol")
        .agg(((pl.col("change_pct").fill_null(0.0) + 1).product() - 1).alias("ret"))
    )
    if g.is_empty():
        return None
    return float(g["ret"].median())


def _amount_20d(data_dir: Path) -> float | None:
    p = Path(data_dir) / "regime_history" / "part.parquet"
    try:
        df = pl.read_parquet(p, columns=["date", "total_amount"])
    except (OSError, pl.exceptions.PolarsError):
        return None
    if df.is_empty():
        return None
    return float(df.sort("date")["total_amount"].tail(20).mean())


def _etf_share_delta(data_dir: Path) -> float | None:
    """五只宽基合计份额的 20 日变化率。转负 = 承接方在撤。"""
    p = Path(data_dir) / "etf_shares" / "etf_shares.parquet"
    try:
        df = pl.read_parquet(p, columns=["date", "symbol", "shares"])
    except (OSError, pl.exceptions.PolarsError):
        return None
    df = df.filter(pl.col("symbol").is_in(list(BROAD_ETFS)))
    if df.is_empty():
        return None
    g = df.group_by("date").agg(pl.col("shares").sum().alias("sh")).sort("date")
    if g.height < 21:
        return None
    now = float(g["sh"][-1])
    then = float(g["sh"][-21])
    if then <= 0:
        return None
    return now / then - 1


def _market(data_dir: Path) -> dict:
    """与指数无关的四条。一份 enriched 只读一次，两处共用。"""
    key = str(data_dir)
    now = time.time()
    with _LOCK:
        hit = _MARKET.get(key)
        if hit and now - hit[0] < _TTL:
            return hit[1]
    df = _recent_enriched(data_dir, days=25)
    ind = _industry_map(data_dir)
    out = {
        "ratio": _tmt_ratio(df, ind),
        "bank": _bank_month(df, ind),
        "amt": _amount_20d(data_dir),
        "share": _etf_share_delta(data_dir),
    }
    with _LOCK:
        _MARKET[key] = (now, out)
    return out


def _state(value: float | None, target: float, *, lower_is_hit: bool) -> str:
    if value is None:
        return "unknown"
    if lower_is_hit:
        if value <= target:
            return "hit"
        return "near" if value <= target * (1 + NEAR_BAND) else "watch"
    if value >= target:
        return "hit"
    return "near" if value >= target * (1 - NEAR_BAND) else "watch"


def _gap(value: float | None, target: float | None) -> float | None:
    """还差多少：`target / value - 1`。正数=还要涨，负数=还要跌，量纲统一成比例。

    ETF 那条的 value 本身就是变化率、target 是 0，除不了，由调用方置 None。
    """
    if value is None or target is None or value == 0:
        return None
    return round(target / value - 1, 4)


def _price_items(cur: dict, seg: dict | None, theta_dn: float) -> list[dict]:
    """两条价格类信号（reclaim / confirm）：方向必须按当前状态分支。

    `toward_px` 在不同状态里不是同一条线：
      * top_forming：toward = 前高 × (1-θ_dn)，是「跌破即确认顶」的下方线，
        lower_is_hit=True；
      * uptrend：toward = 前高 × (1-band_dn)，维持原有口径；
      * bottom_forming：toward = 前低 × (1+θ_up)，是**上方**的底确认线。
        继续按 lower_is_hit=True 判，现价天然低于确认线，会把「底未确认」
        误报成「顶被确认」。这里改写成底部假设对应的两条出口：站上确认线
        （底被确认）与跌破前低（底假设作废），方向与 toward/back 一致；
      * downtrend：顶已经被确认，此时 toward 是进底部形成的反弹线（在现价
        上方/附近的低位），拿它按 lower_is_hit 判「跌破」会恒真；确认线用
        本轮前高 run_high × (1-θ_dn) 还原。
    """
    state = cur.get("state")
    now_px = cur.get("now_px")
    toward = cur.get("toward_px")
    back = cur.get("back_px")
    base = seg.get("base_px") if isinstance(seg, dict) else None

    if state == "bottom_forming":
        return [
            {
                "id": "reclaim",
                "label": "底部假设作废",
                "rule": "收盘跌破前低",
                "value": now_px,
                "target": back,
                "gap": _gap(now_px, back),
                "state": _state(now_px, back, lower_is_hit=True) if back else "unknown",
                "note": "跌破前低就退回「下行」，这是状态机自己的出口",
                "source": "lifecycle",
            },
            {
                "id": "confirm",
                "label": "底被确认",
                "rule": "收盘站上确认线",
                "value": now_px,
                "target": toward,
                "gap": _gap(now_px, toward),
                "state": _state(now_px, toward, lower_is_hit=False) if toward else "unknown",
                "note": "站上就进「上行」，此后 20 日的前瞻统计换一套样本",
                "source": "lifecycle",
            },
        ]

    reclaim = round(base * 1.08, 2) if base else None
    items = [
        # ① 顶部假设作废：段首 +8%（不是收复前高——那要 +17%，等它出现已经晚了）。
        {
            "id": "reclaim",
            "label": "顶部假设作废",
            "rule": "收盘站上段首 +8%",
            "value": now_px,
            "target": reclaim,
            "gap": _gap(now_px, reclaim),
            "state": _state(now_px, reclaim, lower_is_hit=False) if reclaim else "unknown",
            "note": "反弹到不了这一步，就还是派发形态；到了要重新算「这是回调不是顶」",
            "source": "lifecycle",
        },
    ]

    if state == "downtrend":
        run_high = cur.get("run_high")
        confirm_px = round(run_high * (1 - theta_dn), 2) if run_high else None
    else:
        confirm_px = toward
    items.append(
        # ② 顶确认：跌破 θ 确认线。这是状态机自己的出口，不是另设的门槛。
        {
            "id": "confirm",
            "label": "顶被确认",
            "rule": "收盘跌破确认线",
            "value": now_px,
            "target": confirm_px,
            "gap": _gap(now_px, confirm_px),
            "state": _state(now_px, confirm_px, lower_is_hit=True) if confirm_px else "unknown",
            "note": "跌破就进「下行」，此后 20 日的前瞻统计换一套样本",
            "source": "lifecycle",
        }
    )
    return items


def build(data_dir: Path, symbol: str = "000001.SH", threshold: float = 0.25) -> dict:
    """五条信号的当前值。lifecycle 的价格位从 payload 取，避免两处各算一遍。"""
    key = (str(data_dir), symbol, float(threshold))
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < _TTL:
            return hit[1]

    from app.services import lifecycle_board, market_lifecycle as ml

    # peer 必须用面板的规则：`build` 的缓存键含 peer，传 None 会永远 miss，
    # 于是每条信号请求都现场重算一遍 lifecycle（容器内实测 6s）。
    payload = ml.build(
        data_dir, symbol, peer=lifecycle_board.board_peer(symbol), threshold=threshold,
    )
    seg = (payload.get("state_stats") or {}).get("segment") or {}
    cur = payload.get("current") or {}

    mk = _market(data_dir)
    ratio, bank, amt, share = mk["ratio"], mk["bank"], mk["amt"], mk["share"]

    items: list[dict] = []
    # ①② 价格类信号：方向按当前状态分支（见 `_price_items`）。
    items.extend(_price_items(cur, seg, float(payload.get("theta_dn") or threshold)))

    # ③ 科技出清：相对换手降到 1.3 以下。这是「散户走了没有」唯一可量化的代理。
    items.append({
        "id": "tmt",
        "label": "科技出清",
        "rule": "TMT÷非TMT 中位换手 < 1.30",
        "value": round(ratio, 2) if ratio is not None else None,
        "target": TMT_RATIO_FLOOR,
        "gap": _gap(ratio, TMT_RATIO_FLOOR),
        "state": _state(ratio, TMT_RATIO_FLOOR, lower_is_hit=True) if ratio is not None else "unknown",
        "note": "全市场缩量而科技占比不降，说明浮筹还在高频转手，不是沉淀",
        "source": "kline_daily_enriched · 近 25 个交易日",
    })

    # ④ 地量：全市场 20 日均成交额。跌破 1.2 万亿才是「没人玩了」。
    items.append({
        "id": "amount",
        "label": "地量出现",
        "rule": "20 日均成交额 < 1.20 万亿",
        "value": round(amt / 1e12, 2) if amt is not None else None,
        "target": round(AMOUNT_FLOOR / 1e12, 2),
        "gap": _gap(amt, AMOUNT_FLOOR),
        "state": _state(amt, AMOUNT_FLOOR, lower_is_hit=True) if amt is not None else "unknown",
        "note": "缩量到峰值一半只是「退潮」，到 1.2 万亿以下并维持两周才是「没人」",
        "source": "regime_history",
    })

    # ⑤ 承接方撤退：宽基 ETF 合计份额 20 日转负。短期利空，但常出现在底部区域。
    items.append({
        "id": "etf",
        "label": "承接方撤退",
        "rule": "宽基 ETF 合计份额 20 日净变化 < 0",
        "value": round(share, 4) if share is not None else None,
        "target": 0.0,
        "gap": None,
        "state": _state(share, 0.0, lower_is_hit=True) if share is not None else "unknown",
        "note": "越跌越买停了，说明托底的手松了；历史上它常出现在底部区域，不是崩盘信号",
        "source": "etf_shares · 5 只宽基",
    })

    out = {
        "as_of": payload.get("as_of"),
        "symbol": symbol,
        "state": cur.get("state"),
        "state_label": cur.get("state_label"),
        "items": items,
        "hit": sum(1 for x in items if x["state"] == "hit"),
        "unknown": sum(1 for x in items if x["state"] == "unknown"),
    }
    with _LOCK:
        _CACHE[key] = (now, out)
    return out
