// @vitest-environment jsdom
/**
 * 行业 ETF 策略页（2026-12-16 重构）的结构测试。
 *
 * 钉住四件事：
 *   1) 一卡一行业，卡片只属于五态确认后的核心/卫星；
 *   2) 卡片把五态、状态年龄、分辨率、同格证据、买点标的都摊开；
 *   3) 被五态降级的行业单独成段，保留「原判定」而不是静默消失；
 *   4) 页面不再出现执行层 / JB0 / 六格 / 现金腿内容。
 */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { EtfIntraday } from './EtfIntraday'
import type { EtfIntradayPayload } from '@/lib/api'

function row(industry: string, dd: number, verdict: string, extra: Record<string, unknown> = {}) {
  const lifecycle = (extra.lifecycle ?? {}) as { state?: string; fresh?: boolean; age_days?: number }
  const fresh = Boolean(lifecycle.fresh)
  const state = lifecycle.state
  const stateTone = extra.lifecycle ? lifecycle : {
    industry, symbol: '000000.SH', available: true, state,
    state_label: state === 'bottom_forming' ? '底部形成' : state === 'downtrend' ? '下行' : state === 'top_forming' ? '顶部形成' : '上行',
    age_days: fresh ? 12 : 102, fresh,
  }
  return {
    industry,
    dd,
    vol_pct: 90,
    amt_yi: 3.2,
    carrier: '512710.SH',
    carrier_name: `${industry}ETF`,
    close: 0.564,
    trend: 1.5,
    cyc: 16.3,
    z: -1.2,
    quad: '趋势↑·周期小',
    bucket: verdict === '核心' ? '核心' : verdict === '卫星' ? '卫星' : '观察',
    hold: verdict === '核心' ? '200 日' : '20 日',
    verdict,
    base_verdict: (extra.base_verdict as string | undefined) ?? verdict,
    reason: '低波行业的高波时刻：冲击会修复',
    old_status: 'CANDIDATE',
    targets: extra.targets ?? [
      { symbol: '512710.SH', name: `${industry}龙头ETF`, close: 0.544, amt_yi: 3.0 },
      { symbol: '512660.SH', name: `${industry}ETF`, close: 0.953, amt_yi: 2.83 },
    ],
    lifecycle: stateTone,
    resolution: (extra.resolution as string | undefined) ?? (fresh ? 'A' : 'C'),
    resolution_label: (extra.resolution_label as string | undefined) ?? (fresh ? '高分辨' : '状态陈旧'),
    resolution_reason: (extra.resolution_reason as string | undefined)
      ?? (fresh ? '底部形成 · 状态持续 12 日（≤30，状态新鲜）' : '下行 · 状态持续 102 日（>30，历史同格转弱/为负）'),
    fresh,
    state_evidence: extra.state_evidence ?? (fresh ? {
      istate: 'bottom_forming', fresh: true, n: 124, industries: 8, months: 11,
      mean_bp: 650.6, med_bp: 771.1, win_pct: 74.2, ci_lo: 30.3, ci_hi: 979.0,
    } : null),
    state_event_evidence: extra.state_event_evidence ?? null,
    ...extra,
  }
}

const LIFE_EVIDENCE = {
  istate: 'bottom_forming', fresh: true, n: 124, industries: 8, months: 11,
  mean_bp: 650.6, med_bp: 771.1, win_pct: 74.2, ci_lo: 30.3, ci_hi: 979.0,
}
const LIFE_EVENTS = {
  istate: 'downtrend', fresh: true, n: 21, industries: 10, months: 9,
  mean_bp: 1225.6, med_bp: 961.2, win_pct: 95.2, ci_lo: 846.9, ci_hi: 1591.7,
}

function payload(): EtfIntradayPayload {
  const freshLc = {
    industry: '军工', symbol: '399368.SZ', available: true, state: 'bottom_forming',
    state_label: '底部形成', age_days: 12, fresh: true,
  }
  const staleLc = {
    industry: '电新', symbol: '399417.SZ', available: true, state: 'downtrend',
    state_label: '下行', age_days: 102, fresh: false,
  }
  const rows = [
    row('军工', -43.7, '核心', { lifecycle: freshLc, state_evidence: LIFE_EVIDENCE }),
    row('电新', -44.3, '观察', {
      lifecycle: staleLc, base_verdict: '卫星', resolution: 'C', resolution_label: '状态陈旧',
      resolution_reason: '下行 · 状态持续 102 日（>30，历史同格转弱/为负）',
    }),
    row('传媒', -41.4, '位置不够', {
      lifecycle: { industry: '传媒', symbol: '399810.SZ', available: true, state: 'bottom_forming', state_label: '底部形成', age_days: 12, fresh: true },
      resolution: 'A', resolution_label: '高分辨', fresh: true,
    }),
    row('医药', -14.3, '禁入', {
      lifecycle: { industry: '医药', symbol: '000808.SH', available: true, state: 'bottom_forming', state_label: '底部形成', age_days: 114, fresh: false },
      resolution: 'C', resolution_label: '状态陈旧', fresh: false,
    }),
  ]
  return {
    built_at: '2026-12-16 22:10:00',
    data_date: '2026-12-16',
    daily_last: '2026-12-16',
    lag_sessions: 0,
    meta: { n_sym: 717, n_days: 47, n_unit: 10242, n_bars: 491206, start: '2026-09-01', end: '2026-12-16', min_amt: 2e7, per_day: 196.6 },
    by_time: [], by_industry: {} as never, by_time_up: [], by_time_down: [],
    segments: [], dist_up: [], dist_down: [], windows: {},
    range: { rng_bp: 0, close_off_low_bp: 0, open_off_low_bp: 0, close_pos: 0, up_share: 0 },
    limit_buy: [], limit_sell: [], f30_cond: [], month_consistency: {},
    shape: { n: 0, months: 0, start: '', end: '', q_bp: [], cells: [], extremes: [] },
    stock: null,
    today: {
      asof: '2026-12-16',
      rows,
      counts: { 核心: 1, 卫星: 0, 观察: 1, 位置不够: 1, 禁入: 1, 形态不够: 0, 容量不够: 0 },
      rules: [
        { quad: '趋势↑·周期小', bucket: '核心', dd_lo: -1, dd_hi: -0.3, hold: '200 日', note: '低波修复' },
        { quad: '趋势↑·周期大', bucket: '卫星', dd_lo: -0.5, dd_hi: -0.35, hold: '20 日', note: '产业周期' },
        { quad: '趋势↓·周期小', bucket: '观察', dd_lo: -1, dd_hi: -0.45, hold: '20 日', note: '政策博弈' },
        { quad: '趋势↓·周期大', bucket: '禁入', dd_lo: null, dd_hi: null, hold: '—', note: '样本不足' },
      ],
      quadrants: [],
      map: [],
      fresh_days: 30,
      resolution_counts: { A: 2, B: 0, C: 2, downgraded: 1 },
    },
    strategy_meta: {
      name: '行业 ETF 策略', version: 'v4-lifecycle',
      scope: '信号与买点标的', excludes: '仓位、下单与执行', fresh_days: 30,
    },
    market_gate: {
      asof: '2026-12-16', state: '下行·高波', hs300: 3995.2, ma60: 4127.75, vol_pct: 0.762,
      trend_up: false, f3_active: false,
      ev: { ev_bp: 252.9, p_neg: 6.3, win: 59.1, months: 37, n: 2176 },
      verdict: '出手', reason: '历史低位买最优：+253bp / p_neg 6%',
      states: [{ state: '下行·高波', ev_bp: 252.9, p_neg: 6.3, win: 59.1, months: 37, event: null }],
      forward: null,
    },
    research: {
      recovery: null, halfgrid: null, intraday_industry: null, strategy: null, t_shape_stock: null,
      lifecycle: {
        source: '_diag_etf_industry_lifecycle_result.json',
        data: {
          meta: {
            built_at: '2026-12-16T22:00:00', fresh_days: 30, cost_bp: 6,
            definition: {}, caveats: ['事件层样本薄；只给方向。'],
          },
          counts: { candidate_rows: 569, candidate_dates: ['2018-06-25', '2026-12-16'], event_count: 40, event_fresh: 26, index_signal_rows: 3124 },
          candidate: { fwd20: [LIFE_EVIDENCE] },
          candidate_by_fresh: { fwd20: [LIFE_EVIDENCE] },
          events: { fwd20: [LIFE_EVENTS] },
          events_by_fresh: { fwd20: [LIFE_EVENTS] },
          candidate_by_period: [{ ...LIFE_EVIDENCE, period: 'late(2023–2026)' }],
          events_by_period: [],
          index_signal: { fwd20: [{ ...LIFE_EVIDENCE, istate: 'downtrend', mean_bp: 447.3, ci_lo: 100, ci_hi: 800 }] },
          index_signal_by_period: [],
          fresh_sensitivity: [{
            fresh_days: 30,
            candidate_fwd20: [LIFE_EVIDENCE],
            candidate_bottom_forming: [LIFE_EVIDENCE],
            candidate_downtrend: [LIFE_EVENTS],
          }],
          state_only_candidate: [],
        },
      },
    },
    etf_pool: [],
    liquidity_ladder: [],
    notes: {},
  } as unknown as EtfIntradayPayload
}

vi.mock('@/lib/api', () => ({
  api: {
    etfIntraday: async () => payload(),
    etfIntradayHoldings: async () => ({ items: {} }),
    etfIntradayVol: async () => { throw new Error('404 Not Found') },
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
  await act(async () => { await Promise.resolve() })
  await act(async () => { await new Promise(r => setTimeout(r, 0)) })
}

it('候选是一个行业一张卡，只给五态确认的核心/卫星', async () => {
  await render()
  const cards = [...host.querySelectorAll('article')]
  expect(cards).toHaveLength(1)
  expect(cards[0].textContent).toContain('军工')
  expect(cards[0].textContent).toContain('底部形成')
  expect(cards[0].textContent).toContain('高分辨')
  expect(cards[0].textContent).toContain('状态持续 12 日')
})

it('卡片同时给出门槛标尺、同格证据与买点标的', async () => {
  await render()
  const gauge = host.querySelector('[aria-label*="位置深度"]')
  expect(gauge?.getAttribute('aria-label')).toContain('-43.7%')
  expect(gauge?.getAttribute('aria-label')).toContain('门槛 −30%')
  const text = host.textContent!
  expect(text).toContain('候选 20 日 n=124')
  expect(text).toContain('买点标的')
  expect(text).toContain('军工龙头ETF')
  expect(text).toContain('512710.SH')
})

it('被五态降级的行业单独成段，保留原判定与原因', async () => {
  await render()
  const text = host.textContent!
  expect(text).toContain('被五态降级')
  expect(text).toContain('电新')
  expect(text).toContain('原判定 卫星')
  expect(text).toContain('状态持续 102 日')
  expect(text).toContain('状态陈旧')
})

it('全行业阶梯仍列出未达标行业并按深度由深到浅', async () => {
  await render()
  const text = host.textContent!
  expect(text).toContain('全行业阶梯')
  expect(text).toContain('传媒')
  expect(text).toContain('医药')
  expect(text).toContain('位置不够')
  expect(text).toContain('禁入')
  const items = [...host.querySelectorAll('ol li')].map(li => li.textContent ?? '')
  expect(items[0]).toContain('电新')
})

it('页面不含执行层 / JB0 / 六格 / 现金腿 / 下单动作', async () => {
  await render()
  const text = host.textContent!
  expect(text).not.toContain('JB0')
  expect(text).not.toContain('六格')
  expect(text).not.toContain('GC001')
  expect(text).not.toContain('执行卡')
  expect(text).not.toContain('挂单')
  expect(text).not.toContain('开 1 格')
  expect(text).not.toContain('账本待核销')
})

it('规则页展示五态 × 新鲜度证据表，缺失研究快照时给降级提示', async () => {
  window.location.hash = '#rules'
  await render()
  const text = host.textContent!
  expect(text).toContain('策略定义')
  expect(text).toContain('候选层 · 20 日')
  expect(text).toContain('段首事件 · 20 日')
  expect(text).toContain('时间稳定性')
  expect(text).toContain('阈值敏感性')
  expect(text).toContain('只降级、不升级')
})
