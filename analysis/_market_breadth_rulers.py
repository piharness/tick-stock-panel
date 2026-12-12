"""上证 vs 更宽的口径：同一区间四个尺子，量「指数失真」有多大。

口径:
  - 指数收益用收盘价；个股收益用 change_pct 逐股链式累计（区间内 ≥80% 交易日有数据），
    再取截面中位/均值。**不能**拿「日收益中位数」连乘当指数：21 年会被压到 0；
    也不能拿「日均收益」连乘：再平衡 + 涨停/新股偏置会放大到 42 倍。
  - 成交额比 = 最近 20 日全市场日均 / 前 60 日；只能说明热度，不能说明净流入。
  - ETF 只有成交额，没有份额（本地数据边界），所以只能说「活跃度」，不能说「流入」。

复现: backend/.venv/Scripts/python.exe analysis/_market_breadth_rulers.py
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
STOCK = str(ROOT / "data" / "kline_daily_enriched" / "*" / "*.parquet")
ETF = str(ROOT / "data" / "kline_etf_enriched" / "*" / "*.parquet")
WINDOWS = [
    ("2021-09-13", "2024-02-05", "上轮熊"),
    ("2024-02-05", "2026-05-13", "本轮牛"),
    ("2026-05-13", "2026-12-11", "顶至今"),
    ("2026-11-13", "2026-12-11", "最近20日"),
]


def main() -> None:
    con = duckdb.connect()
    con.execute("SET threads=4")

    idx = {
        s: {
            str(r[0]): r[1]
            for r in con.execute(
                f"SELECT CAST(date AS DATE), close FROM read_parquet('{ROOT}/data/index_history/{s}.parquet')"
            ).fetchall()
        }
        for s in ("000001.SH", "000905.SH")
    }

    def stock_dist(a: str, b: str) -> tuple[int, float, float, float, float]:
        q = f"""
        WITH w AS (
          SELECT symbol, sum(ln(1 + change_pct)) s, count(*) n
          FROM read_parquet('{STOCK}')
          WHERE CAST(date AS DATE) > DATE '{a}' AND CAST(date AS DATE) <= DATE '{b}'
            AND change_pct IS NOT NULL AND change_pct > -1 AND change_pct < 1.5
          GROUP BY symbol
          HAVING n >= 0.8 * (
            SELECT count(DISTINCT CAST(date AS DATE)) FROM read_parquet('{STOCK}')
            WHERE CAST(date AS DATE) > DATE '{a}' AND CAST(date AS DATE) <= DATE '{b}'
          )
        )
        SELECT count(*), median(exp(s)-1), avg(exp(s)-1),
               quantile_cont(exp(s)-1, 0.25), quantile_cont(exp(s)-1, 0.75)
        FROM w
        """
        return con.execute(q).fetchone()

    print("区间        上证     中证500   中位股    均值股    中位股 p25~p75   n")
    for a, b, name in WINDOWS:
        n, med, mean, q25, q75 = stock_dist(a, b)
        sh = idx["000001.SH"][b] / idx["000001.SH"][a] - 1
        zz = idx["000905.SH"].get(b, 0) / idx["000905.SH"].get(a, 1) - 1
        print(f"{name:8s} {sh:+7.1%} {zz:+8.1%} {med:+8.1%} {mean:+8.1%}   {q25:+.1%}~{q75:+.1%}   {n}")

    # 成交额：最近 20 日 vs 前 60 日
    ratio = con.execute(f"""
    WITH a AS (SELECT CAST(date AS DATE) d, sum(amount) amt FROM read_parquet('{STOCK}') GROUP BY 1)
    SELECT (SELECT avg(amt) FROM (SELECT amt FROM a ORDER BY d DESC LIMIT 20)) /
           (SELECT avg(amt) FROM (SELECT amt FROM a ORDER BY d DESC LIMIT 60 OFFSET 20))
    """).fetchone()[0]
    print(f"\n最近 20 日全市场日均成交额 / 前 60 日 = {ratio:.2f}×")

    # 宽度摆动的稀有度（2005 起）
    con.execute(f"""
    CREATE OR REPLACE VIEW d AS
    SELECT CAST(date AS DATE) d, median(change_pct) med
    FROM read_parquet('{STOCK}') WHERE change_pct IS NOT NULL GROUP BY 1 ORDER BY 1
    """)
    con.execute("""
    CREATE OR REPLACE VIEW t AS
    SELECT *, (abs(med) >= 0.03)::INT big,
           (sign(med) != sign(lag(med) OVER (ORDER BY d)))::INT flip FROM d
    """)
    con.execute("""
    CREATE OR REPLACE VIEW r AS
    SELECT *, sum(big) OVER (ORDER BY d ROWS 19 PRECEDING) big20,
           sum(flip) OVER (ORDER BY d ROWS 19 PRECEDING) flip20 FROM t
    """)
    cur_big, cur_flip = con.execute("SELECT big20, flip20 FROM r WHERE d = DATE '2026-12-11'").fetchone()
    vals_big = sorted(v[0] for v in con.execute("SELECT big20 FROM r WHERE d >= DATE '2005-02-01'").fetchall() if v[0] is not None)
    vals_flip = sorted(v[0] for v in con.execute("SELECT flip20 FROM r WHERE d >= DATE '2005-02-01'").fetchall() if v[0] is not None)
    import bisect
    pb = bisect.bisect_left(vals_big, cur_big) / len(vals_big) * 100
    pf = bisect.bisect_left(vals_flip, cur_flip) / len(vals_flip) * 100
    print(f"20 日内中位股 |日涨跌| ≥3% 的天数：{cur_big}（2005 以来分位 {pb:.0f}%，中位 {vals_big[len(vals_big)//2]}）")
    print(f"20 日内中位股涨跌方向翻转：{cur_flip} 次（分位 {pf:.0f}%，中位 {vals_flip[len(vals_flip)//2]}）")

    # ETF 活跃度（不是净流入）
    print("\nETF 成交额（无份额，不能证明流入）:")
    etf = con.execute(f"""
    SELECT symbol, CAST(date AS DATE) d, amount, close FROM read_parquet('{ETF}')
    WHERE symbol IN ('512100.SH','510500.SH','159949.SZ','510300.SH') ORDER BY symbol, d
    """).fetchall()
    from collections import defaultdict
    by = defaultdict(list)
    for s, d, amt, px in etf:
        by[s].append((amt, px))
    for s, rows in by.items():
        if len(rows) < 80:
            continue
        a20 = sum(x[0] for x in rows[-20:]) / 20
        a60 = sum(x[0] for x in rows[-80:-20]) / 60
        print(f"  {s}: 20 日均额 {a20/1e8:.1f} 亿 / 前 60 日 {a60/1e8:.1f} 亿 = {a20/a60:.2f}×  "
              f"近 20 日价格 {rows[-1][1]/rows[-21][1]-1:+.1%}")


if __name__ == "__main__":
    main()
