// @vitest-environment jsdom
/**
 * 低位潜伏页 —— DOM 断言，不验证样式。
 *
 * 守住的几条：
 * 1. 五态时钟（指数五态 + 个股分布 + 事件/H2）、三段候选、历史基线都在；
 * 2. 默认只留「回撤 ≥10%」且排除今日涨停的候选（用户能切回去），筛选可一键重置；
 * 3. 历史基线/条件基线/口径默认折叠（摘要常显），缺数据时自动展开显示「未验证」；
 * 4. 体检列合并为「质量 / 估值体检」，不参与默认筛选/排序；
 * 5. loading / no_data / error / 未对齐 四态都有明确文案。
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
  type LowPositionConditional,
  type LowPositionData,
  type LowPositionGrowth,
  type LowPositionGrowthScreened,
  type LowPositionGrowthTrackEntry,
  type LowPositionStat,
} from '@/lib/api'

const { LowPosition } = await import('./Page')

function stat(median = 0.0258, win = 0.581, n = 15746): LowPositionStat {
  return { n, median, mean: median, win, p25: median - 0.05, p75: median + 0.05 }
}

function cand(p: Partial<LowPositionCandidate> & Pick<LowPositionCandidate, 'symbol' | 'name' | 'stage'>): LowPositionCandidate {
  return {
    industry: '半导体', board: '主板', state: 'bottom_forming', state_label: '底部形成',
    gap_pp: 10, trigger_pct: 1.25 / 1.15 - 1, next_label: '上行确认',
    to_low_pct: -0.13, since: '2026-12-08', age_days: 6, chg_since: 0.03,
    dd250: -0.30, dd_bucket: '-40<dd<=-25', ret5: 0.01, ret20: 0.05, price: 10, change_pct: 0.02,
    amount: 2e8, turnover_rate: 3.0, boards: 0, limit_up: false, market_cap: 8e9,
    value: null,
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

function screened(
  p: Partial<LowPositionGrowthScreened> & Pick<LowPositionGrowthScreened, 'symbol' | 'name'>,
): LowPositionGrowthScreened {
  return {
    rank: 1, industry: '半导体', stage: 'bf_early', state: 'bottom_forming',
    gap_pp: 10.14, confirm_rise: 0.088, low_ref: 8.9, since: '2026-11-27', age_days: 14,
    price: 10, mcap: 8e9, amount: 2e8,
    rev_yoy: 0.261, ni_yoy: 0.216, rev_cagr_2y: 0.215, q_rev_yoy: 0.305, q_ni_yoy: 0.178,
    roe: 0.121, ocf_ni: 1.07, debt: 0.388, gm_delta: -0.022, rd_ratio: 0.051,
    pe_ttm: 16.1, peg: 0.74, pb: 1.95, fcf_yield: 0.004, pct3y: 0.25, dd250: -0.58,
    quality_score: 0.69, value_score: 0.78, core: true, good_company: true, good_price: true,
    composite: 0.737, growth_score: 0.7, quality_sub: 0.6, value_sub: 0.5, position_sub: 0.9,
    strict: false,
    ...p,
  }
}

const growthEntry: LowPositionGrowthTrackEntry = {
  id: '2026-12-16:000010.SZ', symbol: '000010.SZ', name: '优质一号', industry: '半导体',
  added_as_of: '2026-12-16', added_rank: 1, added_composite: 0.737,
  entry_state: 'bottom_forming', entry_stage: 'bf_early', entry_price: 10, entry_low: 8.9,
  entry_gap_pp: 10.14, status: 'tracking', status_reason: null, holding_days: 0,
  return_since: 0, last_eval_as_of: '2026-12-16',
  checks: [
    { key: 'low', label: '前低', ok: true, detail: '现价 10.00 ≥ 建仓前低 8.90' },
    { key: 'state', label: '状态', ok: true, detail: 'bottom_forming' },
  ],
}

const growth: LowPositionGrowth = {
  available: true, reason: null, stale: false, as_of: '2026-12-16', generated_at: '2026-12-18',
  version: 'growth-low-v1-20261218', config_hash: 'abc123def456',
  prereg_doc: 'docs/low-position-growth-prereg-20261218.md',
  universe: { label: '低位池（三段、非 ST）', n: 5 },
  funnel: [
    { key: 'pool', label: '低位池', n: 5, note: '三段、非 ST' },
    { key: 'tradeable', label: '可交易', n: 3, note: '非涨停 · 回撤≥10% · 成交额≥1亿' },
    { key: 'value', label: '估值上限', n: 2, note: 'PE_TTM 0~50' },
  ],
  screened_count: 2, strict_count: 1,
  screened: [
    screened({ symbol: '000010.SZ', name: '优质一号', rank: 1, composite: 0.737, strict: true }),
    screened({ symbol: '000011.SZ', name: '周期二号', rank: 2, industry: '工业金属', composite: 0.714, pct3y: 0.44, strict: false }),
  ],
  watchlist: [
    screened({ symbol: '000010.SZ', name: '优质一号', rank: 1, composite: 0.737, strict: true }),
    screened({ symbol: '000011.SZ', name: '周期二号', rank: 2, industry: '工业金属', composite: 0.714, pct3y: 0.44, strict: false }),
  ],
  template: {
    symbol: '002594.SZ', name: '比亚迪', state: 'downtrend', stage: null, gap_pp: 5.77,
    rev_yoy: -0.044, ni_yoy: -0.175, pe_ttm: 21.5, pb: 2.44, roe: 0.113,
    pct3y: 0.18, dd250: -0.307, in_low_pool: false, passes_gates: false,
  },
  gates: [
    { key: 'growth', label: '成长', rule: 'TTM 营收/净利同比 ≥15%' },
    { key: 'quality', label: '质量', rule: 'ROE≥10% · OCF/NI≥0.7' },
  ],
  weights: { growth: 0.35, quality: 0.3, value: 0.2, position: 0.15 },
  limits: {},
  watch_rule: 'composite 前 3（行业去重）',
  prereg: {
    passed: false,
    conclusion: '未通过：不接策略/监控；观察清单只用于跟踪与失效检验',
    rule: '两折均须满足：n≥60、信号日≥20、0.20% 成本净超额中位>0、净胜率>50%、0.30% 成本净超额中位>0',
    window: {
      start: '2023-10-09', end: '2026-12-17', sample_every: 5, horizon: 60,
      entry: 't+1 开盘买', exit: 't+1+60 交易日开盘卖', costs: [0.002, 0.003],
      benchmark: '同日同法全样本等权（open→open）', symbols_replayed: 5315, n_evals: 144, elapsed_s: 24,
    },
    overall: { n: 359, n_dates: 130, net_excess_median: -0.0552, net_excess_win: 0.384 },
    by_year: {},
    folds: [
      { name: '2025', n: 138, n_dates: 48, ret_median: 0.0035, net_excess_median: -0.0801,
        net_excess_win: 0.355, net_excess_median_03: -0.0811, passed: false, reasons: ['0.20% 成本净超额中位≤0'] },
      { name: '2026', n: 102, n_dates: 35, ret_median: -0.0889, net_excess_median: -0.0211,
        net_excess_win: 0.461, net_excess_median_03: -0.0221, passed: false, reasons: ['0.20% 成本净超额中位≤0'] },
    ],
    signal_count: 359, signal_dates: 130, prereg_doc: 'docs/low-position-growth-prereg-20261218.md',
  },
  tracking: { entries: [growthEntry], review_horizon: 60 },
  caveat: '观察清单 = 闸门内按 composite 降序取前 3 个行业互不重复的标的；不是买入判定。',
}

function normRow(p: Partial<LowPositionData['normalized']['screened'][number]> = {}) {
  return {
    rank: 2, symbol: '601666.SH', name: '平煤股份', industry: '煤炭开采加工', stage: 'bf_early',
    state: 'bottom_forming', gap_pp: 12.0, price: 7.58, mcap: 1.87e10, low_ref: 7.04, confirm_rise: 0.08,
    pe_ttm: 30.1, pb: 1.1, norm_pe: 9.1, norm_pb: 0.92, norm_roe: 0.101, norm_ocf_ni: 2.25,
    norm_fcf_yield: 0.036, cycle_pos: 0.30, norm_rev_cagr: 0.033, pos_year_ratio: 1.0, n_years: 10,
    rev_yoy: 0.149, q_rev_yoy: 0.497, q_ni_yoy: 15.18, ocf_ni: 2.1, debt: 0.65,
    pct3y: 0.08, dd250: -0.25, holders: 50878, holder_yoy: -0.42, holder_qoq_pct: -0.0094,
    q_gm: 0.25, q_gm_yoy: 0.03, gm_streak: 1, ni_accel: 0.2, rev_accel: 0.05,
    composite: 0.656, value_sub: 0.89, quality_sub: 0.42, growth_sub: 0.5, chips_sub: 0.67,
    direction_sub: 0.67,
    ...p,
  }
}

const normYongxing = normRow({
  rank: 1, symbol: '002756.SZ', name: '永兴材料', industry: '能源金属', price: 32.76, mcap: 1.77e10,
  low_ref: 30.50, confirm_rise: 0.14, norm_pe: 12.7, norm_roe: 0.189, norm_ocf_ni: 1.05, cycle_pos: 1.08,
  norm_rev_cagr: 0.099, pct3y: 0.19, dd250: -0.62, holders: 59140, holder_yoy: 0.125961, composite: 0.752,
})
const normWanhua = normRow({
  rank: 3, symbol: '600309.SH', name: '万华化学', industry: '化学制品', price: 69.0, mcap: 2.16e11,
  low_ref: 64.95, norm_pe: 16.1, cycle_pos: 1.42, holder_yoy: -0.0056, composite: 0.522,
})

const normTrackEntry: LowPositionData['normalized']['tracking']['entries'][number] = {
  id: '2026-12-18:002756.SZ', symbol: '002756.SZ', name: '永兴材料', industry: '能源金属',
  added_as_of: '2026-12-18', added_rank: 1, added_composite: 0.752, entered_as_of: '2026-12-18',
  entry_state: 'bottom_forming', entry_stage: 'bf_early', entry_price: 32.76, entry_low: 30.50,
  entry_gap_pp: 12.0, status: 'tracking', status_reason: null, holding_days: 0, return_since: 0,
  last_eval_as_of: '2026-12-18',
  checks: [
    { key: 'low', label: '前低', ok: true, detail: '现价 32.76 ≥ 观察前低 30.50' },
    { key: 'gate', label: '闸门', ok: true, detail: '仍在正常化闸门内' },
    { key: 'rank', label: '滞回', ok: true, detail: '排名 1 ≤ 6' },
    { key: 'chips', label: '筹码', ok: true, detail: '股东户数同比 +12.6%' },
  ],
}

const normalized: LowPositionData['normalized'] = {
  available: true, reason: null, stale: false, as_of: '2026-12-16', generated_at: '2026-12-18',
  version: 'norm-low-v2.2-20261223', config_hash: 'eee111fff222',
  prereg_doc: 'docs/low-position-normalized-prereg-v2.2-20261223.md',
  universe: { label: '低位池（三段、非 ST）', n: 5 },
  funnel: [
    { key: 'pool', label: '低位池', n: 5, note: '三段、非 ST' },
    { key: 'tradeable', label: '可交易', n: 3, note: '非涨停 · 回撤≥10% · 成交额≥1亿' },
    { key: 'history', label: '有 10 年账', n: 2, note: 'n_years≥7' },
    { key: 'position', label: '价格位置', n: 2, note: 'pct3y≤60%' },
  ],
  screened_count: 3,
  screened: [normYongxing, normRow(), normWanhua],
  watchlist: [normYongxing, normRow(), normWanhua],
  watch_state: {
    members: [
      { symbol: '002756.SZ', name: '永兴材料', industry: '能源金属', entered_as_of: '2026-12-18', last_rank: 1 },
      { symbol: '601666.SH', name: '平煤股份', industry: '煤炭开采加工', entered_as_of: '2026-12-18', last_rank: 2 },
    ],
  },
  hysteresis: { entry_rank: 3, exit_rank: 6, watch_n: 3 },
  gates: [
    { key: 'history', label: '历史与盈利', rule: '≥7 个有效年报 · 10 年均净利>0' },
    { key: 'value', label: '正常化估值', rule: '0 < 正常化 PE ≤25 · 周期位置 ≤1.75' },
    { key: 'hysteresis', label: '滞回榜单', rule: '进榜=闸门内按 composite 取前 3 个行业互不重复；出榜=闸门失败或排名>6' },
  ],
  weights: { value: 0.35, quality: 0.25, growth: 0.15, chips: 0.1, direction: 0.15 },
  limits: {},
  window: { years: 10, min_years: 7 },
  review_horizon: 60,
  watch_rule: '滞回：进榜=闸门内按 composite 取前 3 个行业互不重复；出榜=闸门失败或排名>6；每日复核',
  prereg: {
    passed: false,
    conclusion: '未通过：不接策略/监控；观察清单只用于观察',
    rule: '两折均须满足：n≥60、信号日≥20、0.20% 成本净超额中位>0、净超额胜率>50%、0.30% 成本净超额中位>0',
    window: {
      start: '2023-10-09', end: '2026-12-18', sample_every: 5, horizon: 60,
      entry: 't+1 开盘买', exit: 't+1+60 交易日开盘卖', costs: [0.002, 0.003],
      benchmark: '同日同法全样本等权（open→open）', symbols_replayed: 5315, n_evals: 144,
      dates_with_passers: 89, passers_per_date_median: 2, passers_per_date_max: 13,
      entries: 74, exits: 71, elapsed_s: 34,
    },
    overall: { n: 177, n_dates: 89, net_excess_median: -0.0235, net_excess_win: 0.446 },
    by_year: {},
    folds: [
      { name: '2025', n: 56, n_dates: 31, ret_median: 0.1337, net_excess_median: -0.0064,
        net_excess_win: 0.5, net_excess_median_03: -0.0074, passed: false,
        reasons: ['n<60', '0.20% 成本净超额中位≤0', '0.30% 成本净超额中位≤0', '净超额胜率≤50%'] },
      { name: '2026', n: 60, n_dates: 29, ret_median: -0.0444, net_excess_median: 0.022,
        net_excess_win: 0.517, net_excess_median_03: 0.021, passed: true, reasons: [] },
    ],
    signal_count: 177, signal_dates: 89, prereg_doc: 'docs/low-position-normalized-prereg-v2.2-20261223.md',
  },
  tracking: { entries: [normTrackEntry], review_horizon: 60 },
  caveat: 'v2.2 是事后规则：正常化 PE = 总市值 ÷ 10 年归母净利均值；预注册检验通过前只作观察。',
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
        kind: 'low_revert', bf_drop10: 0, window_end: '2026-12-17', complete: false },
    },
  },
  candidates: [
    cand({ symbol: '000003.SZ', name: '临界股份', stage: 'dt_ready', state: 'downtrend', state_label: '下行',
      gap_pp: 2, trigger_pct: 1.10 / 1.08 - 1, next_label: '转入底部形成',
      to_low_pct: -0.074, age_days: 7, dd250: -0.30, ret20: 0.05, industry: '半导体',
      value: { core: true, good_company: true, good_price: true, quality_score: 0.72,
        value_score: 0.70, roe: 0.13, pe_ttm: 12.5, pb: 1.3 } }),
    cand({ symbol: '000001.SZ', name: '涨停甲', stage: 'bf_early', limit_up: true, boards: 1,
      dd250: -0.50, industry: '半导体' }),
    cand({ symbol: '000007.SZ', name: '浅回撤庚', stage: 'bf_early', dd250: -0.05, industry: '银行' }),
    cand({ symbol: '000008.SZ', name: '早段己', stage: 'bf_early', dd250: -0.20, industry: '银行' }),
    cand({ symbol: '000002.SZ', name: '前夜乙', stage: 'bf_ready', gap_pp: 3, trigger_pct: 1.25 / 1.22 - 1,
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
  conditional: null,
  growth,
  normalized,
  value_screen: {
    available: true, as_of: '2026-12-16', quality_cut: 0.64, value_cut: 0.63,
    counts: { n_candidates: 5, core: 1, good_company: 2, good_price: 1, qv: 1, good_company_not_price: 1 },
    definitions: {},
    caveat: '体检列是描述性标签，不参与默认候选/排序。',
  },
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

/** 阶段分段按钮（文本以阶段名开头；观察卡按钮也含阶段名，但以股票名开头）。 */
function stageBtn(el: HTMLElement, label: string) {
  return Array.from(el.querySelectorAll('button')).find(b => (b.textContent ?? '').trim().startsWith(label))
}

async function choose(el: HTMLSelectElement | null, value: string) {
  if (!el) throw new Error('下拉框不存在')
  await act(async () => {
    el.value = value
    el.dispatchEvent(new Event('change', { bubbles: true }))
    await new Promise(r => setTimeout(r, 0))
  })
  await act(async () => { await new Promise(r => setTimeout(r, 20)) })
}

function byAria(el: HTMLElement, label: string): HTMLSelectElement {
  return el.querySelector(`select[aria-label="${label}"]`) as HTMLSelectElement
}

it('首屏是成长清单：观察卡、漏斗、预注册未通过与跟踪，参考区默认折叠', async () => {
  const el = await render()
  const text = el.textContent ?? ''
  expect(text).toContain('低位潜伏')
  expect(text).toContain('成长闸门通过')
  expect(text).toContain('观察清单')
  // 观察卡：四轴读数 + 失效线 + 跟踪状态 + 「3年低位」标注（不是入选条件）
  expect(text).toContain('优质一号')
  expect(text).toContain('周期二号')
  expect(text).toContain('营收 +26.1%')
  expect(text).toContain('ROE 12.1%')
  expect(text).toContain('PE 16.1')
  expect(text).toContain('3年分位 25%')
  expect(text).toContain('失效线：跌破')
  expect(text).toContain('跟踪中')
  expect(text).toContain('3年低位')
  expect(text).toContain('其中 3 年低位（pct3y≤30%）1 只')
  expect(text).toContain('（3年低位 1）')
  // 漏斗 + 比亚迪模板对照
  expect(text).toContain('低位池')
  expect(text).toContain('比亚迪')
  expect(text).toContain('你要买的是 2020–2023 年的它')
  // 预注册检验：未通过 → 仅观察
  expect(text).toContain('预注册检验：未通过')
  expect(text).toContain('仅观察，不接策略/监控')
  expect(text).toContain('-8.01%')
  expect(text).toContain('0.30% 成本净超额')
  // 跟踪记录：只增不删；今日清单卡之外的历史记录在这里
  expect(text).toContain('跟踪记录')
  expect(text).toContain('跟踪中 1 条记录')
  expect(text).toContain('失效线未触发（2 项检查）')
  // 周期正常化（v2.2）：10 年正常化盈利 + 盈利方向第五维 + 滞回 + 纸面跟踪；预注册未通过 → 仅观察
  expect(text).toContain('周期正常化清单（v2.2）')
  expect(text).toContain('永兴材料')
  expect(text).toContain('平煤股份')
  expect(text).toContain('万华化学')
  expect(text).toContain('正常化估值')
  expect(text).toContain('PE 12.7')
  expect(text).toContain('周期位置 1.08×')
  expect(text).toContain('v2.2 预注册检验：未通过')
  expect(text).toContain('盈利方向')
  expect(text).toContain('方向分 0.67')
  expect(text).toContain('毛利率同比 +3.0pp')
  expect(text).toContain('n<60')
  expect(text).toContain('有 10 年账')
  expect(text).toContain('滞回')
  expect(text).toContain('纸面跟踪')
  expect(text).toContain('检查 4 项，未触发失效线')
  // 参考区仍渲染（可搜），默认折叠；条件基线缺失 → 展开显示「未验证」
  expect(text).toContain('市场五态时钟')
  expect(text).toContain('上证指数')
  expect(text).toContain('顶部形成')
  expect(text).toContain('中证500')
  expect(text).toContain('全市场个股五态')
  expect(text).toContain('50.5%')
  expect(text).toContain('最近底部放量事件')
  expect(text).toContain('成立')
  expect(text).toContain('H2 早批 20 个自然日翻回率')
  expect(text).toContain('3.8%')
  expect(text).toContain('窗口未满')
  // 默认阶段 = 左侧临界（候选池在参考区里，仍在 DOM）
  expect(text).toContain('临界股份')
  expect(text).toContain('距转入底部形成')
  expect(text).toContain('2.00pp')
  // gap 2pp 是反弹距离；价格再涨 = 1.10/1.08 − 1 ≈ +1.85%（不是 gap/100 的 +2.00%）
  expect(text).toContain('再涨 +1.85%')
  expect(text).toContain('前低参考')
  // 质量/估值体检列（描述性，不改变默认候选/排序）
  expect(text).toContain('质量/估值体检')
  expect(text).toContain('不参与默认候选/排序')
  expect(text).toContain('质量分 0.72')
  expect(text).toContain('好公司')
  expect(text).toContain('好价格')
  expect(text).toContain('PE 12.5')
  expect(text).toContain('质量 / 估值体检')
  expect(text).toContain('估值分 0.70')
  expect(text).toContain('市值 80.00亿')
  // 历史基线（参考区）
  expect(text).toContain('参考 · 历史基线（五态分段回放）')
  expect(text).not.toContain('尚未回放基线')
  expect(text).toContain('每 5 个交易日抽样一天')
  // 折叠区：v2「怎么筛的」+ 参考区 4 个 + 条件基线缺失 → 展开显示「未验证」
  const details = Array.from(el.querySelectorAll('details'))
  expect(details.length).toBe(6)
  expect(details[0].open).toBe(false) // v2 怎么筛的
  expect(details[1].open).toBe(false) // 全量潜伏候选池
  expect(details[2].open).toBe(false) // 市场五态时钟
  expect(details[3].open).toBe(false) // 历史基线
  expect(details[4].open).toBe(true) // 条件基线（缺失 → 展开显示未验证）
  expect(details[5].open).toBe(false) // 口径
  const summaries = Array.from(el.querySelectorAll('summary')).map(s => s.textContent ?? '')
  expect(summaries[0]).toContain('怎么筛的（v2.2）')
  expect(summaries[1]).toContain('三阶段 5 只')
  expect(summaries[3]).toContain('20 日中位 +2.58%')
  expect(summaries[3]).toContain('2026 年 -0.09% / 49.2%')
  expect(summaries[4]).toContain('尚未回放')
  expect(text).toContain('不是买入判定')
})

it('成长清单缺失时给出生成命令，不补零', async () => {
  vi.spyOn(api, 'lowPosition').mockResolvedValue({
    ...fixture,
    growth: { ...growth, available: false, reason: 'data/low_position/growth.json 缺失或不可读' },
  })
  const el = await render()
  const text = el.textContent ?? ''
  expect(text).toContain('成长低位清单尚未生成')
  expect(text).toContain('low_position_growth.py')
  expect(text).toContain('data/low_position/growth.json 缺失或不可读')
  // 参考区仍可用
  expect(text).toContain('临界股份')
})

it('成长清单落后于五态日时提示盘后任务自动更新，不跨日展示', async () => {
  vi.spyOn(api, 'lowPosition').mockResolvedValue({
    ...fixture,
    growth: { ...growth, stale: true, as_of: '2026-12-15' },
  })
  const el = await render()
  expect(el.textContent).toContain('成长清单落后于五态日')
  expect(el.textContent).toContain('盘后清单任务')
})

it('切到早段后，默认排除今日涨停与回撤<10% 的票；取消勾选可看涨停票', async () => {
  const el = await render()
  await click(stageBtn(el, '底部早段'))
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
  await click(stageBtn(el, '底部早段'))
  const bank = Array.from(el.querySelectorAll('button')).find(b => (b.textContent ?? '').trim() === '银行')
  expect(bank).toBeTruthy()
  await click(bank)
  const text = el.textContent ?? ''
  expect(text).toContain('早段己')
  expect(text).not.toContain('临界股份')
  // 行业下拉是唯一筛选状态：点选后回填下拉，并在行业表标出「筛选中」
  expect(byAria(el, '按行业筛选').value).toBe('银行')
  expect(text).toContain('筛选中')
})

it('筛选可一键重置：回撤/涨停/行业恢复默认，阶段保持不变', async () => {
  const el = await render()
  await click(stageBtn(el, '底部早段'))
  // 回撤切到全部：浅回撤庚出现（涨停甲仍被排除）
  await choose(byAria(el, '按 250 日回撤筛选'), 'all')
  let text = el.textContent ?? ''
  expect(text).toContain('浅回撤庚')
  expect(text).not.toContain('涨停甲')
  expect(text).toContain('重置筛选')
  // 取消排除今日涨停：涨停甲出现
  const checkbox = el.querySelector('input[type="checkbox"]') as HTMLInputElement | null
  await click(checkbox)
  expect(el.textContent ?? '').toContain('涨停甲')
  // 点行业表写入行业筛选
  const bank = Array.from(el.querySelectorAll('button')).find(b => (b.textContent ?? '').trim() === '银行')
  await click(bank)
  expect(byAria(el, '按行业筛选').value).toBe('银行')
  // 重置：回撤 ≥10%、排除涨停、行业清空；阶段不变
  await click(button(el, '重置筛选'))
  text = el.textContent ?? ''
  expect(text).toContain('早段己')
  expect(text).not.toContain('涨停甲')
  expect(text).not.toContain('浅回撤庚')
  expect(button(el, '重置筛选')).toBeUndefined()
  expect(byAria(el, '按 250 日回撤筛选').value).toBe('10')
  expect(byAria(el, '按行业筛选').value).toBe('')
  expect((el.querySelector('input[type="checkbox"]') as HTMLInputElement).checked).toBe(true)
})

it('gap 为负时显示「已越过确认线」，不显示负的再涨幅度', async () => {
  const el = await render()
  await click(stageBtn(el, '确认前夜'))
  const text = el.textContent ?? ''
  expect(text).toContain('越线壬')
  expect(text).toContain('已越过上行确认')
  expect(text).toContain('2.00pp')
  expect(text).toContain('待次日确认')
  expect(text).not.toContain('再涨 -2.00%')
})

it('条件基线与预注册检验：未通过时不接策略/监控，H2 翻档可切换', async () => {
  const cond = {
    generated_at: '2026-12-17T12:00:00',
    window: {
      start: '2023-10-09', end: '2026-12-16', sample_every: 5, theta: 0.25,
      h2_horizon_calendar_days: 20, h2_active_age_td: 30, base_cost: 0.002,
      costs: [0.001, 0.002, 0.003], symbols_st_skipped: 198, elapsed_s: 20.7,
    },
    definitions: {},
    conditional: {
      dt_ready: {
        index_sse: {
          top_forming: {
            '20': { fwd: stat(0.0344, 0.63, 4819), excess: stat(0.02, 0.55, 4819), n_dates: 120, n_waves: 0 },
          },
        },
        h2: {
          low_revert: {
            '20': { fwd: stat(0.0115, 0.537, 3024), excess: stat(0.005, 0.5, 3024), n_dates: 120, n_waves: 9 },
          },
        },
      },
    },
    combos: {
      dt_liq: {
        description: '左侧临界 + 成交额≥1亿 + 非涨停',
        periods: {
          '2026': {
            n: 3703, n_dates: 124,
            gross: stat(-0.0073, 0.469, 3703) as never,
            costs: { '0.002': { gross_median: -0.0073, net_median: -0.0093, net_win: 0.4688,
              net_excess_median: -0.0242, net_excess_win: 0.4121 } },
          },
        },
      },
    },
    walk_forward: [
      { name: '2025', selected: 'bf_early_early', description: '底部早段 + 早批',
        test: { n: 5079, n_dates: 144, gross_median: 0.0306, gross_mean: 0.03, gross_win: 0.63,
          excess_median: -0.0237, excess_win: 0.367, net_median: 0.0286, net_win: 0.6332,
          net_excess_median: -0.0257, net_excess_win: 0.367 },
        test_cost_030: { n: 5079, n_dates: 144, gross_median: 0.0306, gross_mean: 0.03, gross_win: 0.63,
          excess_median: -0.0237, excess_win: 0.367, net_median: 0.0276, net_win: 0.6283,
          net_excess_median: -0.0267, net_excess_win: 0.3637 },
        passed: false, reasons: ['base cost 净超额中位 ≤0', 'cost 0.30% 净超额中位 ≤0'] },
    ],
    decision: { passed: false, rule: '两折均需 n≥200 且净超额中位>0', conclusion: '未通过：不接策略/监控，只保留观察池与条件基线' },
    caveat: '描述性证据，非显著性结论。',
  } as unknown as LowPositionConditional
  vi.spyOn(api, 'lowPosition').mockResolvedValue({ ...fixture, conditional: cond })
  const el = await render()
  let text = el.textContent ?? ''
  expect(text).toContain('条件基线与旧预注册检验')
  expect(text).toContain('预注册检验：未通过')
  expect(text).toContain('不接策略/监控')
  expect(text).toContain('顶部形成')
  // 参考区默认折叠；摘要行常显旧预注册结论；口径也折叠
  const details = Array.from(el.querySelectorAll('details'))
  expect(details.length).toBe(6)
  expect(details.every(d => !d.open)).toBe(true)
  const summaries = Array.from(el.querySelectorAll('summary')).map(s => s.textContent ?? '')
  expect(summaries.some(s => s.includes('旧预注册检验：未通过 · 不接策略/监控'))).toBe(true)
  expect(summaries.some(s => s.includes('参考 · 历史基线'))).toBe(true)
  // 展开后条件维度仍可切换
  await click(button(el, 'H2 翻档'))
  text = el.textContent ?? ''
  expect(text).toContain('低翻回（≤15%）')
})

it('条件基线缺失显示未验证，不补零', async () => {
  const el = await render()
  expect(el.textContent).toContain('尚未回放条件基线与预注册检验')
  expect(el.textContent).toContain('conditional.json')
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
