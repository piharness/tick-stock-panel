// @vitest-environment jsdom
// 结构回归：机会雷达（/handbook，原手册的「执行」章独立成页）。
//
// 它与图书馆（nav.test.tsx）的契约对称：
//   - 雷达必须回答「今天有没有可下注的」——一个数字 + 候选卡 + 账户指令；
//   - 反例登记与扫描器必须同屏（不能相加、不能互相替代）——这是合并「仓位艺术」
//     时定下的原则，拆页不能把它拆丢；
//   - 参考性内容（明细/账本/现金腿/四步）默认折叠，但常驻 DOM 可检索；
//   - 理论锚点必须指向图书馆（#rules / #sizing-audit / #replay-day）。
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { Daily } from './Daily'

const art = vi.hoisted(() => ({
  available: true,
  as_of: '2026-11-20',
  definition: {
    index: '全市场等权', state: 'down / flat / up', rule: 'state(t-1)==down 且持续 ≥10 日 → 空仓',
    confirm_days: 10, cost_one_way_bp: 20, lag: 't-1',
  },
  today: {
    date: '2026-11-20', state: 'down', state_age: 14, ret60_pct: -19.51,
    advice: '空仓', stance: 0, since: '2026-11-16', days_in_stance: 5,
    trigger: '下行段结束（首个非 down 日）即回场',
  },
  chosen: { cagr_pct: 2.25, mdd_pct: -44.44, sharpe: 0.21, exposure_pct: 89.5, switches: 26 },
  benchmark: { cagr_pct: 5.31, mdd_pct: -42.71, sharpe: 0.34 },
  stress: { cost_bp: 40, cagr_pct: 1.76, mdd_pct: -45.33 },
  rules: [],
  halves: [],
  placebo: { available: true, blocks: 13, flat_days: 278, p_value: 0.77 },
  checks: [
    { id: 'AC3', name: '规则胜基准', want: '两段均胜', got: '两段都输', pass: false },
  ],
  equity: [],
  flat_stats: { flat_days: 278, flat_mean_bp: 11.1, in_mean_bp: 2.5 },
  neff: { year: '2026', down_overlap: 45, flat_overlap: 121, down_nonoverlap: 2, flat_nonoverlap: 6 },
  warning: '',
}))

const payload = vi.hoisted(() => ({
  meta: {
    asof: '2026-11-20', generated_at: '2026-11-20 17:30:00', mode: 'record-only', note: '',
    dd_convention: '行业净值距 250 日高点', vol_convention: '20 日已实现波动的 500 日分位',
    store_last_session: '2026-11-20',
    thresholds: { low: -0.35, deep: -0.5, vol_hi: 0.66, min_amt20: 3e7, cooldown: 5, hold: 20 },
  },
  market: { state: 'down', hs300_close: 3890.5, ma60: 3900, vol_pct: 0.7, trend_up: false, f3_active: true },
  counts: { industries: 30, in_band: 12, signal: 5, candidate: 2, deep: 1, clusters_today: 1, note: '' },
  industries: [
    {
      industry: '电子', dd: -0.382, vol_pct: 0.93, stale_days: 0, n_etf: 42,
      best_symbol: '159363', best_name: '创业板人工智能ETF华宝', amt20: 9.6e8,
      r1: true, r2: true, r3: true, f6: true, status: 'CANDIDATE', reasons: [],
    },
    {
      industry: '军工', dd: -0.46, vol_pct: 0.66, stale_days: 0, n_etf: 21,
      best_symbol: '512710', best_name: '军工龙头ETF富国', amt20: 3.7e8,
      r1: true, r2: true, r3: true, f6: true, status: 'CANDIDATE', reasons: [],
    },
    {
      industry: '食品饮料', dd: -0.2, vol_pct: 0.4, stale_days: null, n_etf: 15,
      best_symbol: '515170', best_name: '食品饮料ETF', amt20: 2e8,
      r1: false, r2: false, r3: true, f6: false, status: 'NEUTRAL', reasons: ['未到位置'],
    },
  ],
  ledger: {
    events: [
      {
        type: 'event' as const, id: 'e1', date: '2026-11-20', industry: '电子', dd: -0.382,
        vol_pct: 0.93, state: 'down', signal: true, qualified: true, r3: true, f6: true,
        best_symbol: '159363', best_name: '创业板人工智能ETF华宝',
      },
    ],
    settles: [],
    pending: [{ id: 'e1', status: 'PENDING' as const, entry: '2026-11-23', elapsed: 6, hold: 20 }],
    v1: { rule: '', counting: '', left_tail_mapping: '', required: 3, state: 'WAITING', progress: '0/3' },
    low_vol_band_entries: 0,
  },
  data: {
    etf: { base: 'kline_etf_daily', base_last: '2026-11-20', part_days_added: [], last: '2026-11-20', rows: 1 },
    index: { base: 'index_daily_full', base_last: '2026-11-20', part_days_added: [], last: '2026-11-20' },
    lag_sessions: 0,
  },
}))

// 账户快照：段首（seg_first）是页面唯一认的买入口径，与 BUY 指令同集合。
// 2026-11-28 之前页面从账本推段首，2026-11-27 两者分叉（账本=电子，可执行=有色）。
const account = vi.hoisted(() => ({
  meta: {
    generated_at: '2026-11-20 17:31', policy: '', engine: '', adoption: '2026-11-20', init: 600000,
    defensive: { symbol: '511010', name: '国债ETF', method: '' }, rules: {},
    segment: { definition: '候选段首 = status 首过四条 + 60 日冷却', ledger_is_not: '账本事件是位置证据' },
  },
  asof: '2026-11-20',
  seg_first: ['电子'] as string[] | undefined,
  state: {
    equity: 611801, cash: 0,
    defensive: { value: 499700, weight: 0.8166 },
    leg1: { value: 112101, positions: [{ industry: '电子', symbol: '588170.SH', entry: '2026-11-20', exit: null, value: 112101 }] },
    trades_closed: 0,
  },
  instructions: [],
  equity_tail: [],
}))

let throwWatch: boolean
vi.mock('@/lib/api', () => ({
  api: {
    etfWatch: async () => {
      if (throwWatch) throw new Error('404 Not Found')
      return payload
    },
    etfWatchAccount: async () => account,
    watchlistGroups: async () => ({ groups: [{ id: 'g-pool', name: '观察池', color: 'sky' }] }),
    watchlistGroupCreate: async () => { throw new Error('should not create when pool exists') },
    etfWatchCashLeg: async () => { throw new Error('404 Not Found') },
    etfWatchReplay: async () => { throw new Error('404 Not Found') },
    positionArt: async () => art,
    positionArtTail: async () => { throw new Error('404 Not Found') },
  },
}))

let host: HTMLDivElement
let root: Root
let client: QueryClient

beforeEach(() => {
  Object.defineProperty(Element.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() })
  vi.stubGlobal('ResizeObserver', class {
    observe() {}
    unobserve() {}
    disconnect() {}
  })
  window.history.replaceState(null, '', '/handbook')
  throwWatch = false
  account.seg_first = ['电子']
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } })
})

afterEach(async () => {
  await act(async () => root.unmount())
  client.clear()
  host.remove()
  vi.unstubAllGlobals()
  window.history.replaceState(null, '', '/')
})

async function render() {
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/handbook']}>
          <Daily />
        </MemoryRouter>
      </QueryClientProvider>,
    )
  })
  await act(async () => { await new Promise(r => setTimeout(r, 20)) })
  return host
}

it('接口未就绪时给命令与占位数字，不空白也不报错', async () => {
  throwWatch = true
  const el = await render()
  const text = el.textContent ?? ''
  expect(text).toContain('还没有盘后扫描结果')
  expect(text).toContain('python analysis/etf_watch.py')
  // 空态必须顺手说清「不要回测」——否则读者会用回测去填这 3 个坑
  expect(text).toContain('不要回测')
  expect(text).toContain('明日待办')
})

// 这两条从 StructuralEdge.test.tsx 搬来（2026-11-27）：拆页后判定表与账本口径归雷达，
// 那边只剩快照，断言跟着组件走，否则守的是一个已经不渲染这些东西的页面。
it('判定矩阵：四条判据各占一列，且被拦的理由没有被吞掉', async () => {
  const el = await render()
  const text = el.textContent ?? ''
  // 四列判据（原版是数字列 + 一列散文，读者要自己把两处对上才知道被哪条挡住）
  for (const h of ['位置 F1', '形态 F2', '市场 F3', '容量 F6']) expect(text).toContain(h)
  // 汇总行回答「今天谁在挡人」
  expect(text).toContain('条四条全过')
  expect(text).toContain('按第一条不过的判据算')
  // 点=判定的同时，原始理由仍原样带出（挂在 title 上），不是只剩一个状态 Tag
  expect(el.querySelector('[title*="未到位置"]')).not.toBeNull()
  // 颜色不是唯一载体：每个点都有自己的可读标签
  expect(el.querySelectorAll('[role="img"][aria-label="过"]').length).toBeGreaterThan(0)
  expect(el.querySelectorAll('[role="img"][aria-label="不过"]').length).toBeGreaterThan(0)
})

it('账本写清触发日、当时ETF与真实持有进度，不再泛称待到期', async () => {
  const el = await render()
  const text = el.textContent ?? ''
  expect(text).toContain('按自然月聚簇、不按行业行数')
  expect(text).toContain('触发日')
  expect(text).toContain('当时 ETF')
  expect(text).toContain('账本记录')
  expect(text).toContain('位置 · 四条全过')
  expect(text).toContain('账本只记')
  expect(text).toContain('159363')
  expect(text).toContain('11-23 进场 · 6/20 日')
  expect(text).not.toContain('待到期')
})

it('首屏先回答明日动作，候选卡给载体代码且不重复账户级仓位金额', async () => {
  const el = await render()
  const text = el.textContent ?? ''
  expect(text).toContain('11 月 20 日')
  expect(text).toContain('明日买入 1 个行业')
  expect(text).toContain('当前候选')
  expect(text).toContain('今日新入账')
  expect(text).toContain('电子')
  expect(text).toContain('159363')
  expect(text).not.toContain('今日事件簇')
  expect(text).not.toContain('高波信号')
  const cards = Array.from(el.querySelectorAll('section')).find(s => s.textContent?.includes('候选观察'))
  expect(cards?.textContent).toContain('军工')
  expect(cards?.textContent).toContain('512710')
  expect(cards?.textContent).toContain('创业板人工智能ETF华宝')
  const addBtn = cards?.querySelector('[aria-label*="加入自选观察池"]') as HTMLButtonElement | null
  expect(addBtn).not.toBeNull()
  expect(addBtn!.title).toContain('观察池')
  expect(text).not.toContain('一格(权益/6)')
  expect(text).not.toContain('账本内首次触发')
  expect(text).toContain('段首 · 今日首次满足四条')
  expect(text).toContain('延续 · 已在候选段内')
  expect(text).toContain('明日待办')
  expect(text).toContain('继续持有')
})

// 2026-11-27 的真实分叉：账本记电子（回撤重回区间），账户段首是有色。
// 段首只有一个来源（账户快照），账本事件不许把行业顶进「可执行」组。
it('段首只认账户口径：账本里的位置事件不能把行业顶进可执行组', async () => {
  account.seg_first = ['军工']
  const el = await render()
  const text = el.textContent ?? ''
  expect(text).toContain('明日买入 1 个行业')
  const section = Array.from(el.querySelectorAll('section')).find(s => s.textContent?.includes('候选观察'))!
  const grids = Array.from(section.children).filter(
    n => typeof (n as HTMLElement).className === 'string' && (n as HTMLElement).className.includes('grid'),
  ) as HTMLElement[]
  expect(grids).toHaveLength(2)
  expect(grids[0].textContent).toContain('军工')
  expect(grids[1].textContent).toContain('电子')
})

it('账户快照没有段首字段时，宁可不分组也不退回账本口径', async () => {
  account.seg_first = undefined
  const el = await render()
  const text = el.textContent ?? ''
  expect(text).toContain('账户快照未就绪，段首暂分不清')
  expect(text).not.toContain('延续 · 已在候选段内')
})

it('反例登记与账户指令同屏，且「不能相加」的原则没有在拆页时丢掉', async () => {
  const el = await render()
  const text = el.textContent ?? ''
  expect(text).toContain('反例登记')
  expect(text).toContain('不构成指令')
  expect(text).toContain('它今天说')
  expect(text).toContain('不能相加')
})

it('参考区默认折叠但常驻 DOM；折叠标题齐全', async () => {
  const el = await render()
  const folds = Array.from(el.querySelectorAll('details')) as HTMLDetailsElement[]
  expect(folds.length).toBeGreaterThanOrEqual(4)
  for (const d of folds) expect(d.open).toBe(false)
  const text = el.textContent ?? ''
  for (const s of ['判定明细', '事件账本', '现金腿', '如果今天触发']) {
    expect(text).toContain(s)
  }
})

it('理论锚点指向图书馆而不是本页（拆分后规则/验收/回放都在 /library）', async () => {
  const el = await render()
  const links = Array.from(el.querySelectorAll('a')).map(a => a.getAttribute('href'))
  expect(links).toContain('/library')
  expect(links).toContain('/library#rules')
  expect(links).toContain('/library#sizing-audit')
  expect(links).toContain('/library#replay-day')
})
