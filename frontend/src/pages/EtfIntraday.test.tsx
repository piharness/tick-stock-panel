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
import type { EtfIntradayPayload, EtfIntradayPrereg, EtfWatchAccount } from '@/lib/api'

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

// 两个可缺席的读：默认不在，专门用例里再放进来。
let mockAccount: EtfWatchAccount | null = null
let mockPrereg: EtfIntradayPrereg | null = null
/** 覆盖 payload：默认用构造的 payload()，个别用例改到「已核销满仓」的形状。 */
let mockPayload: EtfIntradayPayload | null = null

/** 12 条腿待核销的账户快照 —— 2026-12-04 的真实形状（已清空买入记录、现金全转国债）。 */
function accountWithPending(): EtfWatchAccount {
  return {
    meta: {
      generated_at: '2026-12-03 08:13:46',
      policy: 'JB0',
      engine: 'etf_watch_leg2_rule.replay_joint',
      adoption: '2026-11-20',
      init: 600000,
      slots: 6,
      defensive: { symbol: '511010.SH', name: '511010 国债ETF国泰' },
      rules: {},
      entry: { mode: 'next_open_limit', cap_pct: 3, valid_until: '14:50', note: '' },
      cleared_at: '2026-12-04T10:31:49',
      cleared_note: '买入记录清空（2026-12-04），权益保留，现金全额转国债',
      pending_fills: {
        asof: '2026-12-04',
        legs: 12,
        industries: ['军工', '化工', '通信', '电新', '有色', '电子'],
        note: '12-04 的 12 条腿成交待回写（symbol/shares/price）；回写后删除本字段',
      },
    },
    asof: '2026-12-04',
    state: {
      equity: 620777, cash: 0,
      defensive: { value: 620777, weight: 1 },
      leg1: { value: 0, positions: [] },
      trades_closed: 0,
    },
    instructions: [],
    equity_tail: [['2026-12-02', 620777]],
  } as unknown as EtfWatchAccount
}

function preregPayload(): EtfIntradayPrereg {
  return {
    registered_at: '2026-12-05 19:28:17',
    status: 'COLLECTING',
    required_clusters: 3,
    evaluation_after: '2027-12-05 或 ≥3 个新簇（取较晚）',
    forward_start: '2026-12-05',
    protocol: 'H1：3+3 相对全 20 日……',
    protocol_sha256: 'a193f24708b6c5a6c31caa145f4d666b0c9b75849708d1b63a0fa6e80eb55e44',
    configs: { all20: '6 格 HOLD=20，全事件', '3+3': '3 格 HOLD=200 + 3 格 HOLD=20' },
    cost_budget_pct: 1.5,
    baseline: {
      all20: { ann: 0.0739, mdd: -0.1805, worst20: -0.1537, ratio: 0.409, years: 7.01 },
      '3+3': { ann: 0.051, mdd: -0.1496, worst20: -0.0985, ratio: 0.341, years: 7.01 },
    },
    oos_split_cluster: 4,
    oos_dry_run: {
      early: {
        all20: { ann: 0.0545, mdd: -0.0655, worst20: -0.0545, ratio: 0.832, years: 5.3 },
        '3+3': { ann: 0.0387, mdd: -0.1496, worst20: -0.0985, ratio: 0.259, years: 5.3 },
      },
      late: {
        all20: { ann: 0.0918, mdd: -0.1805, worst20: -0.1537, ratio: 0.509, years: 2.95 },
        '3+3': { ann: 0.0654, mdd: -0.1206, worst20: -0.0952, ratio: 0.542, years: 2.95 },
      },
    },
    verdict: { tail_ok: true, cost_ok: false, switch: false },
    decision: 'keep_all20',
    forward: {
      asof: '2026-12-04',
      status: 'COLLECTING',
      forward_start: '2026-12-05',
      required_clusters: 3,
      evaluation_after: '2027-12-05',
      progress: '0/3',
      settled20: 0,
      settled200: 0,
      closed_clusters: 0,
      decision: null,
    },
  } as unknown as EtfIntradayPrereg
}

vi.mock('@/lib/api', () => ({
  api: {
    etfIntraday: async () => mockPayload ?? payload(),
    etfIntradayHoldings: async () => ({ items: {} }),
    // 账户与前向预注册是「可缺席」的读：不在时页面必须优雅降级（today 仍可读、规则页给提示）。
    etfWatchAccount: async () => {
      if (!mockAccount) throw new Error('404 Not Found')
      return mockAccount
    },
    etfIntradayPrereg: async () => {
      if (!mockPrereg) throw new Error('404 Not Found')
      return mockPrereg
    },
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
  mockAccount = null
  mockPrereg = null
  mockPayload = null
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

// ---------- 2026-12-05 三版：账本待核销 + 前向预注册 ----------
/**
 * 三条用例钉住的都是「同一批事实在页面上不能说三种话」：
 *   1) 12 条腿锁格时，格位必须说「占用」而不是「已用 0 + 空余 0」；
 *   2) 收益数字必须来自预注册基线，旧窗口的 7.72% 不得复述；
 *   3) 账户读不到时页面不许崩（账户是「可缺席」的读）。
 */

it('账本待核销：12 条腿锁格时首屏说「占用 6 / 6」，不再出现「已用 0 + 空余 0」', async () => {
  mockAccount = accountWithPending()
  await render()
  const text = host.textContent!
  expect(text).toContain('格位被锁')
  expect(text).toContain('账本待核销')
  expect(text).toMatch(/占用\s*6\s*\/\s*6/)
  expect(text).not.toContain('已用 0')
  expect(text).toContain('12 条腿待核销')
  // 六个被锁的行业都要点名 —— 「待核销」是唯一能解死锁的对象
  for (const ind of ['军工', '化工', '通信', '电新', '有色', '电子']) expect(text).toContain(ind)
  // 许可与容量相反这件事必须写出来，否则读者只看到「不开新格」
  expect(text).toContain('许可在，容量不在')
})

it('前向预注册：规则页出进度、评估时点与判据，年化/回撤来自基线而不是写死的旧值', async () => {
  mockPrereg = preregPayload()
  window.location.hash = '#rules'
  await render()
  const text = host.textContent!
  expect(text).toContain('0/3')
  expect(text).toContain('2027-12-05')
  expect(text).toContain('收集期不输出收益')
  expect(text).toContain('7.4%')
  expect(text).toContain('-18.1%')
  expect(text).toContain('维持全 20 日')
  // 旧口径（窗口停在 11-20、只算已平仓）的数字不得再出现在页面上
  expect(text).not.toContain('7.72')
})

it('账户缺席（读不到 account.json）时今天页照常可读，且不出现账本条', async () => {
  await render()
  const text = host.textContent!
  expect(text).toContain('今日结论')
  // 没有待核销就没有这条 —— 空账本不该被渲染成「一切正常」
  expect(text).not.toContain('账本待核销')
})

it('预注册缺席时规则页给降级提示，而不是留一块空白', async () => {
  window.location.hash = '#rules'
  await render()
  expect(host.textContent).toContain('还没有预注册协议')
  expect(host.textContent).toContain('规则与证据等级')
})

/** 已核销的账户：12 条腿入账、pump 已删、现金是零头。 */
function accountSettled(): EtfWatchAccount {
  const a = accountWithPending()
  delete a.meta.pending_fills
  a.meta.settled_at = '2026-12-05T20:22:00'
  a.state.leg1 = { value: 579395, positions: [] } as never
  a.state.cash = 13684.86
  a.state.defensive = { value: 0, weight: 0 }
  a.state.equity = 593079.86
  return a
}

/** 已核销满仓的 payload：frozen 消失、六格真占用、腿 1 估算值置 0（页面不许用它）。
 *  bb242987 后闲置资金由后端 plan.idle 产出（target = 权益 − 腿1市值），
 *  fixture 必须同步给 idle 段——组件只渲染、不再自己算「未投」。 */
function payloadSettled(): EtfIntradayPayload {
  const d = payload()
  const bud = d.strategy!.budget
  bud.frozen = undefined
  bud.used_slots = 6
  bud.free_slots = 0
  bud.leg1_value = 0
  // accountSettled 的权益 593079.86 − 腿1 579395 = 13684.86 元 → 13 手 GC001
  d.strategy!.idle = {
    vehicle: '逆回购', symbol: 'GC001.SH', label: '国债逆回购 GC001',
    target: 13684.86, lots: 13, fee_bp: 0.1, min: 1000,
  }
  return d
}

it('核销后满仓不再说「可下注」：候选都在账上，六格全在用', async () => {
  mockPayload = payloadSettled()
  mockAccount = accountSettled()
  await render()
  const text = host.textContent!
  expect(text).toContain('个候选 · 已在账上')
  expect(text).toContain('六格全在用')
  // 已核销 → 账本条必须消失，否则读者会以为还有 12 条腿没回写
  expect(text).not.toContain('账本待核销')
})

it('有候选但计划无可执行（planned=0、有空余格）时，可下注显示 0 而不是候选数', async () => {
  const d = payload()
  const bud = d.strategy!.budget
  bud.used_slots = 0
  bud.free_slots = 6
  d.strategy!.counts = { actionable: 3, planned: 0, skipped: 3, planned_pct: 0 }
  mockPayload = d
  mockAccount = null
  await render()
  const spans = [...host.querySelectorAll('span')]
  const label = spans.find((el) => el.textContent === '个可下注')
  expect(label).toBeTruthy()
  expect(label!.previousElementSibling?.textContent).toBe('0')
  expect(host.textContent).toContain('候选')
})

it('腿 1 市值读账户事实（57.9 万），闲置零钱读 plan.idle 去 GC001', async () => {
  mockPayload = payloadSettled()
  mockAccount = accountSettled()
  window.location.hash = '#rules'
  await render()
  const text = host.textContent!
  // account.json 的 leg1.value = 579,395；payload 的 bud.leg1_value 被置成 0
  expect(text).toContain('57.9 万')
  // bb242987 后零钱的去处是 GC001（权益 − 腿1 = 1.37 万 → 13 手）：
  // 不写出来，读者会以为权益 = 腿 1；「未投」是改造前的旧文案，不许回来
  expect(text).toContain('闲置资金 · GC001')
  expect(text).toContain('1.4 万')
  expect(text).toContain('13 手 · 万 0.1/天 · 14:50 条件单出借')
  expect(text).not.toContain('未投')
  // 不是「满格」场景：满格=闲置为 0，这里账上有零钱
  expect(text).not.toContain('满格，没有闲置资金')
})
