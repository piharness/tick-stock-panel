# 行业核心 · 价格纪律（`/industry-core`）

一句话：**每个同花顺行业（分类首段）一个绝对核心，给出合理/便宜/极端三档价格带、7 项买入
纪律条件和缺口；这是研究口径，不是买入判定。**

## 数据流

- 前端：`frontend/src/custom/industry-core/extension.tsx` + `Page.tsx`（route
  `/industry-core`，侧栏「行业核心」）。
- 后端：`backend/app/custom/industry_core/`（`GET /api/industry-core`，gzip + ETag/304）；
  计算在 `backend/app/services/industry_core.py`。
- 日更：盘后 reconciler 的 `industry_core` item；等个股五态进度与行情到 `exp`
  （`stock_state_progress.as_of == exp`）后调用 `refresh_snapshot()`，写
  `data/industry_core/latest.json`。不依赖 `backend/scripts`，容器内可直接运行。
- `verify`：产物 `version/config_hash` 与当前代码一致、`as_of` 等于页面五态日。
  页面还带 stale 保护；没有固定 18:30 时刻门限，错过当晚会在下一轮巡检补上。
- 口径/预注册：`docs/industry-core-prereg-20261230.md`。页面与明细固定
  `evidence.level = research / verified = false`。
- 前向纸面账本：`backend/app/services/industry_core_forward.py` →
  `data/industry_core/forward.json`；7/7 首次出现登记信号，t+1 开盘进入按 20/60
  交易日评估。2026-12-30 起记录，当前 0 条信号；页面「前向纸面账本」区只展示事实。

## 页面回答什么

1. **核心是谁**：行业市值/营收/正常化 ROE/OCF/近 5 年净利前三综合，每行业 1 个；
   核心待确认（市值不在前 2 或净利前三不足 3 年）单独标红。
2. **现在贵不贵**：自身 10 年正常化估值分位；主锚（金融 PB；高成长 TTM PE；
   其余正常化 PE）+ PB/FCF 交叉；三档价格带；无法锚定时显式降级。
3. **买入理由 / 缺口**：7 项条件（核心稳定、价格带、盈利未恶化、质量未坏、周期不高、
   自身恐慌区、可锚定），只给条件事实，不给单一「建议买入价」。
4. **市场环境**：20 日广度/等权日均/上证 20 日与 250 日回撤，只作背景，不参与条件。

页面状态：`观察` / `接近（研究口径）` / `条件满足（研究口径）` / `无法锚定`。当前
数据日（2026-12-30）没有条件满足的行业核心；这是结果，不是缺陷——页面同时列出每只
的缺口。前向账本从 2026-12-30 开始记录，当前 0 条 7/7 信号；任何条件升级为可执行前，
必须完成前向验证并更新本文件。

## 已知限制

- 同业分类、历史 ST、退市股、财务重述均有偏差；见预注册文档 §6。
- 「非理性」没有公告/事件层，只是代理；出现公司层面坏消息需人工否决。
- 价格带不是目标价/收益预测；阈值可能失效。
