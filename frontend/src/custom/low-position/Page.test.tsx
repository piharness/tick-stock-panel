// @vitest-environment jsdom
/**
 * 低位潜伏页 —— DOM 断言，不验证样式。
 *
 * 守住的几条：
 * 1. 五态时钟（指数五态 + 个股分布 + 事件/H2）、三段候选、历史基线都在；
 * 2. 默认只留「回撤 ≥10%」且排除今日涨停的候选（用户能切回去）；
 * 3. 基线缺失显示「未验证」，不补零；基线只作描述，页面必须带读法提示；
 * 4. loading / no_data / error / 未对齐 四态都有明确文案。
 */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import {
  api,
  type LowPositionBaseline,
  type LowPositionCandidate,
  type LowPositionData,
  type LowPositionStat,
} from '@/lib/api'

const { LowPosition } = await import('./Page')

function stat(median = 0.0258, win = 0.581, n = 15746): LowPositionStat {
  return { n, median, mean: median, win, p25: median - 0.05, p75: median + 0.05 }
}

function cand(p: Partial<LowPositionCandidate> & Pick<LowPositionCandidate, 'symbol' | 'name' | 'stage'>): LowPositionCandidate {
  return {
    industry: '半导体', board: '主板', state: 'bottom_forming', state_label: '底部形成',
    stage_label: '底部早段', gap_pp: 10, trigger_pct: 0.10, next_label: '上行确认',
    to_low_pct: -0.13, since: '2026-12-08', age_days: 6, chg_since: 0.03, chg_high: 0.05, chg_low: -0.02,
    dd250: -0.30, dd_bucket: '-40<dd<=-25', ret5: 0.01, ret20: 0.05, price: 10, change_pct: 0.02,
    amount: 2e8, turnover_rate: 3.0, boards: 0, limit_up: false, market_cap: 8e9,
    float_market_cap: 5e9, metrics_date: '2026-12-16',
    ...p,
  }
}

const baseline: LowPositionBaseline = {
  generated_at: '2026-12-17T10:00:00',
  window: {
    start: '2023-10-09', end: '2026-12-16', sample_every: 5, theta: 0.25, band: 0.1,
    min_days: 500, horizons: [5, 20, 60], symbols_done: 5315, symbols_skipped: 271, elapsed_s: 19.8,
  },
  baseline: {
    '5': { fwd: stat(-0.0021, 0.478, 819139), excess: null },
    '20': { fwd: stat(-0.0063, 0.474, 803194), excess: null },
    '60': { fwd: stat(-0.0127, 0.47, 760674), excess: null },
  },
  segments: {
    dt_ready: {
      '5': { fwd: stat(0.0025, 0.516, 16368), excess: null },
      '20': { fwd: stat(0.0258, 0.581, 15746), excess: null },
      '60': { fwd: stat(0.019, 0.535, 14448), excess: null },
    },
    bf_early: {
      '5': { fwd: stat(0.0, 0.5, 127438), excess: null },
      '20': { fwd: stat(-0.0017, 0.491, 122035), excess: null },
      '60': { fwd: stat(-0.0048, 0.489, 111079), excess: null },
    },
    bf_ready: {
      '5': { fwd: stat(-0.0006, 0.491, 13854), excess: null },
      '20': { fwd: stat(0.0037, 0.51, 13436), excess: null },
      '60': { fwd: stat(-0.0089, 0.482, 12738), excess: null },
    },
    dt_far: { '20': { fwd: stat(0.0084, 0.526, 127969), excess: null } },
    uptrend: { '20': { fwd: stat(-0.0181, 0.438, 153633), excess: null } },
    top_forming: { '20': { fwd: stat(-0.0077, 0.467, 294972), excess: null } },
  },
  segments_by_drawdown: {
    dt_ready: {
      'dd<=-40': { '20': stat(0.0169, 0.537, 4759) },
      '-40<dd<=-25': { '20': stat(0.0346, 0.613, 7262) },
      '-25<dd<=-10': { '20': stat(0.0183, 0.576, 3624) },
      'dd>-10': { '20': stat(-0.0168, 0.333, 6) },
    },
  },
  segments_by_year: {
    dt_ready: {
      '2024': { '20': stat(0.0138, 0.53, 4267) },
      '2025': { '20': stat(0.0611, 0.765, 4506) },
      '2026': { '20': stat(-0.0009, 0.492, 6918) },
    },
  },
  caveat: '每 5 个交易日抽样一天；这是描述性基线，不是独立样本检验。',
}

const fixture: LowPositionData = {
  state: 'ok',
  reason: null,
  as_of: '2026-12-16',
  metrics_as_of: '2026-12-16',
  data: {
    progress_as_of: '2026-12-16', metrics_as_of: '2026-12-16', aligned: true,
    n_progress: 5306, n_st_excluded: 134,
  },
  summary: {
    n_progress: 5306, n_candidates: 5, st_excluded: 134,
    stage_counts: { dt_ready: 1, bf_early: 2, bf_ready: 2 },
  },
  stage_meta: [
    { key: 'dt_ready', label: '左侧临界', source_label: '下行 · 距转入 ≤3pp', next_state: 'bottom_forming',
      next_label: '转入底部形成', rule: '下行态，距转入底部形成 ≤3pp', note: '最早、也最不确认。' },
    { key: 'bf_early', label: '底部早段', source_label: '底部形成 · 早段', next_state: 'uptrend',
      next_label: '上行确认', rule: '底部形成态，距上行确认 >5pp', note: '右侧早期、样本最多。' },
    { key: 'bf_ready', label: '确认前夜', source_label: '底部形成 · 距上行确认 ≤5pp', next_state: 'uptrend',
      next_label: '上行确认', rule: '底部形成态，距上行确认 ≤5pp', note: '确认度最高、位置也最高。' },
  ],
  market: {
    indexes: [
      { symbol: '000001.SH', name: '上证指数', as_of: '2026-12-16', state: 'top_forming',
        state_label: '顶部形成', since: '2026-07-17', age_days: 102, stale: false, cycle_no: null },
      { symbol: '000905.SH', name: '中证500', as_of: '2026-12-16', state: 'bottom_forming',
        state_label: '底部形成', since: '2026-11-30', age_days: 12, stale: false, cycle_no: null },
    ],
    stock_state: {
      as_of: '2026-12-16', n: 5306,
      shares: { uptrend: 0.1255, top_forming: 0.1977, downtrend: 0.1719, bottom_forming: 0.5049, range: 0 },
      ladder: [
        { key: 'uptrend', label: '已确认上行', n: 666, share: 0.1255 },
        { key: 'bf_ready', label: '底部形成 · 距上行确认 ≤5pp', n: 114, share: 0.0215 },
        { key: 'bf_early', label: '底部形成 · 早段', n: 2565, share: 0.4834 },
        { key: 'dt_ready', label: '下行 · 距转入 ≤3pp', n: 105, share: 0.0198 },
        { key: 'dt_far', label: '下行 · 远', n: 807, share: 0.1521 },
        { key: 'top_forming', label: '顶部形成', n: 1049, share: 0.1977 },
        { key: 'range', label: '区间', n: 0, share: 0 },
      ],
      prog_asof: '2026-12-16',
      event: { date: '2026-11-30', first_date: '2026-11-27', peak: 1231, n_days: 3, window_days: 10,
        after10_max_dn: 76, verdict: '成立' },
      events: [],
      event_h2: { wave: '2026-11-27', verdict: '成立', early_n: 2454, revert_rate: 0.038,
        kind: 'low_revert', bf_drop10: 0 },
    },
  },
  candidates: [
    cand({ symbol: '000003.SZ', name: '临界股份', stage: 'dt_ready', state: 'downtrend', state_label: '下行',
      stage_label: '左侧临界', gap_pp: 2, trigger_pct: 0.02, next_label: '转入底部形成',
      to_low_pct: -0.074, age_days: 7, dd250: -0.30, ret20: 0.05, industry: '半导体' }),
    cand({ symbol: '000001.SZ', name: '涨停甲', stage: 'bf_early', limit_up: true, boards: 1,
      dd250: -0.50, industry: '半导体' }),
    cand({ symbol: '000007.SZ', name: '浅回撤庚', stage: 'bf_early', dd250: -0.05, industry: '银行' }),
    cand({ symbol: '000008.SZ', name: '早段己', stage: 'bf_early', dd250: -0.20, industry: '银行' }),
    cand({ symbol: '000002.SZ', name: '前夜乙', stage: 'bf_ready', gap_pp: 3, trigger_pct: 0.03,
      dd250: -0.20, industry: '银行' }),
    cand({ symbol: '000009.SZ', name: '越线壬', stage: 'bf_ready', gap_pp: -2, trigger_pct: 0,
      dd250: -0.20, industry: '银行' }),
  ],
  industries: [
    { industry: '半导体', total: 2, stage_counts: { dt_ready: 1, bf_early: 1, bf_ready: 0 },
      med_gap_pp: 6, med_dd250: -0.4, med_ret20: 0.05, med_amount: 2e8 },
    { industry: '银行', total: 3, stage_counts: { dt_ready: 0, bf_early: 2, bf_ready: 1 },
      med_gap_pp: 3.5, med_dd250: -0.2, med_ret20: 0.05, med_amount: 2e8 },
  ],
  baseline,
  caveats: ['候选不构成买入清单。'],
}

let host: HTMLDivElement
let root: Root
let client: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.spyOn(api, 'lowPosition').mockResolvedValue(fixture)
  host = document.createElement('div')
  document.body.appendChild(host)
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } })
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => root.unmount())
  client.clear()
  host.remove()
  vi.restoreAllMocks()
})

async function render() {
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/low-position']}>
          <LowPosition />
        </MemoryRouter>
      </QueryClientProvider>,
    )
  })
  await act(async () => { await new Promise(r => setTimeout(r, 20)) })
  await act(async () => { await new Promise(r => setTimeout(r, 40)) })
  return host
}

async function click(el: Element | null | undefined) {
  if (!el) throw new Error('目标节点不存在')
  await act(async () => {
    ;(el as HTMLElement).click()
    await new Promise(r => setTimeout(r, 0))
  })
  await act(async () => { await new Promise(r => setTimeout(r, 20)) })
}

function button(el: HTMLElement, text: string) {
  return Array.from(el.querySelectorAll('button')).find(b => (b.textContent ?? '').includes(text))
}

it('渲染五态时钟、默认阶段的候选与历史基线', async () => {
  const el = await render()
  const text = el.textContent ?? ''
  expect(text).toContain('低位潜伏')
  expect(text).toContain('市场五态时钟')
  expect(text).toContain('上证指数')
  expect(text).toContain('顶部形成')
  expect(text).toContain('中证500')
  expect(text).toContain('全市场个股五态')
  expect(text).toContain('50.5%')
  expect(text).toContain('最近底部放量事件')
  expect(text).toContain('成立')
  expect(text).toContain('H2 早批 20 日翻回率')
  expect(text).toContain('3.8%')
  // 默认阶段 = 左侧临界
  expect(text).toContain('临界股份')
  expect(text).toContain('距转入底部形成')
  expect(text).toContain('2.00pp')
  expect(text).toContain('再涨 +2.00%')
  expect(text).toContain('前低参考')
  // 历史基线
  expect(text).toContain('历史基线')
  expect(text).not.toContain('尚未回放基线')
  expect(text).toContain('每 5 个交易日抽样一天')
  // 读法提示
  expect(text).toContain('不是买入清单')
})

it('切到早段后，默认排除今日涨停与回撤<10% 的票；取消勾选可看涨停票', async () => {
  const el = await render()
  await click(button(el, '底部早段'))
  let text = el.textContent ?? ''
  expect(text).toContain('早段己')
  expect(text).not.toContain('涨停甲') // 默认排除今日涨停
  expect(text).not.toContain('浅回撤庚') // 默认回撤 ≥10%
  expect(text).toContain('筛选后')
  expect(text).toContain('当前阶段')

  const checkbox = el.querySelector('input[type="checkbox"]') as HTMLInputElement | null
  expect(checkbox).toBeTruthy()
  await click(checkbox)
  text = el.textContent ?? ''
  expect(text).toContain('涨停甲')
  expect(text).not.toContain('浅回撤庚')
})

it('行业表可点：点行业名把该行业写入候选池筛选', async () => {
  const el = await render()
  await click(button(el, '底部早段'))
  const bank = Array.from(el.querySelectorAll('button')).find(b => (b.textContent ?? '').trim() === '银行')
  expect(bank).toBeTruthy()
  await click(bank)
  const text = el.textContent ?? ''
  expect(text).toContain('早段己')
  expect(text).not.toContain('临界股份')
})

it('gap 为负时显示「已越过确认线」，不显示负的再涨幅度', async () => {
  const el = await render()
  await click(button(el, '确认前夜'))
  const text = el.textContent ?? ''
  expect(text).toContain('越线壬')
  expect(text).toContain('已越过上行确认')
  expect(text).toContain('2.00pp')
  expect(text).toContain('待次日确认')
  expect(text).not.toContain('再涨 -2.00%')
})

it('基线缺失显示未验证，不补零', async () => {
  vi.spyOn(api, 'lowPosition').mockResolvedValue({ ...fixture, baseline: null })
  const el = await render()
  expect(el.textContent).toContain('尚未回放基线')
  expect(el.textContent).toContain('baseline.json')
})

it('五态与指标日不对齐时显示警告', async () => {
  vi.spyOn(api, 'lowPosition').mockResolvedValue({
    ...fixture,
    metrics_as_of: '2026-12-15',
    data: { ...fixture.data, metrics_as_of: '2026-12-15', aligned: false },
  })
  const el = await render()
  expect(el.textContent).toContain('数据日未对齐')
})

it('no_data 显示原因', async () => {
  vi.spyOn(api, 'lowPosition').mockResolvedValue({
    ...fixture, state: 'no_data', reason: 'stock_state_progress.parquet 缺失或不可读',
    candidates: [], industries: [], baseline: null,
    summary: { ...fixture.summary, n_candidates: 0, stage_counts: { dt_ready: 0, bf_early: 0, bf_ready: 0 } },
  })
  const el = await render()
  expect(el.textContent).toContain('暂无低位潜伏数据')
  expect(el.textContent).toContain('stock_state_progress.parquet 缺失或不可读')
})

it('接口失败显示错误态', async () => {
  vi.spyOn(api, 'lowPosition').mockRejectedValue(new Error('boom'))
  const el = await render()
  expect(el.textContent).toContain('接口读取失败')
})

it('加载中显示占位', async () => {
  vi.spyOn(api, 'lowPosition').mockReturnValue(new Promise<LowPositionData>(() => {}))
  const el = await render()
  expect(el.textContent).toContain('正在读取五态进度')
})
