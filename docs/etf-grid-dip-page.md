# 日内网格视图（`/etf-lifecycle` 第 4 个 tab）

**加入日期**：2026-12-13
**回答的问题**：底部形成的行业/主题 ETF 里，明天哪些挂了单就有正期望、挂在哪两个价位。

---

## 1 页面给什么

| 区块 | 内容 | 判读方式 |
|---|---|---|
| 判定条 | 规则一句话：跌 2~3% 买半仓，自入场价 +1.5% 卖 | 不做就别往下看 |
| 四个读数 | 可挂单数、样本数、命中率、扣 9bp 单次期望 | `n` 是同一窄格子的历史次数，不是年化 |
| 触发价表 | 每只 ETF 的现价、触发区（下沿~上沿）、止盈价、份额 20 日、量比、距低点、主题命中 | 默认只列**份额为正**；触发区是 accent 那一列 |
| 最近触发 | 近 12 个交易日已触发的信号与结果（止盈 / 未达） | 用来核对「页面的 E 是不是真的」 |
| 主题命中率 | 样本 ≥40 的主题才列出 | 少于 40 的写「样本不足」，不给排序 |
| 口径 | 四条边界，见 §4 | 外推前先读 |

---

## 2 口径

| 项 | 值 | 理由 |
|---|---|---|
| 状态 | `bottom_forming`，`Lifecycle._replay()` 因果重放 | 状态是路径依赖的，不能由当前价格近似 |
| 入场 | 当日首次跌破 **昨收 −2%**，买半仓 | −2~−3% 段 E 最高（+0.66%）；−3~−4% 只有 +0.13% |
| 不做 | 跌破 −3%、前一日刚触发过 | −4% 以下 E 转负（−0.73%），恐慌日 −2.45% |
| 止盈 | 自入场价 **+1.5%** | 中位最大浮盈只有 1.1%，1.5% 已经偏高，但口径固定便于回测 |
| 成本 | 9bp（佣金万0.5双边 + 价差约 4bp/边） | 佣金不是全部；价差才是主要成本 |
| 出清 | 份额 20 日变化为正优先，**量比不作筛选** | 叠加量比 S<0.90 会把命中率从 49% 打到 39% |

当前校准（2026-05-06 ~ 2026-12-11，5min 回放）：
**n=1270，命中 45.9%，扣成本单次 +0.66%，MAE p10 −2.9%**。

---

## 3 每日更新链路

```
15:40  cron etf_5min_fill          → data/etf_5min_sina/etf_5min.parquet
16:00  reconciler etf_5min         → 兜底同一件事
16:05  reconciler etf_grid_dip     → 本视图
         ├─ 若 etf_lifecycle/latest.json 的 as_of < 5min 最新日，先跑 analysis/etf_lifecycle.py
         └─ 再跑 analysis/etf_grid_dip.py
```

`verify` 只读 `latest.json` 的 `as_of` 是否 ≥ 最近交易日；`inputs` 只 stat 四个上游文件
（5min / 份额 / lifecycle daily / 当日 enriched 分区），任一变化都会触发重产。

产出：`data/etf_grid_dip/latest.json`（`watch` 352 只、`recent` 40 条、`stats`）。
校准结果缓存在 `calibration.json`，7 天内复用；状态重放每次现算（约 3 分钟）。

---

## 4 四条不要改回去

1. **不要用量比筛人。** 「缩量 = 出清」在日内策略上不成立：缩量组命中 36.2%，放量组 40.1%。
   要看「谁在接货」，用份额 20 日变化（申赎是日频的；持有人户数只有半年报，做不了择时）。
2. **不要把 E 外推成年化。** 0.66% 是「触发一次」的期望；一年触发多少次取决于震荡是否持续，
   而这个样本只有 109 个交易日、单一 regime（下跌+反弹）。
3. **不要让跌幅带覆盖 −4%。** 深跌日的 E 是负的，且 MAE 从 −0.4% 放大到 −4.7%。
4. **不要在没有 5min 的情况下算 `recent`。** 日K 看不出「先跌 2% 还是先涨」，顺序错了，
   倒T 与正T 会互相冒充。

---

## 5 复跑

```
backend/.venv/Scripts/python.exe analysis/etf_grid_dip.py        # 产出 latest.json
backend/.venv/Scripts/python.exe analysis/etf_lifecycle.py       # 上游状态（必要时）
```

测试：
```
backend/.venv/Scripts/python.exe -m pytest backend/tests/test_etf_grid_dip_api.py -q
cd frontend && npx vitest run src/pages/EtfLifecycle.test.tsx
```
