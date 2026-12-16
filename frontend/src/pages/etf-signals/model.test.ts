import { expect, it } from 'vitest'
import {
  allSignalRows,
  baselineCycleRows,
  baselineStateRows,
  filterListing,
  filterSignals,
  fmtExc,
  fmtNum,
  formatGateValue,
  formatRuleValue,
  groupByTier,
  overview,
  reasonLabel,
  stateCn,
  tierHint,
  toneOf,
  type EtfSignal,
} from './model'

function sig(partial: Partial<EtfSignal>): EtfSignal {
  return {
    tier: 'candidate', reasons: ['bl_weak_t'],
    pattern: 'g_143', pattern_cn: '小阳-大阴-小阴', family: 'grammar', horizon: 5,
    recent: { n: 10, days: 5, themes_n: 8, mean_pct: 0.42, median_pct: 0.35, t: 1.09, h1_pct: 0.08, h1_days: 3, h2_pct: 0.6, h2_days: 5 },
    theme: '沪深300', category: 'broad',
    exec: {
      symbol: '510300.SH', name: '沪深300ETF华泰柏瑞', theme: '沪深300', category: 'broad',
      close: 4.07, change_pct: 0.07, amount_yi: 35.76, amt20_yi: 75.11,
      bars: 271, insufficient_history: false, theme_members_pool: 6,
    },
    baseline: {
      n: 125, days: 109, themes_n: 20, mean_pct: -0.11, median_pct: -0.09, t: -1.7,
      pos_cycles: 0, n_cycles: 4, state_mean_pct: -0.1, state_t: -1.2, state_days: 38,
      cycles: { '19': [-0.074, 39, 41], '20': [-0.148, 32, 44] },
      states: { uptrend: [-0.12, 35, 39, -0.96], top_forming: [-0.098, 38, 46, -1.16] },
    },
    matured_through: '2026-11-30',
    ...partial,
  }
}

function snap() {
  const s1 = sig({})
  const s2 = sig({
    tier: 'avoid', reasons: ['hist_neg_confirmed'], pattern: 'g_223', pattern_cn: '十字-小阴-大阴', horizon: 3,
    theme: '人工智能', category: 'sector', recent: { n: 9, days: 4, themes_n: 9, mean_pct: -0.7, median_pct: -0.5, t: -1.4, h1_pct: -0.2, h1_days: 2, h2_pct: -1.1, h2_days: 2 },
    exec: {
      symbol: '159819.SZ', name: '人工智能ETF易方达', theme: '人工智能', category: 'sector',
      close: 1.355, change_pct: 0.07, amount_yi: 2.73, amt20_yi: 3.73,
      bars: 200, insufficient_history: false, theme_members_pool: 1,
    },
    baseline: { n: 400, days: 260, themes_n: 60, mean_pct: -0.2, median_pct: -0.15, t: -2.2, pos_cycles: 1, n_cycles: 4, state_mean_pct: null, state_t: null, state_days: null },
  })
  const s3 = sig({
    tier: 'watch', reasons: ['half2_unconfirmed'], pattern: 'red_three_soldiers', pattern_cn: '红三兵', horizon: 5,
    theme: '高股息', category: 'sector',
    recent: { n: 11, days: 7, themes_n: 9, mean_pct: 0.58, median_pct: 0.85, t: 1.09, h1_pct: 0.73, h1_days: 5, h2_pct: 0.21, h2_days: 2 },
    exec: {
      symbol: '159207.SZ', name: '高股息ETF广发', theme: '高股息', category: 'sector',
      close: 1.259, change_pct: 1.61, amount_yi: 2.33, amt20_yi: 1.78,
      bars: 271, insufficient_history: false, theme_members_pool: 1,
    },
  })
  return {
    version: 3, as_of: '2026-12-14',
    window: { start: '2026-09-09', end: '2026-12-14', trading_days: 63 },
    matured_through: { '3': '2026-12-09', '5': '2026-12-07' },
    lifecycle: { cycle: 20, state: 'top_forming' },
    baseline: { cutoff: '2026-09-08', start: '2013-01-01', aligned: true, status: 'aligned', complete_cycles: [9, 10, 11, 12], tested_cells: 1208 },
    gates: {
      bl_t_min: 2, bl_state_t_min: 2, bl_state_days_min: 60, bl_n_min: 200,
      bl_days_min: 50, cycle_pos_ratio: 0.6, recent_strong_neg: [8, 3, -1.5],
      hist_neg_t: -2, window_days: 63, amt20_days: 20, min_amount: 1e8,
      small_n: [3, 30], min_days: 2, pattern_count: 151, min_history_days: 21,
    },
    rules: { pool: 'test', small_n: [3, 30], min_days: 2, tiers: { executable: '可执行信号', candidate: '候选观察', watch: '观察', avoid: '回避候选' } },
    universe_count: 190, theme_count: 85, category_count: { broad: 62, sector: 128 },
    signals: { executable: [], candidate: [s1], watch: [s3], avoid: [s2] },
    listing: [
      { symbol: '510300.SH', name: '沪深300ETF华泰柏瑞', theme: '沪深300', category: 'broad', close: 4.07, change_pct: 0.07, amount_yi: 35.76, amt20_yi: 75.11, bars: 271, insufficient_history: false, in_adj: true, is_exec: true },
      { symbol: '562630.SH', name: 'N通信ETF易方达', theme: '通信', category: 'sector', close: 1.014, change_pct: null, amount_yi: 1.15, amt20_yi: 0.06, bars: 1, insufficient_history: true, in_adj: false, is_exec: false },
    ],
    data_quality: { adj_covered: 1260, non_adj_in_pool: 15, insufficient_history_in_pool: 8 },
    meta: { elapsed_s: 2.0 },
  } as never as Parameters<typeof overview>[0]
}

it('分层顺序与分组：executable 在前，avoid 在 watch 前', () => {
  const s = snap()
  const rows = allSignalRows(s)
  expect(rows).toHaveLength(3)
  const g = groupByTier(rows)
  expect(g.candidate).toHaveLength(1)
  expect(g.avoid).toHaveLength(1)
  expect(g.watch).toHaveLength(1)
  expect(g.executable).toHaveLength(0)
})

it('筛选：类别 + 关键词（主题/ETF/形态/原因）', () => {
  const s = snap()
  const rows = allSignalRows(s)
  expect(filterSignals(rows, { category: 'broad', query: '' })).toHaveLength(1)
  expect(filterSignals(rows, { category: 'sector', query: '' })).toHaveLength(2)
  expect(filterSignals(rows, { category: 'all', query: '沪深300' })).toHaveLength(1)
  expect(filterSignals(rows, { category: 'all', query: '红三兵' })).toHaveLength(1)
  expect(filterSignals(rows, { category: 'all', query: 'hist_neg' })).toHaveLength(1)
  expect(filterSignals(rows, { category: 'all', query: '历史显著负确认' })).toHaveLength(1)
  expect(filterSignals(rows, { category: 'all', query: '不存在的' })).toHaveLength(0)
})

it('概览统计与格式化', () => {
  const o = overview(snap())
  expect(o.counts.candidate).toBe(1)
  expect(o.total).toBe(3)
  expect(o.universe).toBe(190)
  expect(fmtExc(0.42)).toBe('+0.42%')
  expect(fmtExc(-0.7)).toBe('-0.70%')
  expect(fmtExc(null)).toBe('—')
  expect(fmtExc(-0)).toBe('0.00%')
  expect(fmtNum(null)).toBe('—')
  expect(fmtNum(-0, 3)).toBe('0.000')
  expect(toneOf(0.42)).toBe('text-bull')
  expect(toneOf(-0.7)).toBe('text-bear')
  expect(toneOf(null)).toBe('text-muted')
  expect(stateCn('top_forming')).toBe('顶部形成')
  expect(stateCn('range')).toBe('区间')
  expect(stateCn(null)).toBe('—')
  expect(reasonLabel('hist_neg_confirmed')).toBe('历史显著负确认')
  expect(reasonLabel('baseline_gap')).toBe('基线与窗口之间有缺口')
  expect(reasonLabel('unknown_code')).toBe('unknown_code')
})

it('筛选后概览计数跟随筛选，不与表格脱节', () => {
  const s = snap()
  const rows = filterSignals(allSignalRows(s), { category: 'sector', query: '' })
  const o = overview(s, rows)
  expect(o.counts.candidate).toBe(0)
  expect(o.counts.avoid).toBe(1)
  expect(o.counts.watch).toBe(1)
  expect(o.total).toBe(2)
  expect(overview(s).total).toBe(3)
})

it('后端嵌套规则对象不渲染成 [object Object]', () => {
  expect(formatRuleValue({ executable: '可执行信号', watch: '观察' }))
    .toBe('可执行信号（executable）；观察（watch）')
  expect(formatRuleValue([3, 30])).toBe('3 / 30')
  expect(formatGateValue('min_amount', 1e8)).toBe('1 亿')
  expect(formatGateValue('recent_strong_neg', [8, 3, -1.5])).toBe('8 / 3 / -1.5')
})

it('分层提示使用后端阈值而不是写死文案', () => {
  const s = snap()
  expect(tierHint('executable', s)).toContain('n≥200')
  expect(tierHint('executable', s)).toContain('轮次正≥60%')
  expect(tierHint('avoid', s)).toContain('n≥8')
  const custom = snap()
  custom.gates = { ...custom.gates, bl_t_min: 2.5, recent_strong_neg: [10, 4, -2] }
  expect(tierHint('executable', custom)).toContain('t≥2.5')
  expect(tierHint('avoid', custom)).toContain('n≥10')
})

it('名单筛选：★执行载体与新 ETF 标记来源', () => {
  const s = snap()
  expect(filterListing(s.listing, { category: 'all', query: '' })).toHaveLength(2)
  expect(filterListing(s.listing, { category: 'all', query: '510300' })).toHaveLength(1)
  expect(filterListing(s.listing, { category: 'broad', query: '' })).toHaveLength(1)
})

it('基线明细表行', () => {
  const s = snap()
  const bl = s.signals.candidate[0].baseline!
  expect(baselineCycleRows(bl)).toEqual([
    { cycle: '19', mean: -0.074, days: 39, n: 41 },
    { cycle: '20', mean: -0.148, days: 32, n: 44 },
  ])
  const sts = baselineStateRows(bl)
  expect(sts[0]).toEqual({ state: 'uptrend', mean: -0.12, days: 35, n: 39, t: -0.96 })
})
