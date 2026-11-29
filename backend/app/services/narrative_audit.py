"""事件解剖：把一次冲击的涨幅拆成「机械回补」与「消息」两部分，并把假设留给未来结算。

三层，各管一件事：

1. **crosssec（代码算，冻结一次）**：冲击日全市场横截面回归——
   当日收益 ~ 前 20 日收益 + 前 20 日波动 + ln(前一日成交额)。
   R² 回答「这一天有多少是个股层面的机械回补」，残差按板块中位数回答「消息落在哪」。
   冻结的理由：日线明天可能因复权/补数据而变，页面每天重算会让昨天写的 R²
   今天变一个数，账本就失去「不可事后修改」的意义。
2. **narratives（人写，代码不生成）**：二手语料的审计结论。代码不编故事，
   只负责把人工判定与计算结果并排显示。
3. **hypotheses（人写规则，代码结算）**：声明式 `check`，每日按最新数据判 hit/miss。
   不写回文件——判定只依赖数据，重算即幂等。

数据落 `data/narrative/audits/<date>.json`；`shock_ledger.sync` 新增事件时调用
`ensure()` 自动冻结 crosssec，其余字段留空等人工补。

口径注意
--------
- `ret20_pre` 的窗口**不含冲击日**（`shift(1)` 起算），否则「涨了所以前期收益高」是同义反复。
- 规模用「前一日成交额对数」代理，`instruments` 没有流通市值列。
- 涨停按板块前缀取 10/20/30cm，`|ret − limit| < 0.25pp` 且 `close == high`；ST（5cm）会漏。
- `margin` 分区 T−6 披露，所以涉及两融的假设在数据追上之前一律 pending，不提前判。
"""
from __future__ import annotations

import argparse
import json
import logging
import threading
from datetime import date
from pathlib import Path

import numpy as np
import polars as pl

logger = logging.getLogger(__name__)

ENGINE_VERSION = "audit-v1"
#: 风格腿用的银行指数（中证银行，kline_index_daily 有分区）
BANK_INDEX = "399986.SZ"
AUDIT_DIR = "narrative/audits"

#: 同一进程内重复 build 不重算（页面每次 GET 都会走 build）。
#: key = (data_dir, date, 行情末日)；行情推进一天，key 自然失效。
_CACHE: dict[tuple, dict] = {}
_CACHE_LOCK = threading.Lock()

#: 已尝试冻结但日线不足的事件。进程内只试一次，避免每次 GET 都白跑 0.3s。
_TRIED: set[tuple[str, str]] = set()


# ---------------------------------------------------------------- 读写

def audit_path(data_dir: Path, d0: str) -> Path:
    return Path(data_dir) / AUDIT_DIR / f"{d0}.json"


def load(data_dir: Path, d0: str) -> dict | None:
    p = audit_path(data_dir, d0)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001 — 坏文件不能白屏
        logger.warning("audit 读取失败 %s: %s", d0, e)
        return None


def _save(data_dir: Path, d0: str, obj: dict) -> None:
    p = audit_path(data_dir, d0)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


# ---------------------------------------------------------------- 行情

def _months(start: date, end: date) -> list[str]:
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _daily(data_dir: Path, start: date, end: date) -> pl.DataFrame | None:
    """日线：月分区与日分区混存（2026-11 是整月，更早是逐日），两种都要读。"""
    base = Path(data_dir) / "kline_daily"
    if not base.exists():
        return None
    frames = []
    for ym in _months(start, end):
        for pat in (f"date={ym}", f"date={ym}-*"):
            for d in sorted(base.glob(pat)):
                p = d / "part.parquet"
                if p.exists():
                    try:
                        frames.append(pl.read_parquet(p, columns=["symbol", "date", "open", "high", "close", "amount"]))
                    except Exception as e:  # noqa: BLE001
                        logger.warning("kline_daily 读取失败 %s: %s", p, e)
    if not frames:
        return None
    df = pl.concat(frames).unique(subset=["symbol", "date"], keep="last")
    return df.filter((pl.col("date") >= start) & (pl.col("date") <= end)).sort(["symbol", "date"])


def _index_px(data_dir: Path) -> pl.DataFrame | None:
    """指数日线（沪深300 开高低收）。与 narrative_ledger 共用同一份分区。"""
    from app.services import narrative_ledger

    return narrative_ledger._index_px(data_dir)


def _board_limit(sym: str) -> float:
    code = sym.split(".")[0]
    if code.startswith(("300", "301", "688", "689")):
        return 0.20
    if code.startswith(("4", "8", "920")):
        return 0.30
    return 0.10


def limit_up_symbols(df: pl.DataFrame, d0: date) -> set[str]:
    """冲击日涨停集合。df 至少含 d0 与前一交易日。"""
    d = df.sort(["symbol", "date"]).with_columns(
        pl.col("close").shift(1).over("symbol").alias("prev_close")
    )
    d = d.filter((pl.col("date") == d0) & (pl.col("prev_close") > 0))
    if not d.height:
        return set()
    lim = d["symbol"].map_elements(_board_limit, return_dtype=pl.Float64)
    ret = d["close"] / d["prev_close"] - 1
    hit = d.filter(((ret - lim).abs() < 0.0025) & ((pl.col("close") - pl.col("high")).abs() < 1e-6))
    return set(hit["symbol"].to_list())


# ---------------------------------------------------------------- 横截面

def _ols(y: np.ndarray, X: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    """带截距的 OLS + HC0 稳健标准误。X 已是标准化矩阵（不含截距）。"""
    Xd = np.column_stack([np.ones(len(X)), X])
    inv = np.linalg.pinv(Xd.T @ Xd)
    beta = inv @ (Xd.T @ y)
    resid = y - Xd @ beta
    n, k = Xd.shape
    cov = inv @ ((Xd * resid[:, None] ** 2).T @ Xd) @ inv * (n / (n - k))
    se = np.sqrt(np.diag(cov))
    ss_tot = float(((y - y.mean()) ** 2).sum())
    r2 = 1 - float((resid**2).sum()) / ss_tot if ss_tot else 0.0
    return beta, beta / se, r2


def crosssec(data_dir: Path, d0: str) -> dict | None:
    """冲击日横截面解剖。返回 None 表示日线不足（新部署或该日无分区）。"""
    d0d = date.fromisoformat(d0)
    # 需要 21 个交易日的前值 + 1 天，给 60 个自然日余量
    start = date.fromordinal(d0d.toordinal() - 90)
    df = _daily(data_dir, start, d0d)
    if df is None or df.height < 1000:
        return None
    df = df.with_columns(
        pl.col("close").shift(1).over("symbol").alias("prev_close"),
        pl.col("close").shift(21).over("symbol").alias("close_21"),
        pl.col("amount").shift(1).over("symbol").alias("amt_prev"),
    ).with_columns((pl.col("close") / pl.col("prev_close") - 1).alias("ret"))
    df = df.with_columns(
        pl.col("ret").rolling_std(20).over("symbol").shift(1).alias("vol20_pre"),
        (pl.col("prev_close") / pl.col("close_21") - 1).alias("ret20_pre"),
    )
    day = df.filter(
        (pl.col("date") == d0d)
        & pl.col("ret").is_not_null()
        & pl.col("ret20_pre").is_not_null()
        & pl.col("vol20_pre").is_not_null()
        & (pl.col("prev_close") > 0)
    )
    if day.height < 500:
        return None
    day = day.with_columns(
        pl.col("symbol").map_elements(_board_limit, return_dtype=pl.Float64).alias("limit_pct"),
        pl.col("amt_prev").clip(1e5, None).log().alias("ln_amt"),
    ).with_columns(
        (
            ((pl.col("ret") - pl.col("limit_pct")).abs() < 0.0025)
            & ((pl.col("close") - pl.col("high")).abs() < 1e-6)
        ).alias("is_limit_up")
    )

    y = day["ret"].to_numpy() * 100
    feats = {
        "ret20_pre": day["ret20_pre"].to_numpy() * 100,
        "vol20_pre": day["vol20_pre"].to_numpy() * 100,
        "ln_amt": day["ln_amt"].to_numpy(),
    }
    Z = np.column_stack([(v - v.mean()) / (v.std() or 1) for v in feats.values()])
    beta, tval, r2 = _ols(y, Z)
    resid = y - np.column_stack([np.ones(len(Z)), Z]) @ beta

    q = day.with_columns(
        pl.col("ret20_pre").qcut(5, labels=[f"Q{i}" for i in range(1, 6)]).alias("bucket")
    )
    buckets = (
        q.group_by("bucket")
        .agg(
            pl.len().alias("n"),
            (pl.col("ret20_pre") * 100).median().alias("ret20_med_pct"),
            (pl.col("ret") * 100).median().alias("ret_med_pct"),
            pl.col("is_limit_up").mean().alias("limit_up_share"),
        )
        .sort("bucket")
    )

    rk = day.select(["symbol", "ret"]).with_columns(
        pl.Series("resid_pp", resid), (pl.col("ret") * 100).alias("ret_pct")
    )
    board = (
        rk.with_columns(
            pl.when(pl.col("symbol").str.contains(r"^(688|689)")).then(pl.lit("科创板"))
            .when(pl.col("symbol").str.contains(r"^(300|301)")).then(pl.lit("创业板"))
            .when(pl.col("symbol").str.contains(r"^(4|8|920)")).then(pl.lit("北交所"))
            .otherwise(pl.lit("主板")).alias("board")
        )
        .group_by("board")
        .agg(
            pl.len().alias("n"),
            pl.col("resid_pp").median().alias("resid_med_pp"),
            pl.col("ret_pct").median().alias("ret_med_pct"),
        )
        .sort("resid_med_pp", descending=True)
    )
    names = None
    ip = Path(data_dir) / "instruments" / "instruments.parquet"
    if ip.exists():
        try:
            names = pl.read_parquet(ip, columns=["symbol", "name"])
        except Exception:  # noqa: BLE001
            names = None

    def _rows(n: int, asc: bool) -> list[dict]:
        r = rk.sort("resid_pp", descending=not asc).head(n)
        if names is not None:
            r = r.join(names, on="symbol", how="left")
        cols = ["symbol", "name", "ret_pct", "resid_pp"] if names is not None else ["symbol", "ret_pct", "resid_pp"]
        return r.select(cols).with_columns(
            pl.col("ret_pct").round(2), pl.col("resid_pp").round(2)
        ).to_dicts()

    lim = day.filter(pl.col("is_limit_up"))
    rho = day.select(pl.corr("ret", "ret20_pre", method="spearman"))[0, 0]
    prof = None
    if lim.height:
        prof = {
            "n": int(lim.height),
            "ret20_med_pct": round(float(lim["ret20_pre"].median() * 100), 2),
            "ret20_all_med_pct": round(float(day["ret20_pre"].median() * 100), 2),
        }

    return {
        "n": int(day.height),
        "spearman": round(float(rho), 3) if rho is not None else None,
        "limit_up_profile": prof,
        "ret_median_pct": round(float(day["ret"].median() * 100), 2),
        "up_share": round(float((day["ret"] > 0).mean()), 4),
        "limit_up_n": int(day.filter(pl.col("is_limit_up")).height),
        "share_positive_20d_ret": round(float((day["ret20_pre"] > 0).mean()), 4),
        "regression": {
            "x": list(feats.keys()),
            "coef_std": [round(float(b), 3) for b in beta[1:]],
            "t": [round(float(t), 2) for t in tval[1:]],
            "r2": round(float(r2), 4),
        },
        "quintiles": [
            {
                "bucket": r["bucket"],
                "n": r["n"],
                "ret20_med_pct": round(r["ret20_med_pct"], 2),
                "ret_med_pct": round(r["ret_med_pct"], 2),
                "limit_up_share": round(r["limit_up_share"], 4),
            }
            for r in buckets.to_dicts()
        ],
        "resid_by_board": [
            {
                "board": r["board"],
                "n": r["n"],
                "resid_med_pp": round(r["resid_med_pp"], 2),
                "ret_med_pct": round(r["ret_med_pct"], 2),
            }
            for r in board.to_dicts()
        ],
        "resid_std_pp": round(float(np.std(resid)), 2),
        "top_resid": _rows(8, False),
        "bottom_resid": _rows(8, True),
    }


def ensure(data_dir: Path, d0: str) -> dict | None:
    """冻结 crosssec。已存在则不动（只追加）；日线不足则跳过，下次再试。"""
    data_dir = Path(data_dir)
    obj = load(data_dir, d0)
    if obj is not None:
        return obj
    cs = crosssec(data_dir, d0)
    if cs is None:
        return None
    obj = {
        "version": 1,
        "engine_version": ENGINE_VERSION,
        "date": d0,
        "frozen_at": date.today().isoformat(),
        "corpus": None,
        "time_split": None,
        "narratives": [],
        "hypotheses": [],
        "crosssec": cs,
    }
    _save(data_dir, d0, obj)
    return obj


# ---------------------------------------------------------------- 指标

def _row_on(h: pl.DataFrame, d: str) -> dict | None:
    dts = [x.isoformat() if hasattr(x, "isoformat") else str(x) for x in h["date"].to_list()]
    if d not in dts:
        return None
    return h.row(dts.index(d), named=True)


def metrics(data_dir: Path, ev: dict) -> dict:
    """事件用到的全部可算指标。缺数据的一律给 None，不用 0 冒充。"""
    data_dir = Path(data_dir)
    d0 = ev["date"]
    out: dict = {"as_of": None}

    hp = data_dir / "regime_history" / "part.parquet"
    h = pl.read_parquet(hp) if hp.exists() else None
    if h is not None:
        hd = [x.isoformat() if hasattr(x, "isoformat") else str(x) for x in h["date"].to_list()]
        out["as_of"] = hd[-1]
        i0 = hd.index(d0) if d0 in hd else None
        if i0 is not None:
            for k in (1, 3, 5):
                if i0 + k < len(hd):
                    r = h.row(i0 + k, named=True)
                    out[f"t{k}_limit_up"] = int(r.get("limit_up") or 0)
                    out[f"t{k}_above20_pct"] = round(float(r["above_ma20_pct"]) * 100, 1)
            if i0 + 5 < len(hd):
                r5 = h.row(i0 + 5, named=True)
                out["t5_max_consec"] = int(r5.get("max_consecutive") or 0)
                seg = h["total_amount"].to_list()[i0 + 1: i0 + 6]
                if len(seg) == 5:
                    out["avg_amount_5d_yi"] = round(sum(float(x) for x in seg) / 5 / 1e8, 0)

    px = _index_px(data_dir)
    if px is not None:
        hs = px.filter(pl.col("symbol") == "000300.SH").sort("date")
        dts = [x.isoformat() if hasattr(x, "isoformat") else str(x) for x in hs["date"].to_list()]
        if d0 in dts:
            i0 = dts.index(d0)
            c0 = float(hs["close"][i0])
            out["idx_close_shock"] = round(c0, 2)
            if i0 + 1 < len(dts):
                o = float(hs["open"][i0 + 1])
                c = float(hs["close"][i0 + 1])
                out["t1_ret_pct"] = round((c / c0 - 1) * 100, 2)
                out["t1_body_pct"] = round((c / o - 1) * 100, 2) if o else None
            if i0 + 5 < len(dts):
                out["t5_ret_pct"] = round((float(hs["close"][i0 + 5]) / c0 - 1) * 100, 2)
                # 风格腿：中证银行相对沪深300 的 5 日收益（存量搬家的直接读数）
                d5 = dts[i0 + 5]
                bank = px.filter(pl.col("symbol") == BANK_INDEX).sort("date")
                bd = [x.isoformat() if hasattr(x, "isoformat") else str(x) for x in bank["date"].to_list()]
                if d0 in bd and d5 in bd:
                    b0, b5 = float(bank["close"][bd.index(d0)]), float(bank["close"][bd.index(d5)])
                    out["rel_bank_5d_pct"] = round(((b5 / b0) / (float(hs["close"][i0 + 5]) / c0) - 1) * 100, 2)

    mg = data_dir / "margin" / "daily.parquet"
    if mg.exists():
        try:
            m = pl.read_parquet(mg).sort("date")
            md = [str(x) for x in m["date"].to_list()]
            out["margin_as_of"] = md[-1]
            # 取「冲击日之后第一个披露日」，不是最新一天——两融 T−6 披露，
            # 等数据追上时 latest 已经是 6 个交易日之后，用 latest 会把 T+1 的变化
            # 读成一周的变化。同理，冲击日当天首次出现时 latest−base 恒为 0，
            # 会把「还没披露」读成「零变化」，正好落进 H1 的 hit 区间。宁可不判。
            after = [x for x in md if x > d0]
            if d0 in md and after:
                i0m, i1m = md.index(d0), md.index(after[0])
                out["margin_t1_date"] = after[0]
                out["margin_chg_yi"] = round(
                    float(m["fin_balance"][i1m]) - float(m["fin_balance"][i0m]), 1
                )
        except Exception as e:  # noqa: BLE001
            logger.warning("margin 读取失败: %s", e)

    # T+5 涨停组相对全市场的超额：只在 T+5 行情存在时算
    d0d = date.fromisoformat(d0)
    if h is not None:
        hd = [x.isoformat() if hasattr(x, "isoformat") else str(x) for x in h["date"].to_list()]
        i0 = hd.index(d0) if d0 in hd else None
        if i0 is not None and i0 + 5 < len(hd):
            try:
                df = _daily(data_dir, date.fromordinal(d0d.toordinal() - 15), date.fromisoformat(hd[i0 + 5]))
                if df is not None:
                    lu = limit_up_symbols(df, d0d)
                    px5 = df.filter(pl.col("date") == date.fromisoformat(hd[i0 + 5])).select(["symbol", "close"])
                    base5 = df.filter(pl.col("date") == d0d).select(["symbol", pl.col("close").alias("c0")])
                    j = base5.join(px5, on="symbol").with_columns(
                        (pl.col("close") / pl.col("c0") - 1).alias("r")
                    )
                    if j.height > 100 and lu:
                        basket = j.filter(pl.col("symbol").is_in(list(lu)))
                        if basket.height >= 20:
                            out["t5_limitup_med_pct"] = round(float(basket["r"].median() * 100), 2)
                            out["t5_market_med_pct"] = round(float(j["r"].median() * 100), 2)
                            out["t5_limitup_spread_pct"] = round(
                                out["t5_limitup_med_pct"] - out["t5_market_med_pct"], 2
                            )
            except Exception as e:  # noqa: BLE001 — 解剖失败不该让账本消失
                logger.warning("T+5 涨停组计算失败 %s: %s", d0, e)
    return out


_OPS = {
    "lt": lambda v, x: v < x,
    "lte": lambda v, x: v <= x,
    "gt": lambda v, x: v > x,
    "gte": lambda v, x: v >= x,
}


def _eval(check: dict | None, m: dict) -> tuple[str, str]:
    """返回 (status, reading)。status: hit / miss / pending / manual。"""
    if not check:
        return "manual", ""
    parts = check.get("all") or [check]
    reads: list[str] = []
    statuses: list[str] = []
    for p in parts:
        v = m.get(p["metric"])
        unit = p.get("unit", "")
        if v is None:
            statuses.append("pending")
            reads.append(f"{p.get('label', p['metric'])} 待数据")
            continue
        ok = _OPS[p["op"]](v, p["threshold"])
        statuses.append("hit" if ok else "miss")
        reads.append(f"{p.get('label', p['metric'])} {v}{unit}")
    if "pending" in statuses:
        return "pending", " · ".join(reads)
    return ("hit" if all(s == "hit" for s in statuses) else "miss"), " · ".join(reads)


def verdict_of(statuses: dict[str, str], verdicts: list[dict] | None) -> dict | None:
    """把若干条假设的结算状态合成一句读法。第一条命中的规则胜出。

    只在被引用的假设**全部**已结算时才命中（pending / manual 一律不匹配），
    所以「H2 未满足」不会在 H3 还等数据时提前宣布读法被推翻。
    """
    for v in verdicts or []:
        when = v.get("when") or {}
        if when and all(statuses.get(k) == s for k, s in when.items()):
            return {"tag": v.get("tag"), "tone": v.get("tone", "muted"), "text": v.get("text")}
    return None


def build(data_dir: Path, ev: dict) -> dict | None:
    """给一条事件挂上解剖块。无审计文件返回 None（前端不渲染）。"""
    data_dir = Path(data_dir)
    obj = load(data_dir, ev["date"])
    if obj is None:
        # 事件可能是 pipeline 在当日日线落盘之前登记的，那时 ensure 会空跑。
        # 这里补一次；失败只记一次，不在每次 GET 上重试。
        key0 = (str(data_dir), ev["date"])
        if key0 not in _TRIED:
            _TRIED.add(key0)
            try:
                obj = ensure(data_dir, ev["date"])
            except Exception as e:  # noqa: BLE001
                logger.warning("audit 补冻结失败 %s: %s", ev["date"], e)
        if obj is None:
            return None
    key = (str(data_dir), ev["date"], str(obj.get("frozen_at")), ev.get("settled_through"))
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
    if hit is not None:
        return hit

    hyps = []
    if obj.get("hypotheses"):
        m = metrics(data_dir, ev)
    else:
        m = {}
    # 人工记账优先于自动判定：同一件事，人看过一遍就该覆盖脚本的猜测。
    obs = {o["id"]: o for o in obj.get("observations") or [] if o.get("id")}
    for h in obj["hypotheses"]:
        status, reading = _eval(h.get("check"), m)
        o = obs.get(h.get("id"))
        if o:
            status = o.get("status") or status
            reading = o.get("reading") or reading
        # 一个指标都没拿到时，与其显示「X 待数据 · Y 待数据」，不如退回判据本身，
        # 读者至少知道在等什么。部分拿到时保留读数，方便看「一半已兑现」。
        if status == "pending" and reading.count("待数据") == len(reading.split(" · ")):
            reading = ""
        hyps.append({
            "id": h.get("id"),
            "claim": h.get("claim"),
            "rule": h.get("rule"),
            "at": h.get("at"),
            "status": status,
            "reading": reading,
            "observed_at": (o or {}).get("as_of"),
        })
    verdict = verdict_of({h["id"]: h["status"] for h in hyps}, obj.get("verdicts"))

    out = {
        "ok": True,
        "date": obj.get("date"),
        "verdict": verdict,
        "frozen_at": obj.get("frozen_at"),
        "corpus": obj.get("corpus"),
        "time_split": obj.get("time_split"),
        "time_split_5m": obj.get("time_split_5m"),
        "narratives": obj.get("narratives") or [],
        "hypotheses": hyps,
        "crosssec": obj.get("crosssec"),
        "metrics": m,
    }
    with _CACHE_LOCK:
        if len(_CACHE) > 32:
            _CACHE.clear()
        _CACHE[key] = out
    return out


# ---------------------------------------------------------------- CLI

def _main() -> None:
    ap = argparse.ArgumentParser(description="冻结某次冲击的事件解剖")
    ap.add_argument("--date", required=True)
    ap.add_argument("--data-dir", default=str(Path(__file__).resolve().parents[3] / "data"))
    args = ap.parse_args()
    data_dir = Path(args.data_dir)
    obj = load(data_dir, args.date)
    cs = crosssec(data_dir, args.date)
    if cs is None:
        print(f"日线不足，无法计算 {args.date} 的横截面")
        raise SystemExit(1)
    if obj is None:
        obj = {
            "version": 1, "engine_version": ENGINE_VERSION, "date": args.date,
            "frozen_at": date.today().isoformat(), "corpus": None, "time_split": None,
            "narratives": [], "hypotheses": [], "crosssec": cs,
        }
    elif obj.get("crosssec"):
        print(f"{args.date} 的 crosssec 已冻结，不覆盖")
    else:
        obj["crosssec"] = cs
    _save(data_dir, args.date, obj)
    r = cs["regression"]
    print(f"{args.date} n={cs['n']} R²={r['r2']} coef={r['coef_std']} t={r['t']}")


if __name__ == "__main__":
    _main()
