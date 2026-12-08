"""A股「信息反应速度」横截面：隔夜/日内分解 + 行业共同冲击响应。

指标定义
  r_tot = ln(close_t/close_{t-1}) = r_on + r_in      （前复权，恒等式）
  f_ex  = 行业等权收益剔除自身 = (n*f - r_i)/(n-1)
  b_on  = cov(f_ex, r_on)/var(f_ex)                  隔夜响应
  b_in  = cov(f_ex, r_in)/var(f_ex)                  日内响应
  SPEED = b_on/(b_on+b_in)                           信息在开盘前被消化的份额
滞后项 LAG1..3 = cov(f_ex_{t-k}, r_tot)/var(f_ex)    当期反应之外残留的漂移
"""
import duckdb, numpy as np, pandas as pd, sys

con = duckdb.connect(); con.execute("set threads=6")
START = sys.argv[1] if len(sys.argv) > 1 else "2019-01-01"

PANEL = f"""
with k as (
  select symbol, date, open, close, amount, turnover_rate
  from read_parquet('data/kline_daily_enriched/*/*.parquet')
  where date >= DATE '{START}' and open > 0 and close > 0 and amount > 0
),
l as (
  select *, lag(close) over (partition by symbol order by date) prev_close,
         row_number() over (partition by symbol order by date) rn
  from k
)
select symbol, date, open, close, amount, turnover_rate,
       ln(close/prev_close) r_tot, ln(open/prev_close) r_on, ln(close/open) r_in
from l where prev_close is not null and rn > 1
"""
df = con.sql(PANEL).df()
df = df[df.r_tot.notna()].copy()

# 涨跌停/异常截断标记（不剔除，只打标）
df["extreme"] = df.r_tot.abs() > 0.095

ind = con.sql("""select symbol, 所属同花顺行业 ind from read_parquet('data/ext_data/ext_hy_ths/part.parquet')""").df()
df = df.merge(ind, on="symbol", how="left")
df["ind"] = df["ind"].fillna("未分类")
print(f"panel rows={len(df):,} syms={df.symbol.nunique()} days={df.date.nunique()}")

# ---- 行业等权收益（剔除自身）----
g = df.groupby(["date", "ind"]).agg(n=("symbol", "size"),
                                    s_tot=("r_tot", "sum"),
                                    s_on=("r_on", "sum"),
                                    s_in=("r_in", "sum")).reset_index()
g = g[g.n >= 10]                      # 行业当日有效成员≥10，否则不构成"共同信息"
df = df.merge(g, on=["date", "ind"], how="inner")
df["f_ex"] = (df.s_tot - df.r_tot) / (df.n - 1)

# 滞后行业收益（按 symbol，因为停牌不等长）
df = df.sort_values(["symbol", "date"])
for k in (1, 2, 3):
    df[f"f_lag{k}"] = df.groupby("symbol")["f_ex"].shift(k)

print(f"after industry filter rows={len(df):,} syms={df.symbol.nunique()} inds={df.ind.nunique()}")

def reg_cols(d, prefix, ycol, xcols):
    """按 symbol 的 OLS 闭式解，返回 slope 表。单变量可多 x，但这里逐 x 单独回归。"""
    out = {}
    for x in xcols:
        sub = d[[ "symbol", x, ycol]].dropna()
        gg = sub.groupby("symbol").apply(
            lambda t: float(np.polyfit(t[x].values, t[ycol].values, 1)[0]) if len(t) >= 200 and t[x].std() > 0 else np.nan,
            include_groups=False)
        out[f"{prefix}_{x}"] = gg
    return pd.DataFrame(out)

# ---- 主回归：当期隔夜/日内分解（全样本）----
res = reg_cols(df, "all", "r_tot", ["f_ex"])          # 总响应
res = res.rename(columns={"all_f_ex": "b_tot"})
for y in ("r_on", "r_in"):
    r2 = reg_cols(df, "all", y, ["f_ex"])
    res[f"b_{y[2:]}"] = r2["all_f_ex"]

# ---- 滞后响应 ----
for k in (1, 2, 3):
    r3 = reg_cols(df, "all", "r_tot", [f"f_lag{k}"])
    res[f"b_lag{k}"] = r3[f"all_f_lag{k}"]

# ---- 稳健性：剔除涨跌停/极端日 ----
dfn = df[~df.extreme]
resn = reg_cols(dfn, "norm", "r_tot", ["f_ex"]).rename(columns={"norm_f_ex": "b_tot_norm"})
for y in ("r_on", "r_in"):
    resn[f"b_{y[2:]}_norm"] = reg_cols(dfn, "norm", y, ["f_ex"])["norm_f_ex"]
for k in (1, 2, 3):
    resn[f"b_lag{k}_norm"] = reg_cols(dfn, "norm", "r_tot", [f"f_lag{k}"])[f"norm_f_lag{k}"]

# ---- 冲击日子样本：|f_ex| 位于个股自身分布的 top 20% ----
df["f_abs_q"] = df.groupby("symbol")["f_ex"].transform(lambda s: s.abs().rank(pct=True))
dfs = df[df.f_abs_q >= 0.8]
ress = reg_cols(dfs, "shk", "r_tot", ["f_ex"]).rename(columns={"shk_f_ex": "b_tot_shk"})
for y in ("r_on", "r_in"):
    ress[f"b_{y[2:]}_shk"] = reg_cols(dfs, "shk", y, ["f_ex"])["shk_f_ex"]

out = res.join(resn).join(ress)
out["speed"] = out.b_on / out.b_tot
out["speed_norm"] = out.b_on_norm / out.b_tot_norm
out["speed_shk"] = out.b_on_shk / out.b_tot_shk
out["drift"] = (out.b_lag1 + out.b_lag2 + out.b_lag3) / out.b_tot
out["drift_norm"] = (out.b_lag1_norm + out.b_lag2_norm + out.b_lag3_norm) / out.b_tot_norm
out = out.join(df.groupby("symbol").agg(n_obs=("r_tot", "size"),
                                        sd_tot=("r_tot", "std"),
                                        mean_turn=("turnover_rate", "mean"),
                                        extreme_rate=("extreme", "mean")))
out.to_parquet("data/_diag_info_speed.parquet")
print("\n", out.describe().T[["count","mean","std","min","25%","50%","75%","max"]].round(4).to_string())
print("\nvalid speed:", out.speed.notna().sum(), "of", len(out))
