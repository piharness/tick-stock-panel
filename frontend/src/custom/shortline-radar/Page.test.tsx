// @vitest-environment jsdom
/**
 * 短线雷达（第十三版）—— 题材只由涨停原因定义。
 *
 * 这一版最容易被改坏的不是样式，是「口径」：
 *   1. 战场计数必须只数有原因的票，且 Σ 战场 + 孤证 + 无原因 = 可炒涨停；
 *   2. 「疑似扩散」必须显式写明「仅概念、未证实」，且不参与任何加总；
 *   3. 没有原因就显示没有原因，不许悄悄按概念归队；
 *   4. 「为什么不传播」的三个失败数字必须在口径里，否则下一版又会想试；
 *   5. 五个旧属性视图（全市场/蓝筹/白马/龙头/妖股）必须真的消失。
 *
 * 这些断言都不看图，只看 DOM。样式回归由截图负责。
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

function stock(p: Partial<FieldStock> & Pick<FieldStock, 'symbol' | 'name' | 'role'>): FieldStock {
  return {
    boards: 1, change_pct: 0.1, amount: 5e8, turnover_rate: 8, mcap: 6e9,
    first_seal: '09:31', opens: 0, first_lu_date: '2026-12-03',
    hm_net: null, hm_buy: null, hm_seats: [], reason: null, limit_type: null,
    seal_amount: null, token: null,
    ...p,
  }
}

const huawei: FieldBattlefield = {
  key: '华为昇腾', name: '华为昇腾', tokens: ['华为昇腾', '算力租赁'],
  n_limit_up: 3, n_linked: 17, max_boards: 6, ge2: 1, amount: 114.5e8,
  first_seal_median: '09:48', theme_age: 10, age_capped: false,
  history: {
    key: '算力', formed_days: 119, segments: 11, max_run: 104,
    tier: 'evergreen', tier_label: '常青', next_day: 0.451, window_days: 253,
  },
  hm_net: -5.65e7, hm_buy: 2.1e8, hm_stocks: 2, hm_seats: ['玉兰路', 'T王'],
  reasons: ['华为昇腾+算力+词元工厂', '算力租赁+华为昇腾+软件'],
  related: [{ name: '网络安全', n: 2 }],
  aliases: [{ name: '华为昇腾', overlap: 3 }, { name: '云计算', overlap: 2 }],
  leader: stock({
    symbol: '000158.SZ', name: '常山北明', role: 'leader', boards: 6, first_seal: '09:34',
    amount: 64.4e8, hm_net: -4.78e7, token: '华为昇腾',
    reason: '华为昇腾+算力+词元工厂',
  }),
  vanguard: stock({
    symbol: '002335.SZ', name: '嘉环科技', role: 'vanguard', boards: 2, first_seal: '09:31',
    token: '算力租赁', reason: '算力租赁+华为昇腾+算力调度',
  }),
  mid: {
    symbol: '000988.SZ', name: '华胜天成', mcap: 2.7e10, amount: 106.8e8,
    change_pct: -0.045, is_leader: false, boards: 0, via: 'concept',
  },
  rear: [],
  members: [
    stock({
      symbol: '000158.SZ', name: '常山北明', role: 'leader', boards: 6, first_seal: '09:34',
      amount: 64.4e8, hm_net: -4.78e7, token: '华为昇腾',
      reason: '华为昇腾+算力+词元工厂',
    }),
    stock({
      symbol: '002335.SZ', name: '嘉环科技', role: 'vanguard', boards: 2, first_seal: '09:31',
      token: '算力租赁', reason: '算力租赁+华为昇腾+算力调度',
    }),
    stock({
      symbol: '000034.SZ', name: '神州数码', role: 'rear', boards: 1, first_seal: '10:22',
      token: '华为昇腾', reason: '华为昇腾+信创',
    }),
  ],
}

const robot: FieldBattlefield = {
  key: '机器人', name: '机器人', tokens: ['人形机器人'],
  n_limit_up: 2, n_linked: 0, max_boards: 1, ge2: 0, amount: 300e8,
  first_seal_median: '09:48', theme_age: 3, age_capped: false,
  history: {
    key: '机器人', formed_days: 1, segments: 1, max_run: 1,
    tier: 'event', tier_label: '事件', next_day: 0.145, window_days: 253,
  },
  hm_net: null, hm_buy: null, hm_stocks: 0, hm_seats: [],
  reasons: [], related: [], aliases: [],
  leader: stock({
    symbol: '002037.SZ', name: '建设工业', role: 'leader', boards: 1, first_seal: '09:38',
    token: '人形机器人', reason: '人形机器人+兵装重组',
  }),
  vanguard: stock({
    symbol: '600378.SH', name: '昊华科技', role: 'vanguard', boards: 1, first_seal: '09:31',
    token: '人形机器人', reason: '人形机器人+材料',
  }),
  mid: null,
  rear: [],
  members: [
    stock({
      symbol: '002037.SZ', name: '建设工业', role: 'leader', boards: 1, first_seal: '09:38',
      token: '人形机器人', reason: '人形机器人+兵装重组',
    }),
    stock({
      symbol: '600378.SH', name: '昊华科技', role: 'vanguard', boards: 1, first_seal: '09:31',
      token: '人形机器人', reason: '人形机器人+材料',
    }),
  ],
}

const fixture: ShortlineFieldData = {
  as_of: '2026-12-03',
  prev_as_of: '2026-12-02',
  state: 'ok',
  summary: {
    limit_up: 91, eligible: 87, reason_stocks: 31,
    theme_stocks: 5, singleton_stocks: 26, unlabeled: 56,
    assigned: 5, unassigned: 82, battlefields: 2, broken: 38, seal_rate: 70.5,
    max_boards: 6, ge2: 14, first_seal_median: '10:02',
    hm_net: 5.57e7, hm_buy: 9.64e8, hm_stocks: 50, hm_seats: 19,
  },
  battlefields: [huawei, robot],
  singletons: [
    { symbol: '000536.SZ', name: '华映科技', boards: 1, change_pct: 0.1, amount: 3e8, token: '显示面板', reason: '显示面板+国企改革' },
  ],
  unlabeled: [
    { symbol: '000525.SZ', name: '红太阳', boards: 3, change_pct: 0.1, amount: 8.4e8, concepts: ['NMN概念', '合成生物', '农村电商'], reason: null },
    { symbol: '002388.SZ', name: '新亚制程', boards: 2, change_pct: 0.0996, amount: 7.3e8, concepts: ['电子特气', 'PCB概念'], reason: null },
  ],
  seats: [
    { name: '玉兰路', net: 1.89e8, n: 4, rows: [{ symbol: '000158.SZ', name: '常山北明', net: 1.2e8 }] },
    { name: '成都系', net: -0.42e8, n: 2, rows: [{ symbol: '002037.SZ', name: '建设工业', net: -0.2e8 }] },
  ],
  lhb: { trade_date: '2026-12-02', reason_stocks: 31, hot_money_stocks: 50 },
  caliber: {
    window_days: 12, reason_corpus_days: 120, min_theme_members: 2,
    mid_min_amount: 3e7, concept_min_members: 4, concept_max_members: 300,
    theme_roots: ['算力', '光伏', '机器人', 'PCB'],
    synonyms: { 'AI漫剧': 'AI短剧', '抗量子芯片': '抗量子密码' },
    stop_token_count: 96,
    theme_history: {
      window_days: 253, segment_gap: 3, min_members: 2, tiers: { evergreen: 10, mid: 4 },
      next_day_survival: { evergreen: 0.451, mid: 0.176, event: 0.145, all: 0.265 },
      note: 'walk-forward 样本外：前半窗口定类、后半验证；是全类均值，不是个体概率',
    },
    role_rules: {
      leader: '板数最高，同板取成交额最大',
      vanguard: '剩余里首封时间最早，同时刻取成交额大的',
      mid: '题材成员（含疑似扩散）中今日成交额最大且 ≥ 3000 万；通常不涨停',
      rear: '其余按（板数, 成交额）降序，全部列出',
    },
    propagation_holdout: {
      concept_jaccard: 0.118,
      strict_shared_concept: 0.056,
      concept_nb_top3: 0.031,
      note: '同花顺概念与涨停原因几乎正交；没有原因 = 没有题材，不猜。',
    },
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
  certificate: {
    schema_revision: 1,
    strategy_id: 'lu_t1_crash_rebound',
    as_of: '2026-12-02',
    data: {
      status: 'READY', ok: true, has_rows: true, as_of: '2026-12-02',
      expected_as_of: '2026-12-02', lag_sessions: 0, n_rows: 4,
      source_status: 'ready', stale: false, reason: null,
    },
    evidence: {
      status: 'INSUFFICIENT', ok: false, basis: 'median',
      verdict: 'INSUFFICIENT', significance: 'UNKNOWN', n: 0, days: 0,
      n_eff: null, skill: null, skill_lcb: null, reason: '已结算样本 0 < 8',
    },
    execution: {
      status: 'UNVERIFIED', ok: false, fill_mode: 'open_only',
      horizon_sessions: 0, requires_base_inventory: true, cost_basis: 'GROSS',
      net_included: false, capacity_verified: false, checks: [],
      reason: '执行未验证：成本/容量/库存前提未接入读路径',
    },
    actionable: false,
    blocked_by: ['EVIDENCE_INSUFFICIENT', 'EXECUTION_UNVERIFIED'],
    reason: '证据样本不足；执行未验证（成本/容量/库存前提尚未接入）。纸面账本仍会继续记录以积累样本，这不是可下单建议。',
  },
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

const rows = (el: HTMLElement) => Array.from(el.querySelectorAll<HTMLButtonElement>('button[aria-expanded]'))

it('首屏先回答「钱在哪条题材」：只数有原因的票，并写明覆盖率', async () => {
  const el = await render()
  expect(el.textContent).toContain('今天钱在「华为昇腾」')
  expect(el.textContent).toContain('3 只有涨停原因 · 最高 6 板')
  // 闭口三块与总分母都必须在首屏：31 只可炒、5 归入战场、26 孤证、56 无原因
  const closure = el.querySelector('[title*="可炒涨停 87 ="]')
  expect(closure?.getAttribute('title')).toContain('战场 5')
  expect(closure?.getAttribute('title')).toContain('孤证 26')
  expect(closure?.getAttribute('title')).toContain('无原因 56')
  expect(el.textContent).toContain('没有原因就不归属')
  expect(el.textContent).toContain('常山北明')
  expect(el.textContent).toContain('华胜天成')
  // 中军来自概念（不涨停），必须标注「仅概念」
  expect(el.textContent).toContain('（仅概念）')
})

it('五个旧属性视图与观察池真的消失', async () => {
  const el = await render()
  expect(el.querySelectorAll('[role="tab"]')).toHaveLength(0)
  for (const word of ['今日观察池', '蓝筹', '白马', '妖股', '全市场结构']) {
    expect(el.textContent).not.toContain(word)
  }
})

it('排序键都是卡里能看见的读数', async () => {
  const el = await render()
  // 四个排序键：原因只数 / 最高板 / 成交额 / 游资买入
  const sort = el.querySelector('[role="group"]')
  for (const label of ['原因只数', '最高板', '成交额', '游资买入']) {
    expect(sort?.textContent).toContain(label)
  }
  // 排序键对应的值必须在卡上：最高板是带标签的 chip，其余三项在卡脚
  const card = el.querySelector('[data-testid="battlefield-华为昇腾"]')
  expect(card?.textContent).toContain('3 只有原因')
  expect(card?.textContent).toContain('最高 6 板')
  expect(card?.textContent).toContain('首封中位')
  expect(card?.textContent).toContain('成交额')
  expect(card?.textContent).toContain('游资买入')
})

it('卡上的两个形状只读已有字段：板高分布与首封时间带', async () => {
  const el = await render()
  // 华为昇腾成员板数 6 / 2 / 1 → 1板 1 只、2板 1 只、4+ 1 只
  const ladder = el.querySelector('[data-testid="ladder-华为昇腾"]')
  const cells = Array.from(ladder?.children ?? []) as HTMLElement[]
  expect(cells.map(c => c.getAttribute('title'))).toEqual(['1板 1 只', '2板 1 只', '3板 0 只', '4+ 1 只'])
  // 首封带：每个有 first_seal 的成员一个点，缺时间的不画点（机器人 2 只都有）
  expect(el.querySelectorAll('[data-testid="seal-band-华为昇腾"] [data-seal-dot]')).toHaveLength(3)
  expect(el.querySelectorAll('[data-testid="seal-band-机器人"] [data-seal-dot]')).toHaveLength(2)
})

it('默认展开第一名：三名角色 + 全部有原因的成员 + 原始原因', async () => {
  const el = await render()
  expect(rows(el)[0].getAttribute('aria-expanded')).toBe('true')
  expect(rows(el)[1].getAttribute('aria-expanded')).toBe('false')
  expect(el.textContent).toContain('板数最高')
  expect(el.textContent).toContain('首封最早')
  expect(el.textContent).toContain('战场名单（全部有涨停原因）')
  expect(el.textContent).toContain('神州数码')
  expect(el.textContent).toContain('华为昇腾+算力+词元工厂')
  expect(el.textContent).toContain('09:34 封')
})

it('战场行给「历史成型天数/段数」，不是「第几天」', async () => {
  const el = await render()
  // 算力：常青 119 天 / 11 段。这一栏是研究结论的落地：
  // 「第几天」无样本外分辨力，「历史成型次数」有（45.1% vs 14.5%）。
  expect(rows(el)[0].textContent).toContain('常青 119天/11段')
  expect(rows(el)[1].textContent).toContain('事件 1天/1段')
  // 展开后有完整口径：最长连续 + 同类次日存活率 + 样本外标注
  expect(el.textContent).toContain('题材历史')
  expect(el.textContent).toContain('成型 119 天 / 11 段')
  expect(el.textContent).toContain('最长一段 104 天')
  expect(el.textContent).toContain('同类次日仍成型')
  expect(el.textContent).toContain('45.1%')
  expect(el.textContent).toContain('walk-forward 样本外 · 全类均值')
})

it('「疑似扩散」只作提示、明写仅概念，且不进计数', async () => {
  const el = await render()
  expect(el.textContent).toContain('疑似扩散 17')
  expect(el.textContent).toContain('不计入上面的任何数字')
  // 战场计数仍是 3 只，不能把 17 加进去
  expect(rows(el)[0].textContent).toContain('3 只有原因')
})

it('切排序键会改变顺序，顺序来自可见列', async () => {
  const el = await render()
  expect(rows(el)[0].textContent).toContain('华为昇腾')
  const amountBtn = Array.from(el.querySelectorAll('button')).find(b => b.textContent === '成交额')
  await click(amountBtn ?? null)
  // 机器人 300 亿 > 华为昇腾 114.5 亿：按成交额排必须换位
  expect(rows(el)[0].textContent).toContain('机器人')
})

it('未归队分两类：无原因只给概念，孤证给原因词', async () => {
  const el = await render()
  expect(el.textContent).toContain('未归队')
  expect(el.textContent).toContain('红太阳')
  expect(el.textContent).toContain('NMN概念')
  const single = Array.from(el.querySelectorAll('button')).find(b => b.textContent?.includes('孤证'))
  await click(single ?? null)
  expect(el.textContent).toContain('华映科技')
  expect(el.textContent).toContain('显示面板')
})

it('游资席位按净买着色，并绑定龙虎榜日期', async () => {
  const el = await render()
  expect(el.textContent).toContain('游资席位')
  const net = Array.from(el.querySelectorAll('span')).find(s => s.textContent === '+1.89亿')
  expect(net?.className).toContain('text-bull')
  const sell = Array.from(el.querySelectorAll('span')).find(s => s.textContent === '−4200万')
  expect(sell?.className).toContain('text-bear')
})

it('未通过凭证时，LU 条只作观察清单，不再叫买点', async () => {
  const el = await render()
  const strip = el.querySelector('[data-testid="lu-buy-point"]')
  expect(strip).not.toBeNull()
  expect(strip!.textContent).toContain('LU 观察清单')
  expect(strip!.textContent).toContain('未通过闸门')
  expect(strip!.textContent).toContain('证据样本不足')
  expect(strip!.textContent).toContain('4 只')
  expect(strip!.textContent).toContain('p10 −6.80%')
  expect(strip!.textContent).toContain('题材与角色是地图，不是买点')
  expect(strip!.textContent).not.toContain('明日买点')
})

it('口径面板必须带着「三个传播都失败」的数字', async () => {
  const el = await render()
  expect(el.textContent).toContain('为什么不把无原因的票也归进去')
  expect(el.textContent).toContain('11.8%')
  expect(el.textContent).toContain('5.6%')
  expect(el.textContent).toContain('3.1%')
  expect(el.textContent).toContain('不猜')
})

it('没有战场时给结论句，不留空白', async () => {
  vi.spyOn(api, 'shortlineField').mockResolvedValue({
    ...fixture,
    battlefields: [],
    summary: { ...fixture.summary, battlefields: 0, theme_stocks: 0, assigned: 0, unassigned: 87 },
  })
  const el = await render()
  expect(el.textContent).toContain('今天没有成形的题材')
  expect(el.textContent).toContain('全是孤证或散兵')
})

it('历史日期带 ?as_of= 时标记「历史回看」', async () => {
  const el = await render('/shortline-radar?as_of=2026-11-20')
  expect(el.textContent).toContain('历史回看')
  expect(el.textContent).toContain('回到最新')
  expect(el.querySelector('[data-testid="lu-buy-point"]')?.textContent).toContain('LU 历史清单')
})
