"""ETF 版「3 根 K 线 × 近 3 个月小样本超额」观察池扫描（一次性/手动）。

口径与 `/kline-patterns` 的 k3 研究同源：
* 组合：151 个（18 经典 + 8 阴阳 + 125 语法），定义取 `app.services.k3_patterns`；
* 池：**最新交易日成交额 > 1 亿** 的股票型 ETF（剔除债/货币/商品/跨境/红利/银行，
  同 `analysis/etf_lifecycle.py::EXCLUDE`），`theme_of(name)` 归主题；
* 价格：`data/etf_lifecycle/daily_adj.parquet` 份额拆分前复权 OHLC；缺失的新 ETF
  用 `kline_etf_enriched` 原始 OHLC（上市不足 20 日无 scale 自然无信号）；
* 窗口：最近 63 个交易日（2026-09-09 ~ 2026-12-14）；t 收盘出信号 → t+1 开盘入场 →
  t+H 收盘出场，基准为同日同池等权（留一法）；
* 小样本：近期 n∈[3,30]、独立事件日 ≥2；正向观察要求 均超额>0 且 后半段>0；
  ETF 没有 7 轮历史基线，所以只输出观察池/前向验证，不套用股票 `buy` 标签。

产出：
  data/.scratch/etf_small_sample_watch_20261215.json
  docs/etf-small-sample-watch-20261215.md
"""
from __future__ import annotations

import glob
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "analysis"))

from app.services.k3_patterns import build_features, iter_patterns
from etf_lifecycle import EXCLUDE, category_of, theme_of

WINDOW = 63
HORIZONS = (3, 5, 10, 20)
MIN_AMOUNT = 1e8
# 在 etf_lifecycle.EXCLUDE 基础上补齐：黄金商品（金ETF/上海金）、跨境（中韩/道琼斯等）
EXTRA_EXCLUDE = r"金ETF|上海金|中韩|道琼斯|韩国|日本|印度|越南|美国|美股|欧洲|亚洲|全球"
SMALL_LO, SMALL_HI = 3, 30
MIN_DAYS = 2
OUT_JSON = ROOT / "data" / ".scratch" / "etf_small_sample_watch_20261215.json"
OUT_DOC = ROOT / "docs" / "etf-small-sample-watch-20261215.md"


def _load_panel(big: pl.DataFrame, syms: list[str]):
    files = sorted(glob.glob(str(ROOT / "data/kline_etf_enriched/date=*/part.parquet")))[-271:]
    dates = [re.search(r"date=([0-9-]+)", f).group(1) for f in files]
    didx = {d: i for i, d in enumerate(dates)}
    sidx = {s: i for i, s in enumerate(syms)}
    T, S = len(dates), len(syms)
    O = np.full((T, S), np.nan)
    H = np.full((T, S), np.nan)
    L = np.full((T, S), np.nan)
    C = np.full((T, S), np.nan)
    A = np.full((T, S), np.nan)
    rows = []
    for f in files:
        x = pl.read_parquet(f, columns=["symbol", "date", "open", "high", "low", "close", "amount"])
        rows.append(x.filter(pl.col("symbol").is_in(syms)))
    enr = pl.concat(rows).with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    for df in (enr,):
        for r in df.iter_rows(named=True):
            i, s = didx.get(r["date"]), sidx.get(r["symbol"])
            if i is None or s is None:
                continue
            O[i, s], H[i, s], L[i, s], C[i, s] = r["open"], r["high"], r["low"], r["close"]
            A[i, s] = r["amount"]
    adj = pl.read_parquet(ROOT / "data/etf_lifecycle/daily_adj.parquet",
                          columns=["symbol", "date", "open", "high", "low", "close"])
    adj = adj.filter(pl.col("symbol").is_in(syms) & pl.col("date").is_in(dates))
    for r in adj.iter_rows(named=True):
        i, s = didx.get(r["date"]), sidx.get(r["symbol"])
        if i is not None and s is not None:
            O[i, s], H[i, s], L[i, s], C[i, s] = r["open"], r["high"], r["low"], r["close"]
    return dates, O, H, L, C, A


def scan() -> dict:
    ins = pl.read_parquet(ROOT / "data/instruments_etf/instruments_etf.parquet")
    meta = ins.filter(~pl.col("name").str.contains(EXCLUDE) & ~pl.col("name").str.contains(EXTRA_EXCLUDE)).with_columns(
        pl.col("name").map_elements(theme_of, return_dtype=pl.Utf8).alias("theme"),
        pl.col("name").map_elements(lambda n: category_of(theme_of(n)), return_dtype=pl.Utf8).alias("category"),
    )
    files = sorted(glob.glob(str(ROOT / "data/kline_etf_enriched/date=*/part.parquet")))
    latest_file = files[-1]
    latest_date = re.search(r"date=([0-9-]+)", latest_file).group(1)
    last = pl.read_parquet(latest_file)
    amt20_df = pl.concat([pl.read_parquet(f, columns=["symbol", "amount"]) for f in files[-20:]]).group_by(
        "symbol").agg(pl.col("amount").mean().alias("amt20"))
    joined = last.join(meta, on="symbol", how="inner").join(amt20_df, on="symbol", how="left")
    big = joined.filter(pl.col("amount") > MIN_AMOUNT).sort("amount", descending=True)
    syms = big["symbol"].to_list()
    sidx = {s: i for i, s in enumerate(syms)}
    meta_map = {r["symbol"]: r for r in big.iter_rows(named=True)}
    dates, O, H, L, C, A = _load_panel(big, syms)
    T, S = len(dates), len(syms)

    # 数据质量
    valid = (np.isfinite(O) & np.isfinite(H) & np.isfinite(L) & np.isfinite(C)
             & (O > 0) & (H > 0) & (L > 0) & (C > 0))
    consistent = valid & (H >= L - 1e-9) & (H >= np.maximum(O, C) - 1e-9) & (L <= np.minimum(O, C) + 1e-9)
    with np.errstate(divide="ignore", invalid="ignore"):
        ret = np.full((T, S), np.nan)
        ret[1:] = C[1:] / C[:-1] - 1
        oc = np.where(consistent, O / C, np.nan)
        hc = np.where(consistent, H / C, np.nan)
        lc = np.where(consistent, L / C, np.nan)
    ret = np.where(consistent, ret, np.nan)
    feat = build_features(ret.astype(np.float32), oc.astype(np.float32), hc.astype(np.float32),
                          lc.astype(np.float32), np.full((T, S), 0.20, dtype=np.float32))
    eligible = consistent & np.isfinite(A) & (A > 0)

    fwd, pool_sum, pool_cnt = {}, {}, {}
    for h in HORIZONS:
        f = np.full((T, S), np.nan)
        tt = np.arange(0, T - h)
        with np.errstate(invalid="ignore", divide="ignore"):
            f[tt] = C[tt + h] / O[tt + 1] - 1
        fwd[h] = f
        m = np.isfinite(f[tt]) & eligible[tt] & eligible[tt + 1]
        ps, pc = np.zeros(T), np.zeros(T, dtype=int)
        ps[tt] = np.where(m, f[tt], 0.0).sum(axis=1)
        pc[tt] = m.sum(axis=1)
        pool_sum[h], pool_cnt[h] = ps, pc

    wk0 = T - WINDOW
    half = wk0 + WINDOW // 2
    latest_hits: dict[str, list[int]] = {}
    stats: dict[tuple[str, int], dict] = {}
    for fam, code, cn, mask in iter_patterns(feat):
        hs = np.flatnonzero(mask[T - 1] & eligible[T - 1])
        if hs.size:
            latest_hits[code] = hs.tolist()
        for h in HORIZONS:
            ev = np.flatnonzero(mask & eligible)
            t = ev // S
            s = ev % S
            k = (t >= wk0) & (t <= T - 1 - h)
            t, s = t[k], s[k]
            ok = np.isfinite(fwd[h][t, s]) & (pool_cnt[h][t] >= 2)
            t, s = t[ok], s[ok]
            if not t.size:
                continue
            f = fwd[h][t, s]
            exc = f - (pool_sum[h][t] - f) / (pool_cnt[h][t] - 1)
            dm: dict[int, list[float]] = {}
            for ti, ei in zip(t, exc):
                dm.setdefault(int(ti), []).append(float(ei))
            dmn = np.array([np.mean(v) for v in dm.values()])
            nd = len(dmn)
            mean = float(dmn.mean())
            h1 = [float(np.mean(v)) for ti, v in dm.items() if ti < half]
            h2 = [float(np.mean(v)) for ti, v in dm.items() if ti >= half]
            h1m = float(np.mean(h1)) if h1 else None
            h2m = float(np.mean(h2)) if h2 else None
            sd = float(dmn.std(ddof=1)) if nd > 1 else 0.0
            stats[(code, h)] = {
                "cn": cn, "family": fam, "n": len(t), "days": nd,
                "mean": mean, "median": float(np.median(dmn)),
                "t": round(mean / (sd / np.sqrt(nd)), 2) if sd > 0 else None,
                "half1": h1m, "half2": h2m,
                "delta": (h2m - h1m) if h1m is not None and h2m is not None else None,
            }

    # 主题代表：同 theme 内 >1亿 ETF 的 20 日日均成交额最大者
    themes = sorted({meta_map[s]["theme"] for s in syms})
    leaders = {}
    for th in themes:
        mem = [s for s in syms if meta_map[s]["theme"] == th]
        mem.sort(key=lambda s: (-(meta_map[s].get("amt20") or 0), -(meta_map[s].get("amount") or 0)))
        leaders[th] = mem[0]

    strict, watch = [], []
    for code, hs in latest_hits.items():
        for h in HORIZONS:
            st = stats.get((code, h))
            if not st:
                continue
            small = SMALL_LO <= st["n"] <= SMALL_HI and st["days"] >= MIN_DAYS
            if not small or st["mean"] <= 0:
                continue
            rec = {
                "pattern": code, "pattern_cn": st["cn"], "horizon": h,
                "n": st["n"], "days": st["days"], "mean_pct": round(st["mean"] * 100, 2),
                "median_pct": round(st["median"] * 100, 2),
                "half2_pct": round(st["half2"] * 100, 2) if st["half2"] is not None else None,
                "t": st["t"],
                "hits": [],
            }
            for si in hs:
                sym = syms[si]
                m = meta_map[sym]
                rec["hits"].append({
                    "symbol": sym, "name": m["name"], "theme": m["theme"],
                    "category": m["category"], "close": float(C[T - 1, si]),
                    "change_pct": round(float(m["change_pct"]) * 100, 2) if m["change_pct"] is not None else None,
                    "amount_yi": round(float(m["amount"]) / 1e8, 2),
                    "amt20_yi": round(float(m["amt20"]) / 1e8, 2) if m["amt20"] is not None else None,
                    "leader": leaders[m["theme"]],
                })
            if st["half2"] is not None and st["half2"] > 0:
                strict.append(rec)
            else:
                watch.append(rec)

    # 同主题选成交额更大的代表：命中 ETF 只负责触发，最终标的取该主题 20 日均额最大者
    def expand(records: list[dict]) -> list[dict]:
        rows = []
        for r in records:
            by_leader: dict[str, list[dict]] = {}
            for hit in r["hits"]:
                by_leader.setdefault(hit["leader"], []).append(hit)
            for leader_sym, hs in by_leader.items():
                lm = meta_map[leader_sym]
                li = sidx[leader_sym]
                rows.append(dict(
                    r,
                    hits=sorted(hs, key=lambda x: -(x["amt20_yi"] or 0)),
                    target={
                        "symbol": leader_sym, "name": lm["name"], "theme": lm["theme"],
                        "close": float(C[T - 1, li]) if np.isfinite(C[T - 1, li]) else lm["close"],
                        "amount_yi": round(float(lm["amount"]) / 1e8, 2),
                        "amt20_yi": round(float(lm["amt20"]) / 1e8, 2) if lm["amt20"] is not None else None,
                        "bars": bars_map.get(leader_sym, 0),
                    },
                ))
        return sorted(rows, key=lambda r: (-r["mean_pct"], r["horizon"]))

    # bars_map 需在展开前可用
    bars = np.isfinite(C).sum(axis=0)
    bars_map = {syms[i]: int(bars[i]) for i in range(S)}
    strict_d = expand(strict)
    watch_d = expand(watch)

    # 全部 >1亿名单 + 主题 leader 标记
    listing = []
    for r in big.iter_rows(named=True):
        th = r["theme"]
        listing.append({
            "symbol": r["symbol"], "name": r["name"], "theme": th,
            "category": r["category"], "close": r["close"],
            "change_pct": round(float(r["change_pct"]) * 100, 2) if r["change_pct"] is not None else None,
            "amount_yi": round(float(r["amount"]) / 1e8, 2),
            "amt20_yi": round(float(r["amt20"]) / 1e8, 2) if r["amt20"] is not None else None,
            "is_leader": leaders[th] == r["symbol"],
        })
    # 数据不足（<21 根）标记
    bars = np.isfinite(C).sum(axis=0)
    bars_map = {syms[i]: int(bars[i]) for i in range(S)}
    for x in listing:
        x["bars"] = bars_map.get(x["symbol"], 0)
        x["insufficient_history"] = x["bars"] < 21

    out = {
        "as_of": latest_date,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "window": {"start": dates[wk0], "end": dates[-1], "trading_days": WINDOW},
        "rules": {
            "min_amount": MIN_AMOUNT, "small_n": [SMALL_LO, SMALL_HI], "min_days": MIN_DAYS,
            "positive": "mean_exc>0 and half2>0", "entry": "t+1 open", "horizons": list(HORIZONS),
        },
        "universe_count": len(listing),
        "theme_count": len(themes),
        "strict": strict_d,
        "watch": watch_d,
        "listing": listing,
        "themes": {th: {"n": sum(1 for x in listing if x["theme"] == th),
                        "leader": leaders[th],
                        "leader_name": meta_map[leaders[th]]["name"]} for th in themes},
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def _fmt(x, d=2):
    return "—" if x is None else f"{x:+.{d}f}%"


def write_doc(out: dict) -> None:
    L: list[str] = []
    L.append("# 成交额 > 1 亿股票型 ETF × 近 3 个月小样本超额观察池（2026-12-15）")
    L.append("")
    L.append(f"**数据日**：{out['as_of']} 收盘（最新完整日线）　**窗口**：{out['window']['start']} → {out['window']['end']}（{out['window']['trading_days']} 个交易日）")
    L.append(f"**池**：最新日成交额 > 1 亿的股票型 ETF，**{out['universe_count']} 只 / {out['theme_count']} 个主题**（剔除债/货币/商品/跨境/红利/银行；`theme_of` 同主题分组）")
    L.append("")
    L.append("> 口径沿用 `/kline-patterns` 的 3 根 K 线 × 近 3 个月小样本超额：151 组合、t 收盘信号→t+1 开盘→t+H 收盘，同日同池等权留一法基准；小样本 = 近 3 月 **n∈[3,30] 且 ≥2 个独立事件日**。ETF 没有股票那套 7 轮历史基线，因此这里只给**观察池/前向验证**，不套用 `buy` 历史确认标签；均超额单位为单次 H 日相对同池超额，非年化、非保证收益。")
    L.append("")
    L.append("## 1. 小样本正向且后半段确认（严格观察池 → 同主题代表）")
    L.append("")
    if out["strict"]:
        L.append("| 主题代表 | 代码 | 主题 | 触发载体 | 形态 | H | 小样本 n/日 | 均超额 | 后半段 | 12-14 收盘 | 最新额(亿) | 20日均额(亿) | 明日买点 |")
        L.append("|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|")
        for r in out["strict"]:
            target = r.get("target")
            if not target:
                continue
            h = r["horizon"]
            trigger = "、".join(
                f"{x['name']} {x['symbol']}" + ("（=代表）" if x["symbol"] == target["symbol"] else "")
                for x in r["hits"][:3]
            )
            L.append("| {} | {} | {} | {} | {} | H{} | {}/{} | {} | {} | {:.3f} | {:.2f} | {} | {}开盘（参考价 {:.3f}） |".format(
                target["name"], target["symbol"], target["theme"],
                trigger,
                r["pattern_cn"], h, r["n"], r["days"], _fmt(r["mean_pct"]),
                _fmt(r["half2_pct"]), target["close"], target["amount_yi"],
                f"{target['amt20_yi']:.2f}" if target["amt20_yi"] is not None else "—",
                out["as_of"] + " 后首个交易日", target["close"]))
        L.append("")
    else:
        L.append("无严格命中。")
        L.append("")

    L.append("## 2. 观察（小样本均值为正、但后半段未确认）")
    L.append("")
    if out["watch"]:
        L.append("| 形态 | H | n/日 | 均超额 | 后半段 | 主题代表命中（同主题取 20 日均额最大） |")
        L.append("|---|---:|---:|---:|---:|---|")
        for r in out["watch"][:30]:
            t = r["target"]
            trig = "、".join(f"{h['name']} {h['symbol']}" for h in r["hits"][:2])
            if len(r["hits"]) > 2:
                trig += f" 等{len(r['hits'])}只"
            who = f"{t['name']} {t['symbol']}（{t['theme']}）"
            if t["symbol"] not in {h["symbol"] for h in r["hits"]}:
                who += f"；触发 {trig}"
            L.append(f"| {r['pattern_cn']} | H{r['horizon']} | {r['n']}/{r['days']} | {_fmt(r['mean_pct'])} | {_fmt(r['half2_pct'])} | {who} |")
    else:
        L.append("无。")
    L.append("")

    L.append("## 3. 全部成交额 > 1 亿股票型 ETF（★ 同主题 20 日均额代表）")
    L.append("")
    L.append("| 代码 | 名称 | 主题 | 类型 | 收盘 | 当日涨跌 | 当日成交额(亿) | 20日均额(亿) | 说明 |")
    L.append("|---|---|---|---|---:|---:|---:|---:|---|")
    for x in sorted(out["listing"], key=lambda x: (-x["amount_yi"], x["symbol"])):
        mark = "★" if x["is_leader"] else ""
        note = "历史不足21日，无法判形态" if x["insufficient_history"] else ""
        amt20 = f"{x['amt20_yi']:.2f}" if x["amt20_yi"] is not None else "—"
        L.append(f"| {x['symbol']} | {x['name']}{mark} | {x['theme']} | {x['category']} | {x['close']:.3f} | {_fmt(x['change_pct'])} | {x['amount_yi']:.2f} | {amt20} | {note} |")
    L.append("")
    L.append("## 4. 风险与局限")
    L.append("")
    L.append("- **小样本不是结论**：n 只有 3–30、事件日 ≥2；同一波行情会让同主题多只 ETF 重复命中，已按主题取 20 日均额最大的代表，但仍是同一注方向。")
    L.append("- **没有股票生命周期基线**：ETF 侧没有 7 个完整轮次的历史基线与状态条件 t，不能把“小样本观察”写成已验证 edge；这是观察池，不是投资建议。")
    L.append("- **成交额口径**：入池用 2026-12-14 最新日成交额 >1亿（159673 等单日冲量会入池但 20 日均额低于 1 亿，已单列）；同主题代表按 20 日均额更大者选，避免被单日放量带偏。")
    L.append("- **价格口径**：优先 `etf_lifecycle/daily_adj.parquet` 份额拆分前复权 OHLC；12 只新 ETF 不在该表，用 `kline_etf_enriched` 原始 OHLC（历史 <21 日标出不判形态）。")
    L.append("- **日期**：最新完整日线只到 2026-12-14；按 t+1 开盘规则买点是 2026-12-15 开盘（不是 12-16）。若需 12-16 买点，需等 12-15 收盘数据后重跑（脚本可复现）。")
    L.append("")
    L.append(f"复现：`backend/.venv/Scripts/python.exe analysis/_etf_small_sample_watch.py`；中间数据 `{OUT_JSON.relative_to(ROOT)}`。")
    OUT_DOC.write_text("\n".join(L) + "\n", encoding="utf-8")


if __name__ == "__main__":
    out = scan()
    write_doc(out)
    print(json.dumps({
        "as_of": out["as_of"], "universe": out["universe_count"], "themes": out["theme_count"],
        "strict": len(out["strict"]), "watch": len(out["watch"]),
        "strict_seen": [(r["pattern_cn"], r["horizon"], r["n"], r["days"], r["mean_pct"], r.get("target", {}).get("symbol")) for r in out["strict"]],
    }, ensure_ascii=False, indent=1))
