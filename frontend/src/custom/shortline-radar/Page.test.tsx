// @vitest-environment jsdom
/**
 * 短线雷达（第十二版）—— 战场页的语义契约。
 *
 * 这一版把五个属性标签视图换成了「题材战场」，所以测试不再看标签隔离，
 * 改盯另外七件容易改坏的事：
 *   1. 首屏必须先用第一名战场回答「钱在哪」，而不是先给一堆控件；
 *   2. 五个旧视图（全市场/蓝筹/白马/龙头/妖股）与观察池必须真的消失，
 *      不是被 CSS 藏起来；
 *   3. 战场行的四个排序键都必须是可见列（排一个看不见的值无法核对）；
 *   4. 角色（龙头/先锋/中军/后排）互斥且默认展开第一名；
 *   5. 龙虎榜日期与行情日不同时必须显式提示「滞后」，不能读成今天的钱；
 *   6. 空数据/无战场要给出结论句，不是空白；
 *   7. 角色旁边必须有「不是买点」的边界，唯一可执行动作仍在买点条里。
 *
 * 样式回归由截图负责，语义回归由这里负责。
 */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import {
  api, type DecisionLuCandidates, type FieldBattlefield, type FieldStock, type ShortlineFieldData,
} from '@/lib/api'

const { ShortlineRadar } = await import('./Page')

function stock(p: Partial<FieldStock> & Pick<FieldStock, 'symbol' | 'name'>): FieldStock {
  return {
    boards: 1, change_pct: 0.1, amount: 5e8, turnover_rate: 8, mcap: 6e9,
    first_seal: '09:31', opens: 0, first_lu_date: '2026-12-03',
    hm_net: null, hm_buy: null, hm_seats: [], reason: null,
    ...p,
  }
}

const network: FieldBattlefield = {
  key: '网络安全', name: '网络安全', symbols: ['000158.SZ', '603232.SH', '000988.SZ', '300366.SZ'],
  n_limit_up: 4, n_fresh: 4, n_concept: 194, max_boards: 6, ge2: 2, amount: 171.1e8,
  first_seal_median: '13:01', theme_age: 10, age_capped: false, hm_net: -5.65e7, hm_buy: 2.1e8, hm_stocks: 2, hm_seats: ['玉兰路', 'T王'],
  reasons: ['算力租赁+华为昇腾+软件+网络安全'],
  aliases: [{ name: '数据安全', overlap: 3 }, { name: '智慧政务', overlap: 2 }],
  leader: stock({
    symbol: '000158.SZ', name: '常山北明', boards: 6, first_seal: '09:34',
    amount: 64.4e8, hm_net: -4.78e7, hm_seats: ['玉兰路', 'T王'], reason: '华为昇腾+算力+词元工厂',
  }),
  vanguard: stock({ symbol: '603232.SH', name: '格尔软件', boards: 2, first_seal: '09:31', amount: 4.9e8 }),
  mid: {
    symbol: '000988.SZ', name: '华胜天成', mcap: 2.7e10, amount: 106.8e8,
    change_pct: -0.045, is_leader: false, boards: 0,
  },
  rear: [stock({ symbol: '300366.SZ', name: '创意信息', boards: 1, first_seal: '10:48' })],
  rear_more: 0,
}

const army: FieldBattlefield = {
  key: '军民融合', name: '军民融合', symbols: ['002037.SZ', '600378.SH', '002226.SZ'],
  n_limit_up: 3, n_fresh: 2, n_concept: 244, max_boards: 3, ge2: 1, amount: 300e8,
  first_seal_median: '09:48', theme_age: 1, age_capped: false, hm_net: null, hm_buy: null, hm_stocks: 0, hm_seats: [],
  reasons: [],
  aliases: [],
  leader: stock({ symbol: '002037.SZ', name: '建设工业', boards: 3, first_seal: '09:38' }),
  vanguard: stock({ symbol: '600378.SH', name: '昊华科技', boards: 1, first_seal: '09:31' }),
  mid: null,
  rear: [stock({ symbol: '002226.SZ', name: '江南化工', boards: 1, first_seal: '09:31' })],
  rear_more: 0,
}

const fixture: ShortlineFieldData = {
  as_of: '2026-12-03',
  prev_as_of: '2026-12-02',
  state: 'ok',
  summary: {
    limit_up: 91, eligible: 87, broken: 38, seal_rate: 70.5, max_boards: 6, ge2: 14,
    battlefields: 2, assigned: 7, unassigned: 80, first_seal_median: '10:02',
    hm_net: 5.57e7, hm_stocks: 50, hm_seats: 19,
  },
  battlefields: [network, army],
  unassigned: [
    { symbol: '000525.SZ', name: '红太阳', boards: 3, change_pct: 0.1, amount: 8.4e8 },
    { symbol: '002388.SZ', name: '新亚制程', boards: 2, change_pct: 0.0996, amount: 7.3e8 },
  ],
  seats: [
    { name: '玉兰路', net: 1.89e8, n: 4, rows: [{ symbol: '000158.SZ', name: '常山北明', net: 1.2e8 }] },
    { name: '成都系', net: -0.42e8, n: 2, rows: [{ symbol: '002037.SZ', name: '建设工业', net: -0.2e8 }] },
  ],
  lhb: { trade_date: '2026-12-02', reason_stocks: 31, hot_money_stocks: 50 },
  caliber: {
    window_days: 12, concept_min_members: 4, concept_max_members: 300, min_limit_up: 2,
    top_battlefields: 8, mid_min_amount: 3e7, max_rear: 6,
    role_rules: {
      leader: '板数最高，同板取成交额最大',
      vanguard: '剩余里首封时间最早，同时刻取成交额大的',
      mid: '题材成员中今日成交额最大且 ≥ 3000 万',
      rear: '其余按（板数, 成交额）降序，最多 6 只',
    },
    broad_concepts: ['融资融券', '深股通', '预盈预增'],
  },
}

const luFixture: DecisionLuCandidates = {
  as_of: '2026-12-02',
  entry_date: '2026-12-03',
  strategy_id: 'lu-rebound',
  status: 'ready',
  drop_threshold: -5,
  top_n: 20,
  n_rows: 4,
  truncated: 0,
  rows: [
    { symbol: '000530.SZ', name: '冰山冷热', rank: 1, limit_price: 7.1, limit_up_price: 7.11,
      prev_close_raw: 6.45, drop_pct: -6.2, lu_date: '2026-12-01', limit_pct: 0.1, day_amount_yi: 4.8 },
  ] as DecisionLuCandidates['rows'],
  caliber: {},
  warnings: [],
}

let host: HTMLDivElement
let root: Root
let client: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.spyOn(api, 'shortlineField').mockResolvedValue(fixture)
  vi.spyOn(api, 'decisionLuCandidates').mockResolvedValue(luFixture)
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

async function render(path = '/shortline-radar') {
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[path]}>
          <ShortlineRadar />
        </MemoryRouter>
      </QueryClientProvider>,
    )
  })
  await act(async () => { await new Promise(r => setTimeout(r, 20)) })
  await act(async () => { await new Promise(r => setTimeout(r, 40)) })
  return host
}

async function click(el: HTMLElement | null) {
  if (!el) throw new Error('目标节点不存在')
  await act(async () => {
    el.click()
    await new Promise(r => setTimeout(r, 0))
  })
}

const battlefieldButtons = (el: HTMLElement) =>
  Array.from(el.querySelectorAll<HTMLButtonElement>('button[aria-expanded]'))

it('首屏先回答「钱在哪」：第一名战场 + 四个读数 + 龙虎榜日期滞后提示', async () => {
  const el = await render()
  expect(el.textContent).toContain('今天钱在「网络安全」')
  expect(el.textContent).toContain('4 只涨停 · 最高 6 板')
  expect(el.textContent).toContain('龙头')
  expect(el.textContent).toContain('常山北明')
  expect(el.textContent).toContain('涨停 / 可炒')
  expect(el.textContent).toContain('91 / 87')
  expect(el.textContent).toContain('首封中位')
  // 龙虎榜是 12-02、行情是 12-03：必须提示滞后，否则会被读成「今天的钱」
  expect(el.textContent).toContain('龙虎榜 2026-12-02')
  expect(el.textContent).toContain('滞后于行情日')
  // 「游资最多的战场」按毛买排，不按净额（净额会被买卖对冲）
  expect(el.textContent).toContain('游资买入最集中')
})

it('五个旧视图与观察池真的消失', async () => {
  const el = await render()
  expect(el.querySelectorAll('[role="tab"]')).toHaveLength(0)
  expect(el.querySelector('#radar-tab-all')).toBeNull()
  for (const word of ['今日观察池', '跨年妖温度计', '蓝筹', '白马', '妖股', '全市场结构']) {
    expect(el.textContent).not.toContain(word)
  }
  // 「龙头」在新版是战场内角色，不是可切换的属性视图
  expect(el.textContent).toContain('龙头')
})

it('战场行的四个排序键都是可见列', async () => {
  const el = await render()
  const header = el.querySelector('.rounded-card')
  expect(header?.textContent).toContain('最高板')
  expect(header?.textContent).toContain('首封中位')
  expect(header?.textContent).toContain('成交额')
  expect(header?.textContent).toContain('游资净买')
})

it('默认展开第一名战场，三个角色与后排都在', async () => {
  const el = await render()
  const rows = battlefieldButtons(el)
  expect(rows[0].getAttribute('aria-expanded')).toBe('true')
  expect(rows[1].getAttribute('aria-expanded')).toBe('false')
  expect(el.textContent).toContain('板数最高')
  expect(el.textContent).toContain('首封最早')
  expect(el.textContent).toContain('成交额最大')
  // 常山北明既是龙头也是当晚最强的板：首封 09:34 / 未开板
  expect(el.textContent).toContain('09:34 封')
  expect(el.textContent).toContain('后排 1 只')
  expect(el.textContent).toContain('第 10 天')
})

it('点第二行才展开它的梯队；中军缺失时显示 —', async () => {
  const el = await render()
  const rows = battlefieldButtons(el)
  await click(rows[1])
  expect(rows[1].getAttribute('aria-expanded')).toBe('true')
  expect(el.textContent).toContain('建设工业')
  expect(el.textContent).toContain('昊华科技')
  // 军民融合没有成交额过门槛的成员：中军一格必须是 —，不能编一个
  expect(el.textContent).toContain('—')
})

it('切排序键会改变顺序，且顺序来自可见列', async () => {
  const el = await render()
  let rows = battlefieldButtons(el)
  expect(rows[0].textContent).toContain('网络安全')

  const amountBtn = Array.from(el.querySelectorAll('button')).find(b => b.textContent === '成交额')
  await click(amountBtn ?? null)
  rows = battlefieldButtons(el)
  expect(rows[0].textContent).toContain('军民融合')
  expect(rows[0].getAttribute('aria-expanded')).toBe('true')
})

it('「新增」只在覆盖数小于涨停数时出现（贪心切分的边际信息）', async () => {
  const el = await render()
  const rows = battlefieldButtons(el)
  expect(rows[0].textContent).not.toContain('新增')
  expect(rows[1].textContent).toContain('新增 2')
})

it('未归属可展开：散兵有出口，不是被丢掉', async () => {
  const el = await render()
  expect(el.textContent).toContain('未归属 80 只')
  expect(el.textContent).toContain('最高 3 板 红太阳')
  const toggle = Array.from(el.querySelectorAll('button')).find(b => b.textContent?.includes('未归属 80 只'))
  await click(toggle ?? null)
  expect(el.textContent).toContain('新亚制程')
})

it('游资席位按净买着色，并绑定龙虎榜日期', async () => {
  const el = await render()
  expect(el.textContent).toContain('游资席位')
  expect(el.textContent).toContain('玉兰路')
  const net = Array.from(el.querySelectorAll('span')).find(s => s.textContent === '+1.89亿')
  expect(net?.className).toContain('text-bull')
  const sell = Array.from(el.querySelectorAll('span')).find(s => s.textContent === '−4200万')
  expect(sell?.className).toContain('text-bear')
})

it('买点条只保留唯一可执行动作，并写明代价', async () => {
  const el = await render()
  const strip = el.querySelector('[data-testid="lu-buy-point"]')
  expect(strip).not.toBeNull()
  expect(strip!.textContent).toContain('4 只')
  expect(strip!.textContent).toContain('2026-12-03')
  expect(strip!.textContent).toContain('p10 −6.80%')
  expect(strip!.textContent).toContain('唯一有正期望的动作')
  expect(strip!.textContent).toContain('战场与角色是地图，不是买点')
})

it('口径面板从接口读规则，不写死第二份', async () => {
  const el = await render()
  expect(el.textContent).toContain('战场怎么切')
  expect(el.textContent).toContain('板数最高，同板取成交额最大')
  expect(el.textContent).toContain('成员数 4–300 只')
  expect(el.textContent).toContain('−1.85%')
})

it('空战场给出结论句，而不是空白表格', async () => {
  vi.spyOn(api, 'shortlineField').mockResolvedValue({
    ...fixture,
    battlefields: [],
    summary: { ...fixture.summary, battlefields: 0, assigned: 0, unassigned: 87 },
  })
  const el = await render()
  expect(el.textContent).toContain('今天没有成形的战场')
  expect(el.textContent).toContain('全是散兵')
})

it('历史日期带 ?as_of= 时标记「历史回看」', async () => {
  const el = await render('/shortline-radar?as_of=2026-11-20')
  expect(el.textContent).toContain('历史回看')
  expect(el.textContent).toContain('回到最新')
})
