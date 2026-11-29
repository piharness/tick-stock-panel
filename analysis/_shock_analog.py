"""极端普涨日的类比：创业板/科创50 单日暴涨、以及周五暴涨之后的下一个交易日。"""
from __future__ import annotations
import glob, json
from pathlib import Path
import numpy as np, pandas as pd, polars as pl

ROOT = Path(__file__).resolve().parents[1]; DATA = ROOT / "data"

def idx_all():
    full = pl.read_parquet(DATA/"backfill_20261117"/"index_daily_full.parquet",
        columns=["symbol","date","open","high","low","close"])
    files = sorted(glob.glob(str(DATA/"kline_index_daily"/"date=*"/"part.parquet")))
    live = pl.scan_parquet(files, extra_columns="ignore").select(
        ["symbol","date","open","high","low","close"]).collect()
    live = live.filter(pl.col("date") > full["date"].max())
    df = pl.concat([full, live], how="vertical_relaxed").to_pandas()
    df["date"]=pd.to_datetime(df["date"])
    return df

def tab(df, sym, thr, label, out):
    s = df[df.symbol==sym].sort_values("date").set_index("date")
    s["ret"]=(s["close"]/s["close"].shift(1)-1)*100
    s["gap"]=(s["open"]/s["close"].shift(1)-1)*100
    s["intra"]=(s["close"]/s["open"]-1)*100
    n=s.shift(-1)
    s["n_gap"]=(n["open"]/s["close"]-1)*100
    s["n_day"]=(n["close"]/s["close"]-1)*100
    s["n_lo"]=(n["low"]/s["close"]-1)*100
    s["n_hi"]=(n["high"]/s["close"]-1)*100
    ev=s[s["ret"]>=thr].dropna(subset=["n_day"])
    rec={"label":label,"sym":sym,"thr":thr,"n":len(ev),
         "dates":[str(x.date()) for x in ev.index],
         "ret_mean":round(float(ev["ret"].mean()),2),
         "n_gap_med":round(float(ev["n_gap"].median()),2),
         "n_day_mean":round(float(ev["n_day"].mean()),2),
         "n_day_med":round(float(ev["n_day"].median()),2),
         "n_day_win":round(float((ev["n_day"]>0).mean()*100),1),
         "n_lo_med":round(float(ev["n_lo"].median()),2),
         "n_lo_p10":round(float(ev["n_lo"].quantile(.1)),2),
         "n_hi_med":round(float(ev["n_hi"].median()),2)}
    out.append(rec)
    return s

def main():
    df=idx_all(); out=[]; lines=[]
    s300 = tab(df,"000300.SH",3.0,"hs300>=3%",out)
    for sym,thr,lab in [("399006.SZ",9.5,"cyb>=9.5%"),("000688.SH",9.5,"kc50>=9.5%"),
                        ("399006.SZ",5.0,"cyb>=5%"),("000852.SH",5.0,"csi1000>=5%")]:
        tab(df,sym,thr,lab,out)
    for r in out:
        lines.append(str(r))
        lines.append("   dates: "+",".join(r["dates"][-12:]))

    # 上证的周五暴涨之后
    s = s300.copy()
    s["dow"]=s.index.dayofweek
    s["ret"]=(s["close"]/s["close"].shift(1)-1)*100
    fri = s[(s["dow"]==4)&(s["ret"]>=2.5)]
    sub=fri.dropna(subset=["n_day"])
    lines.append(f"\n## 沪深300 周五>=2.5% n={len(sub)} 下一交易日: med {sub['n_day'].median():.2f}% mean {sub['n_day'].mean():.2f}% win {(sub['n_day']>0).mean()*100:.0f}% lo_med {sub['n_lo'].median():.2f}%")
    lines.append("dates: "+",".join(str(x.date()) for x in sub.index))

    # 当前主要指数位置
    lines.append("\n## 11-27 主要指数")
    for sym in ["000300.SH","000852.SH","399006.SZ","000688.SH","000016.SH","000922.SH","399986.SZ"]:
        q=df[df.symbol==sym].sort_values("date")
        if len(q)==0: continue
        q=q.set_index("date")
        c=q["close"].iloc[-1]; hi=q["close"].tail(250).max(); lo=q["close"].tail(250).min()
        pos=(c-lo)/(hi-lo)*100 if hi>lo else np.nan
        r60=(c/q["close"].iloc[-61]-1)*100 if len(q)>61 else np.nan
        d1=(c/q["close"].iloc[-2]-1)*100
        lines.append(f"{sym} close={c:.2f} d1={d1:+.2f}% pos250={pos:.1f}% r60={r60:+.1f}%")

    txt="\n".join(lines)
    (ROOT/"analysis"/"_shock_analog.txt").write_text(txt,encoding="utf-8")
    (ROOT/"analysis"/"_shock_analog.json").write_text(json.dumps(out,ensure_ascii=False,indent=1),encoding="utf-8")
    print(txt)

if __name__=="__main__": main()
