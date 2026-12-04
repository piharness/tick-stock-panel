// @vitest-environment jsdom
/**
 * 决策台「今天」视图的结构测试。
 *
 * 这里只钉住改版时最容易回退的三件事：
 *   1) 一卡一行业（不是一张宽表）—— 候选数 == 卡片数；
 *   2) 深度尺带门槛（位置够不够可以看图，不必回表里查阈值）；
 *   3) 同一行业的「为什么没下单」只出现一次（曾经在一列里重复 6 行）。
 * 数据一律来自构造的 payload，不读 data/ 下的真实产物。
 */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { EtfIntraday } from './EtfIntraday'
import type { EtfIntradayPayload } from '@/lib/api'

const SKIP = '已挂单未成交（未成交即放弃，不重出）'

function row(industry: string, dd: number, verdict: string, extra: Record<string, unknown> = {}) {
  return {
    industry,
    dd,
    vol_pct: 90,
    amt_yi: 3.2,
    carrier: '512710.SH',
    carrier_name: `${industry}ETF`,
    trend: 1.5,
    cyc: 16.3,
    z: -1.2,
    quad: '趋势↑·周期小',
    bucket: verdict === '核心' ? '核心' : verdict === '卫星' ? '卫星' : '观察',
    hold: verdict === '核心' ? '200 日' : '20 日',
    pos: 0.6,
    verdict,
    reason: '低波行业的高波时刻：冲击会修复',
    old_status: 'CANDIDATE',
    close: 0.564,
    ...extra,
  }
}

function payload(): EtfIntradayPayload {
  const rows = [
    row('军工', -43.7, '核心'),
    row('化工', -36.8, '核心'),
    row('通信', -49.9, '卫星', { quad: '趋势↑·周期大', hold: '20 日' }),
    row('传媒', -42.8, '位置不够', { quad: '趋势↓·周期小' }),
    row('医药', -15.3, '禁入', { quad: '趋势↓·周期大' }),
  ]
  return {
    built_at: '2026-12-04 16:46:46',
    data_date: '2026-11-20',
    daily_last: '2026-12-04',
    lag_sessions: 10,
    meta: { n_sym: 717, n_days: 29, n_unit: 5700, n_bars: 273358, start: '2026-09-01', end: '2026-11-20', min_amt: 2e7, per_day: 196.6 },
    by_time: [], by_industry: {} as never, by_time_up: [], by_time_down: [],
    segments: [], dist_up: [], dist_down: [], windows: {},
    range: { rng_bp: 0, close_off_low_bp: 0, open_off_low_bp: 0, close_pos: 0, up_share: 0 },
    limit_buy: [],
    f30_cond: [], month_consistency: {},
    shape: { n: 0, months: 0, start: '', end: '', q_bp: [], cells: [], extremes: [] },
    stock: null,
    today: {
      asof: '2026-12-04',
      rows,
      counts: { 核心: 2, 卫星: 1, 观察: 0, 位置不够: 1, 禁入: 1, 容量不够: 0 },
      rules: [
        { quad: '趋势↑·周期小', bucket: '核心', dd_lo: -1, dd_hi: -0.3, hold: '200 日', pos: 0.6, note: '低波修复' },
        { quad: '趋势↑·周期大', bucket: '卫星', dd_lo: -0.5, dd_hi: -0.35, hold: '20 日', pos: 0.3, note: '产业周期' },
        { quad: '趋势↓·周期小', bucket: '观察', dd_lo: -1, dd_hi: -0.45, hold: '20 日', pos: 0.1, note: '政策博弈' },
        { quad: '趋势↓·周期大', bucket: '禁入', dd_lo: null, dd_hi: null, hold: '—', pos: 0, note: '样本不足' },
      ],
      quadrants: [],
      map: [],
    },
    market_gate: {
      asof: '2026-12-04', state: '下行·高波', hs300: 4005.79, ma60: 4198.55, vol_pct: 0.772,
      trend_up: false, f3_active: false,
      ev: { ev_bp: 252.9, p_neg: 6.3, win: 59.1, months: 37, n: 2176 },
      verdict: '出手', reason: '历史低位买最优：+253bp / p_neg 6%',
      states: [
        { state: '下行·高波', ev_bp: 252.9, p_neg: 6.3, win: 59.1, months: 37, event: null },
        { state: '过渡', ev_bp: 147, p_neg: 4.2, win: 55, months: 45, event: null },
        { state: '上行·低波', ev_bp: -112.9, p_neg: 99.1, win: 44.5, months: 17, event: null },
      ],
      forward: null,
    },
    strategy: {
      version: 'v2',
      budget: {
        equity: 620777, slots: 6, slot_amount: 103462.83, used_slots: 0, free_slots: 0,
        free_amount: 0, leg1_value: 0, defensive_target: 620777,
        frozen: '事实账待回写（12 条腿），先不开新格',
      },
      positions: [],
      defensive: { value: 620777, weight: 1 },
      orders: [],
      skipped: rows.slice(0, 3).map(r => ({ industry: r.industry, why: SKIP })),
      counts: { actionable: 3, planned: 0, skipped: 3, planned_pct: 0 },
      rules: { slots: 6, hold_days: 20, limit_premium: 0.03, carriers: 2, lot: 100 },
    },
    intents: {
      asof: '2026-12-04',
      updated_at: '2026-12-04 16:46:45',
      by_state: { open: 2 },
      rows: [
        {
          id: '2026-12-02-军工', industry: '军工', symbol: '512710.SH', name: '军工ETF', tier: '核心',
          state: 'open', hold_days: 200, seen_days: 3, scan_count: 3, first_seen: '2026-12-02',
          fill_date: null, ret_pct: null, paper_still_held: false,
        },
        {
          id: '2026-11-10-银行', industry: '银行', symbol: '512800.SH', name: '银行ETF', tier: '核心',
          state: 'open', hold_days: 200, seen_days: 12, scan_count: 11, first_seen: '2026-11-10',
          fill_date: '2026-11-12', ret_pct: 1.8, paper_still_held: false,
        },
      ],
      orphans: [],
    },
    research: { strategy: null },
    etf_pool: [],
    liquidity_ladder: [],
    notes: {},
  } as unknown as EtfIntradayPayload
}

vi.mock('@/lib/api', () => ({
  api: {
    etfIntraday: async () => payload(),
    etfIntradayHoldings: async () => ({ items: {} }),
  },
}))

let host: HTMLDivElement
let root: Root

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  window.location.hash = ''
})

afterEach(() => {
  act(() => root.unmount())
  host.remove()
})

async function render() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <EtfIntraday />
      </QueryClientProvider>,
    )
  })
  // 等 useQuery 的 promise 落地再断言
  await act(async () => { await Promise.resolve() })
  await act(async () => { await new Promise(r => setTimeout(r, 0)) })
}

it('候选是一个行业一张卡，卡片数量等于判定为核心/卫星的行业数', async () => {
  await render()
  const cards = [...host.querySelectorAll('article')]
  expect(cards).toHaveLength(3)
  expect(cards.map(c => c.querySelector('h3')?.textContent ?? '')).toEqual(
    expect.arrayContaining([expect.stringContaining('军工'), expect.stringContaining('化工'), expect.stringContaining('通信')]),
  )
})

it('每张卡带门槛标尺：位置深度与门槛同时出现在 aria-label 里', async () => {
  await render()
  const gauges = [...host.querySelectorAll('[aria-label^="位置深度"], [aria-label*="位置深度"]')]
  expect(gauges).toHaveLength(3)
  const jun = gauges.map(g => g.getAttribute('aria-label')).find(l => l?.includes('军工'))
  expect(jun).toContain('-43.7%')
  expect(jun).toContain('门槛 −30%')
})

it('「为什么没下单」每个行业只出现一次，退回整列重复会失败', async () => {
  await render()
  const hits = host.textContent!.split(SKIP).length - 1
  expect(hits).toBe(3)
})

it('全行业阶梯仍列出未达标的行业，并给出判定', async () => {
  await render()
  const text = host.textContent!
  expect(text).toContain('传媒')
  expect(text).toContain('医药')
  expect(text).toContain('位置不够')
  expect(text).toContain('禁入')
  // 两列多栏流不能靠 grid 横填，顺序必须是按深度由深到浅
  const order = [...host.querySelectorAll('ol li')].map(li => li.textContent ?? '')
  expect(order[0]).toContain('通信')
})

it('今日候选之外的主张单独成段，不混进候选卡', async () => {
  await render()
  const text = host.textContent!
  expect(text).toContain('场外主张')
  expect(text).toContain('银行')
  // 银行不在今日候选里，不应出现在任何卡片标题中
  const titles = [...host.querySelectorAll('article h3')].map(h => h.textContent ?? '')
  expect(titles.some(t => t.includes('银行'))).toBe(false)
})
