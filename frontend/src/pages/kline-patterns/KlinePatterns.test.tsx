// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { K3Cell, K3Pattern, K3Snapshot, LifecycleChipsPayload } from '@/lib/api'

vi.mock('@/lib/api', () => ({
  api: {
    klinePatterns: vi.fn(),
    refreshKlinePatterns: vi.fn(),
  },
}))

// 个股详情弹窗是 lazy + echarts 重链，测试里换成只记录「点了谁」的替身。
vi.mock('@/components/StockPreviewDialog', () => ({
  StockPreviewDialog: ({ symbol, name }: { symbol: string | null; name?: string }) =>
    symbol ? <div data-testid="stock-preview" data-symbol={symbol}>{name}</div> : null,
}))

import { api } from '@/lib/api'
import { KlinePatterns } from './KlinePatterns'

const weeks = [
  { key: '2026-11-02', label: '11-02', start: '2026-11-02', end: '2026-11-06' },
  { key: '2026-11-09', label: '11-09', start: '2026-11-09', end: '2026-11-13' },
  { key: '2026-11-16', label: '11-16', start: '2026-11-16', end: '2026-11-20' },
  { key: '2026-11-23', label: '11-23', start: '2026-11-23', end: '2026-11-27' },
]

function cell(partial: Partial<K3Cell>): K3Cell {
  return {
    n: 0, days: 0, stocks: 0, mean: null, median: null, t: null,
    half1: null, half2: null, delta: null, wm: [null, null, null, null], wn: [0, 0, 0, 0],
    baseline: null, recent_small: false, usage: 'watch', ...partial,
  }
}

function pattern(code: string, cn: string, family: K3Pattern['family'], c: Partial<K3Cell>): K3Pattern {
  return {
    code, cn, family, definition: `${cn}：测试定义`,
    boards: { '0': { horizons: { '5': cell(c) } } },
  }
}

function chipsPayload(): LifecycleChipsPayload {
  const metric = (median: number | null) => ({ n: 6, median, min: 0.1, max: 0.9, rows: [] })
  return {
    available: true, as_of: '2026-11-27', data_start: '2005-01-04',
    symbol: '000001.SH', name: '上证指数', threshold: 0.25,
    now: {
      date: '2026-11-27', amount_20d_yi: 16000, amount_pct: 0.48, shrink: 0.5,
      turn_pct: 0.55, sec_rs20: -0.025, sec_share: 0.01, sec_share_ratio: 0.82,
      sec_n: 48, n_stocks: 5000, phase: 'mid', phase_label: '中性',
      cum_turn_since_top: 3.38, days_since_top: 148, since_top_months: 7.1,
      cycle_no: 12, top: '2026-05-13',
    },
    bands: [
      { key: 'ice', label: '冰点', lo: 0, hi: 0.2 }, { key: 'cool', label: '冷清', lo: 0.2, hi: 0.4 },
      { key: 'mid', label: '中性', lo: 0.4, hi: 0.6 }, { key: 'warm', label: '活跃', lo: 0.6, hi: 0.8 },
      { key: 'hot', label: '过热', lo: 0.8, hi: 1.01 },
    ],
    history: [],
    calibration: {
      bottoms: {
        n_dates: 6, amount_pct: metric(0.32), shrink: metric(0.47),
        sec_rs20: metric(-0.055), turn_pct: metric(0.4),
      },
      tops: {
        n_dates: 6, amount_pct: metric(1), shrink: metric(1),
        sec_rs20: metric(0.076), turn_pct: metric(0.8),
      },
      clearance: {
        n: 6, half_life_vs_dn: { n: 6, rho: -0.09 }, shrink_vs_dn: { n: 6, rho: 0.43 },
        rows: [], cum_turnover_median: 1.52,
      },
      baseline: { amount_pct_median: 0.5, shrink_median: 0.6, n_days: 5332 },
    },
    validation: [],
    findings: ['顶部高参与度较稳', '底部极度缩量只部分成立'],
    caveats: ['成交额/换手只是参与行为的代理，不是资金流'],
    source: 'kline_daily_enriched',
  }
}

function snapshot(): K3Snapshot {
  return {
    as_of: '2026-11-27',
    window: { start: '2026-10-01', end: '2026-11-27', trading_days: 40, label: '近3个月' },
    weeks, horizons: [3, 5, 10, 20], matured_through: { '5': '2026-11-20' },
    boards: [{ id: 0, name: '主板' }, { id: 1, name: '创业板' }, { id: 2, name: '科创板' }, { id: 3, name: '北交所' }],
    lifecycle: { symbol: '000001.SH', name: '上证指数', cycle: 20, state: 'top_forming', state_cn: '顶部形成', threshold: 0.25 },
    states: [{ key: 'top_forming', label: '顶部形成' }],
    chip: chipsPayload(),
    chip_band: 'mid',
    chip_bands: [
      { key: 'ice', label: '冰点', lo: 0, hi: 0.2 }, { key: 'cool', label: '冷清', lo: 0.2, hi: 0.4 },
      { key: 'mid', label: '中性', lo: 0.4, hi: 0.6 }, { key: 'warm', label: '活跃', lo: 0.6, hi: 0.8 },
      { key: 'hot', label: '过热', lo: 0.8, hi: 1.01 },
    ],
    volume_classes: [
      { key: 'up', label: '放量递增', definition: '三根成交额逐根放大' },
      { key: 'down', label: '缩量递减', definition: '三根成交额逐根缩小' },
      { key: 'peak', label: '先放后缩', definition: '先放后缩' },
      { key: 'trough', label: '先缩后放', definition: '先缩后放' },
      { key: 'flat', label: '平量/温和', definition: '其余' },
    ],
    volume_step: 0.1,
    complete_cycles: [6, 7, 8, 9, 10, 11, 12], partial_cycles: [5],
    cost_rt: 0.0015, baseline_as_of: '2026-09-30', baseline_cutoff: '2026-09-30', baseline_aligned: true,
    patterns: [
      pattern('g_143', '小阳-大阴-小阴', 'grammar', {
        n: 8, days: 6, stocks: 7, mean: 0.003, median: 0.002, t: 1.8, half1: 0.001, half2: 0.005, delta: 0.004,
        wm: [0.001, null, 0.004, 0.005], wn: [2, 0, 3, 3], recent_small: true, usage: 'buy',
        baseline: {
          n: 80000, days: 4000, mean: 0.0015, median: 0.0005, t: 3.9, pos_cycles: 7, n_cycles: 7,
          state_mean: 0.0018, state_days: 900, history_small: false,
          chip_band: 'mid',
          chips: {
            ice: [-0.002, 389, 4925, -1.75, 0, 4],
            mid: [0.0045, 416, 4626, 1.36, 5, 7],
            hot: [-0.001, 1026, 11768, -0.64, 2, 7],
          },
          chip_mean: 0.0045, chip_days: 416, chip_n: 4626, chip_t: 1.36,
          chip_pos_cycles: 5, chip_n_cycles: 7,
          state_chip: [0.0108, 192, 2694, 2.04],
          vols: {
            up: [-0.0104, 3261, 13987, -10.53, 0, 8],
            down: [-0.0027, 794, 1142, -1.42, 2, 8],
            peak: [0.0041, 162, 1200, 1.04, 4, 8],
            trough: [0.0012, 1967, 2500, 0.45, 5, 8],
            flat: [0.0023, 416, 4626, 1.36, 5, 7],
          },
        },
      }),
      pattern('morning_star_gap', '早晨之星(跳空)', 'classic', {
        n: 4, days: 3, stocks: 4, mean: 0.02, median: 0.01, t: 1.2, half1: 0.01, half2: 0.03, delta: 0.02,
        wm: [null, 0.01, null, 0.03], wn: [0, 2, 0, 2], recent_small: true, usage: 'watch',
        reason: 'baseline_missing', baseline: null,
      }),
      pattern('red_three_soldiers', '红三兵', 'classic', {
        n: 0, usage: 'avoid',
        baseline: { n: 42000, days: 4450, mean: -0.013, median: -0.01, t: -11, pos_cycles: 0, n_cycles: 7, state_mean: -0.004, state_days: 800, history_small: false },
      }),
      pattern('dir_DDD', '阴-阴-阴', 'vocab', {
        n: 5, days: 4, stocks: 5, mean: -0.004, median: -0.003, t: -1.8, half1: -0.002, half2: -0.006, delta: -0.004,
        wm: [-0.002, -0.003, null, -0.006], wn: [1, 2, 0, 2], recent_small: true, usage: 'avoid',
        baseline: { n: 900, days: 500, mean: -0.002, median: 0, t: -1.0, pos_cycles: 3, n_cycles: 5, state_mean: -0.002, state_days: 200, history_small: false },
      }),
      pattern('big_buy', '大样本买点', 'grammar', {
        n: 120, days: 40, stocks: 90, mean: 0.012, median: 0.009, t: 2.1, half1: 0.008, half2: 0.016, delta: 0.008,
        wm: [0.008, 0.01, null, 0.016], wn: [30, 40, 0, 50], recent_small: false, usage: 'buy',
        baseline: { n: 50000, days: 4000, mean: 0.004, median: 0.002, t: 2.2, pos_cycles: 6, n_cycles: 7, state_mean: 0.006, state_days: 800, history_small: false },
      }),
      pattern('big_avoid', '大样本回避', 'classic', {
        n: 80, days: 35, stocks: 70, mean: -0.011, median: -0.008, t: -1.9, half1: -0.006, half2: -0.015, delta: -0.009,
        wm: [-0.006, -0.008, null, -0.015], wn: [20, 25, 0, 35], recent_small: false, usage: 'avoid',
        baseline: { n: 30000, days: 3000, mean: -0.005, median: -0.003, t: -4.0, pos_cycles: 1, n_cycles: 7, state_mean: -0.004, state_days: 700, history_small: false },
      }),
    ],
    latest_signals: {
      red_three_soldiers: {
        '0': {
          count: 2,
          examples: [{ symbol: '000001.SZ', name: '主板样例' }, { symbol: '000002.SZ', name: '主板对照' }],
          symbols: ['000001.SZ', '000002.SZ'],
        },
      },
      g_143: { '0': { count: 1, examples: [{ symbol: '600000.SH', name: '浦发样例' }], symbols: ['600000.SH'] } },
      big_buy: {
        '0': {
          count: 2,
          examples: [{ symbol: '000001.SZ', name: '主板样例' }, { symbol: '000003.SZ', name: '招商样例' }],
          symbols: ['000001.SZ', '000003.SZ'],
        },
      },
      big_avoid: { '0': { count: 1, examples: [{ symbol: '000002.SZ', name: '主板对照' }], symbols: ['000002.SZ'] } },
    },
    latest_quotes: {
      '000001.SZ': { name: '主板样例', board: 0, close: 12.34, change_pct: 0.032, amount_yi: 12.5, turnover_rate: 3.21, volume_class: 'flat' },
      '000002.SZ': { name: '主板对照', board: 0, close: 8.8, change_pct: -0.015, amount_yi: 5.2, turnover_rate: 1.8, volume_class: 'up' },
      '000003.SZ': { name: '招商样例', board: 0, close: 20.1, change_pct: 0.01, amount_yi: 9.9, turnover_rate: 2.2, volume_class: 'peak' },
      '600000.SH': { name: '浦发样例', board: 0, close: 9.9, change_pct: -0.005, amount_yi: 7.7, turnover_rate: 0.9, volume_class: 'trough' },
    },
    meta: { window_days: 40, baseline_version: 1, elapsed_s: 1.1, built_at: '2026-11-27 16:00:00' },
  }
}

let host: HTMLDivElement
let root: Root
let client: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.clearAllMocks()
  vi.mocked(api.klinePatterns).mockResolvedValue(snapshot())
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})

afterEach(async () => {
  await act(async () => root.unmount())
  client.clear()
  host.remove()
})

async function render() {
  await act(async () => {
    root.render(
      <MemoryRouter><QueryClientProvider client={client}><KlinePatterns /></QueryClientProvider></MemoryRouter>,
    )
  })
  await act(async () => { await new Promise(r => setTimeout(r, 20)) })
}

function clickText(text: string) {
  const btn = Array.from(host.querySelectorAll('button')).find(b => b.textContent?.trim() === text)
  expect(btn, `按钮 ${text}`).toBeTruthy()
  act(() => { btn!.click() })
}

function clickButtonIncludes(text: string) {
  const btn = Array.from(host.querySelectorAll('button')).find(b => b.textContent?.includes(text))
  expect(btn, `按钮包含 ${text}`).toBeTruthy()
  act(() => { btn!.click() })
}

it('默认打开近3月小样本趋势，并展示周度详情', async () => {
  await render()
  expect(host.textContent).toContain('近 3 个月小样本趋势')
  expect(host.textContent).toContain('小阳-大阴-小阴')
  expect(host.textContent).toContain('周度超额')
  expect(host.textContent).toContain('买点观察')
  expect(host.textContent).toContain('基线缺失')
  expect(host.textContent).toContain('数据 2026-11-27')
  expect(host.textContent).toContain('筹码中性 +0.45%')
})

it('趋势详情面板展示量能形态条件均值（3 根成交额比例）', async () => {
  await render()
  const tr = Array.from(host.querySelectorAll('tr')).find(row => row.textContent?.includes('小阳-大阴-小阴'))
  expect(tr).toBeTruthy()
  act(() => { (tr as HTMLElement).click() })
  expect(host.textContent).toContain('量能形态条件均值')
  expect(host.textContent).toContain('放量递增')
  expect(host.textContent).toContain('先放后缩')
  expect(host.textContent).toContain('不进入分层')
})

it('切到筹码阶段：复用筹码读数 + 当前档条件均值表 + 校准证据', async () => {
  await render()
  clickText('筹码阶段')
  expect(host.textContent).toContain('筹码博弈：谁还在场')
  expect(host.textContent).toContain('中性')
  expect(host.textContent).toContain('当前筹码档条件均值')
  expect(host.textContent).toContain('小阳-大阴-小阴')
  expect(host.textContent).toContain('筹码校准：顶与底长什么样')
  expect(host.textContent).toContain('不进入买点/回避分层')
})

it('切到买点与风控：股票标的中心；点击标的打开详情且不切到趋势 tab', async () => {
  await render()
  clickText('买点与风控')
  expect(host.textContent).toContain('最新交易日命中股票')
  expect(host.textContent).toContain('主板样例')
  expect(host.textContent).toContain('招商样例')
  expect(host.textContent).toContain('买点观察')
  expect(host.textContent).toContain('量能形态')
  expect(host.textContent).toContain('先放后缩')
  expect(host.textContent).toContain('平量/温和')
  // 买点池默认展示 3 只（600000 / 000001 / 000003）；多空并存标 000001
  const rows = Array.from(host.querySelectorAll('tbody tr'))
  expect(rows.length).toBe(3)
  expect(host.textContent).toContain('多空并存')
  const stockRow = rows.find(tr => tr.textContent?.includes('招商样例'))
  expect(stockRow).toBeTruthy()
  act(() => { (stockRow as HTMLElement).click() })
  const preview = host.querySelector('[data-testid="stock-preview"]')
  expect(preview?.getAttribute('data-symbol')).toBe('000003.SZ')
  expect(preview?.textContent).toContain('招商样例')
  // 关键：点击标的不切换 tab
  expect(host.textContent).toContain('最新交易日命中股票')
  expect(host.textContent).not.toContain('近 3 个月小样本趋势')
  // 切到风险回避池：股票仍是中心
  clickButtonIncludes('风险回避')
  expect(host.textContent).toContain('主板对照')
  expect(host.textContent).toContain('风险回避')
})

it('买点与风控：搜索无匹配时提示搜索无结果，不误报池为空', async () => {
  await render()
  clickText('买点与风控')
  const input = host.querySelector('input[placeholder*="搜索代码"]') as HTMLInputElement | null
  expect(input).toBeTruthy()
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!
  await act(async () => {
    setter.call(input!, '不存在的股票')
    input!.dispatchEvent(new Event('input', { bubbles: true }))
  })
  expect(host.textContent).toContain('当前搜索没有匹配的股票')
  expect(host.textContent).not.toContain('当前板块/H 没有达到规则的买点观察股票')
})

it('切到形态手册：经典定义与全样本底牌都在', async () => {
  await render()
  clickText('形态手册')
  expect(host.textContent).toContain('形态手册与全样本底牌')
  expect(host.textContent).toContain('18 个经典组合的定义')
  expect(host.textContent).toContain('红三兵')
  expect(host.textContent).toContain('口径与维护')
})

it('从形态手册点组合：跳到趋势并真正定位到该组合（买点与风控不再跳转）', async () => {
  await render()
  clickText('形态手册')
  const handBtn = Array.from(host.querySelectorAll('tr'))
    .find(tr => tr.textContent?.includes('大样本回避'))
  expect(handBtn).toBeTruthy()
  act(() => { (handBtn as HTMLElement).click() })
  expect(host.textContent).toContain('大样本回避 · 主板 · H5')
  expect(host.textContent).toContain('周度超额')
})
