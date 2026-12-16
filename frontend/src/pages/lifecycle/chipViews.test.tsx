// @vitest-environment jsdom
/**
 * 筹码视图组件（判定页读数 / 证据页校准）—— 只钉 payload → 渲染的契约：
 *   1) 数字全部来自 payload，不写死；空值显示「—」而不是 0；
 *   2) 历史校准表与事件研究表按后端算好的字段渲染；
 *   3) 不可用时显示 reason，不假装有数据。
 */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it } from 'vitest'
import { ChipEvidence, ChipReadout } from './chipViews'
import type { LifecycleChipMetric, LifecycleChipsPayload } from '@/lib/api'

let host: HTMLDivElement
let root: Root

async function mountView(ui: React.ReactNode) {
  await act(async () => { root.render(ui) })
  await act(async () => { await Promise.resolve() })
}

function metric(n: number, median: number | null, min: number | null, max: number | null, rows: Array<{ date: string; value: number | null }>): LifecycleChipMetric {
  return { n, median, min, max, rows }
}

function payload(over: Partial<LifecycleChipsPayload> = {}): LifecycleChipsPayload {
  return {
    available: true,
    as_of: '2026-12-16',
    data_start: '2005-01-04',
    symbol: '000001.SH',
    name: '上证指数',
    threshold: 0.25,
    now: {
      date: '2026-12-16', amount_20d_yi: 16378, amount_pct: 0.4787, shrink: 0.501,
      turn_pct: 0.5453, sec_rs20: -0.0247, sec_share: 0.0082, sec_share_ratio: 0.818,
      sec_n: 48, n_stocks: 5576, phase: 'mid', phase_label: '中性',
      cum_turn_since_top: 3.38, days_since_top: 148, since_top_months: 7.1,
      cycle_no: 12, top: '2026-05-13',
    },
    bands: [
      { key: 'ice', label: '冰点', lo: 0, hi: 0.2 },
      { key: 'cool', label: '冷清', lo: 0.2, hi: 0.4 },
      { key: 'mid', label: '中性', lo: 0.4, hi: 0.6 },
      { key: 'warm', label: '活跃', lo: 0.6, hi: 0.8 },
      { key: 'hot', label: '过热', lo: 0.8, hi: 1 },
    ],
    history: [
      {
        cycle_no: 7, low: '2008-11-04', high: '2009-08-04', next_low: '2010-07-05',
        full_bull: true, complete: true, up_months: 9, dn_months: 11,
        low_chip: { date: '2008-11-04', amount_pct: 0.364, shrink: 0.214, turn_pct: 0.169, sec_rs20: -0.11 },
        high_chip: { date: '2009-08-04', amount_pct: 0.92, shrink: 1, turn_pct: 1, sec_rs20: 0.052 },
        bottom_chip: { date: '2010-07-05', amount_pct: 0.2787, shrink: 0.399, turn_pct: 0.275, sec_rs20: -0.0038 },
        clearance: {
          dn_days: 222, half_life_days: 134, shrink_at_bottom: 0.399,
          cum_turnover: 0.789, bottom_amount_pct: 0.2787, bottom_sec_rs20: -0.0038,
        },
      },
    ],
    calibration: {
      bottoms: {
        n_dates: 6,
        amount_pct: metric(6, 0.3214, 0.0013, 0.6347, [{ date: '2008-11-04', value: 0.364 }]),
        shrink: metric(6, 0.428, 0.214, 0.806, []),
        sec_rs20: metric(6, -0.025, -0.11, 0.009, []),
        turn_pct: metric(6, 0.5, 0.07, 1, []),
      },
      tops: {
        n_dates: 6,
        amount_pct: metric(6, 1, 0.4307, 1, [{ date: '2009-08-04', value: 0.92 }]),
        shrink: metric(6, 1, 0.7211, 1, []),
        sec_rs20: metric(6, 0.078, -0.336, 0.114, []),
        turn_pct: metric(6, 0.87, 0.06, 1, []),
      },
      clearance: {
        n: 6,
        half_life_vs_dn: { n: 6, rho: -0.086 },
        shrink_vs_dn: { n: 6, rho: 0.429 },
        rows: [],
        cum_turnover_median: 1.518,
      },
      baseline: { amount_pct_median: 0.5, shrink_median: 0.63, n_days: 5100 },
    },
    validation: [
      {
        id: 'broker_low_turn', label: '低位券商转正', rule: 'RS20 由负转正且成交额 3 年分位 ≤ 35%',
        episodes: 15, days: 61, dates: ['2019-01-04'],
        horizons: {
          '60': { n: 15, median: 4.28, win: 66.7 },
          '120': { n: 15, median: 3.54, win: 66.7 },
          '250': { n: 15, median: 5.24, win: 66.7 },
        },
        base: {
          '60': { n: 5000, median: 0.2, win: 51 },
          '120': { n: 4980, median: 1.56, win: 54.7 },
          '250': { n: 4800, median: 2.4, win: 54 },
        },
      },
    ],
    findings: ['底部参与度：6 个历史底里 4 个成交额 3 年分位 < 40%。', '顶部参与度：6 个历史顶里 5 个 ≥ 80%。'],
    caveats: ['散户不可直接观测：成交额/换手/券商是参与行为的代理，不是资金流。'],
    source: 'kline_daily_enriched',
    ...over,
  }
}

beforeEach(() => {
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
})

afterEach(() => {
  act(() => root.unmount())
  host.remove()
})

it('读数卡：显示参与度/缩量/券商/自顶累计换手，阶段与历史中位来自 payload', async () => {
  await mountView(<ChipReadout c={payload()} loading={false} />)
  const t = host.textContent ?? ''
  expect(t).toContain('筹码博弈：谁还在场')
  expect(t).toContain('48%')
  expect(t).toContain('中性')
  expect(t).toContain('16,378 亿')
  expect(t).toContain('0.50×')
  expect(t).toContain('-2.5%')
  expect(t).toContain('0.82×')
  expect(t).toContain('3.38 次')
  expect(t).toContain('历史出清段中位 1.52 次')
  expect(t).toContain('参与度在中性区')
})

it('空值显示「—」而不是 0', async () => {
  const p = payload()
  p.now.amount_pct = null
  p.now.shrink = null
  p.now.sec_rs20 = null
  await mountView(<ChipReadout c={p} loading={false} />)
  const t = host.textContent ?? ''
  expect(t).not.toContain('0.00×')
  expect(t).not.toContain('0.0%')
})

it('不可用时显示原因，不渲染读数', async () => {
  await mountView(<ChipReadout c={{ available: false, reason: '缺少全市场日线' } as LifecycleChipsPayload} loading={false} />)
  expect(host.textContent).toContain('缺少全市场日线')
  expect(host.textContent).not.toContain('自顶累计换手')
})

it('证据页：历史台账、事件研究、结论与口径边界都渲染出来', async () => {
  await mountView(<ChipEvidence c={payload()} />)
  const t = host.textContent ?? ''
  expect(t).toContain('筹码校准：顶与底长什么样')
  expect(t).toContain('2008-11-04')
  expect(t).toContain('2009-08-04')
  expect(t).toContain('134 日')
  expect(t).toContain('0.79 次')
  expect(t).toContain('32%')
  expect(t).toContain('-0.09')
  expect(t).toContain('缩量速度 ↔ 出清时长')
  expect(t).toContain('低位券商转正')
  expect(t).toContain('+4.3%')
  expect(t).toContain('67%')
  expect(t).toContain('基线 +0.2% · 51%')
  expect(t).toContain('散户不可直接观测')
  expect(t).toContain('事件段按 120 交易日去重')
})
