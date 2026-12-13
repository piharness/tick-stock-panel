"""全市场个股五态分布 —— 指数状态失真的解药。

## 为什么需要它

五个宽基里大盘（上证 −14.5% / 沪深300 −21.1%）还在顶部形成、小盘（中证500
−28.2% / 中证1000 −31.5% / 创业板 −46.5%）全部进入底部形成——−25% 确认线
恰好卡在中间。等权指数 −25.9% 与小盘一致。**指数的状态是它权重层的状态**，
不是市场的状态。

把每只股票各自跑一遍五态机再聚合，得到的才是「市场此刻在做什么」：
多少比例的股票在底部形成、多少还在顶部形成。这是唯一能回答
「散户出清了没有」的口径——出清发生在个股，不在指数。

## 口径

- 窗口 2023-10 起（≥773 个交易日）：足够覆盖 2024-02 低点以来的完整一轮；
- 复权：`kline_daily.close × 累积 ex_factor`（除权事件来自 adj_factor/all.parquet）。
  不复权的话，每年两三次分红跳空会被 ZigZag 当成真下跌，累计能把熊市「造」出来；
- **只跑历史 ≥500 日的股票**（与 etf_state_history 同一门槛）：次新股上市初段
  的涨跌停与大波动会污染「上行/下行」的占比；
- 分母 = 当日有数据且通过门槛的股票数（不是恒定的 5586）。

## 产出

- `data/stock_state_history.parquet`：date × 五态计数列。share 在读取时算，
  不在文件里冻（分母会随退市/停牌变）。
- `data/stock_state_transitions.parquet`：date × 每日「转入各态」的只数。
  底部形成放量 + 后续转入下行归零 = 个股层的底部确认（用 2024-09 与
  2026-11 两个大底校准过：真信号两次都被抓住，三次假启动都被过滤）。
- `stock_state_history.parquet` 同时携带 `ew_ret/ew_n`：**等权基准与本分布同源**——
  同一批复权序列、同一个「过门槛」分母。曾用 regime_breadth 的 ew_index（停在 11-27
  的研究产物）+ enriched 中位数补 12 月，那是口径事故：ew_index 是**均值**累乘，
  中位数与它每天差 0.27pp、8 天能把 fwd20 挪动 1-2pp。等权代理必须与分母同源。
- `data/stock_state_events.parquet`：逐股转换事件（symbol/date/from/to）。
  个股轨迹展开与两个活动假设（H1 落后补涨 / H2 早批走坏传导）的累积验证
  都从这里读——假设登记簿的样本随每波事件自动 +1，见 stocks_detail 的 docstring。
- `data/stock_state_progress.parquet`：symbol × 当前状态 × 距下次状态转换
  还差几个百分点（gap_pp），外加个股明细列（行业/名称/现价/当日涨跌/
  自转入累计/转入后最高最低）。聚合成分段横条就是「出清进度谱」，下钻
  就是 /lifecycle 的「个股」视图。**不输出「低吸候选/风险名单」判定**——
  「落后批次补涨」只有 4 个批次样本的弱支持，「早批走坏→落后跟随」完全
  没验证过；页面摆事实，操作判断留给读者。

## 耗时与调度

实测 5586 只 × 773 天 ≈ 20s（Lifecycle 构造 18s + 聚合 2s）。挂 reconciler
每天盘后跑一次，不在请求路径里。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np
import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.services.market_lifecycle import STATE_ORDER, Lifecycle  # noqa: E402

THRESHOLD = 0.25
MIN_DAYS = 500
#: 窗口起点（YYYY-MM）。773 个交易日覆盖 2024-02 低点整轮。
WINDOW_FROM = "2023-10"
STATE_IDS = {s: i for i, s in enumerate(STATE_ORDER)}


def _load_adj_closed(data_dir: Path) -> pl.DataFrame:
    dirs = sorted(
        d for d in (data_dir / "kline_daily").glob("date=*")
        if d.name.split("=", 1)[1] >= WINDOW_FROM
    )
    if not dirs:
        raise SystemExit("kline_daily 没有 2023-10 之后的分区")
    files = [str(d / "*.parquet") for d in dirs]
    k = (
        pl.scan_parquet(files, extra_columns="ignore")
        .select(["symbol", "date", "close"])
        .sort("date")
        .unique(subset=["symbol", "date"], keep="first")
        .collect()
    )
    adj = pl.read_parquet(
        data_dir / "adj_factor" / "all.parquet",
        columns=["symbol", "trade_date", "ex_factor"],
    ).rename({"trade_date": "date"})
    k = (
        k.join(adj, on=["symbol", "date"], how="left")
        .with_columns(pl.col("ex_factor").fill_null(1.0))
        .sort(["symbol", "date"])
        .with_columns(pl.col("ex_factor").cum_prod().over("symbol").alias("cumf"))
        .with_columns((pl.col("close") * pl.col("cumf")).alias("adj_close"))
        .filter(pl.col("adj_close") > 0)
        # 停牌跨段保护：与上一个交易日间隔 >15 个自然日的收益置空（复牌跳空不是日收益，
        # regime_breadth 同款处理——只是这里按复权序列算）。
        .with_columns([
            # Date.diff() 返回 Duration[μs]：cast(Int64) 得到的还是**微秒数**（3.4e11），
            # 与 15 比较仍然恒真——第一版 cast 补丁因此无效。必须 dt.total_days()。
            pl.col("date").diff().over("symbol").dt.total_days().alias("_gap_days"),
            (pl.col("adj_close") / pl.col("adj_close").shift(1).over("symbol") - 1).alias("ret"),
        ])
        # then(None) 必须显式 dtype，否则整列被推断成 Null 类型——第一版这里让 773 天的
        # ret 全部变 null（polars 的 when/then/otherwise 不做类型提升）。
        .with_columns(pl.when(pl.col("_gap_days") > 15).then(pl.lit(None, dtype=pl.Float64)).otherwise(pl.col("ret")).alias("ret"))
    )
    return k.select(["symbol", "date", "adj_close", "ret"])


def build(data_dir: Path = Path("data"), out: Path | None = None) -> dict:
    t0 = time.time()
    k = _load_adj_closed(data_dir)
    n_sym = k["symbol"].n_unique()

    all_dates = sorted(k["date"].unique().to_list())
    date_idx = {d: i for i, d in enumerate(all_dates)}
    n_day = len(all_dates)
    mat = np.zeros((n_day, len(STATE_ORDER)), dtype=np.int32)

    trans = np.zeros((n_day, len(STATE_ORDER)), dtype=np.int32)
    prog_rows: list[dict] = []
    ev_rows: list[dict] = []
    sub_all_last = None
    done = skipped = 0
    for sub in k.partition_by("symbol", as_dict=False):
        if sub.height < MIN_DAYS:
            skipped += 1
            continue
        sub = sub.sort("date")
        try:
            lc = Lifecycle(sub["symbol"][0], sub.select(["date", pl.col("adj_close").alias("close")]), THRESHOLD, with_stats=False)
        except (ValueError, IndexError):
            skipped += 1
            continue
        pts = lc.points
        idx = np.fromiter((date_idx[d] for d in sub["date"].to_list()), dtype=np.int64)
        st = np.fromiter((STATE_IDS[p.state] for p in pts), dtype=np.int64)
        np.add.at(mat, (idx, st), 1)
        # 转换事件流：相邻两天状态不同的次数，按「转入哪一态」计。
        # 第 i 天（窗口首日）不算——没有前态。指数见底前，「转入底部形成」先放量；
        # 见顶前「转入顶部形成」先放量。这是「先发」假设的原始数据。
        chg = np.nonzero(st[1:] != st[:-1])[0] + 1
        if chg.size:
            np.add.at(trans, (idx[chg], st[chg]), 1)
            # 逐股转换事件：个股轨迹展开 + H1/H2 假设的累积样本。
            for ci in chg:
                # ci 是 np.int64——polars Series 不接受 numpy 索引键，必须转 int。
                c = int(ci)
                ev_rows.append({
                    "symbol": sub["symbol"][0],
                    "date": str(sub["date"][c]),
                    "from": STATE_ORDER[int(st[c - 1])],
                    "to": STATE_ORDER[int(st[c])],
                })
        # 状态内进度：距下一次状态转换还差几个百分点。band = 0.4θ 是形成带，
        # θ 是确认线——两条线都是状态机的真实出口，不是另设的门槛。
        last_pt = pts[-1]
        now_px = float(sub["adj_close"][-1])
        st_name = last_pt.state
        gap = None
        try:
            if st_name == "downtrend":
                gap = (lc.band_up - (now_px / last_pt.low_px - 1)) * 100
            elif st_name == "bottom_forming":
                gap = (lc.theta_up - (now_px / last_pt.low_px - 1)) * 100
            elif st_name == "top_forming":
                gap = (lc.theta_dn + (now_px / last_pt.high_px - 1)) * 100
            elif st_name == "uptrend":
                gap = (lc.band_dn - abs(now_px / last_pt.high_px - 1)) * 100
        except ZeroDivisionError:
            gap = None
        # 状态内进度之外，顺带算三个操作读数：自转入以来累计、转入后最高/最低
        # （相对转入日收盘）。它们是「这批已经涨过多少 / 浮动盈亏区间」——
        # 早批与晚批的差异全在这两个数里，比批次标签本身更有用。
        rets = sub["ret"].to_list()
        si = last_pt.since_index
        after = [r for r in rets[si + 1 :] if r is not None]
        cum = 1.0
        hi = 0.0
        lo = 0.0
        run = 1.0
        for r in after:
            run *= (1 + r)
            hi = max(hi, run - 1)
            lo = min(lo, run - 1)
        cum = run - 1
        prog_rows.append({
            "symbol": sub["symbol"][0],
            "state": st_name,
            "gap_pp": round(gap, 2) if gap is not None else None,
            "since": str(sub["date"][last_pt.since_index]),
            "close": round(now_px, 3),
            "chg_1d": round(rets[-1], 4) if rets and rets[-1] is not None else None,
            "chg_since": round(cum, 4),
            "chg_high": round(hi, 4),
            "chg_low": round(lo, 4),
            "as_of": str(sub["date"][-1]),
        })
        done += 1

    total = mat.sum(axis=1)
    # 等权基准：与分布同一个分母（当日有过门槛数据的股票）的复权日收益均值。
    sub_all_last = k["date"].max()
    ew = (
        k.drop_nulls("ret")
        .group_by("date")
        .agg([pl.col("ret").mean().alias("ew_ret"), pl.len().alias("ew_n")])
        .sort("date")
    )
    ew_map = {r["date"]: (r["ew_ret"], r["ew_n"]) for r in ew.iter_rows(named=True)}
    rows = {"date": all_dates, "n": total.tolist()}
    for i, s in enumerate(STATE_ORDER):
        rows[s] = mat[:, i].tolist()
    rows["ew_ret"] = [ew_map.get(d, (None, None))[0] for d in all_dates]
    rows["ew_n"] = [ew_map.get(d, (None, None))[1] for d in all_dates]
    out_df = pl.DataFrame(rows).filter(pl.col("n") > 0)
    target = out or (data_dir / "stock_state_history.parquet")
    out_df.write_parquet(target)

    t_rows = {"date": all_dates}
    for i, s in enumerate(STATE_ORDER):
        t_rows[f"to_{s}"] = trans[:, i].tolist()
    t_out = pl.DataFrame(t_rows)
    t_out.write_parquet(target.parent / "stock_state_transitions.parquet")

    ev_df = pl.DataFrame(ev_rows).sort(["symbol", "date"])
    ev_df.write_parquet(target.parent / "stock_state_events.parquet")

    prog_df = pl.DataFrame(prog_rows).sort("gap_pp", nulls_last=True)
    # 只保留产出当日有数据的行：停牌股的 state/gap 是它最后交易日（可能是一个月前）
    # 的快照，混进今天的谱 = 把旧数据当新数据。过滤后分母与分布的 n 天然一致。
    last_day = str(sub_all_last) if sub_all_last else None
    if last_day:
        before = prog_df.height
        prog_df = prog_df.filter(pl.col("as_of") == last_day)
        if before != prog_df.height:
            print(f"progress 过滤非当日快照: {before} → {prog_df.height}")
    # 行业/名称 join 进明细文件（读层不再三表联合， join 是预计算的一部分）
    try:
        hy = pl.read_parquet(data_dir / "ext_data" / "ext_hy_ths" / "part.parquet",
                             columns=["symbol", "股票简称", "所属同花顺行业"])
        prog_df = (
            prog_df.join(hy.rename({"股票简称": "name"}), on="symbol", how="left")
            .with_columns([
                pl.col("所属同花顺行业").str.split("-").list.first().alias("ind"),
                pl.col("name").fill_null(""),
            ])
            .drop("所属同花顺行业")
        )
    except (OSError, pl.exceptions.PolarsError) as e:
        print(f"行业 join 失败（明细不带行业列）: {e}")
    prog_df.write_parquet(target.parent / "stock_state_progress.parquet")

    last = out_df.row(-1, named=True)
    elapsed = time.time() - t0
    summary = {
        "symbols_done": done,
        "symbols_skipped": skipped,
        "days": out_df.height,
        "elapsed_s": round(elapsed, 1),
        "as_of": str(all_dates[-1]),
        "share": {
            s: round(last[s] / last["n"], 4) if last["n"] else None
            for s in STATE_ORDER
        },
    }
    print(
        f"done={done} skipped={skipped} days={out_df.height} elapsed={elapsed:.1f}s "
        f"as_of={summary['as_of']} "
        + " ".join(f"{s}={summary['share'][s]:.1%}" for s in STATE_ORDER if summary["share"][s] is not None)
    )
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", default="data")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    build(Path(args.data_dir), Path(args.out) if args.out else None)


if __name__ == "__main__":
    main()
