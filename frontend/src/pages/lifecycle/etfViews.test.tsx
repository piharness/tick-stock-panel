// @vitest-environment jsdom
/**
 * 生命周期融合页 · ETF 视图组件的结构测试（2026-12-14 融合后从页面级迁到组件级）。
 *
 * 组件只收 props、不发请求，所以测试直接 mount 组件 + 构造 payload，不需要 mock API。
 * 只钉住几件容易回退的事：
 *   1) 观察池默认按流动性 ≥5000 万过滤、按成交额降序；距低点不进默认排序；
 *   2) stale 契约的显示面：label 用后端改写后的「区间」，徽章旁标「过期」；
 *   3) 点行是「选中」而不是弹窗；重仓股是第二个可点对象，打开的是个股；
 *   4) 上证状态读 board 链（sseBoard），两链数据日不一致时显式告警；
 *   5) 止盈结论与证据的收益数字全部来自 payload，不写死；
 *   6) 网格读数与规则手册的读数来自 payload。
 */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import {
  EtfCarriersView, EtfTakeProfitEvidence, GridDipView, GridRulesView, TakeProfitCallout,
  selectGridWatch,
} from './etfViews'
import type { EtfGridDipPayload, EtfGridPlan, EtfLifecycleItem, EtfLifecyclePayload, LifecyclePayload } from '@/lib/api'

function item(
  symbol: string, name: string, dist: number, state = 'bottom_forming',
  extra: Partial<EtfLifecycleItem> = {},
): EtfLifecycleItem {
  return {
    symbol, name, state,
    state_label: state === 'bottom_forming' ? '底部形成' : state === 'uptrend' ? '上行' : '顶部形成',
    since: '2026-11-30', age_days: 9, last: 1.0, day_chg: -0.01,
    amount: 2.8e8, theme: '有色金属', category: 'sector',
    ret_60d: -0.08, excess_60d: 0.0, rs_pct: 0.5,
    dist_from_low: dist, drawdown: -0.45, toward_pct: 0.2,
    holdings: null, stale: false, bars: 1200, first: '2021-01-01',
    ...extra,
  }
}

const ITEMS = [
  item('159786.SZ', 'VRETF银华', 0.0334, 'bottom_forming', { amount: 0.09e8, theme: 'VR', excess_60d: -0.12, rs_pct: 0.05 }),
  item('560990.SH', '科技先锋ETF中金', 0.0361, 'bottom_forming', { theme: '科技先锋' }),
  item('512400.SH', '有色金属ETF南方', 0.0849, 'bottom_forming', {
    amount: 9e8,
    // stale 契约：state 不改写（仍 bottom_forming），后端 label 写「区间」
    stale: true, state_label: '区间',
    holdings: { codes: ['601899.SH', '603993.SH'], names: ['紫金矿业', '洛阳钼业'] },
  }),
  item('510300.SH', '沪深300ETF华泰柏瑞', 0.28, 'top_forming', { theme: '沪深300', category: 'broad', amount: 1.2e8 }),
]

const ITEMS_FOLDED = [
  ...ITEMS,
  item('510310.SH', '沪深300ETF易方达', 0.19, 'top_forming', { theme: '沪深300', category: 'broad', amount: 0.6e8 }),
]

function groupsPayload(): NonNullable<EtfLifecyclePayload['groups']> {
  const m = (symbol: string, name: string, amt: number, te: number | null, lead = false) => ({
    symbol, name, amount_20d: amt, amount_today: amt, ret_60d: 0.02,
    dist_from_low: 0.18, drawdown: -0.05, te_bp: te, bars: 1200, is_leader: lead,
    fee_rate: lead ? 0.0015 : 0.002, scale: 2.4e11, share_chg20_pct: 0.05,
  })
  return {
    as_of: '2026-12-11',
    shares_as_of: '2026-12-11',
    members: 2,
    summary: {
      etfs: 5, groups: 1, singletons: 3, max_group: 2,
      spread_60d_median_bp: 80, spread_60d_p90_bp: 620, te_median_bp: 14.1,
      fee_covered: 2, scale_covered: 2, shares_as_of: '2026-12-11',
    },
    groups: [{
      theme: '沪深300', category: 'broad', n: 2,
      leader: '510300.SH', leader_name: '沪深300ETF华泰柏瑞',
      amount_20d: 1.2e8, spread_60d_bp: 367, te_median_bp: 14.1,
      members: [m('510300.SH', '沪深300ETF华泰柏瑞', 1.2e8, 0, true),
                m('510310.SH', '沪深300ETF易方达', 0.6e8, 14.1)],
    }],
  }
}

function payload(over: Partial<EtfLifecyclePayload> = {}): EtfLifecyclePayload {
  return {
    as_of: '2026-12-11',
    generated_at: '2026-12-12T23:00:00',
    coverage: { classified: 1361, fetched: 1208, computed: 4, insufficient: 517 },
    market: {
      sse: { symbol: '000001.SH', available: true, state: 'top_forming', label: '顶部形成', since: '2026-07-17', age_days: 99, as_of: '2026-12-11' },
      nonferrous: { symbol: '000819.SH', available: true, state: 'bottom_forming', label: '底部形成', since: '2026-12-01', age_days: 8, as_of: '2026-12-11' },
    },
    distribution: { bottom_forming: 3, downtrend: 0, range: 0, top_forming: 1, uptrend: 0 },
    states: { bottom_forming: '底部形成', downtrend: '下行', range: '区间', top_forming: '顶部形成', uptrend: '上行' },
    takeprofit: {
      as_of: '2024-01-01~2026-12-11', universe: '25 只主流股票类 ETF', cost_bp: 2,
      grid: [{ x: 0.06, uptrend: 75.5, top_forming: -43.1, bottom_forming: -264.7, downtrend: -22.2 }],
      rule: { state: 'uptrend', x: 0.06, bp: 75.5, t: 2.77, n: 132, note: '唯一稳健为正' },
      caveat: '条件期望，不是收益承诺',
    },
    holdings_meta: { source: '天天基金 pingzhongdata', built_at: '2026-12-12 23:40:00', covered: 186 },
    benchmark: { symbol: '000001.SH', window: '60 交易日', ret_60d: -0.078 },
    items: ITEMS,
    caveats: ['距低点小＝反弹得少，不等于会涨'],
    ...over,
  }
}

/** board 链的上证@25% payload（EtfCarriersView 的 sseBoard / TakeProfitCallout 的来源）。 */
const lifecycleFixture = (asOf = '2026-12-11') => ({
  as_of: asOf,
  state: { state: 'top_forming', state_label: '顶部形成', since: '2026-07-17', age_days: 99 },
  current: { gain_from_low: 0.044, drawdown: -0.145 },
}) as unknown as LifecyclePayload

function gridPlan(close: number): EtfGridPlan {
  return {
    tiers: [-0.02, -0.04, -0.06, -0.08].map((lvl, i) => ({
      tier: i + 1,
      level: lvl,
      price: Number((close * (1 + lvl)).toFixed(3)),
      weight: 0.25,
      take_profit: Number((close * (1 + lvl) * 1.015).toFixed(3)),
      label: i === 0 ? '首笔' : i === 3 ? '末档' : `加${i}`,
    })),
    stop_loss: Number((close * 0.9).toFixed(3)),
    resume_price: Number((close * 0.96).toFixed(3)),
    max_adds: 3,
    window: { start: '09:30', end: '10:15', half_after: '10:15', no_new_after: '13:00' },
  }
}

function gridPayload(): EtfGridDipPayload {
  return {
    as_of: '2026-12-11',
    generated_at: '2026-12-13T16:05:00',
    rule: {
      state: 'bottom_forming', dip_lo: -0.03, dip_hi: -0.02, take_profit: 0.015,
      size: 0.5, cost: 0.0009, min_amount: 2e8, min_amp: 0.02, require_down: true,
      require_share_positive: false, note: '跌 2~3% 买半仓',
    },
    stats: {
      available: true,
      window: ['2026-05-06', '2026-12-11'],
      n: 1270, hit: 0.4591, e_raw: 0.0066, e_net: 0.0057,
      mae_med: -0.01, mae_p10: -0.0287,
      by_theme: { 芯片: { n: 56, hit: 0.7857, e_net: 0.0104, mae_med: -0.016 } },
    },
    watch: [
      {
        symbol: '159995.SZ', name: '芯片ETF华夏', theme: '芯片', category: 'sector',
        since: '2026-11-28', age_days: 13, last: 0.877,
        trig_hi: 0.859, trig_lo: 0.851, take_profit: 0.872,
        dist_from_low: 0.06, drawdown: -0.4,
        share_chg20: 0.0164, vol_ratio: 1.014, amount: 1.2e8, amp20: 0.042, r20: -0.059,
        theme_hit: 0.7857, theme_n: 56, grid: gridPlan(0.877),
      },
      {
        symbol: '512200.SH', name: '地产ETF华宝', theme: '地产', category: 'sector',
        since: '2026-12-01', age_days: 10, last: 1.13,
        trig_hi: 1.107, trig_lo: 1.096, take_profit: 1.124,
        dist_from_low: 0.02, drawdown: -0.35,
        share_chg20: -0.15, vol_ratio: 0.8, amount: 1.1e8, amp20: 0.031, r20: -0.022,
        theme_hit: null, theme_n: null, grid: gridPlan(1.13),
      },
    ],
    recent: [{
      date: '2026-12-11', symbol: '159306.SZ', name: '汽车零部件ETF平安',
      theme: '汽车零部件', entry: 1.004, exit: 1.02, ret: 0.015, win: true, mae: -0.0215,
    }],
    caveats: ['日内事件级统计，不是年化收益'],
  }
}

// 详情弹窗是 lazy + echarts 重链，测试里换成可观察的替身，只验证「点了谁」。
vi.mock('@/components/StockPreviewDialog', () => ({
  StockPreviewDialog: ({ symbol, name }: { symbol: string | null; name?: string }) =>
    symbol ? <div data-testid="preview" data-symbol={symbol}>{name}</div> : null,
}))

let host: HTMLDivElement
let root: Root

async function mountView(ui: React.ReactNode) {
  await act(async () => { root.render(ui) })
  await act(async () => { await Promise.resolve() })
  await act(async () => { await new Promise(r => setTimeout(r, 0)) })
}

/** 载体截面默认落在「按主题折叠」；观察池相关测试先切到「观察池」密度。 */
async function mountCarriers(over: Partial<Parameters<typeof EtfCarriersView>[0]> = {}) {
  await mountView(
    <EtfCarriersView
      etf={payload()}
      etfLoading={false}
      etfError={null}
      sseBoard={lifecycleFixture()}
      {...over}
    />,
  )
}

async function clickButton(text: string) {
  const btn = Array.from(host.querySelectorAll('button')).find(b => b.textContent === text)
  expect(btn, `按钮「${text}」应存在`).toBeTruthy()
  await act(async () => { (btn as HTMLElement).click() })
  await act(async () => { await new Promise(r => setTimeout(r, 0)) })
}

async function search(value: string) {
  const input = host.querySelector('input') as HTMLInputElement
  expect(input, '载体截面应有搜索框').toBeTruthy()
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!
  await act(async () => {
    setter.call(input, value)
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await act(async () => { await new Promise(r => setTimeout(r, 0)) })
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

it('载体截面 loading → loaded 重渲染不崩（钉住 hooks 顺序：所有 hook 在数据守卫之前）', async () => {
  // 直接打开 /lifecycle#carriers 且缓存为空的路径：首渲染 loading、数据到达后 full render。
  // 若 hook 出现在 early return 之后，第二次渲染 hooks 数量变化 → React 抛错。
  await act(async () => {
    root.render(<EtfCarriersView etf={undefined} etfLoading etfError={null} sseBoard={lifecycleFixture()} />)
  })
  await act(async () => { await new Promise(r => setTimeout(r, 0)) })
  expect(host.textContent).toContain('读取 ETF 载体截面')
  await act(async () => {
    root.render(<EtfCarriersView etf={payload()} etfLoading={false} etfError={null} sseBoard={lifecycleFixture()} />)
  })
  await act(async () => { await new Promise(r => setTimeout(r, 0)) })
  expect(host.textContent).toContain('ETF 载体截面')
  expect(host.textContent).toContain('五态分布')
})

it('止盈证据加载中显示读取态，不冒充「缺快照」', async () => {
  await mountView(<EtfTakeProfitEvidence data={undefined} loading />)
  expect(host.textContent).toContain('读取 ETF 快照')
  expect(host.textContent).not.toContain('止盈证据缺 ETF 快照')
})

it('观察池默认按成交额 ≥5000万 过滤，切「全部」才见全集；stale 显示「区间 + 过期」', async () => {
  await mountCarriers()
  await clickButton('观察池')
  // 融合后分布卡与观察池同屏，过滤断言只看观察池的表格区域（有「超大盘」列头的那张表）
  const poolTable = () =>
    Array.from(host.querySelectorAll('table')).find(t => t.textContent?.includes('超大盘'))!
  expect(poolTable(), '观察池表格应存在').toBeTruthy()
  // VRETF银华 900 万 < 5000 万：默认不可见
  expect(poolTable().textContent).not.toContain('VRETF银华')
  expect(poolTable().querySelectorAll('tbody tr').length).toBe(2)
  expect(poolTable().textContent).toContain('有色金属')
  expect(poolTable().textContent).toContain('2.80亿')
  // stale 契约的显示面：label 用后端改写后的「区间」（不是原态「底部形成」），徽章旁标「过期」
  expect(poolTable().textContent).toContain('过期')
  expect(poolTable().textContent).toContain('区间')
  const all = Array.from(host.querySelectorAll('button')).find(b => b.textContent === '全部' && b.closest('th') === null)
  await act(async () => { (all as HTMLElement).click() })
  expect(poolTable().textContent).toContain('VRETF银华')
  expect(poolTable().querySelectorAll('tbody tr').length).toBe(3)
})

it('超大盘列渲染 60 日超额与截面百分位', async () => {
  await mountCarriers()
  await clickButton('观察池')
  expect(host.textContent).toContain('超大盘')
  // 512400 fixture：rs_pct 0.5 → #50；159786 被流动性过滤，看不到它的 -12%
  expect(host.textContent).toContain('#50')
  expect(host.textContent).not.toContain('#5\n')
})

it('当前不是上行时，止盈结论说「今天不该止盈」（数字来自 payload，不写死）', async () => {
  await mountView(
    <TakeProfitCallout
      sseState="top_forming"
      sseLabel="顶部形成"
      rule={payload().takeprofit.rule}
    />,
  )
  expect(host.textContent).toContain('今天不该止盈')
  expect(host.textContent).toContain('顶部形成')
  expect(host.textContent).toContain('6%')
  expect(host.textContent).not.toContain('今天允许止盈')
})

it('上证处于规则状态时，止盈结论说「今天允许止盈」（bp/t 来自 payload）', async () => {
  await mountView(
    <TakeProfitCallout sseState="uptrend" sseLabel="上行" rule={payload().takeprofit.rule} />,
  )
  expect(host.textContent).toContain('今天允许止盈')
  expect(host.textContent).toContain('+75.5bp/次')
  expect(host.textContent).toContain('t=2.77')
})

it('上证状态跨链数据日不一致时显式告警，而不是让两个数字各说各话', async () => {
  await mountCarriers({ sseBoard: lifecycleFixture('2026-12-10') })
  expect(host.textContent).toContain('指数层与 ETF 层数据日不一致')
  expect(host.textContent).toContain('2026-12-10')
  expect(host.textContent).toContain('2026-12-11')
  // IndexCell 显示 board 链数据日
  expect(host.textContent).toContain('数据日 2026-12-11')
})

it('两链数据日一致时不出现告警', async () => {
  await mountCarriers()
  expect(host.textContent).not.toContain('指数层与 ETF 层数据日不一致')
})

it('点行是选中：右侧卡出位置读数与前十大重仓，且不直接弹窗', async () => {
  await mountCarriers()
  await clickButton('观察池')
  const row = Array.from(host.querySelectorAll('tbody tr')).find(r => r.textContent?.includes('512400'))
  expect(row).toBeTruthy()
  await act(async () => { (row as HTMLElement).click() })
  expect(host.querySelector('[data-testid="preview"]')).toBeNull()
  expect(host.textContent).toContain('前十大重仓')
  expect(host.textContent).toContain('紫金矿业')
  // stale 标的的详情卡带显式过期标记
  expect(host.textContent).toContain('结构过期 · 按区间读')
})

it('观察池默认按成交额降序，点击表头翻转；距低点不进默认排序', async () => {
  await mountCarriers()
  await clickButton('观察池')
  const head = Array.from(host.querySelectorAll('thead button')).find(b => b.textContent?.includes('成交额'))
  expect(head).toBeTruthy()
  const firstSymbol = () => host.querySelector('tbody tr td')?.textContent ?? ''
  expect(firstSymbol()).toBe('512400.SH')     // 默认成交额降序：9 亿最大；不是距低点最近的 560990
  await act(async () => { (head as HTMLElement).click() })
  expect(firstSymbol()).toBe('560990.SH')     // 首次点击翻转成升序，2.8 亿是池内最小
  await act(async () => { (head as HTMLElement).click() })
  expect(firstSymbol()).toBe('512400.SH')     // 再点翻回降序
})

it('重仓股可点，打开的是个股 symbol', async () => {
  await mountCarriers()
  await clickButton('观察池')
  const row = Array.from(host.querySelectorAll('tbody tr')).find(r => r.textContent?.includes('512400'))
  await act(async () => { (row as HTMLElement).click() })
  const stock = Array.from(host.querySelectorAll('button')).find(b => b.textContent?.includes('紫金矿业'))
  expect(stock).toBeTruthy()
  await act(async () => { (stock as HTMLElement).click() })
  expect(host.querySelector('[data-testid="preview"]')?.getAttribute('data-symbol')).toBe('601899.SH')
})

it('折叠视图：一组一壳，默认展开首组，收起后成员消失，组外标的单列', async () => {
  await mountCarriers({ etf: payload({ items: ITEMS_FOLDED, groups: groupsPayload() }) })
  // 默认就在折叠密度
  expect(host.textContent).toContain('ETF 载体截面')

  // 组行：主题 + 只数；同态（覆盖 100%）只写态名不写计数
  const groupRow = Array.from(host.querySelectorAll('tbody tr'))
    .find(r => r.textContent?.includes('沪深300') && r.textContent?.includes('2'))
  expect(groupRow).toBeTruthy()
  expect(groupRow!.textContent).not.toContain('顶部形成 2')

  // 默认展开首组 → 两只成员都在；份额条按组内最大归一
  expect(host.textContent).toContain('510300.SH')
  expect(host.textContent).toContain('510310.SH')

  // 收起：成员消失，但「单只主题」里的 4 只不受影响
  await act(async () => { (groupRow as HTMLElement).click() })
  expect(host.textContent).not.toContain('510310.SH')
  expect(host.textContent).toContain('单只主题')
  expect(host.textContent).toContain('VRETF银华')
})

it('折叠成员行显示费率/规模/份额变化，不再写「费率暂无数据源」', async () => {
  await mountCarriers({ etf: payload({ items: ITEMS_FOLDED, groups: groupsPayload() }) })
  expect(host.textContent).toContain('费率')
  expect(host.textContent).toContain('规模')
  expect(host.textContent).toContain('份额20日')
  expect(host.textContent).toContain('0.15%')
  expect(host.textContent).toContain('0.20%')
  expect(host.textContent).toContain('2400.00亿')
  expect(host.textContent).toContain('+5.0%')
  expect(host.textContent).not.toContain('费率暂无数据源')
})

it('折叠视图搜索命中组时自动展开成员', async () => {
  await mountCarriers({ etf: payload({ items: ITEMS_FOLDED, groups: groupsPayload() }) })
  // 先手动收起首组，证明搜索会重新展开
  const groupRow = Array.from(host.querySelectorAll('tbody tr'))
    .find(r => r.textContent?.includes('沪深300') && r.textContent?.includes('2'))
  await act(async () => { (groupRow as HTMLElement).click() })
  expect(host.textContent).not.toContain('510310.SH')

  await search('沪深300')
  expect(host.textContent).toContain('510300.SH')
  expect(host.textContent).toContain('510310.SH')
})

it('搜索「宽基」或「沪深300宽基」能命中组，不被角标文案漏掉', async () => {
  await mountCarriers({ etf: payload({ items: ITEMS_FOLDED, groups: groupsPayload() }) })
  await search('宽基')
  expect(host.textContent).toContain('沪深300宽基')
  expect(host.textContent).toContain('510310.SH')

  await search('沪深300宽基')
  expect(host.textContent).toContain('510310.SH')
  expect(host.textContent).not.toContain('有色金属ETF南方')
})

it('数据停更：观察池剔除、平铺标停更、今日显示—、覆盖率计数', async () => {
  const items = ITEMS.map(it => it.symbol === '560990.SH'
    ? { ...it, data_stale: true, last_date: '2026-11-23', day_chg: null }
    : it)
  await mountCarriers({ etf: payload({ items }) })
  expect(host.textContent).toContain('数据停更 1')

  await clickButton('观察池')
  const poolTable = () => Array.from(host.querySelectorAll('table')).find(t => t.textContent?.includes('超大盘'))!
  expect(poolTable().textContent).not.toContain('560990.SH')
  expect(poolTable().querySelectorAll('tbody tr').length).toBe(1)

  await clickButton('全部标的')
  const row = Array.from(host.querySelectorAll('tbody tr')).find(r => r.textContent?.includes('560990.SH'))!
  expect(row.textContent).toContain('停更')
  expect(row.textContent).toContain('—')
})

it('低波动剔除数来自 coverage.low_vol，不写死', async () => {
  const p = payload()
  p.coverage = { ...p.coverage, low_vol: 287 }
  await mountCarriers({ etf: p })
  expect(host.textContent).toContain('低波动 287')
  expect(host.textContent).toContain('已剔除')
})

it('折叠视图缺 groups 时降级为提示，不隐藏五态分布', async () => {
  await mountCarriers()
  expect(host.textContent).toContain('五态分布')
  expect(host.textContent).toContain('还没有主题分组')
})

it('全部标的平铺：按成交额降序，距低点不进默认排序', async () => {
  await mountCarriers({ etf: payload({ items: ITEMS_FOLDED, groups: groupsPayload() }) })
  await clickButton('全部标的')

  const first = host.querySelector('tbody tr td')?.textContent ?? ''
  expect(first).toBe('512400.SH')   // 9 亿最大；不是距低点最近的 159786
})

it('五态卡显示「只 + 主题」并可点击筛选，不再按距低点挑 Top3 名字', async () => {
  await mountCarriers()
  const card = host.querySelector('[data-state="bottom_forming"]') as HTMLElement
  expect(card, '底部形成卡应存在').toBeTruthy()
  expect(card.textContent).toContain('3 主题')
  expect(card.textContent).toContain('3 只')
  // 距低点最近的 VRETF银华/科技先锋不再被当作「代表」展示；卡片里没有名字
  expect(card.textContent).not.toContain('VRETF银华')
  expect(card.textContent).not.toContain('科技先锋ETF中金')

  await act(async () => { card.click() })
  const poolTable = Array.from(host.querySelectorAll('table')).find(t => t.textContent?.includes('超大盘'))!
  expect(poolTable.textContent).toContain('有色金属')
  expect(poolTable.textContent).not.toContain('VRETF银华')
  // 默认选中池内成交额最大的 512400，右侧卡直接出持仓
  expect(host.textContent).toContain('前十大重仓')
  expect(host.textContent).toContain('紫金矿业')
})

it('观察池默认选中成交额最大的一行，而不是空右卡', async () => {
  await mountCarriers()
  await clickButton('观察池')
  expect(host.textContent).toContain('前十大重仓')
  expect(host.textContent).toContain('紫金矿业')
})

it('搜索按主题/名称/代码过滤折叠与观察池', async () => {
  await mountCarriers({ etf: payload({ items: ITEMS_FOLDED, groups: groupsPayload() }) })
  // 折叠：有色金属是单只主题，沪深300 组应被过滤掉
  await search('有色')
  expect(host.textContent).toContain('有色金属ETF南方')
  expect(host.textContent).not.toContain('510300.SH')

  // 观察池：同一搜索词只留 512400；再按代码搜 560990
  await clickButton('观察池')
  let poolTable = Array.from(host.querySelectorAll('table')).find(t => t.textContent?.includes('超大盘'))!
  expect(poolTable.textContent).toContain('512400.SH')
  expect(poolTable.textContent).not.toContain('560990.SH')

  // 当前是「底部形成」筛选；搜沪深300 时自动切到「全部」，否则两只 top_forming 会被筛成 0 行
  await search('沪深300')
  poolTable = Array.from(host.querySelectorAll('table')).find(t => t.textContent?.includes('超大盘'))!
  expect(poolTable.textContent).toContain('510300.SH')
  expect(poolTable.textContent).toContain('510310.SH')

  await search('560990')
  poolTable = Array.from(host.querySelectorAll('table')).find(t => t.textContent?.includes('超大盘'))!
  expect(poolTable.textContent).toContain('科技先锋ETF中金')
  expect(poolTable.textContent).not.toContain('512400.SH')
})

it('分组与快照不同日时折叠视图隐藏分组并提示，而不是 329/746 混屏', async () => {
  await mountCarriers({
    etf: payload({
      items: ITEMS_FOLDED,
      groups: { ...groupsPayload(), as_of: '2026-12-10' },
    }),
  })
  expect(host.textContent).toContain('主题分组不可用')
  expect(host.textContent).toContain('分组数据日 2026-12-10')
  expect(host.textContent).not.toContain('510300.SH')
  expect(host.textContent).not.toContain('138 组')
})

it('止盈证据：唯一可执行的一条与 bp 表都在，数字来自 payload', async () => {
  await mountView(<EtfTakeProfitEvidence data={payload()} />)
  expect(host.textContent).toContain('执行证据')
  expect(host.textContent).toContain('唯一可执行的一条：上行 + 6%')
  expect(host.textContent).toContain('+75.5')
  expect(host.textContent).toContain('条件期望，不是收益承诺')
})

it('止盈证据缺快照时降级为提示', async () => {
  await mountView(<EtfTakeProfitEvidence data={undefined} />)
  expect(host.textContent).toContain('止盈证据缺 ETF 快照')
})

it('日内网格：默认列出全部合格候选（不过滤份额），四档与实测命中率可见', async () => {
  await mountView(<GridDipView data={gridPayload()} loading={false} />)

  // 统计：n=1270、命中 45.9%、单次期望 +0.57%
  expect(host.textContent).toContain('1270')
  expect(host.textContent).toContain('45.9%')
  expect(host.textContent).toContain('+0.57%')
  // 四档列展示首档→末档（0.877 × 0.98 → 0.877 × 0.92）
  expect(host.textContent).toContain('0.859')
  expect(host.textContent).toContain('0.807')
  // 振幅与 20 日收益两列：门槛在表里看得见
  expect(host.textContent).toContain('4.2%')
  expect(host.textContent).toContain('-5.9%')
  // 四档与止损列：选中标的（默认第一只）的明细里能看到首笔价与软网格说明
  expect(host.textContent).toContain('T1')
  expect(host.textContent).toContain('四档等额、不加倍')
  expect(host.textContent).toContain('最多加仓')
  expect(host.textContent).toContain('3')
  // 默认不过滤份额：芯片与地产（-15%）都在；样本不足照常显示
  expect(host.textContent).toContain('芯片ETF华夏')
  expect(host.textContent).toContain('地产ETF华宝')
  expect(host.textContent).toContain('样本不足')

  // 只有显式打开「只看份额为正」才筛掉净赎回
  await clickButton('只看份额为正')
  expect(host.textContent).toContain('芯片ETF华夏')
  expect(host.textContent).not.toContain('地产ETF华宝')
  await clickButton('全部')
  expect(host.textContent).toContain('地产ETF华宝')
})

it('网格表头与单元格按语义对齐：振幅/20日/份额20日各归其列', async () => {
  await mountView(<GridDipView data={gridPayload()} loading={false} />)
  const table = Array.from(host.querySelectorAll('table'))
    .find(t => t.textContent?.includes('份额20日'))!
  expect(table).toBeTruthy()
  const headers = Array.from(table.querySelectorAll('thead th')).map(th => th.textContent?.trim())
  expect(headers).toEqual([
    '名称', '主题', '现价', '四档', '止损', '振幅', '20日', '份额20日', '距低点', '主题命中',
  ])
  const rows = Array.from(table.querySelectorAll('tbody tr'))
  const cells = Array.from(rows[0].querySelectorAll('td'))
  expect(cells[0].textContent).toContain('芯片ETF华夏')
  expect(cells[5].textContent?.trim()).toBe('4.2%')    // 振幅 = amp20*100
  expect(cells[6].textContent?.trim()).toBe('-5.9%')   // 20日 = r20
  expect(cells[7].textContent?.trim()).toBe('+1.6%')   // 份额20日 = share_chg20
  expect(cells[7].className).toContain('text-accent')  // accent 跟着份额列走
  const negCells = Array.from(rows[1].querySelectorAll('td'))
  expect(negCells[5].textContent?.trim()).toBe('3.1%')
  expect(negCells[6].textContent?.trim()).toBe('-2.2%')
  expect(negCells[7].textContent?.trim()).toBe('-15.0%')
  expect(negCells[7].className).toContain('text-secondary')
})

it('网格候选份额缺失时默认保留并显示「—/份额数据缺失」', async () => {
  const g = gridPayload()
  g.watch[1].share_chg20 = null
  await mountView(<GridDipView data={g} loading={false} />)
  const row = Array.from(host.querySelectorAll('tbody tr'))
    .find(r => r.textContent?.includes('地产ETF华宝'))
  expect(row).toBeTruthy()
  const shareCell = row!.querySelectorAll('td')[7]
  expect(shareCell.textContent?.trim()).toBe('—')
  expect(shareCell.querySelector('[title="份额数据缺失"]')).toBeTruthy()
  expect(host.textContent).toContain('全部合格')

  await clickButton('只看份额为正')
  expect(host.textContent).not.toContain('地产ETF华宝')
})

it('筛选纯函数：默认保留全部候选，开启只看份额为正才过滤负值/缺失', () => {
  const watch = gridPayload().watch
  watch[1].share_chg20 = null
  expect(selectGridWatch(watch, false)).toHaveLength(2)
  expect(selectGridWatch(watch, true).map(w => w.symbol)).toEqual(['159995.SZ'])
})

it('规则手册：一分钟版、四道门槛、最坏损失与失效判据都在', async () => {
  await mountView(<GridRulesView data={gridPayload()} loading={false} />)

  expect(host.textContent).toContain('一分钟版')
  expect(host.textContent).toContain('选标的：四道门槛')
  expect(host.textContent).toContain('bottom_forming')
  expect(host.textContent).toContain('建仓：四档等额')
  expect(host.textContent).toContain('时段门')
  expect(host.textContent).toContain('单标的最坏损失：净值 −1.6%')
  expect(host.textContent).toContain('失效判据')
  // 读数来自 payload，不是写死的
  expect(host.textContent).toContain('1270')
})

it('网格加分项：日内池标的带标记，且不改变入池条件', async () => {
  // 地产份额为负，但它在日内池里 → 只该被提前，不该被放宽准入；默认视图不过滤份额
  const g = gridPayload()
  g.watch[1].intraday = { industry: '地产', verdict: '核心', boost: true }
  await mountView(<GridDipView data={g} loading={false} />)

  // 排序由产出脚本负责（payload 的 watch 顺序），页面不重排——这里只钉「标记 + 计数」
  expect(host.textContent).toContain('日内池加分 1')
  const boosted = Array.from(host.querySelectorAll('tbody tr'))
    .find(r => r.textContent?.includes('地产ETF华宝'))
  expect(boosted?.textContent).toContain('日内')
  // 准入没变：默认两只都还在；可选筛选只影响显示
  expect(host.textContent).toContain('芯片ETF华夏')
  await clickButton('只看份额为正')
  expect(host.textContent).not.toContain('地产ETF华宝')
  await clickButton('全部')
  expect(host.textContent).toContain('地产ETF华宝')
})
