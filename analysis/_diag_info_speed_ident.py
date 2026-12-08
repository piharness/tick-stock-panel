"""识别：隔夜收益是否由"前一日A股日内情绪"驱动？
资源股（外盘定价）应无此关联；其他股票应有情绪回吐（负系数）。"""
import duckdb, numpy as np, pandas as pd
con = duckdb.connect(); con.execute("set threads=6")
P = "'data/_diag_info_panel.parquet'"
RES = "('贵金属','工业金属-铜','工业金属-铝','工业金属-铅锌','小金属-其他小金属','油气开采及服务-油服工程','石油加工贸易-石油加工','煤炭开采加工-煤炭开采','港口航运-航运')"

df = con.sql(f"""
with d as (
  select symbol, date, ind, r_on, r_in, r_tot,
         lag(r_in,1) over (partition by symbol order by date) in_l1,
         lag(r_on,1) over (partition by symbol order by date) on_l1,
         case when ind in {RES} then 1 else 0 end res
  from {P} where f_ex is not null
)
select * from d where in_l1 is not null
""").df()
print("rows", len(df))

def slope(g, x, y):
    x = g[x].values; y = g[y].values
    ok = np.isfinite(x) & np.isfinite(y)
    if ok.sum() < 200: return np.nan
    x, y = x[ok], y[ok]
    if x.std() == 0: return np.nan
    return float(np.polyfit(x, y, 1)[0])

rows = []
for y, g in df.groupby(df.date.map(lambda d: d.year)):
    for grp, sub in (("resource", g[g.res==1]), ("other", g[g.res==0])):
        rows.append({"yr": y, "grp": grp,
                     "on_from_in": slope(sub, "in_l1", "r_on"),
                     "on_from_on": slope(sub, "on_l1", "r_on"),
                     "n": len(sub)})
R = pd.DataFrame(rows)
res = R.pivot(index="yr", columns="grp", values=["on_from_in","on_from_on"])
print("\n=== 隔夜收益对前一日收益的斜率（逐年）===")
print(res.round(3).to_string())

print("\n=== 汇总：均值与 t ===")
for m in ("on_from_in","on_from_on"):
    a = R[R.grp=="resource"][m]; b = R[R.grp=="other"][m]
    print(f"{m}: 资源 {a.mean():+.3f} (t={a.mean()/(a.std()/np.sqrt(a.notna().sum())):+.1f}) | "
          f"其他 {b.mean():+.3f} (t={b.mean()/(b.std()/np.sqrt(b.notna().sum())):+.1f})")

# 隔夜持续性
print("\n=== 隔夜波动/均值 ===")
print(df.groupby("res")[["r_on","r_in"]].agg(["mean","std"]).mul(1e2).round(2).to_string())
