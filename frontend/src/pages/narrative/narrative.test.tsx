// @vitest-environment jsdom
// 叙事账本（/narrative）—— 只测对读者有约束的事：
// 1. 首屏结论与五个卷锚点都在（删掉一卷时测试要红）；
// 2. 冻结表行数与 data.ts 一致（改数不会让页面悄悄少一行）；
// 3. 关键读数必须在页面上：−17.3（剂量跨度）/ −33.3（配对）/ 1.10（波动比）/ +291bp（活口在 /chip）；
// 4. 实时块：数据到了要显示 as_of；某块 ok=false 时要写「不可用」而不是白屏或顶替上一日。
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { Narrative } from './Narrative'
import { staleNote } from './DailyReview'
import { QK } from '@/lib/queryKeys'
import { DOSE, EVENT_BUCKETS, EVENT_KIND, EVENT_MOMENTUM, KILL, LAW, LEGS, PAIR, STATE_ZONES, TIERS } from './data'

const state = vi.hoisted(() => ({ payload: null as unknown }))
const ledger = vi.hoisted(() => ({
  as_of: '2026-11-27',
  blocks: {
    temp: {
      ok: true, as_of: '2026-11-27', phase: 'repair', state: 'strong', score: 86,
      limit_up: 428, limit_down: 9, broken_limit: 31, seal_rate: 0.8664, max_consecutive: 6,
      ladder_completeness: 0.5, up_count: 5204, down_count: 168, total_amount_yi: 20065,
      first_board: 302, ge2_count: 126, promo_rate: 0.41,
      pct: { limit_up: 100, seal_rate: 98.4, total_amount: 36, score: 94.4, max_consecutive: 80.8 },
      history: [
        { date: '2026-11-25', limit_up: 80, total_amount_yi: 13000, above20_pct: 10.0, seal_rate_pct: 60.0 },
        { date: '2026-11-26', limit_up: 67, total_amount_yi: 13260, above20_pct: 7.1, seal_rate_pct: 55.0 },
        { date: '2026-11-27', limit_up: 428, total_amount_yi: 20065, above20_pct: 18.4, seal_rate_pct: 86.6 },
      ],
      sample_days: 250,
    },
    structure: {
      ok: true, as_of: '2026-11-27', state: 'ignition', regime: 'washout',
      days_since: 0, shock_date: '2026-11-27', position_cap_pct: 25, climax: false,
      metrics: {
        above20_pct: 18.4, above20_prev_pct: 7.1, d_above_pp: 11.3, d5_pp: 11.2,
        med_ret_pct: 7.01, limit_up: 428, amt_ratio: 1.25, up_share_pct: 96.9,
        pos250_pct: 14.2, r60_pct: -12.3, phase: 'repair', state: 'strong',
      },
      evidence: [
        { key: 'shock_a', label: '冲击腿 A · 全市场中位涨幅', value: 7.01, unit: '%', threshold: '≥ 4.00%', tone: 'ok' },
        { key: 'shock_b', label: '冲击腿 B · MA20 上方单日变化', value: 11.3, unit: 'pp', threshold: '≥ 15pp（与 A 二选一）', tone: 'muted' },
        { key: 'amount', label: '量能 · 成交额 / 20 日均额', value: 1.25, unit: '×', threshold: '≥ 1.05×', tone: 'ok' },
        { key: 'up_share', label: '上涨占比（B 腿需要）', value: 96.9, unit: '%', threshold: '≥ 85%', tone: 'ok' },
        { key: 'regime', label: '冲击前一日 MA20 上方占比', value: 7.1, unit: '%', threshold: '<15 洗盘 / 15–35 修复 / ≥35 趋势', tone: 'warn' },
        { key: 'pos250', label: '沪深300 250 日位置', value: 14.2, unit: '%', threshold: '<35% 为低位', tone: 'ok' },
        { key: 'r60', label: '沪深300 近 60 日', value: -12.3, unit: '%', threshold: '<0 为下跌末端', tone: 'ok' },
      ],
      confirm: {
        trade_no: 3, date_approx: '2026-12-02', price_above: 4063.06,
        above20_min_pct: 30, amt_min_yi: 16138, stop_below: 3883.8, stop_pct: -4.41,
      },
      confirmed: null, confirm_detail: null,
      disclaimer: '状态是规则输出，不是预测。',
    },
    review: {
      ok: true, date: '2026-11-27', today: '2026-11-29', clock: { now: '21:01', phase: 'weekend', today: '2026-11-29' },
      prev_date: '2026-11-26', kind: 'shock',
      headline: '点火：428 家涨停，首仓 25%，等回踩',
      verdict: 'S1 点火：β 行情、不是题材接力（首板 93%、最高 6 板）。首仓只给 25%，不追高，等回踩开盘价。',
      facts: {
        date: '2026-11-27', prev_date: '2026-11-26', median_pct: 7.01, prev_median_pct: -0.79,
        above20: 18.4, prev_above20: 7.1, d_above_pp: 11.3, limit_up: 428, prev_limit_up: 67,
        limit_down: 1, first_board: 399, ge2: 29, max_consec: 6, broken: 31, seal_rate: 86.6,
        up_share: 96.9, amount_yi: 20173, prev_amount_yi: 13260, amt_ratio: 1.25,
        shock: true, regime: 'washout', pos250: 14.2, r60: -12.3, hs300_ret: 4.17,
        cyb_ret: 11.61, kc50_ret: 15.07, sz50_ret: 2.94, bank_ret: -1.72, div_ret: 0.07,
        hs300_close: 4063.06, hs300_low: 3883.8, hs300_open: 3909.0,
        tops: [{ name: '存储芯片', lu: 72, boards: 3 }],
        margin: { as_of: '2026-11-19', balance_yi: 21927, chg5_yi: -811, pct_float: 2.52 },
      },
      sections: [
        { h: '今天是什么日子', ps: ['今天是 S1 点火：全市场中位涨幅 +7.01%，428 家涨停。'] },
        { h: '和昨天比，什么变了', ps: ['广度从 7.1% 到 18.4%（+11.3pp）。'] },
        { h: '为什么发生', ps: ['**位置是必要条件。** 沪深300 在 250 日区间 14.2%。'] },
        { h: '昨天的判断对了吗', ps: ['这是复盘的第一天，没有昨天的判断可以检验。'] },
        { h: '明天怎么办', ps: ['先说明统计能给什么：「洗盘档 + 涨停 428 家」没有第二个样本。'] },
        { h: '长期假设', ps: ['台账里有 3 次点火，已结算 2 次。'] },
      ],
      playbook: {
        if_up: '高开 >0.8% 且 10:30 不破开盘：不追第一波。',
        if_flat: '开在 ±0.8%、盘中回踩后收平：不动。',
        if_down: '平开后跌破 −1.5% 且 14:00 未收回：减到 25% 以下。',
        stop: 3883.8,
        checks: [{ claim: '次日盘中会跌破前收', result: 'pending', detail: '历史 92%' }],
      },
      history: [{ date: '2026-11-27', kind: 'shock', headline: '点火：428 家涨停' }],
    },
    shocks: {
      ok: true, as_of: '2026-11-27', rules_version: 1, stale: false,
      coverage: { start: '2025-05-07', end: '2026-11-27', days: 382 },
      live_start: '2025-05-07',
      events: [
        {
          date: '2026-11-27', rules_version: 1, regime: 'washout', cap_pct: 25,
          frozen: {
            date: '2026-11-27', med_ret_pct: 7.01, limit_up: 428, first_board: 399,
            first_board_share_pct: 93.2, max_consec: 6, above20_prev_pct: 7.1,
            above20_pct: 18.4, d_above_pp: 11.3, up_share_pct: 96.9,
            amount_yi: 20065, amt_ratio: 1.25,
          },
          thresholds: { price_above: 4063.06, above20_min_pct: 30, amt_min_yi: 16138, stop_below: 3883.8, stop_pct: -4.41 },
          settle: {},
          verdict: 'open', verdict_at: null, settled_through: '2026-11-27',
        },
        {
          date: '2026-04-08', rules_version: 1, regime: 'repair', cap_pct: 40,
          frozen: {
            date: '2026-04-08', med_ret_pct: 3.76, limit_up: 119, first_board: 108,
            first_board_share_pct: 90.8, max_consec: 4, above20_prev_pct: 18.9,
            above20_pct: 48.1, d_above_pp: 29.2, up_share_pct: 88.0,
            amount_yi: 23150, amt_ratio: 1.15,
          },
          thresholds: { price_above: 4595.56, above20_min_pct: 53.1, amt_min_yi: 19314, stop_below: 4513.77, stop_pct: -1.78 },
          settle: {
            t1: { date: '2026-04-09', ret_pct: -0.64, low_pct: -0.94 },
            t3: { date: '2026-04-13', ret_pct: 1.1, above20_pct: 50.3, above20_need_pct: 53.1, amt_keep: 0.9, confirmed: false },
            t5: { date: '2026-04-15', ret_pct: 1.95 },
            t20: { date: '2026-05-11', ret_pct: 7.75, mdd_pct: -7.79 },
          },
          verdict: 'failed', verdict_at: '2026-04-13', settled_through: '2026-11-27',
        },
      ],
      prior_events: [
        {
          date: '2014-10-29', rules_version: 1, regime: 'repair', cap_pct: 40,
          frozen: {
            date: '2014-10-29', med_ret_pct: 4.5, limit_up: 90, first_board: 60,
            first_board_share_pct: 66.7, max_consec: 4, above20_prev_pct: 20.0,
            above20_pct: 45.0, d_above_pp: 25.0, up_share_pct: 90.0,
            amount_yi: 15000, amt_ratio: 1.1,
          },
          thresholds: { price_above: 2400, above20_min_pct: 50, amt_min_yi: 12000, stop_below: 2350, stop_pct: -2.0 },
          settle: {
            t1: { date: '2014-10-30', ret_pct: 0.5, low_pct: -0.5 },
            t3: { date: '2014-11-03', ret_pct: 2.0, above20_pct: 48.0, above20_need_pct: 50.0, amt_keep: 0.9, confirmed: true },
            t5: { date: '2014-11-05', ret_pct: 3.0 },
            t20: { date: '2014-12-01', ret_pct: 8.0, mdd_pct: -5.0 },
          },
          verdict: 'confirmed', verdict_at: '2014-11-03', settled_through: '2026-11-27',
        },
      ],
      scoreboard: {
        n_events: 2, n_settled: 1, n_confirmed: 0, confirm_rate_pct: 0,
        prior_confirm_rate_pct: 49, confirmed_f20_median_pct: null, failed_f20_median_pct: 7.75,
        prior_confirmed_f20_pct: 6.6, prior_failed_f20_pct: -0.49,
        min_n_for_read: 10, status: 'accumulating',
      },
      prior: { shock_n: 116, confirm_rate_pct: 49 },
      note: '台账自 2025-05-07 起累积。',
    },
    mainline: {
      ok: true, as_of: '2026-11-27',
      rows: [
        { rank: 1, member: '共封装光学(CPO)', limit_up_count: 66, ge2_count: 4, max_boards: 6, rungs_filled: 2, score: 97.3, leader_symbol: '603960.SH', leader_name: '克来机电', r5_pct: 13.23, r20_pct: 1.55, amt_share_pct: 1.15 },
        { rank: 2, member: '算力租赁', limit_up_count: 46, ge2_count: 5, max_boards: 3, rungs_filled: 2, score: 94.3, leader_symbol: '002197.SZ', leader_name: '证通电子', r5_pct: 8.57, r20_pct: 2.98, amt_share_pct: 0.33 },
      ],
    },
    flows: {
      ok: true,
      margin: { ok: true, as_of: '2026-11-19', balance_yi: 21927, pct_float: 2.52, pct_float_rank: 8.4, net5_yi: -811 },
      dragon: { ok: true, as_of: '2026-11-25', days: 5, net_yi: 25.42, stocks: 330 },
      block: { ok: true, as_of: '2026-11-25', amt5_yi: 72.6, neg_share: 50.2, neg_med: -6.93, deals: 276 },
      etf: { ok: true, as_of: '2026-11-27', share_pct: 24.03, amt_yi: 6380, market_amt_yi: 26550 },
    },
    index: {
      ok: true, as_of: '2026-11-27',
      rows: [
        { symbol: '000001.SH', name: '上证指数', close: 3606.49, ret1_pct: 3.73, vol20_pct: 19.7, vol_rank: 53.5, on5_pct: -0.23, id5_pct: 2.29, window_days: 8772 },
        { symbol: '000905.SH', name: '中证500', close: 6313.63, ret1_pct: 7.68, vol20_pct: 43.8, vol_rank: 91, on5_pct: 0.82, id5_pct: 4.27, window_days: 5318 },
      ],
      etf_rows: [
        { symbol: '510300.SH', name: '沪深300ETF', index_symbol: '000300.SH', close: 4.162, ret1_pct: 5.13, vol20_pct: 22.8, vol_rank: 84.2, r5_pct: 3.58, track5_pp: 0.84, amt_yi: 123.7, window_days: 129 },
        { symbol: '512100.SH', name: '中证1000ETF', index_symbol: '000852.SH', close: 2.464, ret1_pct: 9.56, vol20_pct: 52.6, vol_rank: 100, r5_pct: 7.13, track5_pp: 1.21, amt_yi: 138.2, window_days: 129 },
      ],
    },
    words: {
      ok: true, as_of: '2026-11-25', days: 5,
      rows: [{ word: '人形机器人', n: 17, net_yi: 4.74 }, { word: '算力', n: 7, net_yi: 4.01 }],
    },
    events: {
      ok: true, as_of: '2026-11-27',
      next: {
        days: 3, mcap_yi: 963.2, n: 38,
        by_day: [
          { d: '2026-11-30', n: 19, mcap_yi: 103.6 },
          { d: '2026-12-01', n: 10, mcap_yi: 54.6 },
          { d: '2026-12-17', n: 6, mcap_yi: 1268.1 },
        ],
      },
      top: [
        { date: '2026-12-17', symbol: '600000.SH', name: '浦发银行', kind: '定向增发机构配售股份', mcap_yi: 1268.1, ratio_pct: 12.5 },
        { date: '2026-11-30', symbol: '000001.SZ', name: '平安银行', kind: '首发原股东限售股份', mcap_yi: 103.6, ratio_pct: 2.1 },
      ],
      excluded: {
        n: 2, mcap_yi: 1371.7, horizon_days: 28,
        rows: [
          { date: '2026-12-17', symbol: '600000.SH', name: '浦发银行', mcap_yi: 1268.1, ratio_pct: 12.5 },
          { date: '2026-12-01', symbol: '000001.SZ', name: '平安银行', mcap_yi: 103.6, ratio_pct: 10.5 },
        ],
      },
      recent30: { mcap_yi: 821.4, n: 44 },
      seo90: { n: 57, raise_yi: 1450 },
    },
  },
  disclaimer: '本页是读数，不是信号。',
}))

// 只换 api，保留真实的标签常量（阶段/状态的文案不在这里再抄一份）。
vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return { ...actual, api: { ...actual.api, narrativeLedger: async () => state.payload } }
})

let host: HTMLDivElement
let root: Root
let client: QueryClient

beforeEach(async () => {
  state.payload = ledger
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  // 直接种缓存：这里测的是「数据到了怎么渲染」，异步链路由 react-query 自己保证。
  client.setQueryData(QK.narrativeLedger, ledger)
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <Narrative />
      </QueryClientProvider>,
    )
    for (let i = 0; i < 8; i++) await new Promise(r => setTimeout(r, 0))
  })
})

afterEach(() => {
  act(() => root.unmount())
  host.remove()
  client.clear()
})

it('首屏：结构状态 + 结论带 + 四个摘要 + 叙事腿动作', () => {
  const text = host.textContent ?? ''
  expect(text).toContain('今天发生了什么，明天做什么')
  expect(text).toContain('点火：428 家涨停')
  expect(text).toContain('β 行情')
  expect(text).toContain('首仓 25%')
  expect(text).toContain('没有行情')
  expect(text).toContain('今天是什么日子')
  expect(text).toContain('明天怎么办')
  expect(text).toContain('不追第一波')
  expect(text).toContain('假设记分板')
  expect(text).toContain('2026-04-08')
  expect(text).toContain('待结算')
  // 冲击账本：进行中的单独拎出，历史回放折叠
  expect(text).toContain('进行中')
  expect(text).toContain('上一笔')
  expect(text).toContain('展开全部历史')
  expect(text).toContain('冻结先验')
  expect(text).toContain('仓位 25% · 叙事 1 条排除')
  expect(text).toContain('低位急涨')
  expect(text).toContain('冲击在 11-27')
  expect(text).toContain('约 12-02')
  expect(text).toContain('3883.8')
  expect(text).toContain('叙事是收据，解禁是账单')
  expect(text).toContain('叙事腿可执行动作')
  expect(text).toContain('−17bp')
  expect(text).toContain('解禁前 20 日')
  expect(text).toContain('B · 单市场')
})

it('五卷锚点齐全（删一卷要红）', () => {
  for (const id of ['structure', 'reframe', 'law', 'legs', 'dose', 'pair', 'event', 'bounds', 'live', 'mainline', 'flows', 'index', 'words', 'events', 'judge', 'kill', 'scope']) {
    expect(host.querySelectorAll(`#${id}`).length).toBe(1)
  }
})

it('冻结表行数与 data.ts 一致', () => {
  expect(host.querySelectorAll('#event tbody tr').length).toBe(EVENT_BUCKETS.length + EVENT_MOMENTUM.length + EVENT_KIND.length)
  expect(host.querySelectorAll('#law tbody tr').length).toBe(LAW.length)
  expect(host.querySelectorAll('#legs tbody tr').length).toBe(LEGS.length)
  expect(host.querySelectorAll('#dose tbody tr').length).toBe(DOSE.length)
  expect((host.querySelector('#pair table') as HTMLElement).querySelectorAll('tbody tr').length).toBe(PAIR.length)
  expect(host.querySelectorAll('#kill tbody tr').length).toBe(KILL.length)
  const tierTable = host.querySelectorAll('#pair table')[1]
  expect(tierTable?.querySelectorAll('tbody tr').length).toBe(TIERS.length)
})

it('关键读数在页面上：剂量跨度 / 配对差 / 活口不在本页', () => {
  const dose = host.querySelector('#dose')?.textContent ?? ''
  expect(dose).toContain('−17.3')
  expect(dose).toContain('39.9')
  expect(dose).toContain('22.6')
  const pair = host.querySelector('#pair')?.textContent ?? ''
  expect(pair).toContain('−33.3')
  expect(pair).toContain('−41.2')
  const ev = host.querySelector('#event')?.textContent ?? ''
  expect(ev).toContain('−276.5')
  expect(ev).toContain('−261.6')
  expect(ev).toContain('−318.1')
  expect(ev).toContain('49.1%')
  const legs = host.querySelector('#legs')?.textContent ?? ''
  expect(legs).toContain('+291bp')
})

it('状态块：当前位置 / 九档 / 两个落点 / 成本 / 杀死条件都在', () => {
  const s = host.querySelector('#structure')?.textContent ?? ''
  expect(s).toContain('低位急涨')
  expect(s).toContain('18.4%')
  expect(s).toContain('25%')
  expect(s).toContain('九档')
  expect(s).toContain('0–10%')
  expect(s).toContain('70–100%')
  expect(s).toContain('2024-09-24')
  expect(s).toContain('2026-11-27')
  expect(s).toContain('年换手')
  expect(s).toContain('高位不减仓')
  expect(host.querySelectorAll('#structure [data-zone]').length).toBe(STATE_ZONES.length)
})

it('实时块：温度 / 主线 / 资金 / 指数 / 词频都按 as_of 显示', () => {
  const text = host.textContent ?? ''
  // 温度
  expect(text).toContain('428')
  expect(text).toContain('86.6%')
  expect(text).toContain('5,204')
  // 温度 250 日历史分布图
  expect(text).toContain('涨停家数 · 近 250 日')
  // 主线
  expect(text).toContain('共封装光学(CPO)')
  expect(text).toContain('克来机电')
  expect(text).toContain('+13.23%')
  // 资金四路各自的 as_of（不能并成一天）
  expect(text).toContain('2026-11-19')
  expect(text).toContain('2026-11-25')
  expect(text).toContain('24.03%')
  // 指数
  expect(text).toContain('中证500')
  expect(text).toContain('+7.68%')
  // 宽基 ETF：波动分位与 5 日跟踪偏离
  expect(text).toContain('沪深300ETF')
  expect(text).toContain('+0.84pp')
  // 词频
  expect(text).toContain('人形机器人')
  // 解禁日历
  expect(text).toContain('未来 45 日解禁')
  expect(text).toContain('38 只 / 963.2 亿')
  expect(text).toContain('浦发银行')
  expect(text).toContain('12.5%')
  // 排除规则闭环：可数 + 唯一可执行动作
  expect(text).toContain('排除规则 · 唯一可执行动作')
  expect(text).toContain('未来约 20 个交易日')
  expect(text).toContain('触发 2 只')
  expect(text).toContain('最大三单')
  // 页脚把每块 as_of 再列一遍
  expect(text).toContain('温度 2026-11-27')
  expect(text).toContain('词频 2026-11-25')
})

it('分块降级：某块失败时写「不可用」，不静默顶替', async () => {
  state.payload = {
    ...ledger,
    blocks: {
      ...ledger.blocks,
      structure: { ok: false, error: 'regime_history 不存在' },
      flows: { ok: false, error: 'margin 缺列' },
      words: { ok: false, error: '无龙虎榜缓存' },
    },
  }
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  qc.setQueryData(QK.narrativeLedger, {
    ...ledger,
    blocks: {
      ...ledger.blocks,
      structure: { ok: false, error: 'regime_history 不存在' },
      flows: { ok: false, error: 'margin 缺列' },
      words: { ok: false, error: '无龙虎榜缓存' },
    },
  })
  const host2 = document.createElement('div')
  document.body.appendChild(host2)
  const root2 = createRoot(host2)
  await act(async () => {
    root2.render(
      <QueryClientProvider client={qc}>
        <Narrative />
      </QueryClientProvider>,
    )
    for (let i = 0; i < 8; i++) await new Promise(r => setTimeout(r, 0))
  })
  const text = host2.textContent ?? ''
  expect(text).toContain('结构块不可用')
  expect(text).toContain('资金块不可用')
  expect(text).toContain('词频块不可用')
  // 失败块不能拿别的块顶替：页脚仍写「缺」
  expect(text).toContain('缺')
  act(() => root2.unmount())
  host2.remove()
})

it('非交易日的提示按时段分开，不糊成一句「数据未更新」', () => {
  const trading = staleNote('2026-11-27', '2026-11-30', { now: '10:23', phase: 'trading' })
  expect(trading?.tag).toBe('盘中')
  expect(trading?.text).toContain('还没收盘')
  expect(trading?.text).toContain('10:23')

  const pre = staleNote('2026-11-27', '2026-11-30', { now: '08:40', phase: 'pre_open' })
  expect(pre?.tag).toBe('盘前')
  expect(pre?.text).toContain('09:30 开盘')

  const settling = staleNote('2026-11-27', '2026-11-30', { now: '15:20', phase: 'settling' })
  expect(settling?.tag).toBe('收盘结算中')

  const after = staleNote('2026-11-27', '2026-11-30', { now: '16:10', phase: 'after' })
  expect(after?.tag).toBe('待更新')

  const weekend = staleNote('2026-11-27', '2026-11-29', { now: '21:00', phase: 'weekend' })
  expect(weekend?.tag).toBe('休市')

  const holiday = staleNote('2026-09-30', '2026-10-08', { now: '10:00', phase: 'holiday' })
  expect(holiday?.tag).toBe('假期休市')
  expect(holiday?.text).toContain('已连续 7 天')

  const holidayEarly = staleNote('2026-10-01', '2026-10-05', { now: '10:00', phase: 'holiday' })
  expect(holidayEarly?.tag).toBe('假期休市')
  expect(holidayEarly?.text).toContain('节前最后一个交易日')

  const normalMonday = staleNote('2026-11-27', '2026-11-30', { now: '10:00', phase: 'trading' })
  expect(normalMonday?.tag).toBe('盘中')

  expect(staleNote('2026-11-27', '2026-11-27', { now: '16:00', phase: 'after' })).toBeNull()
})
