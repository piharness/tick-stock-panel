"""稳定性：把样本切成两半，看 speed 的横截面秩相关。若是噪声则无法复现。"""
import duckdb, pandas as pd, numpy as np
con = duckdb.connect(); con.execute("set threads=6")
P = "'data/_diag_info_panel.parquet'"

def slopes(where="true", minobs=150, extra=""):
    return con.sql(f"""
    with d as (select * from {P} where {where} and f_ex is not null and r_on is not null and r_in is not null),
    a as (
      select symbol, count(*) n,
        (count(*)*sum(f_ex*r_on)  - sum(f_ex)*sum(r_on))  / nullif(count(*)*sum(f_ex*f_ex)-sum(f_ex)^2,0) b_on,
        (count(*)*sum(f_ex*r_in)  - sum(f_ex)*sum(r_in))  / nullif(count(*)*sum(f_ex*f_ex)-sum(f_ex)^2,0) b_in,
        (count(*)*sum(f_ex*r_tot) - sum(f_ex)*sum(r_tot)) / nullif(count(*)*sum(f_ex*f_ex)-sum(f_ex)^2,0) b_tot
      from d group by 1 having count(*) >= {minobs}
    )
    select *, b_on/b_tot speed {extra} from a where b_tot > 0.2
    """).df()

h1 = slopes("date < DATE '2023-01-01'")
h2 = slopes("date >= DATE '2023-01-01'")
m = h1.merge(h2, on="symbol", suffixes=("_1", "_2"))
print(f"两段交集标的 {len(m)}")
for c in ("speed", "b_on", "b_tot", "b_in"):
    print(f"  {c:7s} pearson={m[c+'_1'].corr(m[c+'_2']):.3f}  spearman={m[c+'_1'].rank().corr(m[c+'_2'].rank()):.3f}")

# 分年度
yrs = con.sql(f"select distinct year(date) y from {P} order by y").df().y.tolist()
res = {}
for y in yrs:
    s = slopes(f"date >= DATE '{y}-01-01' and date < DATE '{y+1}-01-01'", minobs=100)
    res[y] = s.set_index("symbol").speed
R = pd.DataFrame(res)
print("\n=== 分年度 speed 均值/标准差 ===")
print(pd.DataFrame({"mean": R.mean(), "sd": R.std(), "n": R.notna().sum()}).round(4).to_string())
print("\n=== 年度间秩相关矩阵 ===")
print(R.rank().corr().round(2).to_string())
# 每年均值的标准误（判断年份差异是否只是抽样噪声）
print("\n=== 单年 speed 的横截面分布 ===")
print(R.describe().T[["mean","std","min","25%","50%","75%","max"]].round(4).to_string())
R.to_parquet("data/_diag_info_speed_byyear.parquet")
