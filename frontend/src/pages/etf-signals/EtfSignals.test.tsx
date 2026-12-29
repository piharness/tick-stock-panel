// @vitest-environment jsdom
import { createRoot, type Root } from 'react-dom/client'
import { act } from 'react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { EtfShortTradeSnapshot, EtfSignalsSnapshot } from '@/lib/api'

vi.mock('@/lib/api', () => ({
  api: {
    etfSignals: vi.fn(),
    refreshEtfSignals: vi.fn(),
    etfShortTrade: vi.fn(),
    refreshEtfShortTrade: vi.fn(),
  },
}))

import { api } from '@/lib/api'
import { EtfSignals } from './EtfSignals'

function signal(partial: Partial<import('@/lib/api').EtfSignal>): import('@/lib/api').EtfSignal {
  return {
    tier: 'candidate', reasons: ['bl_weak_t'],
    pattern: 'g_143', pattern_cn: '小阳-大阴-小阴', family: 'grammar', horizon: 5,
    recent: {
      n: 10, days: 5, themes_n: 8, mean_pct: 0.42, median_pct: 0.35,
      p10_pct: -0.8, net_mean_pct: 0.27, net_p10_pct: -0.95,
      t: 1.09, h1_pct: 0.08, h1_days: 3, h2_pct: 0.6, h2_days: 5,
    },
    theme: '沪深300', category: 'broad',
    exec: {
      symbol: '510300.SH', name: '沪深300ETF华泰柏瑞', theme: '沪深300', category: 'broad',
      close: 4.07, change_pct: 0.07, amount_yi: 35.76, amt20_yi: 75.11,
      bars: 271, insufficient_history: false, theme_members_pool: 6,
    },
    baseline: {
      n: 125, days: 109, themes_n: 20, mean_pct: -0.11, median_pct: -0.09,
      p10_pct: -0.8, net_mean_pct: -0.26, net_p10_pct: -0.95, t: -1.7,
      pos_cycles: 0, n_cycles: 4, state_mean_pct: -0.1, state_t: -1.2, state_days: 38,
      cycles: { '20': [-0.148, 32, 44] },
      states: { top_forming: [-0.098, 38, 46, -1.16] },
    },
    observe: {
      breadth: { members: 6, total_members: 6, above_ma20_pct: 66.7, pos5_pct: 50, top1_amount_share_pct: 52.2 },
      share: {
        as_of: '2026-12-11', stale_days: 2, theme_chg_20_pct: 1.2, carrier_chg_20_pct: -0.5,
        theme_members_covered: 6, theme_members_total: 6,
      },
    },
    matured_through: '2026-11-30',
    ...partial,
  }
}

function snapshot(): EtfSignalsSnapshot {
  return {
    version: 3, as_of: '2026-12-14',
    window: { start: '2026-09-09', end: '2026-12-14', trading_days: 63 },
    matured_through: { '5': '2026-12-07' },
    lifecycle: { cycle: 20, state: 'top_forming' },
    baseline: {
      cutoff: '2026-09-08', start: '2013-01-01', aligned: true, status: 'aligned',
      complete_cycles: [9, 10, 11, 12], tested_cells: 1208,
      cost_rt: 0.0015, liquidity_proxy: 'volume×close 代理',
      note: '事件日均值口径；前向收益 t+1 开盘→t+H 收盘', generated_at: '2026-12-16T10:00:00',
    },
    gates: {
      bl_t_min: 2.0, bl_state_t_min: 2.0, bl_state_days_min: 60, bl_n_min: 200,
      bl_days_min: 50, cycle_pos_ratio: 0.6, recent_strong_neg: [8, 3, -1.5],
      hist_neg_t: -2, window_days: 63, amt20_days: 20, min_amount: 1e8,
      small_n: [3, 30], min_days: 2, pattern_count: 151, min_history_days: 21,
    },
    rules: {
      pool: 'point-in-time：每个交易日当日成交额 > 1 亿的股票型 ETF',
      entry: 't 收盘信号 → t+1 开盘 → t+H 收盘',
      small_n: [3, 30], min_days: 2,
      tiers: { executable: '可执行信号', candidate: '候选观察', watch: '观察', avoid: '回避候选' },
    },
    universe_count: 2, theme_count: 2, category_count: { broad: 1, sector: 1 },
    signals: {
      executable: [],
      candidate: [signal({})],
      avoid: [signal({
        tier: 'avoid', reasons: ['hist_neg_confirmed'], pattern: 'g_223', pattern_cn: '十字-小阴-大阴', horizon: 3,
        theme: '人工智能', category: 'sector',
        recent: { n: 9, days: 4, themes_n: 9, mean_pct: -0.7, median_pct: -0.5, t: -1.4, h1_pct: -0.2, h1_days: 2, h2_pct: -1.1, h2_days: 2 },
        exec: {
          symbol: '159819.SZ', name: '人工智能ETF易方达', theme: '人工智能', category: 'sector',
          close: 1.355, change_pct: 0.07, amount_yi: 2.73, amt20_yi: 3.73,
          bars: 200, insufficient_history: false, theme_members_pool: 1,
        },
      })],
      watch: [],
    },
    forward_ledger: {
      cost_rt: 0.0015,
      note: '只把信号日当天登记的记录计入正式汇总；迟到登记单列。',
      entries: [
        {
          id: '2026-12-10|g_143|5|沪深300', as_of: '2026-12-10', tier: 'candidate',
          reasons: ['bl_weak_t'], pattern: 'g_143', pattern_cn: '小阳-大阴-小阴', horizon: 5,
          theme: '沪深300', category: 'broad', exec_symbol: '510300.SH', exec_name: '沪深300ETF华泰柏瑞',
          recent: { mean_pct: 0.42 }, baseline: { mean_pct: -0.11 },
          recorded_at: '2026-12-10T18:00:00+08:00', late: false, status: 'matured',
          entry_date: '2026-12-11', exit_date: '2026-12-17',
          theme_excess_pct: 1.2, net_theme_pct: 1.05, exec_ret_pct: 1.4, net_exec_pct: 1.25,
          matured_through: '2026-12-10',
        },
        {
          id: '2026-12-14|g_223|3|人工智能', as_of: '2026-12-14', tier: 'avoid',
          reasons: ['recent_strong_neg'], pattern: 'g_223', pattern_cn: '十字-小阴-大阴', horizon: 3,
          theme: '人工智能', category: 'sector', exec_symbol: '159819.SZ', exec_name: '人工智能ETF易方达',
          recent: { mean_pct: -0.7 }, baseline: null,
          recorded_at: '2026-12-15T10:00:00+08:00', late: true, status: 'pending',
          entry_date: null, exit_date: null,
        },
      ],
      summary: {
        total: 2, on_time: 1, late: 1, matured: 1, pending: 0, unavailable: 0,
        late_matured: 0, late_pending: 1, theme_excess_mean_pct: 1.2, net_theme_mean_pct: 1.05,
        theme_hit_rate_pct: 100, exec_ret_mean_pct: 1.4, net_exec_mean_pct: 1.25,
        exec_hit_rate_pct: 100, corrupt_lines: 0,
      },
    },
    listing: [
      { symbol: '510300.SH', name: '沪深300ETF华泰柏瑞', theme: '沪深300', category: 'broad', close: 4.07, change_pct: 0.07, amount_yi: 35.76, amt20_yi: 75.11, bars: 271, insufficient_history: false, in_adj: true, is_exec: true },
      { symbol: '159227.SZ', name: '航空航天ETF华夏', theme: '航空航天', category: 'sector', close: 0.826, change_pct: 0.36, amount_yi: 1.03, amt20_yi: 1.47, bars: 200, insufficient_history: false, in_adj: true, is_exec: true },
    ],
    data_quality: { adj_covered: 1260, non_adj_in_pool: 0, insufficient_history_in_pool: 0, non_adj_extreme_ret: 0 },
    meta: { elapsed_s: 1.9, built_at: '2026-12-15 14:00:00', schema_version: 2 },
  } as EtfSignalsSnapshot
}

function shortSnapshot(empty = false): EtfShortTradeSnapshot {
  return {
    version: 1, rule_version: 2, as_of: '2026-12-28', next_entry: 'T+1 开盘',
    market: {
      as_of: '2026-12-28', total_amount: 1.13e12, a20: 1.49e12, a60: 1.58e12,
      ratio: 0.947, a20_down_streak: 7, shrink5: !empty,
    },
    funnel: {
      universe: 424, fresh: 423, with_features: 423, state_bottom: 262,
      high_vol: 49, day_drop: empty ? 0 : 10, after_liquidity: empty ? 0 : 1,
      market_gate: !empty, final: empty ? 0 : 1,
    },
    pool: empty ? [] : [{
      symbol: '510300.SH', name: '沪深300ETF华泰柏瑞', theme: '沪深300', category: 'broad',
      state: 'bottom_forming', state_label: '底部形成', stale: false, since: '2026-12-01',
      age_days: 4, close: 4.07, day_chg: -0.015, volpct: 0.77, drawdown: -0.35,
      amt20: 2e8, ret_60d: -0.2, amount: 2e8, market_a20: 1.49e12, market_a60: 1.58e12,
      market_ratio: 0.947, market_streak: 7, signal_date: '2026-12-28',
      entry_plan: 'next_open', tp_pct: 0.05, sl_pct: -0.05, max_hold_days: 20,
    }],
    rules: {
      universe: '股票型 ETF；池与 /lifecycle 当前快照一致。',
      entry: ['ETF 自身五态 = 底部形成', '20 日波动 500 日分位 >66%'],
      timing: 'T 日盘后计算；T+1 开盘买入。',
      exit: '止盈 +5%、止损 -5%、最多 20 个交易日。',
      cost_bp: 15, selection: '同主题只取 20 日均额最大的 ETF。',
      ranking: '不评分、不跨主题排序。',
      execution: '本页只给信号池和前向账本。',
      evidence_scope: '历史证据来自宽样本。',
    },
    evidence: {
      status: 'research_candidate', label: '5% / -5% / 20 个交易日（T+1 开盘）· 同主题 20 日均额最大',
      research_as_of: '2026-12-28', selected_signals: 759, n: 741, pending: 18,
      mean_bp: 47.8, month_mean_bp: 3.8, month_t: 0.08, win_rate_pct: 54.7,
      p1_bp: -622.1, worst_bp: -840.5, train_mean_bp: 58.1, test_mean_bp: 42.3,
      t_close_mean_bp: 25.8, t_close_month_mean_bp: 28, grid_structures: 864,
      grid: '864 退出结构 × 2 入场时点 × 2 信号集（原始信号集）', cost_bp: 15,
      source_report: 'reports/2026-12-29_ETF短交易_同主题最活跃.md',
      caveats: ['历史证据已按同主题 20 日均额最大重算。'],
    },
    forward_ledger: {
      rule_version: 2,
      selection: 'same_theme_max_amt20',
      cost_rt: 0.0015,
      summary: {
        total: empty ? 0 : 1, formal: empty ? 0 : 1, late: 0, settled: 0,
        pending: empty ? 0 : 1, unavailable: 0, mean_net_bp: null,
        win_rate: null, corrupt_lines: 0,
      },
      entries: empty ? [] : [{
        type: 'signal', id: 'v2|2026-12-28|510300.SH', rule_version: 2,
        selection: 'same_theme_max_amt20', as_of: '2026-12-28',
        signal_date: '2026-12-28', symbol: '510300.SH', name: '沪深300ETF华泰柏瑞',
        theme: '沪深300', category: 'broad', close: 4.07, day_chg: -0.015,
        volpct: 0.77, amt20: 2e8, state: 'bottom_forming', market_a20: 1.49e12, market_a60: 1.58e12,
        market_ratio: 0.947, market_streak: 7, entry_plan: 'next_open',
        tp_pct: 0.05, sl_pct: -0.05, max_hold_days: 20, cost_rt: 0.0015,
        recorded_at: '2026-12-28T23:58:24+08:00', late: false, formal: true,
        status: 'pending_entry', reason: null, entry_date: null, entry_px: null,
        target_px: null, stop_px: null, exit_date: null, exit_px: null,
        exit_reason: null, exit_day: null, gross_ret: null, net_ret: null,
        exit_reason_label: null,
      }],
      truncated: false,
      note: '只统计信号日当天登记的正式记录。',
    },
    data_quality: {
      lifecycle_as_of: '2026-12-28', lifecycle_generated_at: '2026-12-28T16:45:04',
      daily_adj_as_of: '2026-12-28', regime_as_of: '2026-12-28', lifecycle_items: 424,
      lifecycle_data_stale: 1, lifecycle_structural_stale: 0, pool_stale: 0,
    },
    meta: {
      built_at: '2026-12-28T23:58:24+08:00', elapsed_s: 1.08, stamp: 's', schema_version: 1,
    },
  }
}

let host: HTMLDivElement
let root: Root
let qc: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.clearAllMocks()
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.mocked(api.etfSignals).mockResolvedValue(snapshot())
  vi.mocked(api.refreshEtfSignals).mockImplementation(async () => {
    const s = snapshot()
    return s
  })
  vi.mocked(api.etfShortTrade).mockResolvedValue(shortSnapshot())
  vi.mocked(api.refreshEtfShortTrade).mockResolvedValue(shortSnapshot())
})

afterEach(async () => {
  await act(async () => root.unmount())
  qc.clear()
  host.remove()
})

async function render() {
  await act(async () => {
    root.render(
      <MemoryRouter>
        <QueryClientProvider client={qc}>
          <EtfSignals />
        </QueryClientProvider>
      </MemoryRouter>,
    )
  })
  await act(async () => { await new Promise(r => setTimeout(r, 20)) })
}

function clickText(text: string) {
  const btn = Array.from(host.querySelectorAll('button')).find(b => b.textContent?.trim() === text)
  expect(btn, `按钮 ${text}`).toBeTruthy()
  act(() => { btn!.click() })
}

it('渲染页头统计与四个分层区块（含空层）', async () => {
  await render()
  expect(host.textContent).toContain('ETF 信号')
  expect(host.textContent).toContain('可执行信号')
  expect(host.textContent).toContain('候选观察')
  expect(host.textContent).toContain('回避候选')
  expect(host.textContent).toContain('沪深300ETF华泰柏瑞')
  expect(host.textContent).toContain('+0.42%')
  expect(host.textContent).toContain('历史显著负确认')
  expect(host.textContent).toContain('数据 2026-12-14')
})

it('点击候选行展开基线轮次/状态明细', async () => {
  await render()
  const row = [...host.querySelectorAll('tr')].find(tr => tr.textContent?.includes('小阳-大阴-小阴'))
  expect(row).toBeTruthy()
  act(() => { row!.click() })
  expect(host.textContent).toContain('历史基线（宽基，2013 起）')
  expect(host.textContent).toContain('基线轮次')
  expect(host.textContent).toContain('#20')
  expect(host.textContent).toContain('基线状态条件')
  expect(host.textContent).toContain('顶部形成')
})

it('切到全名单：执行载体 ★ 与说明列', async () => {
  await render()
  clickText('全名单 2')
  expect(host.textContent).toContain('全部成交额 > 1 亿股票型 ETF')
  expect(host.textContent).toContain('★')
  expect(host.textContent).toContain('20日均额(亿)')
})

it('切到口径与门槛：门槛常量由后端下发渲染，嵌套 tiers 不出现 [object Object]', async () => {
  await render()
  clickText('口径与门槛')
  expect(host.textContent).toContain('门槛常量')
  expect(host.textContent).toContain('基线全样本 t 下限')
  expect(host.textContent).toContain('2')
  expect(host.textContent).toContain('可执行信号（executable）')
  expect(host.textContent).not.toContain('[object Object]')
  expect(host.textContent).toContain('未扣交易成本')
  expect(host.textContent).toContain('不构成投资建议')
})

it('切到前向账本：只看按时记录汇总，迟到单列', async () => {
  await render()
  clickText('前向账本')
  expect(host.textContent).toContain('账本纪律')
  expect(host.textContent).toContain('已结算')
  expect(host.textContent).toContain('迟到')
  expect(host.textContent).toContain('主题超额（毛/净）')
  expect(host.textContent).toContain('+1.05%')
})

it('切到短交易：T 日盘后池、T+1 开盘与候选警示', async () => {
  await render()
  clickText('短交易')
  await act(async () => { await new Promise(r => setTimeout(r, 20)) })
  expect(api.etfShortTrade).toHaveBeenCalled()
  expect(host.textContent).toContain('T 日盘后计算，同主题只取 20 日均额最大，T+1 开盘买入')
  expect(host.textContent).toContain('前向候选，不是已验证规则')
  expect(host.textContent).toContain('下一交易日开盘池')
  expect(host.textContent).toContain('510300.SH')
  expect(host.textContent).toContain('T+1 开盘')
  expect(host.textContent).toContain('历史研究证据')
  expect(host.textContent).toContain('759 条信号 / 741 笔完成 / 18 笔待成熟')
  expect(host.textContent).toContain('20 日均额')
  expect(host.textContent).toContain('864 组网格')
  expect(host.textContent).not.toContain('可执行信号')
})

it('短交易空池显示市场门/漏斗原因', async () => {
  vi.mocked(api.etfShortTrade).mockResolvedValue(shortSnapshot(true))
  await render()
  clickText('短交易')
  await act(async () => { await new Promise(r => setTimeout(r, 20)) })
  expect(host.textContent).toContain('今日没有满足全部条件的 ETF')
  expect(host.textContent).toContain('市场门未开')
})

it('短交易加载失败显示错误并可重建', async () => {
  vi.mocked(api.etfShortTrade).mockRejectedValue(new Error('数据未到'))
  await render()
  clickText('短交易')
  await act(async () => { await new Promise(r => setTimeout(r, 20)) })
  expect(host.textContent).toContain('短交易快照不可用')
  expect(host.textContent).toContain('数据未到')
})

it('信号行显示 p10/净超额与广度/份额观察，详情解释观察不参与分层', async () => {
  await render()
  expect(host.textContent).toContain('净')
  expect(host.textContent).toContain('p10')
  expect(host.textContent).toContain('广度 67%↑ / 50%+')
  expect(host.textContent).toContain('份额 +1.20%')
  const row = [...host.querySelectorAll('tr')].find(tr => tr.textContent?.includes('小阳-大阴-小阴'))
  expect(row).toBeTruthy()
  act(() => { row!.click() })
  const detail = host.querySelector('#etf-signal-detail')
  expect(detail).toBeTruthy()
  expect(detail!.textContent).toContain('主题广度（观察，不参与分层）')
  expect(detail!.textContent).toContain('窗口内有效K线 271 根')
  expect(detail!.textContent).toContain('历史基线（宽基，2013 起）')
})
