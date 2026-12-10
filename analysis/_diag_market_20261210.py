"""核对 2026-12-10 盘面叙事：指数/成交/涨停质量/消费与半导体两条线。只读，不写生产数据。"""
from __future__ import annotations

import duckdb

ROOT = "D:/DSH/tick-stock-panel/data"
con = duckdb.connect()
con.execute("SET threads=4")


def q(sql: str):
    return con.execute(sql).fetchdf()


print("=" * 84)
print("A. 两条线：消费 vs 芯片，指数当日高点 / 收盘 / 回吐")
print("=" * 84)
lines = q(f"""
    WITH t AS (
        SELECT i.name, d.date, d.close, d.high,
               lag(d.close) OVER (PARTITION BY i.symbol ORDER BY d.date) AS pre
        FROM read_parquet('{ROOT}/kline_index_daily/*/part.parquet') d
        JOIN read_parquet('{ROOT}/instruments_index/*.parquet') i USING(symbol)
        WHERE i.name IN ('中证消费','中证白酒','国证食品','科创芯片','国证芯片','消费电子',
                         '科创50','上证指数','创业板指')
          AND d.date >= DATE '2026-12-04'
    )
    SELECT name, strftime(date,'%m-%d') d,
           round((close/pre-1)*100,2) AS chg,
           round((high/pre-1)*100,2) AS high_pct,
           round((close/high-1)*100,2) AS give_back
    FROM t WHERE pre IS NOT NULL ORDER BY name, date
""")
piv = lines.pivot_table(index="name", columns="d",
                        values=["chg", "give_back"], aggfunc="first")
print(piv.round(2).to_string())

print()
print("=" * 84)
print("B. 涨停 / 炸板（用 instruments.limit_up 精确判）")
print("=" * 84)
lim = q(f"""
    WITH e AS (
        SELECT * FROM read_parquet('{ROOT}/kline_daily_enriched/date=2026-12-10/part.parquet')
    ), i AS (
        SELECT symbol, name, limit_up, limit_down, type FROM read_parquet('{ROOT}/instruments/*.parquet')
    )
    SELECT count(*) FILTER (WHERE e.high >= i.limit_up - 0.005) AS touched,
           count(*) FILTER (WHERE e.close >= i.limit_up - 0.005) AS sealed,
           count(*) FILTER (WHERE e.high >= i.limit_up - 0.005
                              AND e.close < i.limit_up - 0.005) AS broke,
           count(*) FILTER (WHERE e.close <= i.limit_down + 0.005) AS limit_down
    FROM e JOIN i USING(symbol)
""")
print(lim.to_string(index=False))
r = lim.iloc[0]
print(f"炸板率 = {int(r.broke)}/{int(r.touched)} = {r.broke/r.touched*100:.1f}%")

print()
print("=" * 84)
print("C. 成交额近 6 日")
print("=" * 84)
amt = q(f"""
    SELECT strftime(date,'%m-%d') d, round(sum(amount)/1e8,0) AS amt_yi,
           sum(CASE WHEN change_pct>0 THEN 1 ELSE 0 END) AS up,
           sum(CASE WHEN change_pct<0 THEN 1 ELSE 0 END) AS down
    FROM read_parquet('{ROOT}/kline_daily_enriched/*/part.parquet')
    WHERE date >= DATE '2026-12-02' GROUP BY date ORDER BY date
""")
print(amt.to_string(index=False))

print()
print("=" * 84)
print("D. 点名个股：今日 + 前一日")
print("=" * 84)
names = ["西安饮食","会稽山","峨眉山A","峨眉山Ａ","西藏旅游","酒鬼酒","舍得酒业",
         "千禾味业","一鸣食品","桂林旅游","云南旅游",
         "臻宝科技","托伦斯","恒运昌","北方华创","盛剑科技",
         "博菲电气","冰山冷热","北纬科技"]
qm = ",".join(f"'{n}'" for n in names)
stk = q(f"""
    SELECT i.name, strftime(e.date,'%m-%d') d, round(e.close,2) AS close,
           round(e.change_pct*100,2) AS chg,
           round((e.high/e.pre_raw-1)*100,2) AS high_pct,
           round((e.close/e.high-1)*100,2) AS give_back,
           round(e.amount/1e8,2) AS amt_yi
    FROM read_parquet('{ROOT}/kline_daily_enriched/*/part.parquet') e
    JOIN read_parquet('{ROOT}/instruments/*.parquet') i USING(symbol)
    JOIN (SELECT e2.date, e2.symbol, e2.close/(1+e2.change_pct) AS pre_raw
          FROM read_parquet('{ROOT}/kline_daily_enriched/*/part.parquet') e2) x
      ON x.date=e.date AND x.symbol=e.symbol
    WHERE i.name IN ({qm}) AND e.date >= DATE '2026-12-09'
    ORDER BY i.name, e.date
""")
print(stk.to_string(index=False))
found = set(stk["name"].tolist())
print("未命中:", [n for n in names if n not in found])
