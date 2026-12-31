// 后端 API 客户端 — 全项目统一入口
//
// Dev: Vite 按启动脚本解析出的 BACKEND_HOST/BACKEND_PORT 代理 /api
// Prod:同源(FastAPI 托管前端 dist)

import { toast } from '@/components/Toast'

const BASE = ''

type RequestOptions = RequestInit & {
  responseType?: 'json' | 'blob'
  /** 为 true 时不弹错误 toast（由调用方自行汇总提示，如多图串行队列） */
  quiet?: boolean
  /** 请求超时毫秒数; null 关闭。默认 30s — 后端依赖 polars, 偶发挂起时无超时
   *  会占满浏览器同源连接池, 拖垮整页所有请求 (表现为全部排队"已停止")。 */
  timeoutMs?: number | null
}

export class ApiError extends Error {
  readonly status: number

  constructor(message: string, status: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

/**
 * 把浏览器 fetch 抛出的裸网络错误文案翻译成可操作的提示。
 * 各浏览器文案不同: Chrome "Failed to fetch" / Safari "network error" / "Load failed"。
 * 典型根因: 后端等 AI 首包期间流式连接被代理/网关按空闲超时切断, 或 AI 服务繁忙。
 */
export function friendlyStreamError(message: string | undefined | null): string {
  if (!message) return ''
  if (/failed to fetch|network error|load failed|networkerror/i.test(message)) {
    return '网络连接中断: 通常是 AI 服务繁忙, 或代理/网关超时切断了长连接, 请重试'
  }
  return message
}

const DEFAULT_REQUEST_TIMEOUT_MS = 30_000
/** 同步计算型接口 (回测/筛选等) 的放宽超时: 合法耗时可能远超轮询类接口。 */
const COMPUTE_REQUEST_TIMEOUT_MS = 300_000
/** 指数日K：冷盘读取近 330 个日分区在容器内实测 41–45s；后端已加预热/缓存，
 *  这里仍给冷启动留余量，别让默认 30s 先把仍在计算的请求 abort 掉。 */
const INDEX_DAILY_TIMEOUT_MS = 90_000
/** 扩展数据拉取类长请求: 跟随后端配置的单次超时 (timeoutSeconds, 默认 30s) + 10s 解析/写盘缓冲。
 *  浏览器端 fetch 默认 30s abort 会先于后端超时触发, 大响应接口 (如全量集合竞价
 *  /day, 后端超时 120s) 必须把这层同步放宽。 */
const extPullTimeoutMs = (timeoutSeconds?: number) => (timeoutSeconds ?? 30) * 1000 + 10_000

async function request<T>(path: string, init?: RequestOptions): Promise<T> {
  const { quiet, responseType = 'json', timeoutMs = DEFAULT_REQUEST_TIMEOUT_MS, ...fetchInit } = init ?? {}
  const isFormData = fetchInit.body instanceof FormData
  const headers: Record<string, string> = {}
  if (!isFormData) headers['Content-Type'] = 'application/json'
  // 合并调用方传入的 headers (此前会被整体覆盖丢弃)
  Object.assign(headers, fetchInit.headers as Record<string, string> | undefined)
  // 自带 signal 的调用方 (上传/串行队列) 由其自行控制中止; 其余走默认超时。
  const ctl = timeoutMs == null || fetchInit.signal ? undefined : new AbortController()
  const timeoutSeconds = Math.round((timeoutMs ?? DEFAULT_REQUEST_TIMEOUT_MS) / 1000)
  let timer: number | undefined
  if (ctl && timeoutMs != null) timer = window.setTimeout(() => ctl.abort(), timeoutMs)
  let res: Response
  try {
    res = await fetch(`${BASE}${path}`, {
      ...fetchInit,
      headers,
      ...(ctl ? { signal: ctl.signal } : {}),
    })
  } catch (err) {
    if (ctl && err instanceof DOMException && err.name === 'AbortError') {
      const msg = `请求超时（${timeoutSeconds}s）· ${path.split('?')[0]}`
      if (!quiet) toast(msg, 'error')
      throw new ApiError(msg, 0)
    }
    throw err
  } finally {
    if (timer !== undefined) window.clearTimeout(timer)
  }
  if (!res.ok) {
    let detail = ''
    let code = ''
    try {
      const j = JSON.parse(await res.text())
      code = typeof j.code === 'string' ? j.code : ''
      const raw = j.detail ?? j.message ?? ''
      if (Array.isArray(raw)) {
        // FastAPI 422 校验错误: [{type, loc, msg, input}, ...] → 取 msg 拼接
        detail = raw.map((e: any) => e?.msg || String(e)).join('; ')
      } else if (typeof raw === 'string') {
        detail = raw
      } else if (raw && typeof raw === 'object') {
        detail = JSON.stringify(raw)
      }
    } catch { /* ignore */ }
    const msg = detail || `${res.status} ${res.statusText}`
    // 401 (未登录/会话过期) 不弹 toast — 由全局认证拦截器统一跳登录页, 避免刷屏
    // daily_integrity (409) 也不弹: 它是一个**状态**而不是一次失败, 顶部横幅
    // 已经常驻说明; 轮询型接口每 2s 命中一次会把屏幕刷满同样的红条。
    const stateOnly = code === 'daily_integrity'
    if (res.status !== 401 && !stateOnly && !quiet) toast(msg, 'error')
    throw new ApiError(msg, res.status)
  }
  return (responseType === 'blob' ? res.blob() : res.json()) as Promise<T>
}

// ===== Capabilities =====
export interface CapabilityLimits {
  rpm: number | null
  batch: number | null
  subscribe: number | null
}

export interface CapabilitiesResponse {
  label: string
  capabilities: Record<string, CapabilityLimits>
}

// ===== Financials =====
export interface FinancialStatus {
  available: boolean
  tables: Record<string, { rows: number; symbols: number }>
  last_sync: Record<string, string>
  /** 服务端是否正在同步(手动触发)——驱动"同步中"UI 并防重复点击 */
  syncing?: boolean
}

export interface FinancialMetricRecord {
  symbol?: string
  period_end: string
  announce_date?: string | null
  eps_basic?: number | null
  eps_diluted?: number | null
  bps?: number | null
  ocfps?: number | null
  roe?: number | null
  roe_diluted?: number | null
  roa?: number | null
  gross_margin?: number | null
  net_margin?: number | null
  debt_to_asset_ratio?: number | null
  revenue_yoy?: number | null
  net_income_yoy?: number | null
  operating_cash_to_revenue?: number | null
  inventory_turnover?: number | null
  [key: string]: any
}

export interface FinancialIncomeRecord {
  symbol?: string
  period_end: string
  announce_date?: string | null
  revenue?: number | null
  operating_cost?: number | null
  operating_profit?: number | null
  total_profit?: number | null
  net_income?: number | null
  net_income_attributable?: number | null
  basic_eps?: number | null
  diluted_eps?: number | null
  [key: string]: any
}

export interface FinancialBalanceSheetRecord {
  symbol?: string
  period_end: string
  announce_date?: string | null
  total_assets?: number | null
  total_current_assets?: number | null
  cash_and_equivalents?: number | null
  total_liabilities?: number | null
  total_equity?: number | null
  equity_attributable?: number | null
  [key: string]: any
}

export interface FinancialCashFlowRecord {
  symbol?: string
  period_end: string
  announce_date?: string | null
  net_operating_cash_flow?: number | null
  net_investing_cash_flow?: number | null
  net_financing_cash_flow?: number | null
  capex?: number | null
  net_cash_change?: number | null
  [key: string]: any
}

export interface FinancialSharesRecord {
  symbol?: string
  period_end: string
  announce_date?: string | null
  total_shares?: number | null
  float_shares?: number | null
  [key: string]: any
}

/** AI 财务分析历史报告 */
export interface AiFinancialReport {
  id: string
  symbol: string
  name: string
  focus: string
  content: string
  periods?: number
  summary?: string
  created_at: string
}

// ===== 个股分析 =====
export type LevelType = 'sr' | 'pivot' | 'extreme' | 'boll' | 'keltner_s' | 'keltner_m' | 'keltner_l' | 'atr_stop' | 'gap' | 'fib' | 'round'

export interface PriceLevel {
  value: number
  label: string
  type: LevelType
  side: 'resistance' | 'support' | 'neutral'
  strength?: 'strong' | 'medium' | 'weak'
  /** 档位(仅 pivot 有):0=P, 1=R1/S1, 2=R2/S2, 3=R3/S3。前端按"显示到第几档"过滤。 */
  rank?: number
}

/** 带状曲线指标(布林带/Keltner/ATR)的每日时间序列,与 dates 对齐。 */
export interface LevelSeries {
  boll?: { upper: (number | null)[]; lower: (number | null)[]; mid?: (number | null)[] }
  keltner_s?: { upper: (number | null)[]; lower: (number | null)[] }
  keltner_m?: { upper: (number | null)[]; lower: (number | null)[] }
  keltner_l?: { upper: (number | null)[]; lower: (number | null)[] }
  atr?: { stop_loss: (number | null)[]; take_profit: (number | null)[] }
}

/**
 * 筹码分布（换手率衰减模型的完整输出）。
 *
 * 与 `levels.sr` 共用后端同一个 `_chip_weights` 内核 —— 分布图最高的那根柱
 * 与 K 线上的 POC 线必然是同一个价位。所有字段都是 close/volume/turnover 的
 * 确定性函数：它描述「成本在哪里」，不预测「会涨到哪」。
 */
export interface ChipDistribution {
  /** 桶中心价，升序 */
  prices: number[]
  /** 该桶筹码占比（与 prices 等长，合计 1） */
  weights: number[]
  /** 筹码最重的价位 */
  poc: number
  /** 筹码加权平均成本 */
  avg_cost: number
  close: number
  /** 现价及以下的筹码占比 —— 获利盘 */
  profit_ratio: number
  /** 现价以上的筹码占比 —— 套牢盘（上方供给） */
  trapped_ratio: number
  /** 90% 筹码价格带宽度 / 中位价，越小越集中；样本不足时为 null */
  concentration: number | null
  /** 现价 +5% / +10% / +20% 以内的套牢盘占比 */
  overhead: { p5: number; p10: number; p20: number }
  span: { low: number; high: number }
  lookback: number
}

export interface StockLevels {
  levels: Record<LevelType, PriceLevel[]>
  chip?: ChipDistribution | null
  close: number | null
  summary: string
  symbol: string
  /** dates 与 series 对齐;前端按自身 rows 的日期映射,缺失填 null */
  dates?: string[]
  series?: LevelSeries
}

// ===== 股东结构 / 抛压象限 =====

/** 单期股东户数。chg_* 为比例（0.12 = +12%），null 表示该期没有上期可比。 */
export interface HolderPeriod {
  period_end: string
  notice_date: string | null
  holder_num: number | null
  chg_q: number | null
  chg_yoy: number | null
  /** 户均持股市值，万元 */
  avg_mcap: number | null
  /** 户数同比在**同报告期全市场**的横截面分位（0-1，越大＝户数增得越多） */
  pct_yoy: number | null
}

export interface TopFloatHolder {
  rank: number | null
  name: string
  /** 占流通股比例（0-1） */
  ratio: number | null
  is_org: boolean
  type: string | null
  /** 股数变化：数字字符串 = 增减股数；「不变」/「新进」为文本 */
  change: string | null
}

export interface LiftEvent {
  free_date: string
  days_to: number
  pct_of_float: number | null
  pct_of_total: number | null
  /** 解禁市值，亿元 */
  mcap_yi: number | null
  shares_type: string | null
}

/** 象限的实测表现。数字来自回测产出（data/shareholder/quadrant_stats.json）。 */
export interface QuadrantStats {
  label: string
  /** 未来 20 日相对全市场等权的超额，bp */
  bp: number
  t: number
  win: number
  avg_n: number
}

// ===== 买点体检 =====

/** 单个判据条件（多头 C1~C4 / 空头 R1~R3）。 */
export interface EntryCheck {
  id: string
  label: string
  value?: number | null
  hit: boolean
  detail: string
}

/** 一档的历史表现。数字来自 data/entry_check/stats.json（回测产出）。 */
export interface EntryTierStat {
  label?: string
  n: number
  share?: number
  /** 未来 20 日胜率（绝对收益 > 0） */
  win: number
  win_delta_pp: number
  med: number
  q10: number
  /** 暴跌率：未来 20 日跌幅 > 10% 的占比 */
  crash: number
  crash_delta_pp: number
  pl?: number | null
}

export interface EntryStatsMeta {
  criteria?: string
  sample?: string
  n_dates?: number
  n_rows?: number
  fwd_days?: number
  return_basis?: string
  thresholds?: Record<string, unknown>
  generated_by?: string
  honest_note?: string
}

export interface EntryJournalTier {
  n: number
  win?: number
  crash?: number
  mean?: number
}

export interface EntryJournal {
  criteria: string
  total: number
  settled: number
  pending: number
  tiers: Record<string, EntryJournalTier>
  symbol_history: { as_of: string; tier: string; fwd20: number | null; settled_on: string | null }[]
  symbol_settled: number
  recorded_now?: boolean
}

/**
 * 买点体检结果。
 *
 * 它是**风险档位**，不是买入信号：低风险档历史胜率 51.0%（基准 47.35%），
 * 中位 +0.3%；真正的价值在暴跌率（9.7% vs 基准 17.6%）。
 * `calibrated=false` 表示 stats.json 缺失，此时页面不显示任何历史数字。
 */
export interface EntryPointState {
  turnover_pct: number | null
  vol_pct: number | null
  rev_pct: number | null
  holder_pct: number | null
  turnover_abs?: number | null
  ann_vol_abs?: number | null
  ret20_abs?: number | null
}

export interface EntryPointVerdict {
  tier: 'low' | 'mid' | 'high'
  bull_hits: number
  bear_hits: number
  checks: EntryCheck[]
  risks: EntryCheck[]
  missing: string[]
  criteria: string
}

/**
 * 判别联合：`available=false` 时没有 verdict/state/journal。
 *
 * 写成联合而不是"全可选"，是为了让前端**无法**在不可用的情况下读到档位字段 ——
 * 接口失败时最危险的行为是页面上残留一个上一次的「低风险」。
 */
export type EntryPoint =
  | {
      available: false
      symbol: string
      calibrated: false
      reason?: string | null
    }
  | {
      available: true
      symbol: string
      as_of: string
      calibrated: boolean
      state: EntryPointState
      verdict: EntryPointVerdict
      tier_label: string
      stats: {
        base: EntryTierStat | null
        tier: EntryTierStat | null
        all_tiers: Record<string, EntryTierStat> | null
        stability: { years: number; win_below_base: number; crash_worse_than_base: number } | null
        meta: EntryStatsMeta | null
      }
      journal: EntryJournal
    }

export interface ShareholderProfile {
  symbol: string
  available: boolean
  reason: string | null
  holder: {
    latest: HolderPeriod | null
    trend: HolderPeriod[]
    percentile_basis: string
  }
  top_float: { period_end: string | null; rows: TopFloatHolder[]; org_ratio: number | null }
  lift: LiftEvent[]
  pressure: {
    turnover_pct: number | null
    holder_pct: number | null
    as_of: string
    turnover_window: number
    quadrant: {
      key: string | null
      label: string
      stats: QuadrantStats | null
      /** 四格全量，供对比；当前格在 key 里 */
      all: Record<string, QuadrantStats> | null
    }
    stats_meta: {
      sample?: string
      n_dates?: number
      avg_stocks_per_date?: number
      fwd_days?: number
      return_basis?: string
      split?: string
    } | null
  }
}

export interface AiStockReport {
  id: string
  symbol: string
  name: string
  focus: string
  content: string
  summary?: string
  close?: number | null
  levels?: Record<LevelType, PriceLevel[]>
  created_at: string
}

/** 简称轨迹：观测到的事实，不是公告（改名落在 (after, before] 之间）。 */
export interface StockNameHistory {
  symbol: string
  observations: { date: string; name: string }[]
  bands: { name: string; first_seen: string; last_seen: string; n: number }[]
  changes: { from: string; to: string; after: string; before: string; gap_days: number | null }[]
  renamed: boolean
  /** 维表当前简称（独立来源，不参与观测合并） */
  current: string | null
  source: 'dragon_tiger_snapshots'
  snapshots: number
}

/** 退市红线状态：triggered 已触发 / counting 已越线在累计天数 / near 接近 / safe 安全 / unknown 数据不足 */
export type RiskGateStatus = 'triggered' | 'counting' | 'near' | 'safe' | 'unknown'

/** 一条退市红线的当前值、阈值与已连续天数。 */
export interface RiskGate {
  id: string
  label: string
  /** 规则原文，例如「连续 20 个交易日收盘价均低于 1.00 元」 */
  rule: string
  status: RiskGateStatus
  value: number | null
  threshold: number | null
  /** 距阈值的百分比；正=余量，负=已越线 */
  distance_pct: number | null
  streak: number | null
  streak_limit: number | null
  detail: string
}

/** 个股退市红线诊断（面值 / 市值 / 净资产 / 净利润与营收）。 */
export interface StockRiskGuard {
  symbol: string
  name: string | null
  board: string
  is_st: boolean
  st_kind: '*ST' | 'ST' | ''
  /** 最后一个有行情的交易日 */
  as_of: string | null
  gates: RiskGate[]
  /** 口径与样本缺口声明。必须展示，不能折叠 —— 它说明哪些结论不能下 */
  caveats: string[]
  counts: {
    verdict?: string
    equity_trend?: string
  }
}

/** 个股分析图表的取数结果：本地段 + （必要时）上游前复权段，分段标注来源。 */
export interface ChartSegment {
  start: string
  end: string
  source: 'local' | 'upstream'
  n: number
}

export interface ChartSeries extends KlineDailyResponse {
  /** 维表里有没有这只票（区分"票不存在"与"这段没K线"） */
  known?: boolean
  segments?: ChartSegment[]
  coverage?: {
    local_first: string | null
    local_last: string | null
    requested_start: string
    requested_end: string
  }
  upstream?: {
    attempted: boolean
    fetched_rows?: number
    first?: string | null
    last?: string | null
    error?: string | null
    clamped?: boolean
    elapsed_ms?: number
    cached?: boolean
  }
}

// ===== Kline =====
/**
 * 分时接口返回空 rows 时的病因。前四档是「这次没拉到」(可重试), 后三档是
 * 「这个源就给不出」(换源/换日才有意义)。混成一句「数据源未提供」的后果:
 * 通道异常被当成能力缺失, 用户去配置里换源, 而正确动作是点重试。
 */
export type MinuteNoneReason =
  | 'provider_call_failed'
  | 'provider_unavailable'
  | 'provider_no_dataset'
  | 'provider_bad_datetime'
  | 'no_minute_capability'
  | 'provider_no_rows'
  | 'no_rows'

/** 该 reason 是否值得当场重试 (通道/依赖类) */
export function minuteNoneRetryable(reason?: MinuteNoneReason): boolean {
  return (
    reason === 'provider_call_failed' ||
    reason === 'provider_unavailable' ||
    reason === 'provider_bad_datetime' ||
    reason === 'no_rows'
  )
}

export interface MinuteKlineRow {
  datetime: string
  /** 分钟开盘价; 部分数据源历史日无真实分钟 open, 为 null */
  open: number | null
  high: number
  low: number
  close: number
  volume: number
  amount: number | null
}

export interface MinuteKlineSession {
  date: string
  prev_close: number | null
  rows: MinuteKlineRow[]
}

/** 分钟数据缺口体检的一行: 某标的某交易日分钟 K 不完整 */
export interface MinuteGapRow {
  symbol: string
  date: string
  actual_bars: number
  expected_bars: number
  missing_bars: number
  /** 现有数据的首/末分钟 (HH:MM), 用于显示"仅到 13:49" */
  first_time: string | null
  last_time: string | null
}

export interface PriceLimitInfo {
  rate: number
  limit_up: number | null
  limit_down: number | null
  /** 注册制新股上市初期无涨跌幅窗口内为 true: 不画涨跌停带, y 轴按实际数据自适应 */
  no_limit?: boolean
  source: 'rule' | 'instrument'
}

export interface KlineRow {
  symbol?: string
  date: string
  open: number
  high: number
  low: number
  close: number
  volume?: number
  change_pct?: number
  ma5?: number | null
  ma20?: number | null
  ma60?: number | null
  macd_dif?: number | null
  macd_dea?: number | null
  macd_hist?: number | null
  rsi_14?: number | null
  vol_ratio_5d?: number | null
  [key: string]: any
}

export interface KlineDailyResponse {
  symbol: string
  name?: string
  stock_info?: { name?: string; total_shares?: number; float_shares?: number; ext?: Record<string, unknown> }
  rows: KlineRow[]
  source?: string
  /** 本地读失败时后端改为上游实时拉取，并把这个原因带回来（不是"慢"，是读了另一份口径） */
  degraded_reason?: string
}

export interface KlineDailyLatestResponse {
  symbol: string
  row: KlineRow | null
  source: 'live' | 'none'
}

// ===== Watchlist =====
export interface WatchlistEntry {
  symbol: string
  added_at: string
  note?: string
  name?: string | null
  /** 所属分组 id 列表 (同一标的可属于多个分组; 空数组=未分组) */
  group_ids?: string[]
}

export type WatchlistGroupColor =
  | 'sky'
  | 'blue'
  | 'indigo'
  | 'violet'
  | 'fuchsia'
  | 'rose'
  | 'orange'
  | 'amber'
  | 'lime'
  | 'emerald'
  | 'teal'
  | 'cyan'

export interface WatchlistGroup {
  id: string
  name: string
  color: WatchlistGroupColor
}

export interface WatchlistImportCandidate {
  code: string
  symbol: string | null
  name: string | null
  matched: boolean
  already_in_watchlist: boolean
}

export interface WatchlistImportResult {
  provider: string
  codes: string[]
  candidates: WatchlistImportCandidate[]
  matched_count: number
  unmatched_count: number
}

export interface Quote {
  symbol: string
  price?: number
  pct?: number
  close?: number
  change_pct?: number
  [key: string]: any
}

export interface IndexInstrument {
  symbol: string
  name?: string | null
  code?: string | null
  asset_type?: 'index'
  [key: string]: any
}

export interface IndexQuote {
  symbol: string
  name?: string | null
  last_price?: number | null
  close?: number | null
  prev_close?: number | null
  change_pct?: number | null
  change_amount?: number | null
  open?: number | null
  high?: number | null
  low?: number | null
  volume?: number | null
  amount?: number | null
  timestamp?: number | null
  [key: string]: any
}

// ===== Screener =====
export interface ScreenerStrategy {
  id: string
  name: string
  description: string
  source?: string
  /** 支持的周期, 如 ['1d'] / ['1m'] (分钟策略) */
  timeframes?: string[]
}

export interface StrategyLoadError {
  file: string
  error: string
}

export interface ScreenerResult {
  as_of: string
  strategy: string | null
  rows: any[]
  total: number
  elapsed_ms: number
  /** 数据不足/暖机不足提示 (#303); 随结果与盘后缓存返回 */
  warnings?: string[]
}

export interface ScreenerResultSummary {
  total: number
  as_of: string
  /** 渐进式 run_all 写入的计算时间戳 (Unix ms); 监控实时叠加等来源无此字段 */
  computed_at?: number | null
}

export interface ScreenerCachedSummary {
  as_of: string | null
  results: Record<string, ScreenerResultSummary>
  today_ever_counts: Record<string, number>
  updated_at: number | null
  /** 分钟策略后台批量计算中尚未完成的策略 (结果不落盘, 由 handle 快照合入) */
  minute_pending?: string[]
}

/** run_all 渐进式返回: 快策略已算完, 慢策略后台继续算 */
export interface ScreenerRunAllSummary {
  as_of: string | null
  results: Record<string, ScreenerResultSummary>
  /** 尚未算完的策略 (后台继续, 逐个写入缓存) */
  pending?: string[]
  /** 全部算完时为 true */
  complete?: boolean
  /** 后台执行出错时的错误信息 (部分结果仍会返回) */
  error?: string | null
  /** 逐策略执行失败信息: { strategy_id: message } */
  errors?: Record<string, string>
  /** 本次执行起点 (Unix ms, 后端时钟), 用于判断缓存结果是否属于本轮 */
  started_at?: number | null
  /** 已跳过的失效策略 ID (策略池残留, 前端应从池中移除) */
  skipped_unknown?: string[]
}

export interface ScreenerCachedResult {
  result: ScreenerResult | null
  today_ever_rows: Record<string, any> | null
  strategy_ids_by_symbol: Record<string, string[]>
  updated_at: number | null
}

export interface MarketSnapshotRow {
  symbol: string
  name?: string | null
  close?: number | null
  change_pct?: number | null
  amount?: number | null
  volume?: number | null
  turnover_rate?: number | null
  vol_ratio_5d?: number | null
  total_shares?: number | null
  float_shares?: number | null
  market_cap?: number | null
  float_market_cap?: number | null
  consecutive_limit_ups?: number | null
  [key: string]: any
}

export interface OverviewDimensionRankItem {
  name: string
  count: number
  avg_pct: number
  up_count: number
  down_count: number
  amount: number
  /** 该维度组首个命中的扩展字段 "configId.field" (成分股弹窗直连; 无扩展源时缺失) */
  source_field?: string | null
  leader?: {
    symbol?: string | null
    name?: string | null
    change_pct?: number | null
  } | null
}

export interface OverviewMarket {
  as_of: string | null
  quote_status: {
    enabled?: boolean
    running?: boolean
    quote_age_ms?: number | null
    is_trading_hours?: boolean
    [key: string]: any
  }
  indices: IndexQuote[]
  breadth: {
    total: number
    up: number
    down: number
    flat: number
    up_pct: number
    down_pct: number
    avg_pct?: number | null
    median_pct?: number | null
    strong_up?: number
    strong_down?: number
  }
  amount: { total: number; avg: number }
  boards: { board: string; count: number; up: number; down: number; up_pct: number; amount: number }[]
  limit: { limit_up: number; broken: number; failed: number; limit_down: number; max_boards: number; seal_rate?: number; tiers: { boards: number; count: number; stocks?: { symbol: string; name?: string; amount?: number }[] }[]; sealed_ready?: boolean; fake_up?: number; fake_down?: number }
  distribution: { label: string; count: number; pct: number }[]
  trend: { above_ma5: number; above_ma20: number; above_ma60: number; above_ma5_pct: number; above_ma20_pct: number; above_ma60_pct: number; new_high: number; new_low: number }
  activity: { avg_turnover: number; high_turnover: number; high_vol_ratio: number; vol_ratio: number }
  radar: { key: string; label: string; value: number }[]
  emotion: { score: number; label: string }
  top_gainers: MarketSnapshotRow[]
  top_losers: MarketSnapshotRow[]
  turnover_leaders: MarketSnapshotRow[]
  active_leaders: MarketSnapshotRow[]
  concept_rank: { leading: OverviewDimensionRankItem[]; lagging: OverviewDimensionRankItem[] }
  industry_rank: { leading: OverviewDimensionRankItem[]; lagging: OverviewDimensionRankItem[] }
}

// ===== 概念涨幅轮动矩阵 =====
// dates: 日期字符串列表(最新在最前); columns: {日期: [[概念名, 涨幅小数], ...]} 每列各自降序
export interface RpsRotationData {
  dates: string[]
  columns: Record<string, [string, number][]>
  concept_count: number
}

// ===== 市场环境(Regime) =====
export type RegimeState = 'strong' | 'lean_strong' | 'range' | 'lean_weak' | 'weak'

export const REGIME_STATE_LABELS: Record<RegimeState, string> = {
  strong: '强势',
  lean_strong: '偏强',
  range: '震荡',
  lean_weak: '偏弱',
  weak: '弱势',
}

export const REGIME_STATE_COLORS: Record<RegimeState, string> = {
  strong: '#ef4444',      // 红(强)
  lean_strong: '#f97316', // 橙
  range: '#6b7280',       // 灰
  lean_weak: '#3b82f6',   // 蓝
  weak: '#10b981',        // 绿(弱)
}

/** 参照系：某指标在近 N 个交易日里的位置，以及同类日子的次日表现。 */
export interface RegimeContextMetric {
  key: string
  label: string
  /** x=倍率（涨跌家数比） pct=小数制比例 int=家数 amount=元 score=分 */
  unit: 'x' | 'pct' | 'int' | 'amount' | 'score'
  value: number
  /** 0-100：≤ 当日值的占比 */
  pct_rank: number
  p05: number | null
  p50: number | null
  p95: number | null
  n: number
}

export interface RegimeContextAnalog {
  label?: string
  n: number
  /** 次日全市场等权收益（bp）；样本不足时为 null */
  mean_bp: number | null
  hit: number | null
  t: number | null
}

export interface RegimeContext {
  as_of: string | null
  window: number
  n_history: number
  state?: RegimeState | null
  score?: number | null
  metrics: RegimeContextMetric[]
  analogs: Record<string, RegimeContextAnalog>
}

export interface LifecyclePivotRow {
  date: string
  kind: 'L' | 'H'
  price: number
}

export interface LifecycleCycleRow {
  no: number
  low: string
  low_px: number
  high: string
  high_px: number
  next_low: string | null
  next_low_px: number | null
  up_months: number
  up_ret: number
  dn_months: number | null
  dn_ret: number | null
  up_speed: number
  dn_speed: number | null
  complete: boolean
  full_bull: boolean
  regime: 'quick' | 'slow' | 'rebound'
  vol_expand: number | null
  vol_contract: number | null
  /** 上行段内最大回撤：这轮牛市走得顺不顺。 */
  up_max_dd: number | null
}

export type LifecycleState = 'uptrend' | 'top_forming' | 'downtrend' | 'bottom_forming' | 'range'

export interface LifecycleMarketState {
  state: LifecycleState
  /** stale 时写「区间」：状态本身不改写，标签过期（见 stale_from）。 */
  state_label: string
  /** 进入这个状态的那天，不是极值日。 */
  since: string | null
  /** 状态年龄（月），不是「距顶多久」。 */
  since_months: number | null
  /** 极值日：顶部形成=顶、底部形成=底。 */
  ref_date: string | null
  ref_px: number | null
  run_high: number | null
  run_low: number | null
  drawdown: number | null
  bounce: number | null
  /** 进入下一状态的收盘价。 */
  toward_px: number | null
  /** 退回上一状态的收盘价（形成中才有，且真的生效）。 */
  back_px: number | null
  age_days: number | null
  /** 当前年龄在历史同态停留分布里的分位。 */
  age_pct: number | null
  /** 停留超过历史同态 p90：结构过期，按区间读。 */
  stale: boolean
  stale_from: string | null
  stale_after_days: number | null
}

export interface LifecycleStateTransition {
  from: LifecycleState
  to: LifecycleState
  n: number
}

export interface LifecycleStateDwell {
  n: number
  n_done: number
  median_days: number | null
  p75_days: number | null
  p90_days: number | null
  max_days: number | null
  censored_days: number | null
}

export interface LifecycleSegmentShape {
  state: LifecycleState
  start: string
  /** 已走交易日（= age_days，差值不是含首尾的天数）。 */
  days: number
  /** 段首收盘：所有 rel 的分母。段首失守 = now < 0。 */
  base_px: number
  hi: number
  hi_at: string
  hi_px: number
  lo: number
  lo_at: string
  lo_px: number
  /** 现价相对段首。负值 = 这一段已经把起点跌穿了。 */
  now: number
  /**
   * 同态已完成段、截到「当前段已经走了这么多天」时的去向。
   * 无前视：用整段极值会得到 13/13 那种完美分离，那是同义反复。
   * 只有顶部形成给（底部形成的极值方向要反过来读，容易误用）。
   */
  test: {
    at_days: number
    n: number
    up: number
    down: number
    median_ext: number | null
  } | null
}

export interface LifecycleStateStats {
  n_days: number
  stale_pct: number
  transitions: LifecycleStateTransition[]
  dwell: Record<string, LifecycleStateDwell>
  fwd: Record<string, Record<'h20' | 'h60', { median: number | null; mean: number | null; n: number }>>
  baseline: Record<'h20' | 'h60', { median: number | null; win: number | null; n: number }>
  current: {
    state: LifecycleState
    age_days: number
    median_days: number | null
    p90_days: number | null
    n_done: number
    age_pct: number | null
    stale: boolean
    stale_after_days: number | null
  }
  /** 当前段的形状。只在形成态给，且是描述不是判据。 */
  segment?: LifecycleSegmentShape | null
}

export interface LifecycleLadderSeg {
  key: string
  label: string
  n: number
  share: number | null
}

export interface LifecycleStateEvent {
  date: string
  peak: number
  n_days: number
  /** 持续性窗口的实际样本数（事件太近时 <10，verdict 是提前判定）。 */
  window_days?: number
  /** H2 通道：20 日翻回率分诊（low_revert/high_revert/mid）。 */
  kind?: string
  after10_max_dn: number | null
  /** 成立 / 失败 / 待验证。持续性规则已通过 15 波全历史验证（成立组 fwd20 中位 +7.9%）。 */
  verdict: string
}

export interface LifecycleStockState {
  as_of: string
  n: number
  shares: Record<LifecycleState, number | null>
  series: Array<{ date: string } & Record<LifecycleState, number | null>>
  /** 出清进度谱：状态 × 状态内进度聚合成的七段。 */
  ladder?: LifecycleLadderSeg[] | null
  prog_asof?: string | null
  /** 最近一次「转入底部形成放量」波次及其持续性判定。 */
  event?: LifecycleStateEvent | null
  events?: LifecycleStateEvent[] | null
  /** 近 N 日事件流原始序列（证据页画图）。 */
  event_series?: Array<{ date: string; to_bottom_forming: number; to_downtrend: number }> | null
}

export interface LifecycleStockRow {
  symbol: string
  name: string
  gap_pp: number | null
  close: number | null
  chg_1d: number | null
  chg_since: number | null
  chg_high: number | null
  chg_low: number | null
  since: string
}

export interface LifecycleStockIndustry {
  ind: string
  n: number
  med_gap: number | null
  med_chg1d: number | null
  med_chg_since: number | null
  since_min: string
  since_max: string
  stocks: LifecycleStockRow[]
}

export interface LifecycleStockSegment {
  key: string
  label: string
  n: number
  med_gap: number | null
  med_chg_since: number | null
  industries: LifecycleStockIndustry[]
}

export interface LifecycleHypothesis {
  anchor?: string
  early_n?: number
  late_n?: number
  early_chg?: number
  late_chg?: number
  edge_late_pp?: number | null
  wave?: string
  verdict?: string
  early_n2?: number
  revert_rate?: number
  bf_drop10?: number | null
  h2_supported?: boolean
}

export interface LifecycleStocksDetail {
  available?: boolean
  reason?: string
  as_of: string
  segments: LifecycleStockSegment[]
  /** 两个活动假设的当前读数（未证实的潜在 alpha，登记跟踪，n 小不弃标）。 */
  hypotheses?: {
    h1: { anchor: string; early_n: number; late_n: number; early_chg: number; late_chg: number; edge_late_pp: number | null; stale?: boolean } | null
    h1_refute_rule: string
    h2_rows: Array<{ wave: string; verdict: string; early_n: number; revert_rate: number; kind: string; bf_drop10: number | null }>
    h2_refute_rule: string
    as_of: string
  } | null
}

export interface LifecycleStockTrail {
  available?: boolean
  reason?: string
  symbol: string
  events: Array<{ date: string; from: string; to: string }>
}

export interface LifecycleSignal {
  id: 'reclaim' | 'confirm' | 'tmt' | 'amount' | 'etf'
  label: string
  /** 能写进代码的触发条件，不是形容词。 */
  rule: string
  value: number | null
  target: number | null
  /** `target / value - 1`：正数=还要涨，负数=还要跌。ETF 那条除不了，给 null。 */
  gap: number | null
  state: 'hit' | 'near' | 'watch' | 'unknown'
  note: string
  source: string
}

export interface LifecycleSignals {
  as_of: string | null
  symbol: string
  state: string | null
  state_label: string | null
  items: LifecycleSignal[]
  hit: number
  unknown: number
}

/** 筹码博弈层：参与度 / 出清 / 券商先行的代理量 + 历史校准。 */
export interface LifecycleChipReading {
  date: string
  amount_pct: number | null
  shrink: number | null
  turn_pct: number | null
  sec_rs20: number | null
}

export interface LifecycleChipClearance {
  dn_days: number
  half_life_days: number | null
  shrink_at_bottom: number | null
  cum_turnover: number | null
  bottom_amount_pct: number | null
  bottom_sec_rs20: number | null
}

export interface LifecycleChipNow {
  date: string
  amount_20d_yi: number | null
  amount_pct: number | null
  shrink: number | null
  turn_pct: number | null
  sec_rs20: number | null
  sec_share: number | null
  sec_share_ratio: number | null
  sec_n: number
  n_stocks: number
  phase: string
  phase_label: string
  cum_turn_since_top: number | null
  days_since_top: number | null
  since_top_months: number | null
  cycle_no: number | null
  top: string | null
}

export interface LifecycleChipRow {
  cycle_no: number
  low: string
  high: string | null
  next_low: string | null
  full_bull: boolean
  complete: boolean
  up_months: number | null
  dn_months: number | null
  high_chip: LifecycleChipReading | null
  low_chip: LifecycleChipReading | null
  bottom_chip: LifecycleChipReading | null
  clearance?: LifecycleChipClearance
}

export interface LifecycleChipMetric {
  n: number
  median: number | null
  min: number | null
  max: number | null
  rows: Array<{ date: string; value: number | null }>
}

export interface LifecycleChipStudyHorizon {
  n: number
  median: number | null
  win: number | null
}

export interface LifecycleChipStudy {
  id: string
  label: string
  rule: string
  episodes: number
  days: number
  dates: string[]
  horizons: Record<'60' | '120' | '250', LifecycleChipStudyHorizon>
  base: Record<'60' | '120' | '250', LifecycleChipStudyHorizon>
}

export interface LifecycleChipsPayload {
  available: boolean
  reason?: string
  as_of: string
  data_start: string
  symbol: string
  name: string
  threshold: number
  now: LifecycleChipNow
  bands: Array<{ key: string; label: string; lo: number; hi: number }>
  history: LifecycleChipRow[]
  calibration: {
    bottoms: {
      n_dates: number
      amount_pct: LifecycleChipMetric
      shrink: LifecycleChipMetric
      sec_rs20: LifecycleChipMetric
      turn_pct: LifecycleChipMetric
    }
    tops: {
      n_dates: number
      amount_pct: LifecycleChipMetric
      shrink: LifecycleChipMetric
      sec_rs20: LifecycleChipMetric
      turn_pct: LifecycleChipMetric
    }
    clearance: {
      n: number
      half_life_vs_dn: { n: number; rho: number | null }
      shrink_vs_dn: { n: number; rho: number | null }
      rows: Array<{ cycle_no: number; dn_months: number | null } & LifecycleChipClearance>
      cum_turnover_median: number | null
    }
    baseline: { amount_pct_median: number; shrink_median: number; n_days: number }
  }
  validation: LifecycleChipStudy[]
  findings: string[]
  caveats: string[]
  source: string
}

export interface LifecycleCurrent extends LifecycleMarketState {
  cycle_no: number
  /** 本轮类型：当前轮是慢牛，出清段就该拿历史的慢牛分组做分母。 */
  regime: 'quick' | 'slow' | 'rebound'
  toward_distance: number | null
  back_distance: number | null
  low: string
  low_px: number
  high: string | null
  high_px: number | null
  now: string
  now_px: number
  up_months: number | null
  up_ret: number | null
  since_top_months: number | null
  drawdown: number | null
  month_in_cycle: number
  gain_from_low: number
  max_gain: number | null
  progress: number | null
  median_cycle_months: number | null
  cycle_months_range: [number, number] | null
  vol_now20: number | null
  vol_vs_up: number | null
  vol_vs_base: number | null
  /** 上行段内最深回撤与它发生的位置：回踩低点贴住起点 ⇒ 起点是双底，月份可争。 */
  up_max_dd: number | null
  up_max_dd_at: string | null
  up_max_dd_px: number | null
  up_retest_gap: number | null
}

export interface LifecyclePosition {
  window: { drawdown: [number, number]; since_top_months: [number, number] }
  n: number
  raw_hits: number
  fwd20: { median: number; win: number }
  fwd60: { median: number; win: number }
  samples: string[]
  /** 采样单位：按 60 交易日去重后的「段」，不是「天」。 */
  unit: 'day'
}

export interface LifecycleAfterTop {
  /** 与轮次台账同一外键。 */
  cycle_no: number
  top: string
  top_px: number
  current?: boolean
  t1: number | null
  t3: number | null
  t6: number | null
  t12: number | null
  to_bottom: number | null
  bottom_months: number | null
}

export interface LifecycleAfterTopStats {
  n: number
  avg: { t1: number | null; t3: number | null; t6: number | null; t12: number | null }
  available: { t1: number; t3: number; t6: number; t12: number }
  neg6: number
  n6: number
}

export interface LifecycleAnalog {
  cycle_no: number
  top: string
  up_months: number
  up_ret: number
  dn_ret: number
  dn_months: number
  score: number
  /** 分数可分解：score ≈ months + ret + drawdown（权重 0.5 / 0.3 / 0.2）。 */
  score_parts: { months: number; ret: number; drawdown: number }
}

export interface LifecycleRail {
  label: string
  /** 与台账同一外键；当前轮也有编号。 */
  cycle_no: number
  regime: 'quick' | 'slow' | 'rebound'
  current: boolean
  up_ret: number
  dn_ret: number | null
  low_px: number
  /** 时间不画横轴，但图例/tooltip 要靠它不丢。 */
  start_date: string
  top_date: string
  end_date: string | null
  up_months: number
  dn_months: number | null
  /** 上行段压到进度 0..1，y = 收盘/周期低点。 */
  up_x: number[]
  up_y: number[]
  /** 出清段压到进度 1..2（当前轮是 1..1.6 的「还在走」尾巴）。 */
  dn_x: number[]
  dn_y: number[]
}

export interface LifecyclePhase {
  n: number
  up: {
    months_median: number | null; months_min: number | null; months_max: number | null
    ret_median: number | null; long_count: number; short_count: number
    /** 贡献这些统计的轮次。 */
    members: number[]
  }
  down: {
    months_median: number | null; months_min: number | null; months_max: number | null
    ret_median: number | null; ret_worst: number | null
    members: number[]
  }
  vol_contract_median: number | null
  /** 按轮次类型分组：快牛与慢牛的出清段不是同一批样本。 */
  regimes: Record<'quick' | 'slow', { n: number; up: LifecyclePhase['up']; down: LifecyclePhase['down'] }>
}

export interface LifecyclePeer {
  name: string
  symbol: string
  current: LifecycleCurrent | null
  last_cycle: LifecycleCycleRow | null
  cycles: number
  /** 只比同口径量；不提供跨指数 cycle_no 对齐。 */
  divergence: {
    top_gap_months: number | null
    dd_gap: number | null
    dn_speed_gap: number | null
    lead_settled: boolean
    peer_settled: boolean
  }
}

export interface LifecycleLifespan {
  n: number
  median: number | null
  min: number | null
  max: number | null
  members: number[]
}

export interface LifecycleSpeedLinkage {
  n: number
  spearman: number | null
  pearson: number | null
  fastest: { cycle_no: number; up_speed: number; dn_speed: number } | null
  mildest: { cycle_no: number; up_speed: number; dn_speed: number } | null
  pairs: { cycle_no: number; up_speed: number; dn_speed: number }[]
  /** 留一验证：n 只有 7，一个极值就能决定 r。null = 样本不足。 */
  leave_one_out: {
    full: number; min: number; max: number
    pivot: { cycle_no: number; pearson: number }
  } | null
}

export interface LifecycleLowZone {
  start: string
  end: string
  months_from_low: number
  months_from_zone_end: number
  days: number
}

export interface LifecyclePrecision {
  /** 低点区间：确认前距最低收盘 2% 以内的日子。宽度就是「第几个月」的误差带。 */
  zone: LifecycleLowZone | null
  /** 低点被 25% 规则确认的那天（信息可得时间）。 */
  low_confirm: { date: string; px: number; lag_months: number; need: number } | null
  /** 当前锚点是不是 ZigZag 末尾那个未确认的极值。 */
  provisional: { kind: 'high' | 'low'; date: string; px: number; confirm_px: number; distance: number } | null
  /** 5 档阈值各自给出的起点。 */
  votes: Record<string, string | null>
  agree: number
  total: number
  /** 超过它，本轮低点就不再是轮回低点（会否认上一段熊）。 */
  max_threshold: number | null
}

export interface LifecycleScenario {
  label: string
  /** 本档最浅的历史停点（正数，0.27 = −27%）。 */
  lo: number
  floor: number
  /** 本档最深的历史停点 = 证伪价。 */
  ceiling: number
  members: number[]
  n: number
  /** 还在场的轮次里，停在这一档的比例。不是概率。 */
  share: number | null
  kill_px: number
  distance: number
  median_months: number | null
  months_min: number | null
  months_max: number | null
  deadline: string | null
  deadline_passed: boolean
  status: 'live' | 'pending' | 'dead'
}

export interface LifecycleScenarios {
  top_date: string
  top_px: number
  now_px: number
  now_dd: number
  total: number
  open_samples: number
  rows: LifecycleScenario[]
  next_down: LifecycleScenario | null
  /** 反向上破前高 = 熊未成立。 */
  next_up: { px: number; distance: number; precedent: number }
  unit: 'cycle'
}

export interface LifecycleBreadthSummary {
  n: number
  median_dd: number
  /** 距各自 250 日高点还在 −10% 以内。 */
  share_above_10: number
  /** −25% < dd ≤ −10%。 */
  share_mid: number
  /** dd ≤ −25%。 */
  share_below_25: number
}

export interface LifecycleBreadth extends LifecycleBreadthSummary {
  as_of: string
  window_days: number
  min_rows: number
  boards: Record<string, LifecycleBreadthSummary>
}

export interface LifecyclePayload {
  available: boolean
  reason?: string
  as_of: string
  /** 被纳入的那一段数据的第一天。它决定 n，也决定第一个轮回是否左截断。 */
  data_start: string
  symbol: string
  name: string
  threshold: number
  /** 顶/底确认阈值（默认等于 threshold；可分开，但仍是同一条 ZigZag）。 */
  theta_up: number
  theta_dn: number
  /** 形成带 = 0.4θ（后端给，页面不重算）。 */
  band_up: number
  band_dn: number
  /** 五态的唯一文案来源。 */
  state_labels: Record<LifecycleState, string>
  current: LifecycleCurrent
  position: LifecyclePosition | null
  price_basis: 'close'
  cycles: LifecycleCycleRow[]
  phase: LifecyclePhase
  /** 全面牛总时长的分布（progress 的分母）。 */
  lifespan: LifecycleLifespan
  after_top: LifecycleAfterTop[]
  after_top_stats: LifecycleAfterTopStats
  analogs: LifecycleAnalog[]
  rails: LifecycleRail[]
  /** 全面牛里没有画进图谱的轮次（色板 6 色）。 */
  rails_omitted: number[]
  thresholds: Record<string, {
    cycles: number; bulls: number; bull_months_median: number | null
    current_cycle_no?: number; current_low?: string; current_months?: number
  }>
  speed_linkage: LifecycleSpeedLinkage
  precision: LifecyclePrecision
  /** 五态机；range 时可能没有 current。 */
  state?: LifecycleMarketState
  /** 状态的三张历史表：转移、停留（右删失）、每态前瞻收益。 */
  state_stats: LifecycleStateStats | null
  /** 个股五态分布：指数状态是它权重层的投影。预计算文件缺失时为 null，页面降级。 */
  stock_state?: LifecycleStockState | null
  /** 同一时刻的个股宽度：指数答不了「我的持仓」。 */
  breadth: LifecycleBreadth | null
  /** 未来的几条出路 + 各自的证伪价。 */
  scenarios: LifecycleScenarios | null
  peer: LifecyclePeer | null
}

export interface RegimeRow {
  date: string
  state: RegimeState
  score: number
  limit_up: number
  limit_down: number
  broken_limit: number
  max_consecutive: number
  seal_rate: number
  up_count: number
  down_count: number
  up_ratio: number
  index_pct: number
  above_ma20_pct: number
  total_amount: number
  avg_turnover: number
  // 4 个子维度分(0-100, 重算后才有; 旧数据可能缺) — 综合分的加权来源
  avg_pct?: number
  median_pct?: number
  strong_up_pct?: number
  strong_down_pct?: number
  profit_score?: number
  speculation_score?: number
  resilience_score?: number
  trend_score?: number
  // 情绪周期阶段与梯队指标(重算后才有; 旧数据可能缺)
  phase?: MarketPhase | null
  first_board?: number | null
  ge2_count?: number | null
  ge3_count?: number | null
  ge5_count?: number | null
  ladder_completeness?: number | null
  promo_rate?: number | null
  promo_pool?: number | null
}

export interface RegimeHistory {
  rows: RegimeRow[]
  total: number
}

export interface RegimeStateItem {
  state: RegimeState
  label: string
  count: number
  pct: number
}

export interface RegimeStates {
  distribution: RegimeStateItem[]
  days: number
}

export interface RegimeCoverage {
  rows: number
  earliest_date: string | null
  latest_date: string | null
}

// ── 市场阶段(情绪周期) 与 主线 ──
export type MarketPhase = 'ice' | 'ignite' | 'rally' | 'climax' | 'ebb' | 'repair'

export const MARKET_PHASE_LABELS: Record<MarketPhase, string> = {
  ice: '冰点',
  ignite: '启动',
  rally: '主升',
  climax: '高潮',
  ebb: '退潮',
  repair: '修复',
}

export const MARKET_PHASE_COLORS: Record<MarketPhase, string> = {
  ice: '#38bdf8',     // 天蓝(冻结)
  ignite: '#f59e0b',  // 琥珀(升温)
  rally: '#ef4444',   // 红(主升)
  climax: '#d946ef',  // 品红(极端)
  ebb: '#14b8a6',     // 青(退潮)
  repair: '#94a3b8',  // 灰(修复)
}

export const MARKET_PHASE_ORDER: MarketPhase[] = ['ice', 'ignite', 'rally', 'climax', 'ebb', 'repair']

export interface MainlineMemberStat {
  member: string
  top5_days: number
  score_sum: number
  max_boards: number
  leader_symbol: string
}

export interface PhaseSegment {
  phase: MarketPhase
  label: string
  start: string
  end: string
  days: number
  avg_height: number
  avg_first_board: number
  avg_ge2: number
  avg_promo: number | null
  avg_seal_rate: number
  top_mainlines: MainlineMemberStat[]
}

export interface PhaseSegments {
  segments: PhaseSegment[]
  total: number
}

export interface MainlineRow {
  date: string
  kind: string
  member: string
  limit_up_count: number
  ge2_count: number
  max_boards: number
  boards_sum: number
  rungs_filled: number
  leader_symbol: string
  score: number
  rank: number
}

export interface MainlineLeader {
  member: string
  top1_days: number
  avg_score: number
  max_boards: number
}

export interface MainlineFilter {
  min_members: number
  max_members: number
  blacklist: string[]
  exclude_st: boolean
}

// ===== 情绪评分口径 (看板「情绪雷达」配置对话框) =====

/** 一个子项: 原始指标 → [low, high] 归一化到 0..100, 再按 weight 参与维度合成 */
export interface EmotionScoreTerm {
  key: string
  label: string
  weight: number
  low: number
  high: number
  unit: string
}

/** 一个维度: 由若干子项加权得到 0..100; invert = 逆向指标 (分越高盘面越差, 取反) */
export interface EmotionScoreDimension {
  label: string
  weight: number
  invert?: boolean
  terms: EmotionScoreTerm[]
}

export interface EmotionScoreConfig {
  dimensions: Record<string, EmotionScoreDimension>
  /** 档位阈值: score ≥ strong → 强势, ≥ warm → 偏暖, … 递减 */
  thresholds: Record<string, number>
}

export interface EmotionScoreConfigPayload {
  config: EmotionScoreConfig
  defaults: EmotionScoreConfig
  dimension_order: string[]
  labels: { key: string; name: string }[]
  customized: boolean
}

export interface MainlineResult {
  rows: MainlineRow[]
  leaders: MainlineLeader[]
  membership_note: string
  filter: MainlineFilter
}

// ===== 大盘复盘 =====
export interface AiReviewReport {
  id: string
  as_of: string
  focus?: string
  content: string
  summary?: string
  emotion_score?: number | null
  emotion_label?: string
  created_at: string
}

// ===== 龙虎榜 (fuyao 专有, 复盘页) =====
export interface DragonTigerStockItem {
  /** 后端已归一 (缺失时由 ticker 推导); 旧缓存/异常数据源可能为 null, 消费方需兜底 */
  thscode: string | null
  ticker?: string | null
  name?: string | null
  change?: number | null      // 当日涨跌幅 (小数制)
  net_value?: number | null   // 龙虎榜净买入 (元)
  net_rate?: number | null    // 净买占比 (小数制)
  buy_value?: number | null   // 买入额 (元)
  sell_value?: number | null  // 卖出额 (元)
  hot_rank?: number | null    // 同花顺人气排名 (小=靠前)
  range_days?: number | null  // 1=当日榜 3=3日榜
  hot_money_net_value?: number | null
  hot_money_item_net_value?: number | null  // 游资榜 rows 专用: 该席位在该股的净买入
  org_net_value?: number | null
  org_net_rate?: number | null
  org_buy_num?: number | null
  org_sell_num?: number | null
  concept_list?: { name?: string }[] | null
}

export interface DragonTigerHotMoney {
  name?: string | null
  buying?: number | null                    // 席位合计净买入 (元)
  rows?: DragonTigerStockItem[] | null      // 关联股票 (字段同 stock item)
}

export interface DragonTigerPayload {
  state: 'ok' | 'fallback_prev' | 'source_unavailable' | 'no_data'
  requested_date?: string | null
  trade_date?: string | null
  message?: string
  all?: { trade_date?: string | null; stock_count?: number | null; count?: number | null; stock_items?: DragonTigerStockItem[] }
  org?: { trade_date?: string | null; stock_count?: number | null; count?: number | null; stock_items?: DragonTigerStockItem[] }
  hot_money?: { trade_date?: string | null; count?: number | null; hot_money_items?: DragonTigerHotMoney[] }
}

// ===== 盘前风向标 (fuyao 专有, 复盘页) =====
export interface AuctionBenchmarkItem {
  thscode: string
  ticker?: string | null
  name?: string | null
  auction_pct?: number | null   // 竞价涨跌幅 (百分数原值, 如 9.97 = +9.97%)
  tags?: string[]               // 同花顺概念标签
  day0_oc?: number | null       // 当日开盘买→收盘卖 (小数制, 服务端由本地日K enrich)
  day0_pct?: number | null      // 当日全天涨跌幅 (小数制)
  d1_pct?: number | null        // 次日收盘→收盘 (小数制; 最新交易日无次日为 null)
}

export interface AuctionBenchmarkPayload {
  state: 'ok' | 'fallback_prev' | 'source_unavailable' | 'no_data'
  requested_date?: string | null
  trade_date?: string | null
  count?: number
  message?: string
  items?: AuctionBenchmarkItem[]
}

// ===== 短线雷达（博弈角色主场分类 + 资金位次标签） =====

/** 资金位次 —— 已降级为标签：回答「当日成交额/换手分位排第几」，不是页面主轴 */
export type ShortlineRadarLevel = 'core' | 'active' | 'background' | 'silent'

/** 等级迁移：up=升格（被重新关注）；down=降格（被抛弃）；new=前一交易日无此票 */
export type ShortlineRadarTransition = 'up' | 'down' | 'stay' | 'new'

/** 风险标记：high=ST/*ST；watch=市值<10亿或成交额<2000万；none=正常 */
export type ShortlineRadarRisk = 'high' | 'watch' | 'none'

/**
 * 博弈角色主场 —— 页面主轴。
 * 由「20 日换手率中位 × 20 日流通市值中位」的当日横截面分位切四格：
 *   institution 大市值×低换手   quant   大市值×高换手
 *   hotmoney    小市值×高换手   nowhere 小市值×低换手
 */
export type ShortlineRadarArena = 'institution' | 'quant' | 'hotmoney' | 'nowhere'

/**
 * 属性标签 —— 可叠加的**过滤条件**，不是分类。
 * 四个词不在同一维度（蓝筹=规模+稳定 / 白马=盈利+成长 / 龙头=行业内地位 / 妖股=波动+投机），
 * 实测 18 只同时命中 3 个 ⇒ 互斥分组会给出错误断言。
 */
export type ShortlineRadarTag = 'bluechip' | 'whitehorse' | 'leader' | 'yaogu'

/**
 * 阶段 —— 唯一区分「有预测价值」和「已被兑现」的字段。
 *
 * cold 是唯一有 lift 的一段；hot 占全市场高分票 95.9%，是追高榜的主体。
 * 这个字段不是分类学的产物，是 4052 次「涨停 + 游资净买」样本算出来的。
 */
export type ShortlineRadarStage = 'cold' | 'warming' | 'hot' | 'fading'

/** 席位背书：今日被高声誉游资席位净买入（与冷启动触点正交的「接力」信号） */
export interface SeatBackingItem {
  symbol: string
  name: string | null
  /** 营业部名称 */
  seat_name: string
  /** 该席位过去 20 次上榜买入的平均未来 3 日收益（小数，无前视） */
  rep20: number
  /** 当日净买入额 */
  net: number | null
  /** 席位数据日期（盘后，≤ as_of） */
  date: string
}

/** 观察池：漏斗最后一层，只输出排序、不输出概率 */
export interface ShortlineRadarPick {
  symbol: string
  name: string | null
  arena: ShortlineRadarArena
  stage: ShortlineRadarStage
  industry: string | null
  risk: ShortlineRadarRisk
  /** 结构分 0~1：振幅/换手/市值/当日成交额四项分位等权。无校准，不可读成概率 */
  heat: number
  amp20: number
  turn_med: number
  amount: number
  mcap: number
  ret20: number | null
  /** 60 日涨幅（下跌中继杀手用：<−10% 说明高波动来自出货） */
  ret60: number | null
  /** 上市天数（次新杀手用：<250 日不进触点） */
  listing_days: number | null
  lu_days: number
  p_amp: number
  p_turn_med: number
  p_amount: number
  /** 入选理由（人话，可复核） */
  reasons: string[]
  /** 席位背书；null = 今日无高声誉席位买入该票（冷启动触点通常为 null） */
  seat_backing?: SeatBackingItem | null
}

/** 市场情绪闸门：连板晋级率在近期窗口的分位 → 三态 */
export interface MarketEmotion {
  available: boolean
  reason?: string
  /** 今日连板晋级率 = 今日连板数 / 昨日涨停数 */
  upgrade_rate?: number
  n_lu_today?: number
  n_lianban_today?: number
  /** 今日晋级率在近 120 个交易日的分位（0~1） */
  pct?: number
  state?: 'green' | 'amber' | 'red'
  label?: string
  hint?: string
  window_days?: number
}

/** 一个登记窗口的聚合读数（按月聚簇，fwd20 重叠 20 倍 ⇒ 每月只算 1 个观测） */
export interface SortAuditWindow {
  months: number
  /** 现行规则月均「选中−池」提升（bp/20日） */
  cur_lift_bp: number | null
  cur_t: number | null
  /** 候选规则同口径 */
  shadow_lift_bp: number | null
  shadow_t: number | null
  /** 候选 − 现行 的月度配对差 */
  paired_delta_bp: number | null
  paired_t: number | null
  /** 候选「选中−全市场」月均毛超额扣双边 12bp */
  shadow_net_bp: number | null
}

/** 排序体检：现行排序键 vs 同日随机 15 只的零分布（前向登记，预注册 heat-sort-2026-11-24）。
 *  单一实现点 backend/app/services/shortline_audit.py；判据见 docs/structural-edge/prereg-heat-sort.md。
 *  这里只读产出物，不计算、不裁决 —— 裁决由人在评估日按冻结判据执行。
 *  裁决只看 `forward`；`all` 混着回填对照（样本内），只作参照。 */
export interface SortAudit {
  generated_at: string
  prereg_id: string
  rule_current: string
  rule_shadow: string
  note: string
  gate: { min_months: number; lift_delta_bp: number; t: number; net_bp: number }
  all: SortAuditWindow
  forward: SortAuditWindow | null
  days_registered: number
  /** 前向登记天数（裁决只看这部分） */
  fwd_days: number
  /** 回填对照天数（样本内，不参与裁决） */
  backfill_days: number
  days_evaluated: number
  days_pending: number
}

/** 观察漏斗：每一层删掉了什么 */
/** 跨年妖候选池：8 画像 → 6 条件（实时计算，独立口径，替代旧「锁仓 + 上方无抛压」）。
 *
 *  条件：现价 3~15 元 + 流通市值 10~60 亿 + 近 20 日有涨停 + 非 ST/北交所/次新
 *  + 名字记忆点。排序 net_gain = ret20 − ret60 降序；tier：ret60 < 30% 第一梯队。 */
export interface CrossYearCandidate {
  symbol: string
  name: string
  /** 6 位代码 */
  code: string
  /** 现价（元） */
  price: number
  /** 流通市值（元） */
  float_cap: number
  /** 20 日涨幅（小数，0.49 = +49%） */
  ret20: number | null
  /** 60 日涨幅（小数，负 = 前期深跌/横盘，位置更干净） */
  ret60: number | null
  /** 位置干净度 = ret20 − ret60（排序键，降序） */
  net_gain: number
  /** 近 20 日涨停天数 */
  lu20: number
  /** 当日换手率（百分数） */
  turnover_rate: number | null
  /** 名字记忆点（东方/龙/洋/阳/羊/福/喜/吉祥/凤凰/万事/长虹/金龙） */
  mem: boolean
  /** 申万行业 */
  industry: string | null
  /** 梯队：1 = 位置干净（ret60<30%，刚启动）；2 = 位置偏高（已涨过一轮） */
  tier: 1 | 2
}

export interface CrossYearWatch {
  criteria: {
    price_min: number
    price_max: number
    mcap_min: number
    mcap_max: number
    min_listing_days: number
    ret60_clean: number
    mem: string
  }
  /** 全市场 → 候选（六条件筛选） */
  budget: { market: number; candidates: number }
  tier1: CrossYearCandidate[]
  tier2: CrossYearCandidate[]
}

export interface ShortlineRadarFocus {
  budget: { market: number; struct: number; cold: number; picks: number }
  stages: Record<ShortlineRadarStage, number>
  picks: ShortlineRadarPick[]
  /** 池子成员与 heat 四项分位：排序体检的登记素材（页面不展示，台账用） */
  pool?: { symbol: string; heat: number; p_amp: number; p_turn_med: number; p_scale: number; p_amount: number; amount: number }[]
  /** 热度门槛（heat 四项分位等权的均值下限）：页面文案直接引用，不抄第二份常量 */
  heat_cut: number
  /** 观察池取数（按 heat 降序取前几名） */
  top_n: number
  /** 席位接力榜：今日被高声誉席位净买入的票（独立于冷启动触点的接力信号） */
  seat_backing: SeatBackingItem[]
  /** 排序体检产出物；null = 尚未生成（定时任务未跑过） */
  sort_audit?: SortAudit | null
  /** 市场情绪闸门：今天该不该动手的总开关 */
  emotion: MarketEmotion
  /** 跨年妖候选池：独立口径；老响应可能没有这个键，页面按缺省不渲染 */
  cross_year?: CrossYearWatch
  /** 漏斗单步删除量：non_cold + st + bse + thin + young + falling = budget.struct − budget.cold */
  excluded: {
    non_cold: number
    st: number
    bse: number
    thin: number
    young: number
    falling: number
    /** 全市场阶段计数（不是单步删除量） */
    hot: number
    warming: number
    fading: number
  }
}

export interface ShortlineRadarTagSummary {
  tag: ShortlineRadarTag
  label: string
  hint: string
  count: number
  share: number
  /** 历史 fwd20 跌超 20% 的概率；null = 该标签无历史背书（白马缺 PIT 财报） */
  dd20: number | null
  med_ret20: number | null
  validated: boolean
}

export interface ShortlineRadarLevelSummary {
  level: ShortlineRadarLevel
  label: string
  hint: string
  count: number
  share: number
}

export interface ShortlineRadarArenaSummary {
  arena: ShortlineRadarArena
  label: string
  hint: string
  count: number
  share: number
  /** 历史 fwd20 跌超 20% 的概率（2024-01..2026-10，34 个基期） */
  dd20: number
  /** 历史 fwd20 收益中位（小数） */
  med_ret20: number
  /** 该格内各资金位次的票数 */
  levels: Record<ShortlineRadarLevel, number>
}

export interface ShortlineRadarRow {
  symbol: string
  name: string | null
  arena: ShortlineRadarArena
  level: ShortlineRadarLevel
  /** 命中的属性标签（可 0~4 个） */
  tags: ShortlineRadarTag[]
  /** 阶段：cold 有预测价值，hot 是已被兑现 */
  stage: ShortlineRadarStage
  /** 同花顺一级行业；null = 未收录 */
  industry: string | null
  mcap: number
  turnover_rate: number
  amount: number
  /** 窗口内换手率中位（%），主场分类轴 */
  turn_med: number
  /** 当日换手 / 窗口换手中位：>1 表示今天比平时活跃 */
  turn_ratio: number
  /** 窗口内有效天数（次新不足窗口时为实际天数） */
  n_days: number
  /** 20 日市值中位的当日横截面分位（0~1，1=最大）——主场横轴 */
  p_scale: number
  /** 20 日换手中位的当日横截面分位 ——主场纵轴 */
  p_turn_med: number
  /** 当日换手的横截面分位（等级口径） */
  p_turnover: number
  /** 当日成交额的横截面分位（等级口径） */
  p_amount: number
  /** 20 日均振幅的横截面分位 —— 结构分的第一项，实测 AUC 0.734（最高） */
  p_amp: number
  /** 20 日均振幅：(高−低)/收 的 20 日均值 */
  amp20: number | null
  /** 近 20 日涨停天数（阶段判定用；与 60 日的 lu_days 不是同一个口径） */
  lu20: number
  /** 结构分 0~1，四项分位等权。排序用，不是概率 */
  heat: number
  /** 60 日收益率标准差；样本 <20 天时为 null */
  vol60: number | null
  /** 20 日涨幅 */
  ret20: number | null
  /** 60 日内涨停天数 */
  lu_days: number
  /** 财务（PIT：回看早于公告日时为 null） */
  roe: number | null
  revenue_yoy: number | null
  net_income_yoy: number | null
  gross_margin: number | null
  debt_to_asset_ratio: number | null
  report_period: string | null
  prev_level: ShortlineRadarLevel | null
  transition: ShortlineRadarTransition
  risk: ShortlineRadarRisk
  risk_reason: string | null
}

export interface ShortlineRadarData {
  as_of: string | null
  prev_as_of: string | null
  /** 主场窗口（交易日），恒为 20 */
  window_days: number
  /** 标签统计窗口（交易日），恒为 60 */
  stats_window: number
  summary: {
    arenas: ShortlineRadarArenaSummary[]
    levels: ShortlineRadarLevelSummary[]
    tags: ShortlineRadarTagSummary[]
    /** 四段计数（cold/warming/hot/fading） */
    stages: Record<ShortlineRadarStage, number>
    /** 全市场基线，用来对照「这个标签有没有真的比大盘好」 */
    market: { dd20: number; med_ret20: number }
    total: number
    transitions: Record<ShortlineRadarTransition, number>
    risk: Record<ShortlineRadarRisk, number>
    /** 全量 ST 名单里当日无成交（停牌/退市整理）、因而不在 rows 里的数量 */
    risk_absent: number
    /** 当前可用的最新财报期；null = 该日期尚无已公告财报 */
    financial_period: string | null
  }
  /** 观察漏斗 + 观察池 */
  focus: ShortlineRadarFocus
  rows: ShortlineRadarRow[]
  disclaimer: string
}

// ===== 短线雷达 · 题材战场 =====
// 与后端 app/services/shortline_field.py 的 payload 一一对应。
// 题材**只由个股自己的涨停原因**定义：没有原因 = 没有题材（不传播、不猜）。
// 角色是当日盘口的描述，不是预测：全样本首板后买入 20 日超额 −1.85%（t −15.94）。
export interface FieldStock {
  symbol: string
  name: string | null
  boards: number
  change_pct: number | null
  amount: number | null
  turnover_rate: number | null
  mcap: number | null
  /** 首次封板时刻 "HH:MM"；分钟分区缺失时为 null */
  first_seal: string | null
  /** 当日开板次数 */
  opens: number
  first_lu_date: string | null
  /** 龙虎榜游资净买（元）；该股不在游资榜上时为 null（≠ 0） */
  hm_net: number | null
  /** 毛买（只加正的席位净额） */
  hm_buy: number | null
  hm_seats: string[]
  reason: string | null
  /** 板型：一字板 / T字板 / 换手板（涨停池字段；缺数据为 null） */
  limit_type: string | null
  /** 封单额（元；涨停池字段） */
  seal_amount: number | null
  /** 该股原因里命中的题材词（原话） */
  token: string | null
  /** 题材内角色：龙头 / 先锋 / 后排 */
  role: 'leader' | 'vanguard' | 'rear'
}

export interface FieldMid {
  symbol: string
  name: string | null
  mcap: number | null
  amount: number | null
  change_pct: number | null
  is_leader: boolean
  boards: number
  /** reason = 它本身也在战场名单里；concept = 来自题材别名概念（通常不涨停） */
  via: 'reason' | 'concept'
}

export interface FieldBattlefield {
  key: string
  name: string
  /** 成员各自的原因词（原话），用于显示题材的别名 */
  tokens: string[]
  /** 有涨停原因、且归到本题材的票数（唯一计数口径） */
  n_limit_up: number
  /** 仅概念相连、**没有**涨停原因的票数：提示扩散，不计入任何加总 */
  n_linked: number
  max_boards: number
  ge2: number
  amount: number
  first_seal_median: string | null
  /** 本轮第几天：从窗口内最早首板日算起（描述性，无样本外预测力） */
  theme_age: number | null
  age_capped: boolean
  /** 题材历史：成型天数/段数。研究表明「历史成型次数」比「第几天」有预测力 */
  history: {
    key: string
    formed_days: number
    segments: number
    max_run: number
    tier: 'evergreen' | 'mid' | 'event'
    tier_label: string
    /** 同类题材的样本外次日存活率（全类均值，不是这条题材的个体概率） */
    next_day: number | null
    window_days: number | null
  } | null
  hm_net: number | null
  hm_buy: number | null
  hm_stocks: number
  hm_seats: string[]
  reasons: string[]
  related: { name: string; n: number }[]
  aliases: { name: string; overlap: number }[]
  leader: FieldStock | null
  vanguard: FieldStock | null
  mid: FieldMid | null
  rear: FieldStock[]
  members: FieldStock[]
}

export interface ShortlineFieldData {
  as_of: string | null
  prev_as_of: string | null
  state: 'ok' | 'no_kline' | 'no_data'
  summary: {
    limit_up: number
    /** 可炒涨停：剔除 ST 与北交所后的池子 */
    eligible: number
    /** 有涨停原因的票数 */
    reason_stocks: number
    /** 归入某个战场的票数（= assigned） */
    theme_stocks: number
    /** 有原因、但同族只有它一只（孤证） */
    singleton_stocks: number
    /** 没有涨停原因（或原因全是噪声词） */
    unlabeled: number
    assigned: number
    unassigned: number
    battlefields: number
    broken: number
    seal_rate: number | null
    max_boards: number
    ge2: number
    first_seal_median: string | null
    hm_net: number
    hm_buy: number
    hm_stocks: number
    hm_seats: number
  }
  battlefields: FieldBattlefield[]
  singletons: { symbol: string; name: string | null; boards: number; change_pct: number | null; amount: number | null; token: string; reason: string | null }[]
  unlabeled: { symbol: string; name: string | null; boards: number; change_pct: number | null; amount: number | null; concepts: string[]; reason: string | null }[]
  seats: { name: string; net: number; n: number; rows: { symbol: string; name: string | null; net: number }[] }[]
  lhb: { trade_date: string | null; reason_stocks: number; hot_money_stocks: number }
  caliber: {
    window_days: number
    reason_corpus_days: number
    min_theme_members: number
    mid_min_amount: number
    concept_min_members: number
    concept_max_members: number
    theme_roots: string[]
    synonyms: Record<string, string>
    stop_token_count: number
    theme_history: {
      /** 统计窗口（交易日）：与研究里的 survival 基线一致，硬截断 */
      window_days: number
      segment_gap: number
      min_members: number
      tiers: { evergreen: number; mid: number }
      next_day_survival: Record<'evergreen' | 'mid' | 'event' | 'all', number>
      note: string
    }
    role_rules: Record<'leader' | 'vanguard' | 'mid' | 'rear', string>
    propagation_holdout: {
      concept_jaccard: number
      strict_shared_concept: number
      concept_nb_top3: number
      note: string
    }
  }
}

// ===== 套路裁决 =====
/** 单个套路的每日滚动读数（页面 `/playbook` 唯一数据源）。 */
export interface PlaybookData {
  as_of: string | null
  thermometer: {
    n_days: number
    /** 四量对次日打板收益的滚动相关系数 */
    corr: { seal_rate: number | null; prom_1to2: number | null; premium_today: number | null; max_board: number | null }
    latest: {
      date: string
      seal_rate: number | null
      max_board: number
      prom_1to2: number | null
    }
    series: Array<{ date: string; seal_rate: number | null; max_board: number; prom_1to2: number | null; premium_next: number | null }>
  }
  quant_seat: {
    n: number
    ret_next_open: number | null
    win: number | null
    /** 席位榜比行情晚几个交易日（龙虎榜 T+1 盘后披露的实锤） */
    lhb_lag: number | null
    latest_seat_date: string | null
    series: Array<{ date: string; ret: number; win: number; n: number }>
  }
}

// ===== 北交所 30cm =====
/** 北交所 30cm 涨停的独立裁决读数（页面 `/bj30` 唯一数据源）。 */
export interface Bj30Data {
  as_of: string | null
  /** 涨停池里北交所样本数（254 天 = 0，数据盲区） */
  pool_bj_samples: number
  /** 三档涨停次日开盘溢价对照（同口径，日K直接识别） */
  compare: {
    cm10: { n: number; mean: number | null; median: number | null; win: number | null }
    cm20: { n: number; mean: number | null; median: number | null; win: number | null }
    cm30: { n: number; mean: number | null; median: number | null; win: number | null }
  }
  bj_30cm: {
    n: number
    mean: number | null
    median: number | null
    win: number | null
    p10: number | null
    p25: number | null
    p75: number | null
    p90: number | null
    /** 次日涨超 10%（地天板）的占比 —— 长尾右偏的来源 */
    tail_gt10pct: number | null
    /** 次日亏钱的占比 */
    loss_ratio: number | null
  }
  series: Array<{ date: string; n: number; ret: number; win: number }>
  recent_records: Array<{ date: string; symbol: string; ret: number }>
}

// ===== Strategy Engine =====
/** 参数级联显隐条件 (UI 元数据, 后端原样透传)。三种形态可递归组合:
 *  { param, in } — values[param] ∈ in;  { all: [...] } — 全部成立;  { any: [...] } — 任一成立 */
export interface ParamVisibleIf {
  param?: string
  in?: (string | number | boolean)[]
  all?: ParamVisibleIf[]
  any?: ParamVisibleIf[]
}

/** 仓位策略定义 (设置 → 定义 → 仓位策略 / 回测设置引用) */
export interface PositionPolicyMeta {
  id: string
  label: string
  description: string
  params: StrategyParamDef[]
}
export interface PositionPolicyInfo {
  id: string
  label: string
  description: string
  params: StrategyParamDef[]
  source_file: string
}
export interface PositionPolicyTemplate {
  key: string
  label: string
  description: string
  meta: { id: string; label: string; description: string; params: StrategyParamDef[] }
  code: string
}
export interface PositionPolicySavePayload {
  id?: string
  label: string
  description?: string
  params?: StrategyParamDef[]
  code: string
}

export interface StrategyParamDef {
  id: string
  label: string
  type: 'float' | 'int' | 'select' | 'bool' | 'string'
  default: number | string | boolean
  min?: number
  max?: number
  step?: number
  options?: string[]
  /** UI 元数据: 分组节标题 (相同组名的相邻参数归并) */
  group?: string
  /** UI 元数据: 级联显隐 — 条件成立时显示 (见 ParamVisibleIf) */
  visible_if?: ParamVisibleIf
  /** UI 元数据: select 各选项被选中时批量应用的参数值 (如标的池预设 → 开关+默认值) */
  option_applies?: Record<string, Record<string, string | number | boolean>>
}

export interface CompositeChildInfo {
  id: string
  name: string
  source: string
  weight: number
}

export type StrategyCapabilityKey = 'monitor' | 'overlay' | 'walkforward' | 'paper'

/** 单个能力项: supported=false 时 reason 为不可用原因; supported=true 时 reason 可为约束说明。 */
export interface StrategyCapability {
  supported: boolean
  reason: string
}

export interface StrategyDetail {
  id: string
  name: string
  description: string
  tags: string[]
  source: 'custom' | 'ai' | 'composite'
  research_only?: boolean
  execution_backend: 'polars_expr' | 'matrix_native' | 'python_history_legacy' | 'composite' | 'minute_filter'
  /** 后端按执行后端派生的能力表 (monitor/overlay/walkforward/paper) */
  capabilities: Record<StrategyCapabilityKey, StrategyCapability>
  asset_types: string[]
  timeframes: string[]
  version: string
  basic_filter: Record<string, any>
  params: StrategyParamDef[]
  params_defaults: Record<string, any>
  scoring: Record<string, number>
  scoring_directions: Record<string, ScoringDirection>
  entry_signals: string[]
  exit_signals: string[]
  // 叠加条件 (每策略 overlay 硬过滤); 无覆盖时空数组
  overlay_filter?: CustomSignalCondition[]
  minute_exit_trigger_supported_signals: string[]
  stop_loss: number | null
  take_profit: number | null
  trailing_stop: number | null
  trailing_take_profit_activate: number | null
  trailing_take_profit_drawdown: number | null
  max_hold_days: number | null
  display_limit?: number
  order_by: string
  descending: boolean
  limit: number
  // 叠加策略(composite)专属: 子策略列表与合并模式。非 composite 时为 null。
  composite_children?: CompositeChildInfo[] | null
}

export type ScoringDirection = 'high' | 'low'

export interface StrategyBuildResult {
  code: string
  meta: Record<string, any>
  valid: boolean
  error: string | null
}

export type StrategyBuildStreamEvent =
  | { type: 'meta'; strategy_id?: string; step?: number }
  | { type: 'delta'; content: string }
  | ({ type: 'result' } & StrategyBuildResult)
  | { type: 'error'; message: string }
  | { type: 'ping' }

export interface StrategyCodeSaveResult {
  ok: boolean
  strategy_id: string
  source: 'ai' | 'custom' | 'composite'
  path: string
  meta: Record<string, any>
  research_only?: boolean
}

/** AI 迭代每一轮的回测证据 (stats 为比率, 0.15 = 15%) */
export interface AiIterateRound {
  round: number
  stats: Record<string, number> | null
  change_summary: string
}

export interface AiIterateResult {
  draft_strategy_id: string
  rounds: AiIterateRound[]
  final_code: string
  final_meta: Record<string, any>
}

// ===== Custom Signals (自定义信号) =====
export interface CustomSignalCondition {
  left: string     // 字段名
  op: string       // > >= < <= == !=
  right: string | number  // "field:xxx" 或数字常量 (迁移的历史信号常量为 number, 后端两者均合法)
  leftDays?: number   // 左字段取几日前 (0=当日, 默认)
  rightDays?: number  // 右字段取几日前 (仅 right 为字段时有意义)
}

export interface CustomSignal {
  id: string
  name: string
  kind: 'entry' | 'exit' | 'both'
  conditions: CustomSignalCondition[]
  enabled: boolean
  timeframe?: 'daily' | 'intraday'
  min_bars?: number
  /** 显式输出列名 (缺省 csg_{id}); 迁移自内置的定义沿用 signal_* 原列名, 编辑保存须原样回传 */
  column?: string
}

export interface CustomSignalFieldGroup {
  key: string
  label: string
  fields: { key: string; label: string }[]
}

export interface CustomSignalOptions {
  fields: { key: string; label: string }[]
  groups?: CustomSignalFieldGroup[]
  maxDays?: number
  operators: string[]
  /** string 扩展字段 (概念/行业归属): 这些字段用 stringOperators + 字符串右值 */
  stringFields?: string[]
  stringOperators?: string[]
  kinds: { key: string; label: string }[]
}

export interface CustomSignalAIGenerateResult {
  name: string
  conditions: CustomSignalCondition[]
}

// ===== Monitor (监控规则 + 触发记录) =====
export interface MonitorCondition {
  field: string
  op: string              // truth | > >= < <= == !=
  value?: number | null   // op 非 truth 时必填
}

export type StrategyNotifyEvent = 'buy_signal' | 'sell_signal' | 'pool_entry' | 'pool_exit'

export type SectorKind = 'index' | 'concept' | 'industry'

export interface SectorMonitorTarget {
  key: string
  kind: SectorKind
  name: string
  symbol?: string
  source_id?: string
  field?: string
  source_field?: string
  value?: string
  level?: number | null
  available: boolean
  member_count: number
}

export interface AbnormalWindowInfo {
  /** 实时偏离值 (小数) */
  value: number
  /** 该窗口阈值 (小数) — 后端已按偏离方向取对应侧 (严重异动负向更严) */
  threshold: number
  /** 接近度 |value|/threshold */
  closeness: number
}

export type AbnormalStatus = 'triggered' | 'edge' | 'watch'

export interface AbnormalRow {
  symbol: string
  name: string | null
  board: string
  st: boolean
  close: number | null
  rt_pct: number | null
  windows: Record<string, AbnormalWindowInfo>
  max_closeness: number
  status: AbnormalStatus
}

export interface AbnormalOverview {
  asof: number
  cache_date: string | null
  bench_rt_pct: number
  includes_today: boolean
  rules: Array<{
    board: string
    st: boolean
    /** 各窗口双侧阈值 {up: 正向, down: 负向} (小数) */
    thresholds: Record<string, { up: number; down: number }>
    note: string
  }>
  counts: { triggered: number; edge: number; watch: number }
  rows: AbnormalRow[]
}

// ===== 盘中异动 (enriched 当日信号聚合, 异动监控「盘中」tab) =====
export type IntradaySignalKey = 'limit_up' | 'broken' | 'recovery' | 'limit_down'
  | 'new_high' | 'new_low' | 'volume_surge'

export interface AbnormalIntradayRow {
  symbol: string
  name?: string | null
  close?: number | null
  change_pct?: number | null      // 今日涨跌幅 (小数制)
  amplitude?: number | null       // 日振幅 (小数制)
  vol_ratio_5d?: number | null    // 5日量比
  turnover_rate?: number | null   // 换手率 (百分数原值)
  consecutive_limit_ups?: number | null
  signals: IntradaySignalKey[]    // 命中信号 (按优先级排序)
}

export interface AbnormalIntradayPayload {
  cache_date?: string | null
  counts?: Partial<Record<IntradaySignalKey, number>>
  rows?: AbnormalIntradayRow[]
}

export interface MonitorRule {
  id: string
  name: string
  enabled: boolean
  type: 'strategy' | 'signal' | 'price' | 'market' | 'ladder' | 'sector' | 'abnormal' | 'volume_delta' | 'date'
  asset_type?: 'stock' | 'etf' | 'index'
  scope: 'symbols' | 'all' | 'sector' | 'watchlist_group'
  symbols: string[]
  /** scope=watchlist_group 时绑定的自选分组 id (成员动态解析, 增删自选自动生效) */
  group_id?: string | null
  sector?: string | null
  sector_kind?: SectorKind | null
  sector_targets?: SectorMonitorTarget[]
  sector_trigger?: 'change_pct' | 'momentum'
  threshold_pct?: number
  window_minutes?: 1 | 3 | 5 | 10 | 15
  /** abnormal 专属: 关注窗口 (any=全部) */
  abnormal_window?: 'any' | '3d' | '10d' | '30d'
  strategy_id?: string | null
  direction: 'entry' | 'exit' | 'both' | 'up' | 'down'
  notify_events?: StrategyNotifyEvent[]
  score_min?: number | null
  score_max?: number | null
  conditions: MonitorCondition[]
  logic: 'and' | 'or'
  cooldown_seconds: number
  severity: 'info' | 'warn' | 'critical'
  message: string
  webhook_url?: string
  webhook_enabled?: boolean  // 兼容老规则, 已由 webhook_channels 取代
  webhook_channels?: string[]  // 合法值: feishu | wecom | custom | email
  created_at?: string
  runtime_warning?: string
  /** 读取时派生 (不落盘): 规则当前是否可运行; 仅 strategy 规则会返回 false */
  runnable?: boolean
  /** 读取时派生 (不落盘): 不可运行原因 (如策略类型不支持实时监控) */
  unsupported_reason?: string
  // ladder 专属: 封单监控; volume_delta 复用 metric 表示阈值口径 (volume=手数, amount=金额)
  metric?: 'sealed_vol' | 'sealed_amount' | 'volume' | 'amount'
  threshold?: number                        // 封单 <= 此值时报警
  // volume_delta 专属 (轮询放量): 相邻两次全市场快照的成交量增量(手)
  threshold_volume?: number                 // 单轮增量 >= 此值时报警
  threshold_amount?: number                 // metric=amount 时: 单轮增量 >= 此值(元)时报警
  basic_filter?: VDBasicFilter             // 基础过滤 (与策略 basic_filter 语义对齐)
  // date 类型 (日期提醒): 纯日历窗口, 无行情 conditions
  remind_date?: string | null   // YYYY-MM-DD
  lead_days?: number            // 提前 N 天进入提醒窗口
  lot_id?: string               // 由「持仓提醒」页生成的规则, 托管在批次页 (监控中心只读)
}

// 批次登记 (薄批次, 页面名"持仓提醒") — 只作监控规则生成的载体, 不做任何会计
export interface Lot {
  id: string
  symbol: string
  qty: number
  cost_price: number
  buy_date?: string | null
  target_pct: number
  stop_pct: number
  remind_date?: string | null
  lead_days: number
  created_at?: string
}

/**
 * 席位锁仓状态（持仓排雷）。
 * 只覆盖上过龙虎榜的个股；ETF / 未上榜个股不会出现在 items 里 —— 那是「无数据」，不是「安全」。
 * level=review 仅驱动人工复核，不构成卖出指令（依据按日 t=−1.86，边缘显著）。
 */
export interface SeatRiskItem {
  relay5: number | null
  net5_ratio: number | null
  streak: number | null
  dist_hi: number | null
  level: 'review' | 'watch' | 'ok'
}

export interface SeatRiskResponse {
  /** 状态表的最新席位日，可能早于今天，UI 必须透出 */
  as_of: string | null
  items: Record<string, SeatRiskItem>
}

// ===== Paper (虚拟账户/模拟盘) =====
/** 多账户: 追加 ?account= 查询参数 (缺省账户由后端 default 兜底)。 */
function accUrl(base: string, account?: string): string {
  if (!account) return base
  return `${base}${base.includes('?') ? '&' : '?'}account=${encodeURIComponent(account)}`
}

export interface PaperAccount {
  id: string
  name?: string
  initial_cash: number
  cash: number
  commission_pct: number
  stamp_tax_pct: number
  slippage_bps: number
  queue_limit_orders?: boolean
  status: 'active' | 'frozen'
  created_at: string
}

export interface PaperAccountSummary {
  id: string
  name: string
  status: 'active' | 'frozen'
  initial_cash?: number
  cash?: number
  latest_nav?: number | null
  created_at?: string
}

/** 多账户横向对比行 (GET /api/paper/compare): 概览 + 回合统计 + 定版净值
 *  holdings_count 起的对比字段为后端加法扩展, 旧响应可能缺失 → 可选 */
export interface PaperCompareRow {
  account: string
  name: string
  status: 'active' | 'frozen'
  initial_cash: number
  fees: { commission_pct: number; stamp_tax_pct: number; slippage_bps: number }
  total: number
  cash: number
  market_value: number
  total_pnl: number
  pnl_pct: number | null
  rounds: number
  win_rate: number
  profit_loss_ratio: number | null
  avg_holding_days: number
  realized_pnl: number
  max_drawdown: number | null
  nav: Array<{ date: string; nav: number }>
  /** 对比展示字段 (后端增量, 旧响应可缺) */
  holdings_count?: number
  created_at?: string | null
  last_nav_date?: string | null
  /** 最近两个定版净值的涨跌 (百分数值, 1.5 = +1.5%) */
  day_change_pct?: number | null
  auto_rules?: Array<{ name: string; match_kind: string; match_id: string; side: 'buy' | 'sell'; enabled: boolean }>
  auto_enabled?: number
  /** 盘中实时估算 (后端增量, 当日快照就绪才有): live_* 为快照价口径 */
  live_total?: number | null
  live_pnl_pct?: number | null
  estimating?: boolean
}

/** FIFO 配对回合 (GET /api/paper/rounds): 开仓成本含买入费, 平仓净额扣卖出费 */
export interface PaperRound {
  symbol: string
  open_date: string
  close_date: string
  qty: number
  pnl: number
  pnl_pct: number
  holding_days: number
}

/** 对比批量创建的单个来源 (POST /api/paper/arena/batch_create) */
export interface PaperArenaSource {
  name?: string
  match_kind: 'strategy' | 'rule'
  match_id: string
  side?: 'buy' | 'sell' | 'auto'
  size_mode?: 'fixed_amount' | 'pct_equity'
  size_value?: number
  order_type?: 'market' | 'next_open' | 'close'
  cooldown_days?: number
  /** 最大同时持仓标的数 (0 = 不限); 对齐回测 max_positions 口径 */
  max_positions?: number
}

export interface PaperHolding {
  symbol: string
  asset_type: string
  qty: number
  avg_cost: number
  last_price: number
  market_value: number
  pnl: number
  pnl_pct: number
  available_qty: number
}

export interface PaperNavItem {
  date: string
  cash: number
  mv: number
  nav: number
  benchmark_close?: number
}

export interface PaperOverview {
  initialized: boolean
  account_id?: string
  account_name?: string
  status?: 'active' | 'frozen'
  queue_limit_orders?: boolean
  cash?: number
  market_value?: number
  total?: number
  total_pnl?: number
  initial_cash?: number
  estimating?: boolean
  holdings?: PaperHolding[]
  fees?: { commission_pct: number; stamp_tax_pct: number; slippage_bps: number }
}

export interface PaperOrder {
  id: string
  symbol: string
  asset_type: string
  side: 'buy' | 'sell'
  qty: number
  order_type: 'market' | 'next_open' | 'close'
  status: 'pending' | 'filled' | 'cancelled' | 'expired'
  ref_price?: number | null
  postponed: number
  source: string
  created_at: string
  filled_at?: string | null
  fill_price?: number | null
  fees?: number | null
  reason?: string | null
}

export interface PaperAutoRule {
  id: string
  name: string
  match_kind: 'strategy' | 'rule'
  match_id: string
  /** auto = 跟随策略信号方向 (入场/进池买入, 出场/移出全平); 仅 match_kind=strategy 支持 */
  side: 'buy' | 'sell' | 'auto'
  size_mode: 'fixed_amount' | 'pct_equity'
  size_value: number
  order_type: 'market' | 'next_open' | 'close'
  cooldown_days: number
  /** 最大同时持仓标的数 (仅约束买入开新仓, 0 = 不限); 对齐回测 max_positions 口径 */
  max_positions?: number
  enabled: boolean
  created_at: string
}

export interface PaperFill {
  seq: number
  ts: string
  date: string
  order_id: string | null
  symbol: string
  asset_type: string
  side: 'buy' | 'sell' | 'corp_action'
  qty?: number
  price?: number
  fee?: number
  kind?: 'fill' | 'corp_action'
  factor?: number
  qty_before?: number
  cost_before?: number
}

export interface VDBasicFilter {
  price_min?: number | null                 // 股价下限 (元)
  price_max?: number | null                 // 股价上限 (元)
  market_cap_min?: number | null            // 总市值下限 (元)
  float_cap_min?: number | null             // 流通市值下限 (元)
  float_cap_max?: number | null             // 流通市值上限 (元)
  amount_min?: number | null                // 当日成交额下限 (元)
  exclude_st?: boolean                      // 剔除 ST
}

export interface MonitorRuleOptions {
  threshold_fields: { key: string; label: string }[]
  builtin_signals: { key: string; label: string }[]
  custom_signals: { key: string; label: string }[]
  operators: string[]
  types: { key: string; label: string }[]
  scopes: { key: string; label: string }[]
  logics: { key: string; label: string }[]
  severities: { key: string; label: string }[]
  directions: { key: string; label: string }[]
  intraday_signal_support: {
    available: boolean
    source: string | null
    max_symbols: number
    reason: string
  }
  sector_targets: Record<SectorKind, SectorMonitorTarget[]>
}

export interface AlertEvent {
  ts: number
  rule_id?: string
  rule_name?: string
  source: string
  type: string
  symbol?: string
  name?: string | null
  message: string
  price?: number | null
  change_pct?: number | null
  signals?: string[]
  severity?: string
  strategy_id?: string
  conditions?: MonitorCondition[]
  logic?: 'and' | 'or'
  sector_kind?: SectorKind
  sector_key?: string
  sector_name?: string
  sector_source_field?: string
  sector_value?: string
  sector_level?: number | null
  window_change_pct?: number | null
  coverage_ratio?: number
  valid_count?: number
  total_count?: number
  up_count?: number
  down_count?: number
  leader?: { symbol?: string; name?: string; change_pct?: number } | null
  /** 异动边缘告警 (source=abnormal) 附加字段 */
  abnormal_window?: string
  abnormal_value?: number
  abnormal_threshold?: number
  abnormal_closeness?: number
  /** ext 富化字段 (行业/概念等), 键为 "{configId}__{fieldName}" */
  [key: string]: unknown
}

/** 生成监控规则 id (时间戳 + 随机后缀), 用户无需手动填写。 */
export function genRuleId(): string {
  const ts = Date.now().toString(36)
  const rand = Math.random().toString(36).slice(2, 6)
  return `mr_${ts}_${rand}`
}

// ===== Limit Ladder =====
export interface LimitLadderStock {
  symbol: string
  name?: string | null
  close?: number | null
  change_pct?: number | null
  consecutive_limit_ups?: number | null
  consecutive_limit_downs?: number | null
  status?: 'limit_up' | 'broken' | 'failed' | 'limit_down' | 'recovery' | null
  /** 五档 sealed: real=真封板, fake=假涨停(已归炸板), pending=待确认, null=降级/无能力 */
  sealed_status?: 'real' | 'fake' | 'pending' | null
  /** 封单量(买一/卖一量), 仅真封板有值 */
  sealed_vol?: number | null
  /** 最终状态为涨跌停且当天开高低收四价相同 */
  is_one_word?: boolean
}

export interface LimitLadderTier {
  boards: number
  count: number
  stocks: LimitLadderStock[]
}

export interface LimitLadderResult {
  as_of: string
  tiers: LimitLadderTier[]
  /** 双方向涨跌停计数(修正后, 不论当前 direction) */
  counts?: { up: number; down: number }
  /** 双方向涨跌停原始计数(修正前, 供弹窗对比) */
  counts_raw?: { up: number; down: number }
  /** sealed 数据是否就绪(false→前端显示降级标识) */
  sealed_ready?: boolean
  /** sealed 数据 age(秒), null=盘后定版或无数据 */
  sealed_age?: number | null
  /** sealed 修正统计: real=真封板, fake=假涨停(归炸板), pending=待确认 */
  sealed_counts?: { real: number; fake: number; pending: number }
  /** 涨停侧 sealed 明细 */
  sealed_counts_up?: { real: number; fake: number; pending: number }
  /** 跌停侧 sealed 明细 */
  sealed_counts_down?: { real: number; fake: number; pending: number }
}

// ===== Backtest =====
export interface BacktestResult {
  run_id: string
  config: any
  stats: Record<string, any>
  equity_curve: { date: string; value: number }[]
  trades: any[]
  per_symbol_stats: { symbol: string; total_return: number }[]
}

// ===== Factor Backtest =====
export interface FactorColumn {
  id: string
  label: string
  group: string
  desc: string
}

// ===== Factor Library (注册表, P1) =====
export type FactorKind = 'base' | 'virtual' | 'composite' | 'custom'
export type FactorStability = 'stable' | 'experimental' | 'deprecated'

export interface FactorLibraryItem {
  id: string
  label: string
  group: string
  kind: FactorKind
  version: number
  formula: string
  direction: 'high' | 'low' | 'none'
  unit: string
  warmup_bars: number
  pit: boolean
  asset_types: string[]
  stability: FactorStability
  /** 完整生命周期状态; 内置因子无盘上定义 → null (stability 是它的二元投影) */
  status: 'draft' | 'active' | 'watch' | 'retired' | null
  scale_free: boolean
  dependencies: string[]
}

export interface FactorDslError {
  code: string
  message: string
  position: { offset: number; line: number }
  detail?: Record<string, unknown>
}

export interface FactorValidateResponse {
  ok: boolean
  errors: FactorDslError[]
  dependencies: string[]
  referenced_factors: string[]
  warmup_bars: number
  cross_sectional: boolean
}

export interface FactorTrialResponse {
  ok: boolean
  n_dates: number
  null_ratio: number | null
  ic_mean: number | null
  ic_std: number | null
  ir: number | null
  ic_win_rate: number | null
  t_newey_west?: number | null
  ic_series: { date: string; ic: number; n_symbols: number }[]
  message?: string
}

export interface GroupStat {
  group: number
  label: string
  total_return: number
  annual_return: number
  max_drawdown: number
  sharpe: number
  win_rate: number
}

/** 回测候选 (candidates): 回测报告的持久化标量摘要; metrics 单位为小数 (0.052 = 5.2%) */
export interface BacktestCandidate {
  id: string
  kind: 'factor' | 'strategy'
  name: string
  source_id: string
  metrics: Partial<{
    total_return: number
    annual_return: number
    max_drawdown: number
    sharpe: number
    sortino: number
    win_rate: number
    n_trades: number
    profit_factor: number
    avg_return: number
    median_return: number
  }>
  data_as_of: string | null
  status: 'pending' | 'validated' | 'rejected'
  created_at: string
}

export interface FactorBacktestResult {
  run_id: string
  config: Record<string, any>
  ic_mean: number | null
  ic_std: number | null
  ir: number | null
  ic_win_rate: number | null
  ic_series: { date: string; ic: number }[]
  group_stats: GroupStat[]
  group_nav: Record<string, any>[]
  long_short_stats: Record<string, any>
  long_short_nav: { date: string; value: number }[]
  elapsed_ms: number
  n_symbols: number
  n_dates: number
  error: string | null
}

export interface FactorBatchItem {
  factor_name: string
  label: string
  group: string
  ic_mean: number | null
  ir: number | null
  ic_win_rate: number | null
  long_short_return: number | null
  long_short_max_drawdown: number | null
  n_symbols: number
  n_dates: number
  elapsed_ms: number
  error: string | null
  // metrics_v2 (P3): NW HAC t 值与 BH-FDR q 值; 样本不足为 null (前端降级经验规则)
  t_naive?: number | null
  t_newey_west?: number | null
  nw_lag?: number | null
  p_value?: number | null
  q_value?: number | null
}

export interface FactorBatchResult {
  run_id: string
  config: Record<string, any>
  results: FactorBatchItem[]
  elapsed_ms: number
  n_symbols: number
  n_dates: number
  error: string | null
}

// ===== Factor / strategy mining =====
export type MiningBudgetProfile = 'exploratory' | 'balanced' | 'strict'
export type MiningRunStatus =
  | 'queued'
  | 'running'
  | 'cancelling'
  | 'succeeded'
  | 'succeeded_with_budget_exhausted'
  | 'failed'
  | 'cancelled'
  | 'interrupted'
  | 'skipped_prerequisite'

export interface MiningAvailability {
  asset_type: 'stock' | 'etf'
  budget_profile: MiningBudgetProfile
  trading_bars: number
  required_bars: number
  outer_folds: number
  required_outer_folds: number
  eligible: boolean
  available_start: string | null
  available_end: string | null
  effective_start: string | null
  effective_end: string | null
  suggested_start: string | null
}

/** 挖掘锁诊断 (撞锁降级模式的持有者线索 + 强制释放判定)。 */
export interface MiningLockStatus {
  held: boolean
  mine: boolean
  holder: {
    pid: number
    started_at?: string
    process_started_at?: number
    role?: string
    host?: string
    schema_version?: number
  } | null
  /** 持有者线索来源: 锁文件内容 / 旧格式锁经操作系统扫描反查 */
  holder_source?: 'file' | 'os-scan' | null
  holder_alive: boolean
  pid_consistent: boolean
  active_runs: number
  store_idle_seconds: number | null
  stale_after_seconds: number
  force_releasable: boolean
  reason: string | null
}

export interface MiningRequestV1 {
  factor_names: string[]
  strategy_ids?: string[]
  symbols?: string[] | null
  asset_type?: 'stock' | 'etf'
  start?: string | null
  end?: string | null
  budget_profile?: MiningBudgetProfile
  commission_pct?: number
  stamp_tax_pct?: number
  slippage_bps?: number
  correlation_threshold?: number
  max_combination_factors?: number
  beam_width?: number
  max_finalists?: number
  force?: boolean
}

export interface MiningRunProgress {
  phase: string
  label?: string
  done?: number
  total?: number
  percent?: number
  elapsed_ms?: number
  message?: string
}

export interface MiningRun {
  run_id: string
  signature: string
  status: MiningRunStatus
  request: MiningRequestV1 & { auto?: boolean; auto_screening?: AutoScreening }
  source?: 'manual' | 'scheduled' | 'auto'
  created_at: string
  updated_at: string
  started_at?: string | null
  finished_at?: string | null
  data_as_of?: string | null
  progress?: MiningRunProgress | null
  error?: string | null
  reused?: boolean
  summary?: MiningResultSummary | null
}

// 自动挖掘 L1 筛选摘要 (后端 app/services/auto_mining.py 产出结构)
export interface AutoScreening {
  profile: MiningBudgetProfile
  gate: { min_abs_ic: number; min_abs_ir: number; min_abs_t: number; max_q: number }
  screen_window: { start: string; end: string }
  n_total: number
  n_qualified: number
  pool: string[]
  pool_truncated: boolean
  qualified: Array<{ factor_name: string; label: string; group: string; ic: number | null; ir: number | null; t: number | null; q: number | null; direction: 1 | -1 }>
  failed: Array<{ factor_name: string; label: string; group: string; ic: number | null; ir: number | null; t: number | null; q: number | null; reason: string }>
  reason_counts: Record<string, number>
  elapsed_ms: number
}

export interface MiningAutoStartPayload {
  asset_type?: 'stock' | 'etf'
  start?: string | null
  end?: string | null
  budget_profile?: MiningBudgetProfile
  correlation_threshold?: number
  force?: boolean
}

export interface MiningAutoStartResponse {
  started: boolean
  reason?: string
  run?: MiningRun
  screening?: AutoScreening
}

export interface MiningResultSummary {
  factor_count: number
  selected_factor_count: number
  candidate_count: number
  valid_fold_count: number
  skipped_fold_count: number
  confidence: 'low' | 'standard' | 'high'
  budget_exhausted?: boolean
  elapsed_ms?: number
  peak_rss_bytes?: number
}

export interface MiningFactorRow {
  factor_name: string
  label?: string
  direction: 1 | -1
  score: number | null
  ic_mean: number | null
  ir: number | null
  coverage: number | null
  turnover: number | null
  spread_return?: number | null
  spread_sharpe?: number | null
  selected: boolean
  excluded_reason?: string | null
}

export interface MiningRegimeRow {
  state: 'overall' | 'strong' | 'range' | 'weak' | string
  label: string
  n_dates: number
  total_return: number | null
  sharpe: number | null
  max_drawdown: number | null
}

export interface MiningFoldRow {
  fold: number
  label?: string
  train_start?: string
  train_end?: string
  test_start?: string
  test_end?: string
  selected_factors?: string[]
  total_return: number | null
  sharpe: number | null
  max_drawdown?: number | null
  n_trades?: number | null
  skipped?: boolean
  reason?: string | null
  evaluation_kind?: 'selected' | 'cross' | 'benchmark' | null
}

export interface MiningCandidateGate {
  qualified: boolean
  reasons: string[]
}

export interface MiningCandidateRow {
  signature: string
  name: string
  kind: 'factor_combination' | 'existing_strategy'
  factor_names?: string[]
  strategy_id?: string | null
  regime_state?: string | null
  score: number | null
  oos_return: number | null
  oos_sharpe: number | null
  oos_max_drawdown: number | null
  oos_positive_fold_ratio: number | null
  oos_n_trades: number | null
  confidence: 'low' | 'standard' | 'high'
  valid_folds?: number | null
  skipped_folds?: number | null
  promoted_candidate_id?: string | null
  published_strategy_id?: string | null
  gate?: MiningCandidateGate | null
  folds?: MiningFoldRow[]
}

export interface MiningTelemetry {
  elapsed_ms?: number
  peak_rss_bytes?: number
  panel_scans?: number
  matrix_bytes?: number
  cache_hits?: number
  fold_reuses?: number
  serialized_result_bytes?: number
  phase_ms?: Record<string, number>
}

export interface MiningRequestSummary {
  asset_type: string
  budget_profile: string
  start: string | null
  end: string | null
  factor_count: number
  strategy_count: number
  commission_pct: number | null
  stamp_tax_pct: number | null
  slippage_bps: number | null
  correlation_threshold: number | null
}

export interface MiningResult {
  run_id: string
  methodology_version: string
  algorithm_version: string
  data_as_of: string | null
  summary: MiningResultSummary
  request_summary?: MiningRequestSummary | null
  factors: MiningFactorRow[]
  correlation: {
    labels: string[]
    matrix: (number | null)[][]
    pair_counts?: (number | null)[][]
    threshold: number
  }
  regimes: MiningRegimeRow[]
  candidates: MiningCandidateRow[]
  folds: MiningFoldRow[]
  telemetry: MiningTelemetry
}

export interface MiningEvent {
  id: number
  type: string
  timestamp?: string
  payload?: Record<string, unknown>
  message?: string
}

export interface MiningScheduleConfig {
  mining_schedule_enabled: boolean
  mining_schedule_weekday: number
  mining_budget_profile: Exclude<MiningBudgetProfile, 'exploratory'>
}

export type ResearchCandidateKind = 'factor' | 'strategy'
export type ResearchCandidateStatus = 'pending' | 'validated' | 'rejected'

export interface ResearchCandidate {
  id: string
  kind: ResearchCandidateKind
  name: string
  source_id: string
  config: Record<string, unknown>
  metrics: Record<string, number | string | boolean | null>
  data_as_of: string | null
  status: ResearchCandidateStatus
  created_at: string
  updated_at: string
}

export interface ResearchCandidateCreate {
  kind: ResearchCandidateKind
  name: string
  source_id: string
  config: Record<string, unknown>
  metrics: Record<string, number | string | boolean | null>
  data_as_of?: string | null
  status?: ResearchCandidateStatus
}

// ===== Strategy Backtest =====
export interface StrategyBacktestTrade {
  symbol: string
  name?: string
  entry_date: string
  exit_date: string
  entry_price: number
  exit_price: number
  pnl_pct: number
  duration: number
  exit_reason: string
  shares?: number
  lots?: number
  position_pct?: number
  entry_value?: number
  exit_value?: number
  pnl_amount?: number
  entry_score?: number | null
  entry_signal_date?: string | null
  exit_signal_date?: string | null
  blocked_exit_days?: number
  entry_signal_id?: string | null
  exit_signal_id?: string | null
}

export interface BacktestEvidenceCheck {
  kind: string
  cutoff: string
  status: 'completed' | 'error'
  differences: number
  compared_values: number
  error?: string
  examples: {
    date: string; symbol: string; field: string; cutoff: string
    baseline: number | string | boolean | null
    recomputed: number | string | boolean | null
  }[]
}

export interface BacktestEvidence {
  schema_version: number
  run_id: string
  created_at: string
  runtime: { application: string; python: string; polars: string; numpy: string; code_sha256: string }
  config: Record<string, unknown>
  config_sha256: string
  strategy: { id: string; backend: string; sha256: string; changed_during_run: boolean }
  data: {
    sha256: string
    origin: string
    asset_type: string
    daily_price_basis: string
    datasets: Record<string, {
      sha256: string; fields: Record<string, string>; rows: number; symbols: number | null
      start: string | null; end: string | null
    }>
  }
  reproducibility_sha256: string
  lookahead: {
    status: 'passed' | 'failed' | 'partial' | 'error' | 'insufficient' | 'cancelled'
    sampled: boolean
    differences: number
    checks: BacktestEvidenceCheck[]
    reports: { scope: string; status: string; checks: BacktestEvidenceCheck[]; differences: number }[]
  }
  persistence: { status: 'saved' | 'error'; error?: string }
  execution_timing?: {
    status: 'passed' | 'failed' | 'insufficient'
    compared_values: number
    differences: number
    examples: { symbol: string; side: string; signal_date: string; fill_date: string }[]
  }
  limitations: string[]
}

export interface StrategyBacktestResult {
  run_id: string
  config: Record<string, any>
  stats: Record<string, any>
  equity_curve: { date: string; value: number; cash?: number; positions?: number; exposure?: number }[]
  drawdown_curve: { date: string; value: number }[]
  benchmark_curve?: { date: string; value: number; close?: number; name?: string; symbol?: string }[]
  trades: StrategyBacktestTrade[]
  /** v1 因子归因: 入场信号日因子值快照 × 成交盈亏 (胜/败单均值对比); 无评分因子或分钟路径时为 null */
  factor_attribution?: {
    factors: { factor: string; win_mean: number | null; lose_mean: number | null; win_n: number; lose_n: number }[]
    n_win: number
    n_lose: number
  } | null
  per_symbol_stats: {
    symbol: string
    n_trades: number
    total_return: number
    win_rate: number
    best: number
    worst: number
  }[]
  strategy_info: {
    id: string
    name: string
    description: string
    entry_signals: string[]
    exit_signals: string[]
    stop_loss: number | null
    take_profit: number | null
    trailing_stop: number | null
    trailing_take_profit_activate: number | null
    trailing_take_profit_drawdown: number | null
    score_min: number | null
    score_max: number | null
    max_hold_days: number | null
    source: string
    execution_backend?: string
    // 叠加策略回测: 子策略构成与权重归因
    composite_children?: { id: string; weight: number }[]
  }
  elapsed_ms: number
  error: string | null
  evidence?: BacktestEvidence | null
}

// ===== Settings =====

/** 端点发现清单 —— 对应 tickflow.org/endpoints.json */
export interface EndpointItem {
  id: string
  url: string
  label: string
  region?: string
  description?: string
  premium?: boolean
}

export interface EndpointManifest {
  version?: number
  description?: string
  healthPath?: string
  /** 每端点测试轮数,用于 /health 多轮探测取中位数 */
  testRounds?: number
  endpoints: EndpointItem[]
  /** 数据来源:remote=远程拉取 / fallback=内置回退列表 */
  source?: 'remote' | 'fallback'
}

/** 赞助商模型条目 — /v1/models 的 pricing/context_length 精简视图 */
export interface SponsorModelItem {
  id: string
  context_length?: number | null
  discount_rate?: number
  input_price?: number | null
  output_price?: number | null
  /** 忙时折扣率 (timePricing 的 BUSY 档); 无忙闲时定价的模型为 null */
  busy_discount_rate?: number | null
  /** 闲时折扣率 (timePricing 的 OFF_PEAK 档) */
  offpeak_discount_rate?: number | null
  /** 闲时时段说明, 上游原文 (如 "00:00-09:00、12:00-14:00、18:00-00:00") */
  offpeak_label?: string | null
  /** 上游判定的当前时段: BUSY / OFF_PEAK */
  current_band?: string | null
  /** 当前时段对应的折扣率 */
  current_discount_rate?: number | null
}

export interface SettingsState {
  mode: 'none' | 'free' | 'api_key'
  tickflow_api_key_masked: string
  has_tickflow_key: boolean
  tier_label: string
  current_endpoint: string
  probe_log: string[]
  missing_caps: string[]
  extras_caps: string[]
  // 首次使用引导
  onboarding_completed: boolean
  // 配置文件位置 (secrets.json: AI 与数据源 Key 统一存放)
  secrets_path?: string
  // AI 配置
  ai_provider: string
  ai_protocol?: string
  ai_base_url: string
  ai_api_key_masked: string
  has_ai_key: boolean
  ai_configured?: boolean
  ai_model: string
  ai_openai_model?: string
  ai_reasoning_effort?: string
  ai_codex_model?: string
  ai_codex_command?: string
  ai_codex_reasoning_effort?: string
  ai_user_agent: string
  ai_max_output_tokens?: number
  ai_context_window?: number
  ai_round_checkpoint?: number
}

/** 保存 TickFlow Key 的响应(先探后存) */
export interface SaveTickflowKeyResult {
  ok: boolean
  /** ok=false 且 key 无效时的原因标识,前端据此提示「Key 无效」 */
  reason?: 'invalid'
  error?: string
  mode?: 'none' | 'free' | 'api_key'
  tier_label?: string
  current_endpoint?: string
  tickflow_api_key_masked?: string
  capabilities_count?: number
}

export interface DataSourceItem {
  name: string
  display_name: string
  datasets: string[]
  path?: string | null
}

/** 内置可选插件数据源 (plugins/ 目录, 需手动装依赖) */
export interface SourcePackagePreview {
  manifest: { name: string; display_name?: string; version: string; author?: string; description?: string; datasets: string[] }
  digest: string
  errors: string[]
  installed_version: string | null
  pending_version?: string | null
  revision?: string
}

export interface ExtensionPackagePreview {
  manifest: { id: string; display_name?: string; version: string; author?: string; description?: string; backend: string; frontend?: string }
  digest: string
  revision: string
  errors: string[]
  files: string[]
  installed_version: string | null
  pending_version?: string | null
}

export interface ManagedExtensionPackage {
  id: string
  name: string
  version?: string | null
  pending_version?: string | null
  previous_version?: string | null
  runtime_version?: string | null
  enabled: boolean
  frontend?: boolean
  status: string
  error: string
  pending_remove?: boolean
  failed_version?: string | null
  revision?: string
}

export type ImportCenterPreview =
  | { kind: 'resources'; preview: ResourceTransferPreview }
  | { kind: 'backup'; preview: ConfigBackupInspect }
  | { kind: 'source'; preview: SourcePackagePreview }
  | { kind: 'extension'; preview: ExtensionPackagePreview }
  | { kind: 'page'; preview: { filename: string; size: number; digest: string; source: boolean; suggested_id: string } }

export interface PluginDataSourceItem {
  can_test?: boolean
  origin?: 'builtin' | 'external'
  version?: string
  enabled?: boolean
  pending_version?: string | null
  previous_version?: string | null
  pending_remove?: boolean
  update_error?: string | null
  name: string
  display_name: string
  datasets: string[]
  runtime: string          // node | python | none
  available: boolean       // 依赖是否已安装
  status: string           // 可用性原因 (供 UI 显示)
  description: string
  install_hint: string     // 未装依赖时显示的安装命令
  homepage?: string        // 插件官网/申请地址 (manifest 可选声明)
  homepage_label?: string  // 官网入口文案，缺省使用「显示名 官网」
  api_key_env?: string     // 声明后设置页提供 Key 输入框 (先探后存)
  api_key_masked?: string  // 当前生效 Key 的脱敏串 (secrets.json 优先, .env 兜底; 与 TickFlow Key 同一展示契约)
  billing?: string         // 计费标识 (可选): "points" → 能力芯片/适配行标注「积分」
  billing_note?: string    // 计费提示 (可选): 积分消耗与频率/范围的关系, 按警示样式展示
  usage_notes?: string[]   // 使用要点 (可选): 各能力规模/节奏, 详情卡以列表展示
  key_manage_url?: string  // Key/账务管理页 (可选): 插件详情展示入口链接
  key_manage_label?: string // 账户入口文案，缺省使用「管理 Key / 查看账户用量」
}

/** 数据源路由偏好字段 (每个能力一个, 与后端能力注册表一一对应) */
export type ProviderField =
  | 'daily_data_provider'
  | 'adj_factor_provider'
  | 'minute_data_provider'
  | 'full_minute_data_provider'
  | 'depth5_data_provider'
  | 'realtime_data_provider'
  | 'financial_data_provider'

/** 能力路由矩阵中的一个候选源 (candidates 只含当前确实可提供该能力的源) */
export interface CapabilityCandidate {
  name: string
  display: string
  kind: 'builtin' | 'plugin' | 'custom'
  available: boolean
  status: string
  note?: string | null
}

/** 一个能力 (标准化数据集) 的路由视图 */
export interface CapabilityRoute {
  id: string
  label: string
  desc: string
  field: ProviderField | null                    // null = 不可路由能力 (仅 TickFlow 提供)
  default: string
  tf_tier: string                                  // TickFlow 所需最低订阅档位
  tf_available: boolean                            // 当前 TickFlow 档位是否提供该能力
  usable: boolean                                  // 生效源当前能否真正提供 (各页能力门控的统一判定)
  current: string                                  // 原始偏好值
  current_display: string
  effective: string                                // 当前生效源 (独立路由, current 即生效)
  effective_display: string
  candidates: CapabilityCandidate[]                // 当前可用候选 (按当前 TickFlow 档位过滤)
  pending: CapabilityCandidate[]                   // 声明了该能力但未就绪的源 (置灰提示)
}

export interface CapabilityMatrix {
  tickflow_tier?: string                           // TickFlow 当前档位基础名 (none/free/...)
  capabilities: CapabilityRoute[]
}

export interface DataSourceLoadError {
  name?: string
  path: string
  errors: string[]
}

export interface DataSourcesResponse {
  builtin: DataSourceItem[]
  plugins: PluginDataSourceItem[]
  custom: DataSourceItem[]
  errors: DataSourceLoadError[]
  config_dir: string
}

export interface DataSourceTestResult {
  error?: string
  provider: string
  dataset: string
  rows: number
  columns: string[]
  preview: Record<string, unknown>[]
}

/** 插件 Key 保存结果 (先探后存: 无效 Key 返回 ok=false 且不落盘) */
export interface PluginKeyResult {
  ok: boolean
  reason?: string
  error?: string
  api_key_masked?: string
  plugin_available?: boolean
  plugin?: PluginDataSourceItem | null
}

export interface DatasetConfig {
  url: string
  method: string
  batch?: number | null
  rpm?: number | null
  response_path: string
  field_map: Record<string, string>
  transforms?: Record<string, string>
  symbols_param?: string
  start_param?: string
  end_param?: string
  asset_type_param?: string | null
  freq_param?: string | null
  timeout?: number | null
}

export interface AuthConfig {
  type: string
  token_env?: string | null
  header?: string
  param?: string
}

export interface CustomSourceConfig {
  name: string
  display_name: string
  auth: AuthConfig
  datasets: Record<string, DatasetConfig>
}

export interface WecomBotStatus {
  enabled: boolean
  running: boolean
  connected: boolean
  bot_id_configured: boolean
  secret_configured: boolean
  last_error: string
}

/** API Token 记录 (管理视图, 不含哈希) */
export interface ApiTokenRecord {
  id: string
  name: string
  scopes: string[]
  created_at: string
  last_used_at?: string | null
  revoked: boolean
}

/** 声效语音包 (用户上传的自定义提示音) */
export interface SoundPack {
  name: string
  size: number
  ext: string
}

/** 配置备份 — 预览 (inspect) 与导入结果 (apply), 对应后端 config_backup */
export interface ConfigBackupCategoryCount {
  key: string
  label: string
  count: number
  conflicts: number
}

export interface ConfigBackupInspect {
  created_at: string
  app_version: string
  has_secrets: boolean
  categories: ConfigBackupCategoryCount[]
  total_files: number
  conflict_files: number
  out_of_scope_files: number
}

export interface ConfigBackupApplyCategory {
  key: string
  label: string
  imported: number
  skipped_conflict: number
  failed: { file: string; error: string }[]
  /** 导入即冒烟 (仅 custom_signals/custom_factors): 逐条校验+编译+依赖检查结果 */
  smoke?: (DefinitionSmokeResult & { file: string })[]
}

/** 统一定义目录项 (GET /api/definitions) — 信号+因子统一视图 */
export interface DefinitionsCatalogItem {
  kind: 'signal' | 'factor'
  id: string
  label: string
  enabled?: boolean
  timeframe?: string
  lang: string
  status?: string
  group?: string
  dependencies?: string[]
  warmup_bars?: number | null
  /** 目录不因单个坏定义失败 — 坏条目携带错误原因 (隔离要求) */
  error?: string
}

export type ResourceKind = 'strategy' | 'signal' | 'factor'
export interface ResourceRef { kind: ResourceKind; id: string }
export interface TransferResource extends ResourceRef { label: string; description?: string; source?: string; draft?: boolean }
export interface ResourceTransferEntry {
  key: string
  kind: ResourceKind | 'settings' | 'code'
  id: string
  label: string
  path: string
  dependencies: string[]
  local_dependencies: string[]
  issues: string[]
  action: 'create' | 'reuse' | 'conflict'
  draft?: boolean
  comparison?: { local: string; incoming: string; truncated: boolean } | null
  referenced_by?: string[]
}
export interface ResourceTransferPreview {
  roots: string[]
  entries: ResourceTransferEntry[]
  counts: Record<string, number>
  revision: string
}
export interface ResourceTransferResult {
  imported: number
  reused: number
  counts: Record<ResourceKind, number>
  resources: string[]
  changed: string[]
  drafts?: string[]
}

/** 导入冒烟结果 (POST /api/definitions/smoke) */
export interface DefinitionSmokeResult {
  ok: boolean
  issues: { code: string; message: string }[]
  dependencies: string[]
  warmup_bars: number | null
}

export interface ConfigBackupApplyResult {
  categories: ConfigBackupApplyCategory[]
  preferences_merged: boolean
  secrets_merged: boolean
  skipped_unselected: number
  out_of_scope_files: number
  reload_hints: Record<string, boolean>
}

export interface Preferences {
  realtime_quotes_enabled: boolean
  watchlist_groups_in_nav: boolean
  minute_sync_enabled: boolean
  minute_sync_days: number
  minute_sync_segment_days: number
  minute_refresh_enabled: boolean
  minute_refresh_interval: number
  daily_data_provider?: string
  adj_factor_provider?: string
  minute_data_provider?: string
  /** 全量分钟 (盘中全市场分钟落盘) 生效源; 默认 tickflow (需 Expert 档) */
  full_minute_data_provider?: string
  /** 分钟源 1 分钟历史深度(交易日); null/缺省 = 深历史 (如 tickflow)。分时档位据此收窄 */
  minute_history_days?: number | null
  depth5_data_provider?: string
  realtime_data_provider?: string
  financial_data_provider?: string
  data_source_job_timeout_s: number
  data_source_long_job_timeout_s: number
  minute_batch_compress: boolean
  daily_batch_compress: boolean
  realtime_pull_stock?: boolean
  realtime_pull_etf?: boolean
  pipeline_pull_a_share: boolean
  pipeline_pull_etf: boolean
  pipeline_pull_index: boolean
  pipeline_regime_enabled: boolean
  /** 自动发卡配置（决策账本盘后管道） */
  decision_auto?: DecisionAutoConfig
  regime_batch_days: number
  regime_warmup_days: number
  pipeline_index_symbols: string
  pipeline_schedule: { hour: number; minute: number }
  instruments_schedule: { hour: number; minute: number }
  enriched_batch_size: number
  index_daily_batch_size: number
  /** daily-batch 单请求标的数上限, 同时是前端分块大小 (系统设置 → 批量请求) */
  daily_batch_symbols: number
  /** minute-batch 单请求标的数上限, 同时是前端分块大小 */
  minute_batch_symbols: number
  /** 回测/优化 worker RSS 内存上限 (GiB), 0 = 不限制 (系统设置 → 性能与内存) */
  backtest_worker_rss_limit_gib: number
  /** 本机允许填写的上限 (GiB): 容器内存的 60%, 由后端按 cgroup 算出 */
  backtest_worker_rss_limit_max_gib: number
  limit_ladder_monitor_enabled: boolean
  depth_polling_interval: number
  depth_finalize_time: { hour: number; minute: number }
  review_schedule: { enabled: boolean; hour: number; minute: number }
  review_push_channels: string[]
  review_push_mode?: 'auto' | 'manual'
  /** 用户自定义复盘系统提示词；空串 = 使用内置默认模板 */
  market_recap_system_prompt?: string
  sse_refresh_pages: Record<string, boolean>
  strategy_monitor_enabled: boolean
  strategy_monitor_ids: string[]
  system_notify_enabled: boolean
  feishu_webhook_url?: string
  feishu_webhook_secret?: string
  wecom_webhook_url?: string
  custom_webhook_url?: string
  custom_webhook_secret_set?: boolean
  email_smtp_config?: EmailSmtpConfig
  email_smtp_password_set?: boolean
  wecom_bot_id?: string
  wecom_bot_secret?: string
  wecom_bot_enabled?: boolean
  webhook_enabled_default?: boolean
  webhook_default_channels?: string[]
  nav_order: string[]
  nav_hidden: string[]
  /** 看板自定义布局; null/缺省 = 未自定义(前端内置默认布局) */
  dashboard_layout: { v: number; items: Array<{ i: string; t: string; x: number; y: number; w: number; h: number; p?: Record<string, string> }> } | null
  screener_auto_run: boolean
  /** AI 助手动作工具是否免确认直接执行 (默认 false) */
  assistant_auto_approve_actions: boolean
  /** AI 助手打开时是否显示毛玻璃遮罩, 点击遮罩关闭 (默认 true) */
  assistant_mask_enabled: boolean
  minute_intraday_refresh: boolean
  minute_intraday_refresh_interval: number
  monitor_ext_fields: { concept: MonitorExtFieldItem | null; industry: MonitorExtFieldItem | null }
}

export interface EmailSmtpConfig {
  host: string
  port: number
  security: 'ssl' | 'starttls' | 'none'
  username: string
  from_address: string
  to_addresses: string[]
}

/** 监控中心 ext 字段单项配置 (行业/概念标签的来源 + 显示裁剪) */
export interface MonitorExtFieldItem {
  /** "configId.fieldName" */
  field: string
  /** 显示前N个标签, 0=不限制 */
  maxTags?: number
  /** 隐藏的位置 (0-based), 如 [0] 表示隐藏第一个 */
  hiddenIndices?: number[]
}
export interface StrategyAlertEvent {
  source: 'strategy' | 'depth'
  type: string
  strategy_id?: string
  symbol?: string
  name?: string | null
  message: string
  price?: number | null
  change_pct?: number | null
  signals?: string[]
  /** ext 富化字段 (行业/概念等), 键为 "{configId}__{fieldName}" */
  [key: string]: unknown
}

// ===== 板块切换 (盘中轮动, 全量分钟聚合) =====
export interface SectorRotationPoint {
  time: string
  rotation: number
  leader: string
  leader_pct: number | null
  market_pct: number | null
  /** 该桶上穿 0 轴 (转强) 的板块数 */
  cross_up?: number
  /** 该桶下穿 0 轴 (转弱) 的板块数 */
  cross_down?: number
}

/** 0 轴穿越事件 (涨跌切换): dir=up 转强 / down 转弱 */
export interface SectorCrossEvent {
  time: string
  name: string
  dir: 'up' | 'down'
  pct: number | null
}

export interface SectorRotationSector {
  name: string
  pct_now: number | null
  pct_prev: number | null
  rank_now: number | null
  rank_prev: number | null
  rank_change: number | null
  flow: number | null
  score: number | null
  n_members: number
  n_members_with_bars: number
}

export interface SectorRotation {
  status: 'ok' | 'no_data' | 'empty'
  reason?: string
  date?: string
  kind?: 'concept' | 'industry'
  basis?: string
  flow_field?: string | null
  flow_available?: boolean
  bucket_minutes?: number
  member_count?: number
  /** 内置属性板块排除名单 (供前端编辑器预填/恢复默认) */
  default_exclude_sectors?: string[]
  /** 自动活跃榜成员数上限 */
  max_auto_members?: number
  as_of?: string
  timeline: SectorRotationPoint[]
  /** 0 轴穿越事件 (全市场板块, 最新在前, 封顶 120 条) */
  cross_events?: SectorCrossEvent[]
  sectors: SectorRotationSector[]
  /** 热度板块 × 分钟桶涨幅矩阵 (行序同 sectors, 供热力图按分钟轮动展示) */
  series?: {
    buckets: string[]
    /** 展示板块名 (活跃榜 TopN 或自定义监控清单, 涨幅走势线模式共用) */
    sectors: string[]
    /** matrix[行][列] = 该板块该桶涨幅; 无行情为 null */
    matrix: (number | null)[][]
  }
  /** 全部板块清单按活跃度降序 (近 30 分钟成分股成交额合计; 量额缺失为 null 排后; 永不剔除) */
  universe?: SectorRotationUniverseItem[]
}

export interface SectorRotationUniverseItem {
  name: string
  pct_now: number | null
  activity: number | null
  n_members: number
  n_members_with_bars: number
  /** 被自动活跃榜过滤 (排除名单/成员数超限); 仅影响自动选取, 仍可手动加入自定义 */
  excluded?: boolean
}

/** 页面插件元数据 — data/ext_pages/{id}/page.json, 后端源 app/services/ext_pages.py */
export interface RuntimePagePack {
  id: string
  enabled: boolean
  label: string
  path: string
  size: number
  sha256: string
  uploaded_at: number
  error: string
  managed_by?: string
  version?: string
}

// ===== 升级保护 (二次开发) =====
/** 报告文件分类: restorable=新版没动可恢复 / conflict=双方都改需手工合并 /
 *  match=内容已一致 / added_lost=用户新建文件新版没有 */
export type UpgradeGuardCategory = 'restorable' | 'conflict' | 'match' | 'added_lost'

export interface UpgradeGuardReportFile {
  relpath: string
  category: UpgradeGuardCategory
  current_exists: boolean
}

export interface UpgradeGuardReport {
  id: string
  from_version: string
  to_version: string
  created_at: string
  counts: Record<UpgradeGuardCategory, number>
  files: UpgradeGuardReportFile[]
  dir: string
}

export interface UpgradeGuardStatus {
  enabled: boolean
  reason?: string
  scanning?: boolean
  program_root?: string
  manifest_version?: string | null
  current_version?: string
  last_scan?: string
  modified?: string[]
  added?: string[]
  backup_dir?: string
  reports_dir?: string
  pending_report?: UpgradeGuardReport | null
}

// ===== 策略守护 (发布后持续复验) =====
export interface GuardianConfig {
  guardian_schedule_enabled: boolean
  guardian_watch_pct: number
  guardian_retire_pct: number
  guardian_k_max: number
  lab_mined_slot_limit: number
}

export interface GuardianRun {
  run_id: string
  status: string
  request: Record<string, any>
  created_at: string | null
  updated_at: string | null
  started_at: string | null
  finished_at: string | null
  error: string | null
  progress: { done?: number; total?: number; strategy_id?: string; verdict?: string } | null
}

export interface GuardianProfile {
  strategy_id: string
  name: string | null
  status: 'pending' | 'healthy' | 'watch' | 'retired'
  status_reason: string | null
  status_since: string | null
  baseline: {
    kind: 'mining_gate' | 'trailing_reference' | null
    data_as_of: string | null
    objective: string | null
    score: number | null
    n_trades: number | null
    max_drawdown: number | null
  }
  checks_count: number
  consecutive_watch: number
  alert: boolean
  last_check: {
    checked_at: string | null
    verdict: 'healthy' | 'watch' | 'retired' | null
    skipped: boolean
    reason: string | null
    error: string | null
    degradation_pct: number | null
    objective: string | null
    window_start: string | null
    window_end: string | null
    k: number | null
    reasons: string[]
  } | null
  updated_at: string | null
}

export interface GuardianCombinationSuggestion {
  a: string
  b: string
  corr: number
  common_days: number
}

export interface GuardianCombinations {
  schema_version?: number
  generated_at?: string
  window_start?: string
  window_end?: string
  pairs_evaluated?: number
  suggestions: GuardianCombinationSuggestion[]
}

export interface GuardianOverview {
  items: GuardianProfile[]
  config: GuardianConfig
  active_run: GuardianRun | null
  combinations: GuardianCombinations | null
}

export interface LoopAlphaTheme {
  candidate_id: string
  formula: string
  template?: string | null
  seeds?: string | null
  direction?: 'high' | 'low' | null
  confirmation_ic?: number | null
  confirmation_q?: number | null
  dsr?: number | null
}

export interface LoopAlphaRun {
  run_id: string
  status?: string | null
  created_at?: string | null
  elapsed_s?: number | null
  generated?: number | null
  confirmed?: number | null
  provisional?: number | null
  confirmed_themes?: number | null
  /** DSR 门槛 (来自该 run 的 config.min_dsr, 老 run 缺省 0.90) */
  min_dsr?: number | null
  /** 通过 DSR 门槛的主题数; 为 0 时本次搜索的结论是「没找到」 */
  dsr_pass?: number | null
  top_themes?: LoopAlphaTheme[]
}

export interface LoopFreshnessEntry {
  page: 'strategy' | 'factor' | 'backtest'
  label: string
  subject: string
  last_at: string | null
  age_days: number | null
  state: 'fresh' | 'aging' | 'stale' | 'never'
  /** 门槛随响应下发, 前端不另存一份 */
  fresh_days: number
  stale_days: number
  detail: {
    alpha_run?: LoopAlphaRun | null
    mining_run?: { run_id?: string | null; status?: string | null; created_at?: string | null; finished_at?: string | null } | null
    candidates?: number
    published?: number
    profiles?: number
    by_status?: Record<string, number>
  }
}

export interface LoopAdmissionItem {
  strategy_id: string
  verdict: 'admitted' | 'blocked'
  stage: 'unadopted' | 'guardian_status' | 'baseline_not_oos' | 'no_check' | 'degraded' | 'admitted'
  reasons: string[]
  status: string | null
  baseline_kind: string | null
  degradation_pct: number | null
  last_checked_at: string | null
  last_verdict: string | null
  in_ledger: boolean
  in_paper: boolean
  /** 环境标注：headwind 只表示 β 没有顺风，不改变 verdict（策略本身仍可能健康）。 */
  regime?: 'headwind' | 'neutral'
  /**
   * 持仓拥挤度：该策略最近一张有标的的卡，选股落在当日换手率分位何处。
   * 只读暴露，不改 verdict —— 高换手策略在牛市里正是靠这个暴露赚钱。
   */
  crowding?: LoopCrowdingExposure | null
}

export interface LoopCrowdingExposure {
  pct: number
  max_pct: number
  covered: number
  card_as_of: string | null
  card_id: string | null
  crowded: boolean
}

export interface LoopCrowding {
  available: boolean
  quantile: number
  crowded_share: number | null
  note: string
}

/**
 * 市场环境层。**只描述、不阻断**：广度阈值 50% 附近是尖峰而非平台，
 * 且该状态对未来 20 日无预测力（中位 −0.11%），所以它不会否决任何准入。
 */
export interface LoopMarketContext {
  state: 'risk_on' | 'risk_off' | 'unknown'
  as_of: string | null
  breadth_20d: number | null
  eq_ma20_bp: number | null
  window: number
  samples: number | null
  threshold: number
  note: string
  error?: string
  evidence?: {
    fwd20_median_pct: number
    fwd20_positive_pct: number
    same_state_days: number
    benchmark_10y_total_pct: number
    source: string
  }
}

export interface LabLoopStatus {
  available: boolean
  error?: string
  as_of?: string
  basis?: string
  freshness?: LoopFreshnessEntry[]
  autonomy?: {
    mining?: { enabled: boolean; weekday: number; profile: string }
    guardian?: { enabled: boolean }
    /** 主动搜索：唯一自己生成假设的环节，算进 `any_enabled`。 */
    alpha?: { enabled: boolean; day: number; profile: string; max_formulas: number }
    decision?: { enabled: boolean }
    any_enabled?: boolean
  }
  admission?: { total: number; admitted: number; blocked: number; items: LoopAdmissionItem[] }
  market?: LoopMarketContext
  crowding?: LoopCrowding
  linkage?: {
    ledger?: { enabled: boolean; execute: boolean; strategy_id: string | null; lu_rebound_enabled: boolean }
    paper?: { accounts: number; enabled_rules: number; by_strategy: Record<string, string[]> }
  }
  next_actions?: { page: string; level: 'warn' | 'info'; text: string }[]
}

/** 主动搜索的调度配置（`GET /api/backtest/lab/alpha-search/status` 的 `config`）。 */
export interface LabAlphaConfig {
  enabled: boolean
  /** 每月第几天跑（1..28）。29-31 在部分月份不存在，所以上界是 28。 */
  alpha_search_day: number
  alpha_search_profile: string
  alpha_search_max_formulas: number
}

/** 调度状态：最近一次 claim + 现在有没有在跑。
 *
 *  `latest_claim === null` 表示**从来没跑过**，与「跑了但失败」不同：
 *  前者要问为什么没触发，后者看 `latest.error`。 */
export interface LabAlphaSchedule {
  latest_claim: string | null
  latest: {
    status?: string
    started_at?: string
    finished_at?: string
    as_of?: string
    run_id?: string | null
    error?: string
    counts?: Record<string, number>
  } | null
  running: boolean
  running_claim?: string | null
  error?: string
}

export interface LabAlphaStatus {
  config: LabAlphaConfig
  schedule: LabAlphaSchedule
  /** 最近一次成功落盘的报告摘要；`null` = 从没有任何 report.json。 */
  latest: LoopAlphaRun | null
}

export interface LabReport {
  generated_at: string
  loop?: LabLoopStatus
  mining: {
    last_run: {
      run_id: string
      status: string
      created_at: string | null
      finished_at: string | null
      algorithm_version?: string | null
      confidence?: string | null
      candidate_count?: number | null
      valid_fold_count?: number | null
      refinement?: Record<string, any> | null
      trials_used?: number | null
    } | null
  }
  guardian: {
    profiles: number
    by_status: Record<string, number>
    alerts: number
    last_run: { run_id: string; status: string; created_at: string | null; finished_at: string | null } | null
  }
  combinations: { generated_at?: string | null; suggestions: GuardianCombinationSuggestion[] }
  slots: {
    active_mined: number
    active_mined_ids: string[]
    limit: number
    full: boolean
  }
}

// ===== API surface =====
// ===== 决策账本 (Decision Ledger) =====
// 三态门禁: PASS / TRIGGERED / UNKNOWN。UNKNOWN 不是 PASS, UI 必须分开显示,
// 否则"读不到"会被读成"没问题" —— 这正是这一层存在的理由。
export type DecisionCheckStatus = 'PASS' | 'TRIGGERED' | 'UNKNOWN'
export type DecisionGateDecision = 'GO' | 'GO_WITH_UNKNOWNS' | 'STOP_NEW' | 'STOP_NEW_AND_REVIEW'

export type DecisionCheck = {
  id: string
  rule: string
  status: DecisionCheckStatus
  detail: string
  evidence: Record<string, unknown>
}

export type DecisionGates = {
  as_of: string
  decision: DecisionGateDecision
  blocked: boolean
  checks: DecisionCheck[]
  notes: string[]
}

export type DecisionCardSummary = {
  card_id: string
  as_of: string
  created_at: string
  strategy_id: string | null
  account_id: string | null
  horizon_sessions: number
  benchmark: string
  picks: number
  gates_decision: DecisionGateDecision | null
  override: { reason: string } | null
  sealed_sha256: string | null
}

/** 自动发卡配置（`decision_auto_*` 偏好，`GET /api/settings/preferences` 的 `decision_auto` 字段） */
export type DecisionAutoConfig = {
  enabled: boolean
  strategy_id: string
  top_n: number
  horizon: number
  basis: 'abs' | 'median'
  account_id: string
  allow_prior: boolean
  /** 撮合口径。L1 分支忽略它并强制 `open_only`（那是策略定义的一部分）。 */
  fill_mode?: 'limit' | 'open_only'
  /** 建卡后是否自动下单到模拟盘。只作用于主腿的卡：LU 腿的回合需要底仓配对。 */
  execute?: boolean
  /** 第二条腿（涨停次日砸盘反转）的开关。**与 `enabled` 无关**：主腿关着，
   *  这条腿照样发卡。 */
  lu_rebound_enabled?: boolean
}

/** `POST /api/decision/produce` 的返回。`status != 'created'` 时看 `reason`。
 *
 *  后半段（`empty` / `skipped_not_closed` / …）是**名单**的状态被透传上来：
 *  名单没成立时卡也不发，且原因要能被读出来。把它们压成 `scan_failed`
 *  会让「数据没收盘」和「代码炸了」变成同一句话。 */
export type DecisionProduceSummary = {
  status: 'created' | 'skipped_gate' | 'skipped_no_picks' | 'skipped_no_evidence'
    | 'exists' | 'disabled' | 'no_strategy' | 'no_engine' | 'scan_failed'
    | 'empty' | 'skipped_not_closed' | 'skipped_no_data' | 'invalid_top_n' | 'failed'
  reason?: string
  card_id?: string
  gates?: DecisionGates
  settle?: { cards: number; written: number; pending: number }
  strategy_id?: string
  /** 本次运行的每日名单摘要（不含 rows）。 */
  slate?: {
    as_of: string | null
    entry_date: string | null
    strategy_id: string
    status: string
    n_rows: number | null
    stale_at_build: boolean | null
    lag_sessions_at_build: number | null
    reason?: string | null
    written?: boolean
  }
}

export type DecisionScore = {
  basis?: 'abs' | 'median'
  n: number
  not_filled: number
  pending: number
  days?: number
  hit_rate: number | null
  brier: number | null
  brier_const: number | null
  /** 三个基线分开报告：random=p=0.5；clim=展开 climatology（决策时点可知的最优常数）；
   *  insample=样本内命中率（事后最优，恒 ≥ 任何常数预测器，只做诊断）。
   *  abs 口径的 `skill` 分母是 clim，不是 insample——后者会让 skill 恒 ≤ 0。 */
  brier_random?: number | null
  brier_clim?: number | null
  brier_insample?: number | null
  skill: number | null
  /** 相对展开基线的 skill。与 `skill` 的差 = 基础胜率本身贡献的那部分。 */
  skill_vs_clim?: number | null
  skill_lcb?: number | null
  /** 读数：`skill_lcb > 0` 吗。它不回答「这个下界可不可信」——那是 `significance`。 */
  skill_lcb_positive?: boolean
  /** 结论三态。`UNKNOWN` = 有效样本不足（`n_eff < 30` 或 Newey-West 不可用），
   *  既不是 PASS 也不是 FAIL。读这个字段区分「测过了，没有」和「测不了」。 */
  significance?: 'PASS' | 'FAIL' | 'UNKNOWN'
  /** 向后兼容：等价于 `significance === 'PASS'`。新代码请读 `significance`。 */
  significant?: boolean
  /** 等效独立样本数。`n` 是观测数、`days` 是决策日数，都不回答「有几个独立样本」：
   *  20 日持有期让相邻决策日重叠 19 天，386 条观测 / 40 天可能只值 1–2 个。 */
  n_eff?: number | null
  /** HAC 滞后阶数 = 最长持有期 − 1。 */
  hac_lag?: number | null
  /** false ⇒ `n_eff` 是构造值（不重叠窗口数，MA(H−1) ⇒ n/H），不是 NW 估计值。
   *  此时 `skill` / `skill_lcb` 只能读作「不可判定」——`significance` 会是 UNKNOWN。 */
  n_eff_reliable?: boolean
  logloss: number | null
  ret_median: number | null
  excess_mean: number | null
  /** 逐 pick 的 iid 下界。同日相关与持有期重叠都没计，只作历史字段保留，勿用于推断。 */
  excess_lcb: number | null
  /** 日聚 + Newey-West 的 HAC 标准误（lag = 最长持有期 − 1）。 */
  excess_se_hac?: number | null
  /** 与 `skill_lcb` 同口径的单侧 90% 下界——超额读数请看这个。 */
  excess_lcb_hac?: number | null
  /** 判决六态。与 `significance` 同轴：`BEATS_CONSTANT` 要求下界为正，
   *  `UNKNOWN` 表示分数可读但样本不足以支撑任何结论。 */
  verdict: 'INSUFFICIENT' | 'UNKNOWN' | 'BEATS_CONSTANT' | 'NO_INFORMATION'
    | 'NOT_ESTABLISHED' | 'KILL'
  reason: string
  /** 按 p_win 出处分组：ledger（账本自举）/ prior（冷启动常数）/ unknown（人手填或旧记录）。
   *  合并分数会被没有信息的那段稀释，所以后端同时给出拆分。
   *  分组的判决走同一个谓词——组越小 `n_eff` 越低，它最容易假绿。 */
  by_source?: Record<string, {
    n: number
    days: number
    hit_rate: number
    brier: number
    skill: number | null
    skill_lcb?: number | null
    n_eff?: number | null
    verdict: 'INSUFFICIENT' | 'UNKNOWN' | 'BEATS_CONSTANT' | 'NO_INFORMATION'
      | 'NOT_ESTABLISHED' | 'KILL'
    reason?: string
  }>
}

/** 决策凭证的三轴（`GET /api/decision/slate` / `lu-rebound/candidates`）。
 *
 *  `ready` 只回答数据；本类型把「数据 / 证据 / 执行」分开，只有三轴同时通过
 *  `actionable` 才为真。页面不得用 `slate.status === 'ready'` 代替这个判断。 */
export type DecisionCertificateData = {
  status: 'READY' | 'STALE' | 'WAITING' | 'MISSING' | 'FAILED'
  ok: boolean
  has_rows: boolean
  as_of: string | null
  expected_as_of: string | null
  lag_sessions: number | null
  n_rows: number
  source_status: string
  stale: boolean
  reason: string | null
}

export type DecisionCertificateEvidence = {
  status: 'VALIDATED' | 'INSUFFICIENT' | 'UNKNOWN' | 'NO_INFORMATION'
    | 'NOT_ESTABLISHED' | 'KILL' | 'NO_STRATEGY'
  ok: boolean
  basis: 'abs' | 'median'
  verdict: string | null
  significance?: string | null
  n?: number
  days?: number
  n_eff?: number | null
  skill?: number | null
  skill_lcb?: number | null
  reason?: string | null
  /** 净收益闸门：按账户费率扣掉往返成本后的日等权超额下界。 */
  net?: {
    status: 'VALIDATED' | 'INSUFFICIENT' | 'NOT_ESTABLISHED'
    ok: boolean
    basis: 'abs' | 'median'
    n: number
    days: number
    cost_bp: number | null
    cost_model: string
    min_commission_included: boolean
    accounts: string[]
    excess_mean: number | null
    excess_lcb_hac: number | null
    reason: string
  }
  by_basis?: Record<string, {
    basis: 'abs' | 'median'
    verdict: string
    significance: string
    n: number
    days: number
    n_eff: number | null
    skill: number | null
    skill_lcb: number | null
    reason: string
  }>
}

export type DecisionCertificateExecutionCheck = {
  id: string
  status: 'PASS' | 'UNKNOWN' | 'TRIGGERED'
  detail: string
}

export type DecisionCertificateExecution = {
  status: 'VERIFIED' | 'UNVERIFIED'
  ok: boolean
  fill_mode: string | null
  horizon_sessions: number | null
  requires_base_inventory: boolean | null
  cost_basis: 'GROSS' | string
  net_included: boolean
  capacity_verified: boolean
  inventory?: {
    checked: boolean
    account_id: string
    required_picks: number
    covered: number
    missing: string[]
    reason: string | null
  } | null
  checks: DecisionCertificateExecutionCheck[]
  reason: string
}

export type DecisionCertificate = {
  schema_revision: number
  strategy_id: string | null
  as_of: string | null
  data: DecisionCertificateData
  evidence: DecisionCertificateEvidence
  execution: DecisionCertificateExecution
  actionable: boolean
  blocked_by: string[]
  reason: string
}

export type DecisionPrior = {
  p0: number | null
  /** 采样日之间的标准误。横截面观测高度相关，不能用 n_obs 算。 */
  p0_se?: number | null
  p0_range?: [number, number] | null
  n_dates: number
  n_obs: number
  horizon: number
  sample?: number
  step?: number
  sample_dates?: string[]
  note?: string
  reason?: string
}

/** 空仓成绩单（`GET /api/decision/overview` 的 `flat` 块）。
 *
 *  口径只有一条：`benchmark_ret` = 决策日收盘 → horizon 后收盘的基准收益。
 *  「避开了多少」= 它的负号，所以正数躲对了、负数踏空了 —— 两者必须并列显示，
 *  只报躲对的部分等于自己给自己发奖状。 */
export type DecisionFlatSummary = {
  /** 累计写入的空仓结算行数（含未到期）。 */
  records: number
  /** 已到期并算出基准收益的条数。 */
  settled: number
  /** 空仓后基准下跌 = 这次不参与躲对了。 */
  avoided: number
  /** 空仓后基准上涨 = 踏空。它不是失败，是空仓的成本。 */
  missed: number
  hit_rate: number | null
  avoided_sum_pct: number
  missed_sum_pct: number
  /** 净效果 = 躲开的跌幅 − 踏空的涨幅，正数才说明「这段时间空仓是对的」。 */
  net_pct: number
  mean_avoided_pct: number | null
  mean_missed_pct: number | null
  /** `decision_record_flat` 开关。false 时 0 条记录说明「没在记」，不是「没躲对」。 */
  enabled?: boolean
}

export type DecisionOverview = {
  as_of: string
  gates: DecisionGates
  cards: number
  latest_cards: DecisionCardSummary[]
  settlements: number
  score: DecisionScore
  /** 选股口径：因变量是「跑赢同日全市场中位数」，常数基线精确为 50%。 */
  score_median?: DecisionScore
  flat?: DecisionFlatSummary
}

/** 每日名单的一行（`GET /api/decision/slate`）。
 *
 *  `limit_price` 是**集合竞价挂单价**（`floor(raw_close × 0.99, 0.01)`），
 *  不是收盘价：开盘 ≤ 它才算低开够深、才该成交。 */
export type DecisionSlateRow = {
  symbol: string
  rank: number
  mom20_pct: number | null
  prev_close_raw: number | null
  limit_price: number
  gap_threshold_pct: number
  day_amount_yi: number | null
  tradable: boolean
  /** 以下字段由 API 从当日卡 join 而来；没有卡时为 null。 */
  in_card?: boolean
  p_win?: number | null
  card_limit_price?: number | null
  /** 名单与卡的限价不一致 ⇒ 名单在封卡之后被重算过。 */
  limit_mismatch?: boolean | null
}

export type DecisionSlateStatus =
  | 'ready' | 'empty' | 'skipped_not_closed'
  | 'skipped_no_data' | 'invalid_top_n' | 'failed'

export type DecisionSlate = {
  schema_revision: number
  as_of: string | null
  entry_date: string | null
  strategy_id: string
  status: DecisionSlateStatus
  top_n: number
  n_rows: number
  rows: DecisionSlateRow[]
  truncation: { top_n: number; rule: string | null; source: string | null }
  caliber: Record<string, unknown>
  panel_since: string | null
  warnings: string[]
  stale_at_build: boolean | null
  lag_sessions_at_build: number | null
  expected_as_of_at_build: string | null
  built_at: string
  first_built_at?: string
  reason?: string
  /** 谁写的：`pipeline` 盘后自动 / `backfill` 事后补算。旧文件没有这个字段。 */
  origin?: 'pipeline' | 'backfill' | null
  /** 以下三项在**读取时刻**重算，不听 `stale_at_build`：
   *  昨天写的文件今天一定旧了，把旧结论返回出去等于让停滞永远沉默。 */
  expected_as_of: string
  lag_sessions: number
  stale: boolean
}

/** 序列里的一天。`present=false` 是「根本没有文件」，与「有文件但没成立」不同：
 *  前者要问管道为什么没跑，后者原因在 `status`/`reason` 里。 */
export type DecisionSlateDay = {
  as_of: string
  present: boolean
  status: DecisionSlateStatus | null
  n_rows: number | null
  built_at: string | null
  origin: string | null
  reason: string | null
}

/** 窗口内逐日点名。`holes` = 没有可执行名单的日期，按时间序。 */
export type DecisionSlateSeries = {
  lookback: number
  sessions: number
  ready: number
  empty: number
  missing: string[]
  unreadable: string[]
  not_ready: string[]
  holes: string[]
  head: DecisionSlateDay | null
  days: DecisionSlateDay[]
}

export type DecisionSlateCard = {
  card_id: string
  as_of: string
  strategy_id: string | null
  picks: number
  in_card: number
  horizon_sessions: number
  fill_mode?: string | null
  gates_decision: DecisionGateDecision | null
  verified: boolean
  verify_reason: string | null
  limit_mismatches: string[]
}

export type DecisionSlateResponse = {
  /** 窗口内最新一份**数据成立**的名单，不是最新文件；有效性看 `certificate`。 */
  slate: DecisionSlate
  card: DecisionSlateCard | null
  /** 目录里最新的一份，无论成不成立。与 `slate` 不同 ⇒ 最近一次运行没成立。 */
  head: DecisionSlate | null
  series: DecisionSlateSeries
  certificate?: DecisionCertificate
}

/** 涨停次日砸盘反转（第二条生产腿）的一行。
 *
 *  `limit_price` 是**涨停价的下一分**，不是「愿意付的最高价」：A 股报价都在
 *  0.01 的格点上，所以「开盘 ≤ 它」恰好等价于「开盘没封涨停」。用涨停价本身
 *  当限价，一字板会被算成成交——那批正是买不到的样本。
 *
 *  `drop_pct` 是 T+1 **日内** `open→close` 的跌幅（百分数，负值），不是昨收
 *  比出来的隔夜跌幅：砸盘发生在盘中，那才是信号本身。 */
export type DecisionLuRow = {
  symbol: string
  name: string | null
  rank: number
  limit_price: number
  limit_up_price: number
  prev_close_raw: number
  drop_pct: number
  lu_date: string
  limit_pct: number
  day_amount_yi: number | null
}

/** `ready` 只表示清单已生成；有效性看 `certificate`。其余三种是「为什么没有清单」。 */
export type DecisionLuStatus =
  | 'ready' | 'empty' | 'skipped_not_closed' | 'skipped_no_data'

export type DecisionLuCandidates = {
  as_of: string
  /** 为空 ⇒ 次日分区未落盘，不是「明天没有交易」。 */
  entry_date: string | null
  strategy_id: string
  status: DecisionLuStatus
  drop_threshold: number
  top_n: number
  n_rows: number
  truncated: number
  rows: DecisionLuRow[]
  caliber: Record<string, unknown>
  warnings: string[]
  reason?: string
  /** 读侧按 as_of 对最新交易日重算的新鲜度；旧接口没有这三个字段。 */
  stale?: boolean
  expected_as_of?: string | null
  lag_sessions?: number | null
  certificate?: DecisionCertificate
}

// ===== 仓位艺术 (position-art) =====
// 与后端 app/services/position_art.py 的 payload 一一对应。
export interface PositionArtToday {
  date: string
  state: 'down' | 'flat' | 'up'
  state_age: number
  ret60_pct: number | null
  advice: '空仓' | '在场'
  stance: number
  since: string
  days_in_stance: number
  trigger: string
}

export interface PositionArtRule {
  confirm_days: number
  cagr_pct: number
  mdd_pct: number
  sharpe: number | null
  exposure_pct: number
  switches: number
  is_default: boolean
}

export interface PositionArtCheck {
  id: string
  name: string
  want: string
  got: string
  pass: boolean
}

export interface PositionArtHalf {
  label: string
  days: number
  base_cagr_pct: number
  rule_cagr_pct: number
  base_mdd_pct: number
  rule_mdd_pct: number
}

export interface PositionArtEquityPoint { date: string; base: number; rule: number }
export interface PositionArtSwitch { date: string; to: number; state: string }

export interface PositionArtCell {
  n_overlap: number
  n_nonoverlap: number
  med_pct: number
  pos_pct: number
  med_nonoverlap_pct: number
}

export interface PositionArtPayload {
  available: boolean
  reason?: string
  as_of?: string
  definition?: { index: string; state: string; rule: string; confirm_days: number; cost_one_way_bp: number; lag: string }
  today?: PositionArtToday
  chosen?: { cagr_pct: number; mdd_pct: number; sharpe: number | null; exposure_pct: number; switches: number }
  benchmark?: { cagr_pct: number; mdd_pct: number; sharpe: number | null }
  stress?: { cost_bp: number; cagr_pct: number; mdd_pct: number }
  rules?: PositionArtRule[]
  halves?: PositionArtHalf[]
  placebo?: { available: boolean; blocks?: number; flat_days?: number; p_value?: number; placebo_med_pct?: number; placebo_p90_pct?: number; reason?: string }
  cells?: Record<string, PositionArtCell>
  neff?: { year: string; down_overlap: number; flat_overlap: number; down_nonoverlap: number; flat_nonoverlap: number }
  checks?: PositionArtCheck[]
  series?: { date: string; ew_idx: number; state: string; w: number }[]
  equity?: PositionArtEquityPoint[]
  flat_stats?: { flat_days: number; flat_mean_bp: number | null; in_mean_bp: number | null }
  recent_switches?: PositionArtSwitch[]
  total_switches?: number
  warning?: string
}

export interface PositionArtTailCell {
  mq?: number
  tq?: number
  mkt_state?: string
  n: number
  p_tail_pct: number
  med_pct: number
}

export interface PositionArtTail {
  available: boolean
  reason?: string
  year?: number
  cut_pct?: number
  horizon?: number
  cells?: PositionArtTailCell[]
  by_turnover?: PositionArtTailCell[]
  by_mcap?: PositionArtTailCell[]
  by_state?: PositionArtTailCell[]
  best?: PositionArtTailCell | null
  worst?: PositionArtTailCell | null
  ratio?: number | null
}

// ===== 形态组合（3 根 K 线 × 生命周期 × 近 3 个月小样本趋势） =====
export type K3Usage = 'buy' | 'turn' | 'avoid' | 'watch'

/** 筹码参与度档统计：[均值超额, 事件日数, 事件数, t_day, 正轮次数, 轮次数] */
export type K3ChipStat = [number | null, number, number, number | null, number, number]

export interface K3Baseline {
  n: number
  days: number
  mean: number | null
  median: number | null
  t: number | null
  pos_cycles: number
  n_cycles: number
  state_mean: number | null
  state_days: number
  state_t?: number | null
  /** 全历史各参与度档（成交额 3 年分位）的条件统计；键为 ice/cool/mid/warm/hot */
  chips?: Record<string, K3ChipStat>
  /** 当前参与度档 + 该档条件均值（不进入买点/回避分层，只作分辨率展示） */
  chip_band?: string | null
  chip_mean?: number | null
  chip_days?: number
  chip_n?: number
  chip_t?: number | null
  chip_pos_cycles?: number
  chip_n_cycles?: number
  /** 当前价格状态 × 当前筹码档的 [均值, 事件日, 事件数, t] */
  state_chip?: [number | null, number, number, number | null] | null
  /** 3 根成交额比例关系（up/down/peak/trough/flat）的 [均值, 事件日, 事件数, t, 正轮次, 轮次数] */
  vols?: Record<string, K3ChipStat>
  history_small: boolean
}

export interface K3Cell {
  n: number
  days: number
  stocks: number
  mean: number | null
  median: number | null
  t: number | null
  half1: number | null
  half2: number | null
  delta: number | null
  /** 每周日均超额（对齐 snapshot.weeks；None = 当周无已成熟信号） */
  wm: Array<number | null>
  wn: number[]
  baseline: K3Baseline | null
  recent_small: boolean
  usage: K3Usage
  reason?: string
}

export interface K3Pattern {
  code: string
  family: 'classic' | 'vocab' | 'grammar'
  cn: string
  definition: string
  boards: Record<string, { horizons: Record<string, K3Cell> }>
}

export interface K3Week {
  key: string
  label: string
  start: string
  end: string
}

export interface K3LatestSignal {
  count: number
  examples: Array<{ symbol: string; name: string }>
  /** 最新交易日该组合命中的全部股票（老快照没有此字段时回退 examples） */
  symbols?: string[]
}

/** 最新交易日命中股票的行情快照：市价用 raw_close（展示），涨跌用复权 change_pct */
export interface K3LatestQuote {
  name: string
  board: number
  close: number | null
  change_pct: number | null
  amount_yi: number | null
  turnover_rate: number | null
  /** 最新交易日 3 根成交额比例关系：up/down/peak/trough/flat */
  volume_class?: string | null
}

export interface K3Snapshot {
  as_of: string
  window: { start: string; end: string; trading_days: number; label: string }
  weeks: K3Week[]
  horizons: number[]
  matured_through: Record<string, string | null>
  boards: Array<{ id: number; name: string }>
  lifecycle: {
    symbol: string
    name: string
    cycle: number | null
    state: string
    state_cn: string
    threshold: number
  }
  states: Array<{ key: string; label: string }>
  /** 筹码博弈层（与 /lifecycle/chips 同一份后端计算）；数据不足时为 null */
  chip?: LifecycleChipsPayload | null
  chip_band?: string | null
  chip_bands?: Array<{ key: string; label: string; lo: number; hi: number }>
  /** 3 根成交额比例关系分类（量能形态）及定义，阈值 ±volume_step */
  volume_classes?: Array<{ key: string; label: string; definition: string }>
  volume_step?: number
  complete_cycles?: number[]
  partial_cycles?: number[]
  cost_rt: number
  baseline_as_of: string | null
  baseline_cutoff?: string | null
  baseline_aligned?: boolean
  classic_overlaps?: string[]
  patterns: K3Pattern[]
  latest_signals: Record<string, Record<string, K3LatestSignal>>
  latest_quotes?: Record<string, K3LatestQuote>
  meta: {
    window_days: number
    baseline_version: number
    elapsed_s: number
    built_at?: string
    stamp?: string
    schema_version?: number
  }
}

export type EtfTier = 'executable' | 'candidate' | 'watch' | 'avoid'

export interface EtfExec {
  symbol: string
  name: string
  theme: string
  category: string
  close: number
  change_pct: number | null
  amount_yi: number
  amt20_yi: number | null
  bars: number
  insufficient_history: boolean
  theme_members_pool: number
}

export interface EtfBaselineView {
  n: number
  days: number
  themes_n: number
  mean_pct: number | null
  median_pct: number | null
  p10_pct?: number | null
  net_mean_pct?: number | null
  net_p10_pct?: number | null
  t: number | null
  pos_cycles: number
  n_cycles: number
  state_mean_pct: number | null
  state_t: number | null
  state_days: number | null
  cycles?: Record<string, [number, number, number]>
  states?: Record<string, [number, number, number, number | null]>
}

export interface EtfBreadthObservation {
  members: number
  total_members: number
  above_ma20_pct: number | null
  pos5_pct: number | null
  top1_amount_share_pct: number | null
}

export interface EtfShareObservation {
  as_of: string | null
  stale_days: number | null
  theme_chg_20_pct: number | null
  carrier_chg_20_pct: number | null
  theme_members_covered: number
  theme_members_total: number
}

export interface EtfObserve {
  breadth: EtfBreadthObservation
  share: EtfShareObservation
}

export interface EtfSignal {
  tier: EtfTier
  reasons: string[]
  pattern: string
  pattern_cn: string
  family: string
  horizon: number
  recent: {
    n: number
    days: number
    themes_n: number
    mean_pct: number | null
    median_pct: number | null
    p10_pct?: number | null
    net_mean_pct?: number | null
    net_p10_pct?: number | null
    t: number | null
    h1_pct: number | null
    h1_days: number
    h2_pct: number | null
    h2_days: number
  }
  theme: string
  category: string
  exec: EtfExec
  baseline: EtfBaselineView | null
  observe?: EtfObserve | null
  matured_through: string
}

export interface EtfForwardEntry {
  id: string
  as_of: string
  tier: EtfTier
  reasons: string[]
  pattern: string
  pattern_cn: string
  horizon: number
  theme: string
  category: string
  exec_symbol: string | null
  exec_name: string | null
  recent: Record<string, number | null>
  baseline: Record<string, number | null> | null
  recorded_at: string | null
  late: boolean
  status: 'pending' | 'matured' | 'unavailable'
  entry_date?: string | null
  exit_date?: string | null
  theme_excess_pct?: number | null
  theme_fwd_pct?: number | null
  benchmark_pct?: number | null
  net_theme_pct?: number | null
  exec_ret_pct?: number | null
  net_exec_pct?: number | null
  reason?: string | null
  settled_at?: string | null
  matured_through?: string | null
  cost_rt?: number | null
}

export interface EtfForwardLedger {
  entries: EtfForwardEntry[]
  cost_rt?: number | null
  summary: {
    total: number
    on_time: number
    late: number
    matured: number
    pending: number
    unavailable: number
    late_matured: number
    late_pending: number
    theme_excess_mean_pct: number | null
    net_theme_mean_pct: number | null
    theme_hit_rate_pct: number | null
    exec_ret_mean_pct: number | null
    net_exec_mean_pct: number | null
    exec_hit_rate_pct: number | null
    corrupt_lines: number
  }
  note: string
}

export interface EtfListingRow {
  symbol: string
  name: string
  theme: string
  category: string
  close: number
  change_pct: number | null
  amount_yi: number
  amt20_yi: number | null
  bars: number
  insufficient_history: boolean
  in_adj: boolean
  is_exec: boolean
}

export interface EtfSignalsSnapshot {
  version: number
  as_of: string
  window: { start: string; end: string; trading_days: number }
  matured_through: Record<string, string>
  lifecycle: { cycle: number | null; state: string | null }
  baseline: {
    cutoff?: string | null
    as_of?: string | null
    start?: string | null
    complete_cycles?: number[] | null
    tested_cells?: number | null
    aligned: boolean
    status?: 'aligned' | 'overlap' | 'gap' | 'missing'
    cost_rt?: number | null
    liquidity_proxy?: string | null
    note?: string | null
    generated_at?: string | null
    history_days?: number | null
    themes?: number | null
    kept_equity_in_adj?: number | null
  }
  gates: Record<string, number | number[]>
  rules: Record<string, string | number | number[] | Record<string, string>>
  universe_count: number
  theme_count: number
  category_count: Record<string, number>
  signals: Record<EtfTier, EtfSignal[]>
  forward_ledger: EtfForwardLedger
  listing: EtfListingRow[]
  data_quality: Record<string, number>
  meta: {
    elapsed_s: number
    built_at?: string
    stamp?: string
    schema_version?: number
  }
}

export interface EtfShortTradeMarket {
  as_of: string
  total_amount: number
  a20: number
  a60: number
  ratio: number
  a20_down_streak: number
  shrink5: boolean
}

export interface EtfShortTradePoolRow {
  symbol: string
  name: string | null
  theme: string | null
  category: string | null
  state: string | null
  state_label: string | null
  stale: boolean
  since: string | null
  age_days: number | null
  close: number | null
  day_chg: number | null
  volpct: number | null
  amt20: number | null
  drawdown: number | null
  ret_60d: number | null
  amount: number | null
  market_a20: number
  market_a60: number
  market_ratio: number
  market_streak: number
  signal_date: string
  entry_plan: string
  tp_pct: number
  sl_pct: number
  max_hold_days: number
}

export interface EtfShortTradeRules {
  universe: string
  entry: string[]
  timing: string
  exit: string
  cost_bp: number
  selection: string
  ranking: string
  execution: string
  evidence_scope: string
}

export interface EtfShortTradeEvidence {
  status: string
  label: string
  research_as_of: string
  selected_signals: number
  n: number
  pending: number
  mean_bp: number
  month_mean_bp: number
  month_t: number
  win_rate_pct: number
  p1_bp: number
  worst_bp: number
  train_mean_bp: number
  test_mean_bp: number
  t_close_mean_bp: number
  t_close_month_mean_bp: number
  grid_structures: number
  grid: string
  cost_bp: number
  source_report: string
  caveats: string[]
}

export interface EtfShortTradeForwardSummary {
  total: number
  formal: number
  late: number
  settled: number
  pending: number
  unavailable: number
  mean_net_bp: number | null
  win_rate: number | null
  corrupt_lines: number
}

export type EtfShortTradeForwardStatus = 'pending_entry' | 'holding' | 'settled' | 'unavailable'

export interface EtfShortTradeForwardEntry {
  type: string
  id: string
  rule_version?: number
  selection?: string
  as_of: string
  signal_date: string
  symbol: string
  name: string | null
  theme: string | null
  category: string | null
  close: number | null
  day_chg: number | null
  volpct: number | null
  amt20?: number | null
  state: string | null
  market_a20: number | null
  market_a60: number | null
  market_ratio: number | null
  market_streak: number | null
  entry_plan: string
  tp_pct: number
  sl_pct: number
  max_hold_days: number
  cost_rt: number
  recorded_at: string
  late: boolean
  formal: boolean
  status: EtfShortTradeForwardStatus
  reason: string | null
  entry_date: string | null
  entry_px: number | null
  target_px: number | null
  stop_px: number | null
  exit_date: string | null
  exit_px: number | null
  exit_reason: string | null
  exit_day: number | null
  gross_ret: number | null
  net_ret: number | null
  exit_reason_label: string | null
}

export interface EtfShortTradeForwardLedger {
  rule_version: number
  selection: string
  cost_rt: number
  summary: EtfShortTradeForwardSummary
  entries: EtfShortTradeForwardEntry[]
  truncated: boolean
  note: string
}

export interface EtfShortTradeSnapshot {
  version: number
  rule_version: number
  as_of: string
  next_entry: string
  market: EtfShortTradeMarket
  funnel: {
    universe: number
    fresh: number
    with_features: number
    state_bottom: number
    high_vol: number
    day_drop: number
    after_liquidity: number
    market_gate: boolean
    final: number
  }
  pool: EtfShortTradePoolRow[]
  rules: EtfShortTradeRules
  evidence: EtfShortTradeEvidence | null
  forward_ledger: EtfShortTradeForwardLedger
  data_quality: {
    lifecycle_as_of: string
    lifecycle_generated_at: string | null
    daily_adj_as_of: string
    regime_as_of: string
    lifecycle_items: number
    lifecycle_data_stale: number
    lifecycle_structural_stale: number
    pool_stale: number
  }
  meta: {
    built_at: string
    elapsed_s: number
    stamp: string
    schema_version: number
  }
}

// ===== 主线龙头图谱 =====
// 与后端 app/services/leader_chain.py 的 payload 一一对应。
// 成分=同花顺概念/行业当前快照；角色=节点内 核心龙头/中军/先锋（互斥）；
// 热度是跨主线排序分，不是概率；validation 是历史回放产物（null=未验证）。

export interface LeaderChainStock {
  role: 'leader' | 'core' | 'pioneer'
  role_label: string
  symbol: string
  name: string | null
  /** 不复权原始价 raw_close（缺失时回退前复权 close） */
  price: number | null
  /** 小数口径：0.0366 = +3.66% */
  change_pct: number | null
  amount: number | null
  /** 百分数口径：5 = 5% */
  turnover_rate: number | null
  ret5: number | null
  ret20: number | null
  market_cap: number | null
  boards: number
  score: number
  parts: Record<string, number>
}

export interface LeaderChainStats {
  member_count: number
  up_count: number
  down_count: number
  up_ratio: number | null
  avg_pct: number | null
  median_pct: number | null
  limit_up_count: number
  max_boards: number
  total_amount: number | null
  ret5: number | null
  ret20: number | null
}

export interface LeaderChainNode extends LeaderChainStats {
  id: string
  label: string
  /** 从上一节点到本节点的传导逻辑；首节点为链条入口逻辑 */
  logic: string | null
  membership_count: number
  leaders: LeaderChainStock[]
}

export interface LeaderChainChain {
  id: string
  title: string
  nodes: LeaderChainNode[]
}

export interface LeaderChainLine {
  id: string
  name: string
  category: string
  thesis: string
  heat_rank: number
  heat_score: number
  heat_parts: Record<string, number>
  stats: LeaderChainStats
  chains: LeaderChainChain[]
}

export interface LeaderChainHot {
  kind: string
  name: string
  heat_score: number
  heat_parts: Record<string, number>
  stats: LeaderChainStats
  leaders: LeaderChainStock[]
}

export interface LeaderChainValidationRole {
  samples: number
  role_mean: number | null
  node_ew_mean: number | null
  market_ew_mean: number | null
  excess_vs_node: number | null
  win_rate_vs_node: number | null
  t_stat_vs_node: number | null
  excess_vs_market: number | null
  win_rate_vs_market: number | null
}

export interface LeaderChainValidation {
  generated_at: string
  as_of: string
  window: {
    signals: number
    start: string
    end: string
    forward_to: string
    skipped_days: number
    node_samples: number
  }
  horizons: Record<'1' | '5' | '20', Record<'leader' | 'core' | 'pioneer', LeaderChainValidationRole>>
  taxonomy_revision?: string | null
  membership_note?: string | null
  caveat?: string | null
}

export interface LeaderChainData {
  as_of: string | null
  prev_as_of: string | null
  state: 'ok' | 'no_data'
  reason?: string | null
  membership_as_of?: string | null
  method: {
    taxonomy_version?: number
    taxonomy_revision?: string | null
    leader_weights: Record<string, number>
    heat_weights: Record<string, number>
    leader_candidate_share: number
    leader_candidate_min: number
    leader_candidate_cap: number
    ret5_days: number
    ret20_days: number
    role_labels: Record<string, string>
    min_hot_concept_members: number
    hot_concept_limit: number
    price_basis: string
    membership_note?: string | null
    leader_score_note?: string
    heat_note?: string
  }
  summary: {
    lines: number
    nodes: number
    mapped_symbols: number
    market: {
      member_count: number
      avg_pct: number | null
      median_pct: number | null
      up_ratio: number | null
      limit_up_count: number
      total_amount: number | null
    } | null
  }
  lines: LeaderChainLine[]
  unmapped_hot: LeaderChainHot[]
  validation: LeaderChainValidation | null
}

// ===== 低位潜伏（个股五态机） =====
// 与后端 app/services/low_position.py 的 payload 一一对应。
// 五态机 θ=25% / band=10%，与 /lifecycle 个股明细同源；候选只是观察池，不是买入清单。

export interface LowPositionStat {
  n: number
  median: number
  mean: number
  win: number
  p25?: number
  p75?: number
}

export interface LowPositionStageMeta {
  key: string
  label: string
  source_label: string
  next_state: string
  next_label: string
  rule: string
  note: string
}

/** 当前截面的描述性体检（不参与默认候选/排序）；只含页面展示字段。 */
export interface LowPositionValue {
  core: boolean
  good_company: boolean
  good_price: boolean
  quality_score: number | null
  value_score: number | null
  roe: number | null
  pe_ttm: number | null
  pb: number | null
}

export interface LowPositionValueScreen {
  available: boolean
  as_of: string | null
  quality_cut: number | null
  value_cut: number | null
  counts: {
    n_candidates: number
    core: number
    good_company: number
    good_price: number
    qv: number
    good_company_not_price: number
  } | null
  definitions: Record<string, string>
  caveat: string
}

export interface LowPositionCandidate {
  symbol: string
  name: string
  industry: string
  board: string
  state: string
  state_label: string
  stage: string
  /** 距下一状态出口还差几个百分点（正数）；不是收益预测 */
  gap_pp: number | null
  /** gap_pp 换成「再涨百分之几」；正数 */
  trigger_pct: number | null
  next_label: string
  /** 前低/低点参考：从现价跌百分之几到低点（负数） */
  to_low_pct: number | null
  since: string | null
  age_days: number | null
  chg_since: number | null
  /** 距 250 日最高复权收盘的回撤（小数，负数） */
  dd250: number | null
  dd_bucket: string | null
  ret5: number | null
  ret20: number | null
  price: number | null
  /** 小数：0.0366 = +3.66% */
  change_pct: number | null
  amount: number | null
  /** 百分数：5 = 5% */
  turnover_rate: number | null
  /** 连板数（0 = 未涨停） */
  boards: number
  limit_up: boolean
  market_cap: number | null
  /** 质量/估值体检；数据缺失时为 null，不参与默认筛选/排序 */
  value: LowPositionValue | null
}

export interface LowPositionIndustry {
  industry: string
  total: number
  stage_counts: Record<string, number>
  med_gap_pp: number | null
  med_dd250: number | null
  med_ret20: number | null
  med_amount: number | null
}

export interface LowPositionIndex {
  symbol: string
  name: string
  as_of: string | null
  state: string | null
  state_label: string | null
  since: string | null
  age_days: number | null
  stale: boolean
  cycle_no: number | null
}

export interface LowPositionEvent {
  date: string
  first_date: string
  peak: number
  n_days: number
  window_days: number
  after10_max_dn: number | null
  verdict: string
}

export interface LowPositionH2 {
  wave: string
  verdict: string
  early_n: number
  revert_rate: number
  kind: string
  bf_drop10: number | null
  /** H2 用 20 个自然日窗：波首+20 自然日；as_of 未到即 complete=false */
  window_end?: string
  complete?: boolean
}

export interface LowPositionLadderItem {
  key: string
  label: string
  n: number
  share: number | null
}

export interface LowPositionStockState {
  as_of: string | null
  n: number
  shares: Record<string, number>
  ladder: LowPositionLadderItem[]
  prog_asof: string | null
  event: LowPositionEvent | null
  events: LowPositionEvent[]
  event_h2: LowPositionH2 | null
}

export interface LowPositionBaselineSlice {
  fwd: LowPositionStat | null
  excess: LowPositionStat | null
}

export interface LowPositionBaseline {
  generated_at: string
  window: {
    start: string | null
    end: string | null
    sample_every: number
    theta: number
    band: number
    min_days: number
    horizons: number[]
    symbols_done: number
    symbols_skipped: number
    elapsed_s: number
  }
  baseline: Record<string, LowPositionBaselineSlice>
  segments: Record<string, Record<string, LowPositionBaselineSlice>>
  segments_by_drawdown: Record<string, Record<string, Record<string, LowPositionStat | null>>>
  segments_by_year: Record<string, Record<string, Record<string, LowPositionStat | null>>>
  caveat: string
}

// ── 条件基线 + 预注册筛选（docs/low-position-prereg-20261217.md） ──
export interface LowPositionConditionalHorizon {
  fwd: LowPositionStat
  excess: LowPositionStat
  n_dates: number
  n_waves: number
}

export interface LowPositionConditionalCell {
  '5'?: LowPositionConditionalHorizon
  '20'?: LowPositionConditionalHorizon
  '60'?: LowPositionConditionalHorizon
}

export interface LowPositionComboFlatStat {
  n: number
  n_dates: number
  gross_median: number
  gross_mean: number
  gross_win: number
  excess_median: number
  excess_win: number
  net_median: number
  net_win: number
  net_excess_median: number
  net_excess_win: number
}

export interface LowPositionComboCost {
  gross_median: number
  net_median: number
  net_win: number
  net_excess_median: number
  net_excess_win: number
}

export interface LowPositionComboPeriod {
  n: number
  n_dates: number
  gross: LowPositionComboFlatStat
  costs: Record<string, LowPositionComboCost>
}

export interface LowPositionCombo {
  description: string
  periods: Record<string, LowPositionComboPeriod | null>
}

export interface LowPositionWalkForwardFold {
  name: string
  selected: string | null
  description?: string
  train?: LowPositionComboFlatStat | null
  test?: LowPositionComboFlatStat | null
  test_cost_030?: LowPositionComboFlatStat | null
  passed: boolean
  reasons?: string[]
  reason?: string
}

export interface LowPositionConditional {
  generated_at: string
  window: {
    start: string
    end: string
    sample_every: number
    theta: number
    h2_horizon_calendar_days: number
    h2_active_age_td: number
    base_cost: number
    costs: number[]
    symbols_st_skipped: number
    elapsed_s: number
  }
  definitions: Record<string, unknown>
  conditional: Record<string, Record<string, Record<string, LowPositionConditionalCell>>>
  combos: Record<string, LowPositionCombo>
  walk_forward: LowPositionWalkForwardFold[]
  decision: { passed: boolean; rule: string; conclusion: string }
  caveat: string
}

// ── 成长质量 × 估值 × 位置 × 状态 观察流水线（2026-12-18，页面首屏） ──

export interface LowPositionGrowthFunnelStep {
  key: string
  label: string
  n: number
  note: string
}

export interface LowPositionGrowthGate {
  key: string
  label: string
  rule: string
}

export interface LowPositionGrowthScreened {
  rank: number
  symbol: string
  name: string
  industry: string
  stage: string
  state: string
  gap_pp: number | null
  /** 再涨多少（小数）触发本段确认线；由 gap 反推，非预测 */
  confirm_rise: number | null
  /** 建仓时估算的前低参考价（跌破即失效） */
  low_ref: number | null
  since: string | null
  age_days: number | null
  price: number | null
  mcap: number | null
  amount: number | null
  rev_yoy: number | null
  ni_yoy: number | null
  rev_cagr_2y: number | null
  q_rev_yoy: number | null
  q_ni_yoy: number | null
  roe: number | null
  ocf_ni: number | null
  debt: number | null
  gm_delta: number | null
  rd_ratio: number | null
  pe_ttm: number | null
  peg: number | null
  pb: number | null
  fcf_yield: number | null
  pct3y: number | null
  dd250: number | null
  quality_score: number | null
  value_score: number | null
  core: boolean
  good_company: boolean
  good_price: boolean
  composite: number
  growth_score: number
  quality_sub: number
  value_sub: number
  position_sub: number
  /** pct3y ≤30%：同时处在近 3 年价格低位 */
  strict: boolean
}

export interface LowPositionGrowthCheck {
  key: string
  label: string
  ok: boolean | null
  detail: string
}

export interface LowPositionGrowthTrackEntry {
  id: string
  symbol: string
  name: string
  industry: string
  added_as_of: string
  added_rank: number | null
  added_composite: number | null
  entry_state: string
  entry_stage: string
  entry_price: number | null
  entry_low: number | null
  entry_gap_pp: number | null
  status: 'tracking' | 'invalid' | 'matured'
  status_reason: string | null
  holding_days: number
  return_since: number | null
  last_eval_as_of: string
  checks: LowPositionGrowthCheck[]
}

export interface LowPositionGrowthPreregStat {
  n: number
  n_dates: number
  ret_median?: number
  ret_mean?: number
  ret_win?: number
  net_excess_median?: number
  net_excess_mean?: number
  net_excess_win?: number
  net_excess_median_03?: number
  net_excess_win_03?: number
}

export interface LowPositionGrowthPreregFold extends LowPositionGrowthPreregStat {
  name: string
  passed: boolean
  reasons: string[]
}

export interface LowPositionGrowthPrereg {
  passed: boolean
  conclusion: string
  rule: string
  window: {
    start: string | null
    end: string | null
    sample_every: number
    horizon: number
    entry: string
    exit: string
    costs: number[]
    benchmark: string
    symbols_replayed: number
    n_evals: number
    /** 有通过闸门标的的信号日数（v2 正常化规则会远小于 n_evals） */
    dates_with_passers?: number
    passers_per_date_median?: number
    passers_per_date_max?: number
    /** 滞回状态机：进榜/移出次数（v2.1 起） */
    entries?: number
    exits?: number
    elapsed_s: number
  }
  overall: LowPositionGrowthPreregStat
  by_year: Record<string, LowPositionGrowthPreregStat>
  folds: LowPositionGrowthPreregFold[]
  signal_count: number
  signal_dates: number
  prereg_doc: string
}

export interface LowPositionGrowthTemplate {
  symbol: string
  name: string
  state: string | null
  stage: string | null
  gap_pp: number | null
  rev_yoy: number | null
  ni_yoy: number | null
  pe_ttm: number | null
  pb: number | null
  roe: number | null
  pct3y: number | null
  dd250: number | null
  in_low_pool: boolean
  passes_gates: boolean
}

export interface LowPositionGrowth {
  available: boolean
  reason: string | null
  /** 产物数据日落后于页面五态日 */
  stale: boolean
  as_of: string | null
  generated_at: string | null
  version: string
  config_hash: string
  prereg_doc: string
  universe: { label: string; n: number } | null
  funnel: LowPositionGrowthFunnelStep[]
  screened_count: number
  strict_count: number
  screened: LowPositionGrowthScreened[]
  watchlist: LowPositionGrowthScreened[]
  template: LowPositionGrowthTemplate | null
  gates: LowPositionGrowthGate[]
  weights: Record<string, number>
  limits: Record<string, number>
  watch_rule: string
  prereg: LowPositionGrowthPrereg | null
  tracking: {
    entries: LowPositionGrowthTrackEntry[]
    review_horizon: number
    config_hash?: string
  }
  caveat: string
}

export interface LowPositionNormalizedRow {
  rank: number
  symbol: string
  name: string
  industry: string
  stage: string
  state: string
  gap_pp: number | null
  price: number | null
  mcap: number | null
  /** 观察前低：跌破即移出纸面跟踪（由 gap 反推，非预测） */
  low_ref: number | null
  confirm_rise: number | null
  pe_ttm: number | null
  pb: number | null
  /** 总市值 ÷ 最近最多 10 个年度归母净利均值 */
  norm_pe: number | null
  norm_pb: number | null
  norm_roe: number | null
  norm_ocf_ni: number | null
  norm_fcf_yield: number | null
  /** TTM 归母净利 ÷ 10 年均净利（>1 = 盈利高于历史中枢） */
  cycle_pos: number | null
  norm_rev_cagr: number | null
  pos_year_ratio: number | null
  n_years: number | null
  rev_yoy: number | null
  q_rev_yoy: number | null
  q_ni_yoy: number | null
  ocf_ni: number | null
  debt: number | null
  pct3y: number | null
  dd250: number | null
  holders: number | null
  holder_yoy: number | null
  holder_qoq_pct: number | null
  /** 最新单季毛利率（1 − 单季营业成本 / 单季营收） */
  q_gm: number | null
  /** 最新单季毛利率 − 上年同季毛利率（百分点） */
  q_gm_yoy: number | null
  /** 连续 q_gm_yoy > 0 的季数；非相邻季或缺失清零 */
  gm_streak: number | null
  /** 最新单季净利同比 − 上一季净利同比（百分点） */
  ni_accel: number | null
  /** 最新单季营收同比 − 上一季营收同比（百分点） */
  rev_accel: number | null
  composite: number
  value_sub: number
  quality_sub: number
  growth_sub: number
  chips_sub: number
  /** 盈利方向第五维：q_gm_yoy / gm_streak / ni_accel / rev_accel 组内百分位等权 */
  direction_sub: number
}

export interface LowPositionNormalizedTrackCheck {
  key: string
  label: string
  ok: boolean | null
  detail: string
}

export interface LowPositionNormalizedTrackEntry {
  id: string
  symbol: string
  name: string
  industry: string
  added_as_of: string
  added_rank: number | null
  added_composite: number | null
  entered_as_of?: string | null
  entry_state: string | null
  entry_stage: string | null
  entry_price: number | null
  entry_low: number | null
  entry_gap_pp: number | null
  status: 'tracking' | 'invalid' | 'matured'
  status_reason: string | null
  holding_days: number
  return_since: number | null
  last_eval_as_of: string
  checks: LowPositionNormalizedTrackCheck[]
}

export interface LowPositionNormalizedStateMember {
  symbol: string
  name?: string | null
  industry?: string | null
  entered_as_of?: string | null
  entered_rank?: number | null
  entered_composite?: number | null
  last_rank?: number | null
  last_composite?: number | null
  last_as_of?: string | null
}

/** 周期正常化（v2.2）观察清单：10 年正常化盈利 + 质量 + 长周期成长 + 盈利方向 + 滞回榜单 + 纸面跟踪 */
export interface LowPositionNormalized {
  available: boolean
  reason: string | null
  stale: boolean
  as_of: string | null
  generated_at: string | null
  version: string
  config_hash: string
  prereg_doc: string
  universe: { label: string; n: number } | null
  funnel: LowPositionGrowthFunnelStep[]
  screened_count: number
  screened: LowPositionNormalizedRow[]
  watchlist: LowPositionNormalizedRow[]
  /** 滞回状态：进榜=前 3 行业去重，出榜=闸门失败或排名 > exit_rank */
  watch_state: { members: LowPositionNormalizedStateMember[]; as_of?: string | null }
  hysteresis: { entry_rank: number; exit_rank: number; watch_n: number }
  gates: LowPositionGrowthGate[]
  weights: Record<string, number>
  limits: Record<string, number>
  window: { years: number; min_years: number }
  review_horizon: number
  watch_rule: string
  prereg: LowPositionGrowthPrereg | null
  tracking: {
    entries: LowPositionNormalizedTrackEntry[]
    review_horizon: number
    config_hash?: string
  }
  caveat: string
}

export interface LowPositionData {
  state: 'ok' | 'no_data'
  reason: string | null
  as_of: string | null
  metrics_as_of: string | null
  data: {
    progress_as_of: string | null
    metrics_as_of: string | null
    aligned: boolean
    n_progress: number
    n_st_excluded: number
  }
  summary: {
    n_progress: number
    n_candidates: number
    st_excluded: number
    stage_counts: Record<string, number>
  }
  stage_meta: LowPositionStageMeta[]
  market: {
    indexes: LowPositionIndex[]
    stock_state: LowPositionStockState | null
  }
  candidates: LowPositionCandidate[]
  industries: LowPositionIndustry[]
  baseline: LowPositionBaseline | null
  conditional: LowPositionConditional | null
  /** 成长质量 × 估值 × 位置 × 状态 观察流水线（首屏）；缺产物时 available=false */
  growth: LowPositionGrowth
  /** 周期正常化（v2）：10 年正常化盈利 + 筹码；缺产物时 available=false */
  normalized: LowPositionNormalized
  /** 质量/估值体检的当前截面汇总；缺数据时 available=false */
  value_screen: LowPositionValueScreen
  caveats: string[]
}

// ===== 行业核心 · 价格纪律（研究口径） =====
// 与后端 app/services/industry_core.py 的 payload 一一对应。
// 价格带来自自身历史估值分布；条件满足 ≠ 建议买入，尚未通过预注册/前向验证。

export type IndustryCoreZone = 'extreme' | 'cheap' | 'fair' | 'expensive' | 'unavailable'

export interface IndustryCoreMethod {
  key: string
  current: number | null
  percentile: number | null
  bands: {
    fair: [number, number]
    cheap: [number, number]
    extreme: number
  } | null
  samples: number
  history_years: number
  zone: IndustryCoreZone
  cheap_side: 'low' | 'high'
}

export interface IndustryCorePriceBands {
  primary: string
  zone: IndustryCoreZone
  fair: [number, number]
  cheap: [number, number]
  extreme: number
  current_percentile: number | null
  history: { samples: number; years: number; window_years: number; min_years: number }
  methods: Record<string, IndustryCoreMethod>
  warnings: string[]
  distance_to_cheap_pct: number | null
  method: string
}

export interface IndustryCoreCheck {
  key: string
  label: string
  ok: boolean
  detail: string
}

export interface IndustryCoreTrapFlag {
  key: string
  label: string
  severity: string
  detail: string
}

export interface IndustryCoreExpectationScenario {
  required_return: number
  epv_ratio: number | null
  implied_growth: number | null
}

export interface IndustryCoreExpectations {
  fcf_yield: number | null
  historical_revenue_cagr: number | null
  scenarios: IndustryCoreExpectationScenario[]
}

export interface IndustryCoreRow {
  industry: string
  symbol: string
  name: string | null
  state: string | null
  gap_pp: number | null
  mcap: number | null
  price: number | null
  core: {
    score: number | null
    mcap_rank: number
    rev_rank: number
    ni_top3_years: number
    rev_top3_years: number
    years: number
    n_years: number
    stable: boolean
    norm_roe: number | null
    norm_ocf_ni: number | null
    last_rev: number | null
    components: Record<string, number | null>
  }
  price_bands: IndustryCorePriceBands | null
  /** 无法锚定的原因（金融业无通用模型 / 没有可用 PE/FCF 样本等） */
  anchor_reason: string | null
  /** 陷阱雷达：本地可复核的辅助警告，不参与 7 项条件 */
  trap_flags: IndustryCoreTrapFlag[]
  /** 简化预期诊断（永续 EPV / 隐含增速）；不参与 7 项条件 */
  expectations: IndustryCoreExpectations | null
  fundamentals: {
    ttm_rev: number | null
    ttm_ni: number | null
    rev_yoy: number | null
    ni_yoy: number | null
    q_rev_yoy: number | null
    q_ni_yoy: number | null
    gm_delta: number | null
    roe: number | null
    ocf_ni: number | null
    debt: number | null
    norm_roe: number | null
    cycle_pos: number | null
    pos_year_ratio: number | null
    n_years: number
  }
  stress: {
    ret5: number | null
    ret20: number | null
    ret20_pct: number | null
    dd250: number | null
    price_date: string | null
  }
  conditions: IndustryCoreCheck[]
  verdict: {
    status: string
    passed: number
    total: number
    failed: string[]
    condition_met: boolean
  }
  evidence: { level: string; verified: boolean; prereg_doc: string; note: string }
}

export interface IndustryCoreForwardHorizon {
  status: string
  date: string | null
  open: number | null
  gross: number | null
  net_base: number | null
  net_stress: number | null
  benchmark: {
    market_eq: number | null
    industry_size: number | null
    n_market?: number
    n_industry_size?: number
  } | null
  benchmark_used: string | null
  net_excess_base: number | null
  net_excess_base_market: number | null
  net_excess_stress: number | null
  net_excess_stress_market: number | null
}

export interface IndustryCoreForwardEntry {
  id: string
  signal_as_of: string
  symbol: string
  name: string | null
  industry: string | null
  signal_price: number | null
  config_hash: string
  entry: { date: string | null; open: number | null }
  horizons: Record<'20' | '60', IndustryCoreForwardHorizon>
  status: string
}

export interface IndustryCoreForwardHorizonSummary {
  n_done: number
  n_pending: number
  gross_mean: number | null
  gross_median: number | null
  net_excess_mean: number | null
  net_excess_median: number | null
  net_excess_win: number | null
  net_excess_stress_mean: number | null
}

export interface IndustryCoreForward {
  summary: {
    signals: number
    pending_entry: number
    tracking: number
    matured: number
    horizons: Record<'20' | '60', IndustryCoreForwardHorizonSummary>
    started_as_of: string | null
    last_evaluated_as_of: string | null
  }
  entries: IndustryCoreForwardEntry[]
  started_as_of: string | null
  last_evaluated_as_of: string | null
  config_hash: string
  prereg_doc: string
}

export interface IndustryCoreData {
  available: boolean
  reason: string | null
  stale: boolean
  page_as_of: string | null
  as_of: string | null
  generated_at: string | null
  version: string
  config_hash: string
  prereg_doc: string
  summary: {
    industries: number
    cores: number
    anchorable: number
    cheap_or_extreme: number
    conditions_met: number
    near: number
    missing_industries: string[]
    zones: Record<string, number>
    trap_flagged: number
  }
  market: {
    state: string | null
    breadth_20d: number | null
    eq_ma20_bp: number | null
    note: string | null
    index?: {
      symbol: string; as_of: string; ret20: number | null; dd250: number | null
    } | null
  } | null
  cores: IndustryCoreRow[]
  /** 前向纸面账本（7/7 信号、t+1 开盘、20/60 交易日）；旧快照可能没有 */
  forward?: IndustryCoreForward | null
  trap_gaps: string[]
  trap_note: string
  expectation_note: string
  caveat: string
  evidence: { level: string; verified: boolean; prereg_doc: string } | null
}

export const api = {
  // ===== 决策账本 =====
  decisionOverview: (asOf?: string) =>
    request<DecisionOverview>(`/api/decision/overview${asOf ? `?as_of=${encodeURIComponent(asOf)}` : ''}`),
  decisionCards: (limit = 50) =>
    request<{ total: number; cards: DecisionCardSummary[] }>(`/api/decision/cards?limit=${limit}`),
  /** 每日名单 —— 唯一产地的只读出口。HTTP 层不重算，只读盘后管道落的那一份。 */
  decisionSlate: (asOf?: string) =>
    request<DecisionSlateResponse>(
      `/api/decision/slate${asOf ? `?as_of=${encodeURIComponent(asOf)}` : ''}`,
    ),
  /** 第二条生产腿（涨停次日砸盘反转）的次日挂单清单。
   *
   *  **与 `decisionSlate` 并列，不是它的一项**：这条腿是 `horizon=0` +
   *  `open_only`（当日收盘卖出），L1 是 20 日持有。共用一份名单会让
   *  「今天买哪几只」有两个答案，而界面只会显示其中一个。 */
  decisionLuCandidates: (asOf?: string) =>
    request<DecisionLuCandidates>(
      `/api/decision/lu-rebound/candidates${asOf ? `?as_of=${encodeURIComponent(asOf)}` : ''}`,
    ),
  decisionSettle: () =>
    request<{ cards: number; considered: number; written: number; pending: number; not_filled: number }>(
      '/api/decision/settle',
      { method: 'POST' },
    ),
  decisionScore: (includePrior = false) =>
    request<{ score: DecisionScore; prior?: DecisionPrior }>(
      `/api/decision/score?include_prior=${includePrior ? 'true' : 'false'}`,
    ),
  /** 手动触发一次「结算 + 自动发卡」，与盘后管道同一入口（配置来自 decision_auto 偏好） */
  decisionProduce: (asOf?: string) =>
    request<DecisionProduceSummary>(
      `/api/decision/produce${asOf ? `?as_of=${encodeURIComponent(asOf)}` : ''}`,
      { method: 'POST' },
    ),
  /** 部分更新自动发卡配置，返回更新后的完整配置 */
  updateDecisionAutoConfig: (req: Partial<DecisionAutoConfig>) =>
    request<DecisionAutoConfig>('/api/settings/preferences/decision-auto-config', {
      method: 'PUT',
      body: JSON.stringify(req),
    }),

  health: () => request<{ status: string; version: string; mode: string }>('/health'),

  /** 行业 ETF 盘后扫描的最新一份读数。
   *
   *  只读产出物：判定口径的唯一产地在 analysis/_diag_industry_etf_asym.py（由
   *  analysis/etf_watch.py 盘后写入 data/etf_watch/latest.json），后端不复算，
   *  否则「跌破 35%」就会有两个答案。 */
  etfWatch: () => request<EtfWatchPayload>('/api/etf-watch', { quiet: true }),
  etfIntraday: () => request<EtfIntradayPayload>('/api/etf-intraday', { quiet: true }),
  /** 股票型 ETF 生命周期快照：状态、距底部、五态止盈实测（analysis/etf_lifecycle.py 产出）。 */
  etfLifecycle: () => request<EtfLifecyclePayload>('/api/etf-lifecycle', { quiet: true }),
  /** ETF 日内网格：底部形成 + 跌 2~3% 买半仓、+1.5% 卖 的触发价与实测（analysis/etf_grid_dip.py 产出）。 */
  etfGridDip: () => request<EtfGridDipPayload>('/api/etf-grid-dip', { quiet: true }),
  etfIntradayHoldings: () => request<EtfHoldingsPayload>('/api/etf-intraday/holdings', { quiet: true }),
  etfIntradayPrereg: () => request<EtfIntradayPrereg>('/api/etf-intraday/prereg', { quiet: true }),
  etfIntradayVol: () => request<EtfIvVol>('/api/etf-intraday/vol', { quiet: true }),
  etfWatchReplay: () => request<EtfWatchReplay>('/api/etf-watch/replay', { quiet: true }),
  /** 已冻结快照的日期列表（时间选择器的选项来源）。 */
  etfWatchDays: () => request<{ days: string[] }>('/api/etf-watch/days', { quiet: true }),
  /** 某一交易日的冻结快照（与 latest.json 同构，不可改写）。 */
  etfWatchDay: (day: string) => request<EtfWatchPayload>(`/api/etf-watch/daily/${day}`, { quiet: true }),
  etfWatchAccount: () => request<EtfWatchAccount>('/api/etf-watch/account', { quiet: true }),
  /** 现金腿下单计划：取整只在 analysis/etf_watch_cash_leg.py::plan 发生一次，页面只渲染。 */
  etfWatchCashLeg: () => request<EtfWatchCashLeg>('/api/etf-watch/cash-leg', { quiet: true }),

  // ===== Auth (访问认证) =====
  authStatus: () =>
    request<{ configured: boolean; authenticated: boolean }>('/api/auth/status'),
  authSetup: (password: string) =>
    request<{ ok: boolean }>('/api/auth/setup', {
      method: 'POST',
      body: JSON.stringify({ password }),
    }),
  authLogin: (password: string) =>
    request<{ ok: boolean }>('/api/auth/login', {
      method: 'POST',
      body: JSON.stringify({ password }),
    }),
  authLogout: () =>
    request<{ ok: boolean }>('/api/auth/logout', { method: 'POST' }),
  authChangePassword: (oldPassword: string, newPassword: string) =>
    request<{ ok: boolean }>('/api/auth/change-password', {
      method: 'POST',
      body: JSON.stringify({ old_password: oldPassword, new_password: newPassword }),
    }),

  settings: () => request<SettingsState>('/api/settings'),
  saveTickflowKey: (api_key: string) =>
    request<SaveTickflowKeyResult>('/api/settings/tickflow-key', {
      method: 'POST',
      body: JSON.stringify({ api_key }),
    }),
  clearTickflowKey: () =>
    request<any>('/api/settings/tickflow-key', { method: 'DELETE' }),

  /** 标记首次使用向导完成（持久化到后端 preferences） */
  completeOnboarding: () =>
    request<{ ok: boolean; onboarding_completed: boolean }>(
      '/api/settings/onboarding/complete', { method: 'POST' },
    ),

  /** 保存 AI 配置 */
  saveAiSettings: (ai: { provider?: string; base_url?: string; api_key?: string; model?: string; protocol?: string; reasoning_effort?: string; codex_command?: string; codex_reasoning_effort?: string; user_agent?: string; max_output_tokens?: number; context_window?: number; round_checkpoint?: number }) =>
    request<{ ok: boolean; ai_provider?: string; ai_protocol?: string; ai_model?: string; ai_openai_model?: string; ai_reasoning_effort?: string; ai_codex_model?: string; ai_codex_command?: string; ai_codex_reasoning_effort?: string; ai_configured?: boolean; ai_max_output_tokens?: number; ai_context_window?: number; ai_round_checkpoint?: number }>('/api/settings/ai', {
      method: 'POST',
      body: JSON.stringify(ai),
    }),

  /** 一键清空 AI 配置(保留自定义 UA) */
  clearAiSettings: () =>
    request<{ ok: boolean }>('/api/settings/ai', { method: 'DELETE' }),

  /** 草稿连通性测试 — 只验证当前表单值, 不保存任何配置 */
  testAiSettings: (
    ai: { provider?: string; base_url?: string; api_key?: string; model?: string; protocol?: string },
    opts?: { timeoutMs?: number },
  ) =>
    request<{ ok: boolean; model?: string; response?: string; error?: string; error_type?: string }>('/api/settings/ai/test', {
      method: 'POST',
      body: JSON.stringify(ai),
      ...(opts?.timeoutMs != null ? { timeoutMs: opts.timeoutMs } : {}),
    }),

  upgradeGuardStatus: () => request<UpgradeGuardStatus>('/api/upgrade-guard/status'),
  upgradeGuardScan: () => request<UpgradeGuardStatus>('/api/upgrade-guard/scan', { method: 'POST' }),
  upgradeGuardRestore: (reportId: string, relpath: string) =>
    request<{ ok: boolean; restored: string }>('/api/upgrade-guard/restore', {
      method: 'POST',
      body: JSON.stringify({ report_id: reportId, relpath }),
    }),
  upgradeGuardDismiss: () => request<{ ok: boolean }>('/api/upgrade-guard/dismiss-report', { method: 'POST' }),

  /** 赞助商(RunningHub)模型列表(后端代理, 规避其网关按 Origin 过滤) */
  sponsorModels: () =>
    request<{ models: string[]; items?: SponsorModelItem[] }>('/api/settings/ai/sponsor-models'),

  // ===== API Token 管理 (开放层; 仅 UI 会话可达) =====
  apiTokensList: () =>
    request<{ tokens: ApiTokenRecord[] }>('/api/settings/api-tokens'),

  /** 创建 Token — 明文只在本次响应出现一次 */
  apiTokenCreate: (name: string, scopes: string[]) =>
    request<{ token: ApiTokenRecord; plaintext: string }>('/api/settings/api-tokens', {
      method: 'POST',
      body: JSON.stringify({ name, scopes }),
    }),

  apiTokenRevoke: (id: string) =>
    request<{ status: string; id: string }>(`/api/settings/api-tokens/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    }),

  preferences: () => request<Preferences>('/api/settings/preferences'),
  importCenterInspect: (files: File[]) => {
    const body = new FormData()
    files.forEach(file => body.append('files', file))
    return request<ImportCenterPreview>('/api/import-center/inspect', { method: 'POST', body, quiet: true, timeoutMs: 120_000 })
  },
  extensionPackages: () => request<ManagedExtensionPackage[]>('/api/extension-packages'),
  installExtensionPackage: (file: File, digest: string, revision: string) => {
    const body = new FormData()
    body.append('file', file); body.append('digest', digest); body.append('revision', revision); body.append('trusted', 'true')
    return request<{ id: string; message: string }>('/api/extension-packages/install', { method: 'POST', body, quiet: true })
  },
  extensionPackageFrontend: (file: File, digest: string) => {
    const body = new FormData()
    body.append('file', file); body.append('digest', digest); body.append('trusted', 'true')
    return request<Blob>('/api/extension-packages/frontend', { method: 'POST', body, responseType: 'blob', quiet: true })
  },
  manageExtensionPackage: (id: string, action: string, revision?: string) =>
    request<{ id: string; message: string }>('/api/extension-packages/' + encodeURIComponent(id) + '/manage', {
      method: 'POST', body: JSON.stringify({ action, revision }), quiet: true,
    }),
  importCenterInstallPage: (file: File, id: string, digest: string, overwrite: boolean) => {
    const body = new FormData()
    body.append('file', file); body.append('id', id); body.append('digest', digest)
    body.append('trusted', 'true'); body.append('overwrite', String(overwrite))
    return request<RuntimePagePack>('/api/import-center/page', { method: 'POST', body, quiet: true, timeoutMs: COMPUTE_REQUEST_TIMEOUT_MS })
  },
  importCenterProjectPage: (namespace: string, id: string, overwrite: boolean) =>
    request<RuntimePagePack>('/api/import-center/project', { method: 'POST', body: JSON.stringify({ namespace, id, overwrite, trusted: true }), quiet: true, timeoutMs: COMPUTE_REQUEST_TIMEOUT_MS }),
  inspectSourcePackage: (file: File) => {
    const body = new FormData()
    body.append('file', file)
    return request<SourcePackagePreview>('/api/custom/source-packages/inspect', { method: 'POST', body, quiet: true })
  },
  installSourcePackage: (file: File, digest: string, revision?: string) => {
    const body = new FormData()
    body.append('file', file)
    body.append('digest', digest)
    if (revision) body.append('revision', revision)
    return request<{ name: string; message: string }>('/api/custom/source-packages/install', { method: 'POST', body, quiet: true, timeoutMs: 120_000 })
  },
  manageSourcePackage: (name: string, action: string, resetRoutes = false) =>
    request<{ name: string; message: string }>(`/api/custom/source-packages/${encodeURIComponent(name)}/manage`, {
      method: 'POST', body: JSON.stringify({ action, reset_routes: resetRoutes }), quiet: true,
    }),
  dataSources: () => request<DataSourcesResponse>('/api/settings/data-sources'),
  capabilityMatrix: () => request<CapabilityMatrix>('/api/settings/capability-matrix'),
  dataSource: (name: string) => request<CustomSourceConfig>(`/api/settings/data-sources/${encodeURIComponent(name)}`),
  saveDataSource: (config: CustomSourceConfig) =>
    request<DataSourcesResponse>('/api/settings/data-sources', {
      method: 'POST',
      body: JSON.stringify(config),
    }),
  deleteDataSource: (name: string) =>
    request<DataSourcesResponse>(`/api/settings/data-sources/${encodeURIComponent(name)}`, { method: 'DELETE' }),
  reloadDataSources: () => request<DataSourcesResponse>('/api/settings/data-sources/reload', { method: 'POST' }),
  installPlugin: (name: string) => {
    // npm install 可能耗时较长, 用 6 分钟超时
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), 360_000)
    return request<DataSourcesResponse & { install_ok: boolean; install_message: string }>(
      `/api/settings/plugins/${encodeURIComponent(name)}/install`,
      { method: 'POST', signal: controller.signal },
    ).finally(() => clearTimeout(timer))
  },
  uninstallPlugin: (name: string) =>
    request<DataSourcesResponse & { uninstall_ok: boolean; uninstall_message: string }>(
      `/api/settings/plugins/${encodeURIComponent(name)}/install`,
      { method: 'DELETE' },
    ),
  savePluginKey: (plugin: string, apiKey: string) => {
    // 先探后存: 后端用候选 Key 实探一次。HTTP 型源秒级; 子进程实探型源(如 TdxQuant
    // 冷启动 DLL + 预热 + 实探)实测 ~35s, 超时给到 75s 兼顾最坏情况, 报错可读。
    return request<PluginKeyResult>('/api/settings/plugin-key', {
      method: 'POST',
      body: JSON.stringify({ plugin, api_key: apiKey }),
      timeoutMs: 75_000,
    })
  },
  clearPluginKey: (plugin: string) =>
    request<PluginKeyResult>(`/api/settings/plugin-key/${encodeURIComponent(plugin)}`, { method: 'DELETE' }),
  testDataSource: (
    provider: string,
    dataset: string,
    symbols?: string[],
    config?: CustomSourceConfig,
  ) =>
    request<DataSourceTestResult>('/api/settings/data-sources/test', {
      method: 'POST',
      body: JSON.stringify({ provider, dataset, symbols, config }),
    }),
  updateDataProviders: (cfg: Partial<Pick<Preferences, ProviderField>>) =>
    request<Pick<Preferences, ProviderField>>(
      '/api/settings/preferences/data-providers',
      { method: 'PUT', body: JSON.stringify(cfg) },
    ),
  updateDataSourceJobTimeouts: (dataSourceJobTimeoutS: number, dataSourceLongJobTimeoutS: number) =>
    request<Pick<Preferences, 'data_source_job_timeout_s' | 'data_source_long_job_timeout_s'>>(
      '/api/settings/preferences/data-source-job-timeouts',
      {
        method: 'PUT',
        body: JSON.stringify({
          data_source_job_timeout_s: dataSourceJobTimeoutS,
          data_source_long_job_timeout_s: dataSourceLongJobTimeoutS,
        }),

      },
    ),

  /** 分时批量响应 gzip 压缩开关 (网络设置) — 逐请求即时生效 */
  updateMinuteBatchCompress: (enabled: boolean) =>
    request<Pick<Preferences, 'minute_batch_compress'>>('/api/settings/preferences/minute-batch-compress', {
      method: 'PUT',
      body: JSON.stringify({ minute_batch_compress: enabled }),
    }),

  /** 日K批量响应 gzip 压缩开关 (与分时独立) — 逐请求即时生效 */
  updateDailyBatchCompress: (enabled: boolean) =>
    request<Pick<Preferences, 'daily_batch_compress'>>('/api/settings/preferences/daily-batch-compress', {
      method: 'PUT',
      body: JSON.stringify({ daily_batch_compress: enabled }),
    }),
  updateMinuteSync: (enabled: boolean, days: number, segmentDays?: number) =>
    request<Preferences>('/api/settings/preferences/minute-sync', {
      method: 'PUT',
      body: JSON.stringify({
        minute_sync_enabled: enabled,
        minute_sync_days: days,
        ...(segmentDays != null ? { minute_sync_segment_days: segmentDays } : {}),
      }),
    }),

  /** 全量分钟 (盘中全市场分钟落盘) 服务状态 (按能力路由: TickFlow Expert 或声明 full_minute 的插件/自定义源) */
  minuteRefreshStatus: () =>
    request<{
      available: boolean
      enabled?: boolean
      running?: boolean
      /** 读侧 freshness: 本地分区正被服务持续写入 (前端据此切本地读/解除截断) */
      healthy?: boolean
      provider?: string
      provider_effective?: string
      repair_only?: boolean
      interval_seconds?: number
      capability_ok?: boolean
      in_trading_hours?: boolean
      gate_reason?: string | null
      rounds?: number
      last_round_at?: number | null
      last_round_ms?: number | null
      last_rows?: number
      last_symbols?: number
      last_requests?: number
      next_round_at?: number | null
      last_error?: string | null
    }>('/api/settings/minute-refresh/status'),

  /** 分钟数据缺口体检: 列出本地分区中分钟 K 不完整的 (标的, 交易日)。
   *  只发现不补齐 — 超出上游历史窗口的缺口补不回来, 前端据此标注。 */
  minuteGaps: (params?: { symbols?: string[]; dates?: string[]; limit?: number }) => {
    const q = new URLSearchParams()
    if (params?.symbols?.length) q.set('symbols', params.symbols.join(','))
    if (params?.dates?.length) q.set('dates', params.dates.join(','))
    if (params?.limit) q.set('limit', String(params.limit))
    const qs = q.toString()
    return request<{
      status: string
      scanned_dates: number
      scanned_symbols: number
      complete_dates: string[]
      inactive_symbol_days?: number
      gaps: MinuteGapRow[]
      /** 整日缺失: 同日日K 有成交、分钟分区没有任何记录。明细受 limit 截断。 */
      whole_day_gaps?: MinuteGapRow[]
      whole_day_truncated?: boolean
      summary_by_date: {
        date: string
        gap_symbols: number
        missing_bars: number
        expected_bars: number
        /** 当日整日缺席的标的数(不并入 gap_symbols) */
        missing_whole_symbols?: number
      }[]
      truncated: boolean
      limit?: number
    }>(`/api/kline/minute-gaps${qs ? `?${qs}` : ''}`)
  },
  updatePipelinePullTypes: (cfg: Partial<Pick<Preferences, 'pipeline_pull_a_share' | 'pipeline_pull_etf' | 'pipeline_pull_index'>>) =>
    request<{
      pipeline_pull_a_share: boolean
      pipeline_pull_etf: boolean
      pipeline_pull_index: boolean
    }>('/api/settings/preferences/pipeline-pull-types', {
      method: 'PUT',
      body: JSON.stringify(cfg),
    }),
  updatePipelineRegimeEnabled: (enabled: boolean) =>
    request<{ pipeline_regime_enabled: boolean }>('/api/settings/preferences/pipeline-regime-enabled', {
      method: 'PUT',
      body: JSON.stringify({ pipeline_regime_enabled: enabled }),
    }),
  updateRegimeBatchParams: (params: { batch_days?: number; warmup_days?: number }) =>
    request<{ regime_batch_days: number; regime_warmup_days: number }>('/api/settings/preferences/regime-batch-params', {
      method: 'PUT',
      body: JSON.stringify(params),
    }),
  updatePipelineIndexSymbols: (symbols: string) =>
    request<{ pipeline_index_symbols: string }>('/api/settings/preferences/pipeline-index-symbols', {
      method: 'PUT',
      body: JSON.stringify({ symbols }),
    }),
  updateRealtimeQuotes: (enabled: boolean) =>
    request<{ realtime_quotes_enabled: boolean; realtime_allowed?: boolean; mode?: string; error?: string }>('/api/settings/preferences/realtime-quotes', {
      method: 'PUT',
      body: JSON.stringify({ realtime_quotes_enabled: enabled }),
    }),
  updateRealtimeQuoteScope: (cfg: Partial<Pick<Preferences, 'realtime_pull_stock' | 'realtime_pull_etf'>>) =>
    request<Partial<Preferences>>('/api/settings/preferences/realtime-quote-scope', {
      method: 'PUT',
      body: JSON.stringify(cfg),
    }),
  updateWatchlistGroupsInNav: (enabled: boolean) =>
    request<{ watchlist_groups_in_nav: boolean }>('/api/settings/preferences/watchlist-groups-in-nav', {
      method: 'PUT',
      body: JSON.stringify({ watchlist_groups_in_nav: enabled }),
    }),
  quoteStatus: () =>
    request<{
      enabled: boolean
      running: boolean
      paused?: boolean
      mode?: 'none' | 'watchlist' | 'full_market'
      realtime_allowed?: boolean
      interval_s: number
      symbol_count: number
      watchlist_symbol_count?: number
      index_symbol_count?: number
      etf_symbol_count?: number
      quote_age_ms: number | null
      is_trading_hours: boolean
      is_polling_window?: boolean
      market_phase?: string
      final_sync_done?: boolean
      final_sync_failed?: string | null
      last_fetch_ms: number | null
    }>('/api/intraday/status'),
  quoteInterval: () =>
    request<{ interval: number; min_interval: number; max_interval: number }>(
      '/api/settings/preferences/quote-interval',
    ),
  updateQuoteInterval: (interval: number) =>
    request<{ interval: number; min_interval: number; max_interval: number }>(
      '/api/settings/preferences/quote-interval',
      { method: 'PUT', body: JSON.stringify({ interval }) },
    ),
  intradayRefresh: () => request<{ status: string }>('/api/intraday/refresh', { method: 'POST' }),
  indexQuotes: (symbols?: string[]) =>
    request<{ rows: IndexQuote[]; count: number }>(
      `/api/intraday/indices${symbols?.length ? `?symbols=${encodeURIComponent(symbols.join(','))}` : ''}`,
    ),
  updateRealtimeMonitorConfig: (cfg: {
    sse_refresh_pages?: Record<string, boolean>
    strategy_monitor_enabled?: boolean
    strategy_monitor_ids?: string[]
    screener_auto_run?: boolean
    minute_intraday_refresh?: boolean
    minute_intraday_refresh_interval?: number
    monitor_ext_fields?: { concept: MonitorExtFieldItem | null; industry: MonitorExtFieldItem | null }
  }) =>
    request<{
      sse_refresh_pages: Record<string, boolean>
      strategy_monitor_enabled: boolean
      strategy_monitor_ids: string[]
      screener_auto_run: boolean
      minute_intraday_refresh: boolean
      minute_intraday_refresh_interval: number
      monitor_ext_fields: { concept: MonitorExtFieldItem | null; industry: MonitorExtFieldItem | null }
    }>('/api/settings/preferences/realtime-monitor', {
      method: 'PUT',
      body: JSON.stringify(cfg),
    }),
  updateSystemNotify: (enabled: boolean) =>
    request<{ system_notify_enabled: boolean }>('/api/settings/preferences/system-notify', {
      method: 'PUT',
      body: JSON.stringify({ enabled }),
    }),
  /** AI 助手「动作工具免确认」开关 (默认关闭) */
  updateAssistantAutoApprove: (enabled: boolean) =>
    request<{ assistant_auto_approve_actions: boolean }>('/api/settings/preferences/assistant-auto-approve', {
      method: 'PUT',
      body: JSON.stringify({ enabled }),
    }),
  /** AI 助手「毛玻璃遮罩」开关 (默认开启) */
  updateAssistantMask: (enabled: boolean) =>
    request<{ assistant_mask_enabled: boolean }>('/api/settings/preferences/assistant-mask', {
      method: 'PUT',
      body: JSON.stringify({ enabled }),
    }),
  updateFeishuWebhook: (url: string, secret: string = '') =>
    request<{ feishu_webhook_url: string; feishu_webhook_secret: string }>('/api/settings/preferences/feishu-webhook', {
      method: 'PUT',
      body: JSON.stringify({ url, secret }),
    }),
  updateWecomWebhook: (url: string) =>
    request<{ wecom_webhook_url: string }>('/api/settings/preferences/wecom-webhook', {
      method: 'PUT',
      body: JSON.stringify({ url }),
    }),
  updateCustomWebhook: (url: string, secret?: string) =>
    request<{ custom_webhook_url: string; custom_webhook_secret_set: boolean }>('/api/settings/preferences/custom-webhook', {
      method: 'PUT',
      body: JSON.stringify({ url, ...(secret !== undefined ? { secret } : {}) }),
    }),
  updateEmailSmtp: (config: EmailSmtpConfig, password?: string) =>
    request<{ email_smtp_config: EmailSmtpConfig; email_smtp_password_set: boolean }>('/api/settings/preferences/email-smtp', {
      method: 'PUT',
      body: JSON.stringify({ ...config, ...(password !== undefined ? { password } : {}) }),
    }),
  sendTestWebhook: (channel: 'feishu' | 'wecom' | 'custom' | 'email') =>
    request<{ ok: boolean; detail: string }>('/api/settings/preferences/webhook-test', {
      method: 'POST',
      body: JSON.stringify({ channel }),
    }),
  updateWecomBot: (botId: string, secret: string, enabled: boolean = true) =>
    request<{
      wecom_bot_id: string
      wecom_bot_secret: string
      wecom_bot_enabled: boolean
      wecom_bot_status: WecomBotStatus
    }>('/api/settings/preferences/wecom-bot', {
      method: 'PUT',
      body: JSON.stringify({ bot_id: botId, secret, enabled }),
    }),
  toggleWecomBot: (enabled: boolean) =>
    request<{ wecom_bot_enabled: boolean; wecom_bot_status: WecomBotStatus }>('/api/settings/preferences/wecom-bot-toggle', {
      method: 'PUT',
      body: JSON.stringify({ enabled }),
    }),
  updateWebhookDefault: (enabled: boolean) =>
    request<{ webhook_enabled_default: boolean }>('/api/settings/preferences/webhook-enabled-default', {
      method: 'PUT',
      body: JSON.stringify({ enabled }),
    }),
  updateWebhookDefaultChannels: (channels: string[]) =>
    request<{ webhook_default_channels: string[] }>('/api/settings/preferences/webhook-default-channels', {
      method: 'PUT',
      body: JSON.stringify({ channels }),
    }),
  updatePipelineSchedule: (hour: number, minute: number) =>
    request<{ hour: number; minute: number }>('/api/settings/preferences/pipeline-schedule', {
      method: 'PUT',
      body: JSON.stringify({ hour, minute }),
    }),
  updateReviewSchedule: (enabled: boolean, hour: number, minute: number) =>
    request<{ enabled: boolean; hour: number; minute: number }>('/api/settings/preferences/review-schedule', {
      method: 'PUT',
      body: JSON.stringify({ enabled, hour, minute }),
    }),
  updateReviewPush: (channels: string[], mode?: 'auto' | 'manual') =>
    request<{ review_push_channels: string[]; review_push_mode: 'auto' | 'manual' }>('/api/settings/preferences/review-push', {
      method: 'PUT',
      body: JSON.stringify({ channels, mode: mode ?? null }),
    }),
  /** 复盘系统提示词: 自定义值 + 内置默认全文(按需拉取, 供「填入默认模板」) */
  getMarketRecapPrompt: () =>
    request<{ custom: string; default: string; customized: boolean }>('/api/settings/preferences/market-recap-prompt'),
  /** 保存自定义复盘系统提示词; 空串 = 恢复内置默认模板 */
  updateMarketRecapPrompt: (prompt: string) =>
    request<{ custom: string; customized: boolean }>('/api/settings/preferences/market-recap-prompt', {
      method: 'PUT',
      body: JSON.stringify({ prompt }),
    }),
  updateDepthPollingInterval: (interval: number) =>
    request<{ depth_polling_interval: number }>('/api/settings/preferences/depth-polling-interval', {
      method: 'PUT',
      body: JSON.stringify({ interval }),
    }),
  updateLimitLadderMonitor: (enabled: boolean) =>
    request<{ limit_ladder_monitor_enabled: boolean }>('/api/settings/preferences/limit-ladder-monitor', {
      method: 'PUT',
      body: JSON.stringify({ enabled }),
    }),
  runLimitLadderFix: () =>
    request<{ ok: boolean; count: number; msg: string }>('/api/settings/preferences/limit-ladder-monitor/run', {
      method: 'POST',
    }),
  updateDepthFinalizeTime: (hour: number, minute: number) =>
    request<{ hour: number; minute: number }>('/api/settings/preferences/depth-finalize-time', {
      method: 'PUT',
      body: JSON.stringify({ hour, minute }),
    }),
  saveNavOrder: (nav_order: string[]) =>
    request<{ nav_order: string[] }>('/api/settings/preferences/nav-order', {
      method: 'PUT',
      body: JSON.stringify({ nav_order }),
    }),
  saveNavHidden: (nav_hidden: string[]) =>
    request<{ nav_hidden: string[] }>('/api/settings/preferences/nav-hidden', {
      method: 'PUT',
      body: JSON.stringify({ nav_hidden }),
    }),
  /** 保存看板自定义布局; layout=null 恢复默认布局 */
  saveDashboardLayout: (layout: Preferences['dashboard_layout']) =>
    request<{ dashboard_layout: Preferences['dashboard_layout'] }>('/api/settings/preferences/dashboard-layout', {
      method: 'PUT',
      body: JSON.stringify({ layout }),
    }),
  updateInstrumentsSchedule: (hour: number, minute: number) =>
    request<{ hour: number; minute: number }>('/api/settings/preferences/instruments-schedule', {
      method: 'PUT',
      body: JSON.stringify({ hour, minute }),
    }),
  updateEnrichedBatchSize: (size: number) =>
    request<{ enriched_batch_size: number }>('/api/settings/preferences/enriched-batch-size', {
      method: 'PUT',
      body: JSON.stringify({ size }),
    }),
  updateIndexDailyBatchSize: (size: number) =>
    request<{ index_daily_batch_size: number }>('/api/settings/preferences/index-daily-batch-size', {
      method: 'PUT',
      body: JSON.stringify({ size }),
    }),
  updateDailyBatchSymbols: (size: number) =>
    request<{ daily_batch_symbols: number }>('/api/settings/preferences/daily-batch-symbols', {
      method: 'PUT',
      body: JSON.stringify({ size }),
    }),
  updateMinuteBatchSymbols: (size: number) =>
    request<{ minute_batch_symbols: number }>('/api/settings/preferences/minute-batch-symbols', {
      method: 'PUT',
      body: JSON.stringify({ size }),
    }),
  updateBacktestWorkerRssLimit: (gib: number) =>
    request<{ backtest_worker_rss_limit_gib: number }>('/api/settings/preferences/backtest-worker-rss-limit', {
      method: 'PUT',
      body: JSON.stringify({ gib }),
    }),

  // 声效语音包 (自定义提示音, data/sound_packs)
  listSoundPacks: () =>
    request<{ packs: SoundPack[] }>('/api/settings/sound-packs'),

  uploadSoundPack: (file: File) => {
    const fd = new FormData()
    fd.append('file', file)
    return request<{ status: string; pack: SoundPack }>('/api/settings/sound-packs', {
      method: 'POST',
      body: fd,
      timeoutMs: 30_000,
    })
  },

  deleteSoundPack: (name: string) =>
    request<{ status: string }>(`/api/settings/sound-packs/${encodeURIComponent(name)}`, {
      method: 'DELETE',
    }),

  // 自选列表列配置
  watchlistColumns: () =>
    request<{ columns: any[] | null }>('/api/settings/preferences/watchlist-columns'),
  updateWatchlistColumns: (columns: any[]) =>
    request<{ columns: any[] }>('/api/settings/preferences/watchlist-columns', {
      method: 'PUT',
      body: JSON.stringify({ columns }),
    }),

  // 策略结果列表列配置
  screenerResultColumns: () =>
    request<{ columns: any[] | null }>('/api/settings/preferences/screener-result-columns'),
  updateScreenerResultColumns: (columns: any[]) =>
    request<{ columns: any[] }>('/api/settings/preferences/screener-result-columns', {
      method: 'PUT',
      body: JSON.stringify({ columns }),
    }),

  capabilities: () => request<CapabilitiesResponse>('/api/capabilities'),
  version: () => request<{ version: string }>('/api/data/version'),
  redetectCapabilities: () =>
    request<CapabilitiesResponse>('/api/capabilities/redetect', { method: 'POST' }),

  klineDaily: (symbol: string, days = 120, dateRange?: { start: string; end: string }, extColumns?: string) =>
    request<KlineDailyResponse>(
      (dateRange
        ? `/api/kline/daily?symbol=${encodeURIComponent(symbol)}&start_date=${dateRange.start}&end_date=${dateRange.end}`
        : `/api/kline/daily?symbol=${encodeURIComponent(symbol)}&days=${days}`)
      + (extColumns ? `&ext_columns=${encodeURIComponent(extColumns)}` : ''),
    ),
  klineDailyLatest: (symbol: string) =>
    request<KlineDailyLatestResponse>(
      `/api/kline/daily/latest?symbol=${encodeURIComponent(symbol)}`,
    ),
  klineDailyBatch: (symbols: string[], days = 12) =>
    request<{ data: Record<string, KlineRow[]> }>('/api/kline/daily-batch', {
      method: 'POST',
      body: JSON.stringify({ symbols, days }),
    }),
  klineMinuteBatch: (symbols: string[], date?: string, preferLocal?: boolean, since?: string) =>
    request<{ data: Record<string, MinuteKlineRow[]>; full_minute_local?: boolean; incremental?: boolean }>('/api/kline/minute-batch', {
      method: 'POST',
      body: JSON.stringify({ symbols, date, ...(preferLocal ? { prefer_local: true } : {}), ...(since ? { since } : {}) }),
    }),
  instrumentSearch: (q: string, limit = 20, assetTypes?: string) =>
    request<{ results: { symbol: string; name: string; code: string; asset_type?: string }[] }>(
      `/api/kline/instruments/search?q=${encodeURIComponent(q)}&limit=${limit}${assetTypes ? `&asset_types=${encodeURIComponent(assetTypes)}` : ''}`,
    ),

  /** 批量查股票名称 (传入 symbol 列表, 返回 {symbol: name}) */
  instrumentNames: (symbols: string[]) =>
    request<{ names: Record<string, string> }>('/api/kline/instruments/names', {
      method: 'POST',
      body: JSON.stringify(symbols),
    }),
  klineMinute: (symbol: string, date?: string, live?: boolean) =>
    request<{
      symbol: string
      name?: string
      stock_info?: { name?: string; total_shares?: number; float_shares?: number }
      date: string | null
      rows: MinuteKlineRow[]
      /** local=完整; local_partial=本地有但不完整(见 expected/actual); live=源实时; none=无数据 */
      source?: 'local' | 'local_partial' | 'live' | 'none'
      /**
       * source=none 时的病因。拉取失败(可重试) 与 源确实没有这一天(重试无用)
       * 都返回空 rows, 混成一句「数据源未提供」会把通道异常说成源的能力缺失。
       */
      reason?: MinuteNoneReason
      /** local_partial 时: 该交易日应有根数 / 实有根数 */
      expected?: number
      actual?: number
      asset_type?: 'stock' | 'etf' | 'index'
      price_limit?: PriceLimitInfo | null
      prev_close?: number | null
    }>(
      `/api/kline/minute?symbol=${encodeURIComponent(symbol)}${date ? `&date=${date}` : ''}${live ? '&live=1' : ''}`,
    ),
  klineMinuteRange: (symbol: string, days = 10, freq = '1m') =>
    request<{
      symbol: string
      name?: string
      asset_type: 'stock' | 'etf' | 'index'
      requested_days: number
      freq?: string
      sessions: MinuteKlineSession[]
      source: 'local' | 'none'
    }>(
      `/api/kline/minute-range?symbol=${encodeURIComponent(symbol)}&days=${days}${freq && freq !== '1m' ? `&freq=${encodeURIComponent(freq)}` : ''}`,
    ),
  indexDaily: (symbol: string, days = 120, dateRange?: { start: string; end: string }) =>
    request<{
      symbol: string
      name?: string
      index_info?: IndexInstrument
      rows: KlineRow[]
      source?: string
    }>(
      dateRange
        ? `/api/index/daily?symbol=${encodeURIComponent(symbol)}&start_date=${dateRange.start}&end_date=${dateRange.end}`
        : `/api/index/daily?symbol=${encodeURIComponent(symbol)}&days=${days}`,
      { timeoutMs: INDEX_DAILY_TIMEOUT_MS },
    ),
  indexMinute: (symbol: string, date?: string) =>
    request<{
      symbol: string
      name?: string
      date: string | null
      rows: MinuteKlineRow[]
      source?: string
    }>(
      `/api/index/minute?symbol=${encodeURIComponent(symbol)}${date ? `&date=${date}` : ''}`,
    ),
  syncIndexInstruments: () =>
    request<{ status: string; count: number }>('/api/index/sync_instruments', { method: 'POST' }),
  syncIndexDaily: (days = 365) =>
    request<{ status: string; index_count: number; rows_written: number }>(
      `/api/index/sync_daily?days=${days}`,
      { method: 'POST' },
    ),
  syncSymbol: (symbol: string, days = 250) =>
    request<{ symbol: string; rows_written: number }>(
      `/api/kline/sync?symbol=${encodeURIComponent(symbol)}&days=${days}`,
      { method: 'POST' },
    ),
  syncMinute: (days?: number, extend?: boolean) =>
    request<{ status: string; job_id: string }>('/api/kline/sync_minute', {
      method: 'POST',
      body: JSON.stringify({ ...(days ? { days } : {}), ...(extend ? { extend: true } : {}) }),
    }),
  syncMinuteSingle: (symbol: string, days?: number) =>
    request<{ status: string; symbol: string; rows: number }>('/api/kline/sync_minute_single', {
      method: 'POST',
      body: JSON.stringify({ symbol, ...(days != null ? { days } : {}) }),
    }),
  repairMinuteGaps: (symbols: string[]) =>
    request<{ status: string; job_id: string }>('/api/kline/repair_minute_gaps', {
      method: 'POST',
      body: JSON.stringify({ symbols }),
    }),
  clearMinute: () =>
    request<{ status: string; removed: number }>('/api/kline/clear_minute', {
      method: 'POST',
      body: JSON.stringify({ confirm: true }),
    }),
  extendHistory: (value: number, unit: 'day' | 'month' | 'year') =>
    request<{ status: string; job_id: string }>('/api/kline/extend_history', {
      method: 'POST',
      body: JSON.stringify({ value, unit }),
    }),
  repairDaily: (startDate: string) =>
    request<{ status: string; job_id: string }>('/api/kline/repair_daily', {
      method: 'POST',
      body: JSON.stringify({ start_date: startDate }),
    }),
  rebuildEnriched: () =>
    request<{ status: string; job_id: string }>('/api/kline/rebuild_enriched', {
      method: 'POST',
    }),

  watchlistList: () => request<{ symbols: WatchlistEntry[] }>('/api/watchlist'),
  watchlistAdd: (symbol: string, note = '', groupId?: string | null) =>
    request<{ symbols: WatchlistEntry[] }>('/api/watchlist', {
      method: 'POST',
      body: JSON.stringify({ symbol, note, group_id: groupId ?? null }),
    }),
  watchlistBatchAdd: (symbols: string[], note = '', groupId?: string | null, groupIds?: string[]) =>
    request<{ symbols: WatchlistEntry[]; added: number }>('/api/watchlist/batch', {
      method: 'POST',
      body: JSON.stringify({
        symbols,
        note,
        group_id: groupId ?? null,
        group_ids: groupIds?.length ? groupIds : null,
      }),
    }),
  watchlistGroups: () =>
    request<{ groups: WatchlistGroup[] }>('/api/watchlist/groups'),
  watchlistGroupCreate: (name: string, color: WatchlistGroupColor) =>
    request<{ groups: WatchlistGroup[]; group: WatchlistGroup }>('/api/watchlist/groups', {
      method: 'POST',
      body: JSON.stringify({ name, color }),
    }),
  watchlistGroupRename: (groupId: string, name: string, color: WatchlistGroupColor) =>
    request<{ groups: WatchlistGroup[] }>(
      `/api/watchlist/groups/${encodeURIComponent(groupId)}`,
      { method: 'PUT', body: JSON.stringify({ name, color }) },
    ),
  watchlistGroupReorder: (orderedIds: string[]) =>
    request<{ groups: WatchlistGroup[] }>('/api/watchlist/groups/reorder', {
      method: 'PUT',
      body: JSON.stringify({ ordered_ids: orderedIds }),
    }),
  watchlistGroupDelete: (groupId: string) =>
    request<{ groups: WatchlistGroup[]; symbols: WatchlistEntry[] }>(
      `/api/watchlist/groups/${encodeURIComponent(groupId)}`,
      { method: 'DELETE' },
    ),
  watchlistGroupClear: (groupId: string) =>
    request<{ symbols: WatchlistEntry[] }>(
      `/api/watchlist/groups/${encodeURIComponent(groupId)}/clear`,
      { method: 'POST' },
    ),
  watchlistSetGroup: (symbol: string, groupId: string | null) =>
    request<{ symbols: WatchlistEntry[] }>(
      `/api/watchlist/${encodeURIComponent(symbol)}/group`,
      { method: 'PUT', body: JSON.stringify({ group_id: groupId }) },
    ),
  watchlistGroupAddMember: (groupId: string, symbol: string) =>
    request<{ symbols: WatchlistEntry[] }>(
      `/api/watchlist/groups/${encodeURIComponent(groupId)}/members/${encodeURIComponent(symbol)}`,
      { method: 'POST' },
    ),
  watchlistGroupRemoveMember: (groupId: string, symbol: string) =>
    request<{ symbols: WatchlistEntry[] }>(
      `/api/watchlist/groups/${encodeURIComponent(groupId)}/members/${encodeURIComponent(symbol)}`,
      { method: 'DELETE' },
    ),
  watchlistOcrStatus: () =>
    request<{ provider: string; available: boolean }>('/api/watchlist/ocr-status'),
  watchlistImportImage: (file: File, signal?: AbortSignal, quiet = false) => {
    const fd = new FormData()
    fd.append('file', file)
    return request<WatchlistImportResult>('/api/watchlist/import-image', {
      method: 'POST',
      body: fd,
      signal,
      quiet,
    })
  },
  watchlistImportCsv: (file: File, signal?: AbortSignal, quiet = false) => {
    const fd = new FormData()
    fd.append('file', file)
    return request<WatchlistImportResult>('/api/watchlist/import-csv', {
      method: 'POST',
      body: fd,
      signal,
      quiet,
    })
  },
  watchlistImportCodes: (text: string, signal?: AbortSignal) =>
    request<WatchlistImportResult>('/api/watchlist/import-codes', {
      method: 'POST',
      body: JSON.stringify({ text }),
      signal,
    }),
  watchlistRemove: (symbol: string) =>
    request<{ symbols: WatchlistEntry[] }>(
      `/api/watchlist/${encodeURIComponent(symbol)}`,
      { method: 'DELETE' },
    ),
  watchlistMoveToTop: (symbol: string) =>
    request<{ symbols: WatchlistEntry[] }>(
      `/api/watchlist/${encodeURIComponent(symbol)}/top`,
      { method: 'POST' },
    ),
  watchlistClear: () =>
    request<{ removed: number }>('/api/watchlist', { method: 'DELETE' }),
  watchlistQuotes: () => request<{ quotes: Quote[] }>('/api/watchlist/quotes'),
  watchlistEnriched: (extColumns?: string) =>
    request<{
      rows: any[]
      as_of: string | null
      elapsed_ms: number
      /** 按资产类型的行情日期 (ISO); 缺失 (旧后端) 时前端按不新鲜处理 */
      dates?: { stock: string | null; etf: string | null; index: string | null }
    }>(
      extColumns
        ? `/api/watchlist/enriched?ext_columns=${encodeURIComponent(extColumns)}`
        : '/api/watchlist/enriched',
    ),

  // timeframe='all' 时不传参数 → 后端不过滤周期, 返回日线+分钟合并列表
  screenerStrategies: async (assetType?: 'stock' | 'etf' | 'index', timeframe: '1d' | '1m' | 'all' = '1d') => {
    const data = await request<{
      strategies: StrategyDetail[]
      load_errors?: StrategyLoadError[]
      legacy_migration?: { seeded_signals?: number; seeded_strategies?: number; archived_files?: string[] }
    }>(
      `/api/strategies?${assetType ? `asset_type=${assetType}&` : ''}${timeframe !== 'all' ? `timeframe=${timeframe}` : ''}`,
    )
    return { presets: data.strategies, load_errors: data.load_errors, legacy_migration: data.legacy_migration }
  },
  screenerRunPreset: (strategy_id: string, pool?: string[], asOf?: string, extColumns?: string, assetType: 'stock' | 'etf' = 'stock', timeframe: '1d' | '1m' = '1d') =>
    request<ScreenerResult>('/api/screener/run_preset', {
      method: 'POST',
      timeoutMs: COMPUTE_REQUEST_TIMEOUT_MS,
      body: JSON.stringify({ strategy_id, pool, as_of: asOf ?? null, ext_columns: extColumns || null, asset_type: assetType, timeframe }),
    }),
  screenerRunCustom: (conditions: string[], orderBy?: string, limit = 30, pool?: string[], extColumns?: string, assetType: 'stock' | 'etf' = 'stock') =>
    request<ScreenerResult>('/api/screener/run', {
      method: 'POST',
      timeoutMs: COMPUTE_REQUEST_TIMEOUT_MS,
      body: JSON.stringify({ conditions, order_by: orderBy, limit, pool, ext_columns: extColumns || null, asset_type: assetType }),
    }),
  screenerRunAll: (asOf?: string, strategyIds?: string[], assetType: 'stock' | 'etf' = 'stock', timeframe: '1d' | '1m' = '1d') =>
    request<ScreenerRunAllSummary>(
      '/api/screener/run_all', { method: 'POST', timeoutMs: COMPUTE_REQUEST_TIMEOUT_MS, body: JSON.stringify({ as_of: asOf ?? null, strategy_ids: strategyIds ?? null, asset_type: assetType, timeframe, summary_only: true }) },
    ),
  screenerCachedSummary: () =>
    request<ScreenerCachedSummary>('/api/screener/cached-summary'),
  screenerCachedResult: (strategyId: string, extColumns?: string) =>
    request<ScreenerCachedResult>(
      extColumns
        ? `/api/screener/cached-result/${encodeURIComponent(strategyId)}?ext_columns=${encodeURIComponent(extColumns)}`
        : `/api/screener/cached-result/${encodeURIComponent(strategyId)}`,
    ),
  screenerCached: (extColumns?: string) =>
    request<{ as_of: string | null; results: Record<string, { total: number; as_of: string; rows: any[]; warnings?: string[] }>; today_ever_matched: Record<string, string[]> | null; today_ever_rows: Record<string, Record<string, any>> | null; updated_at: number | null }>(
      extColumns
        ? `/api/screener/cached?ext_columns=${encodeURIComponent(extColumns)}`
        : '/api/screener/cached',
    ),
  // 兼容直接作为 queryFn 使用的旧调用方 (React Query 会把 QueryFunctionContext 传入首参):
  // 仅 string 日期参数才拼 as_of, 其余按无日期(最新快照)处理。
  marketSnapshot: (asOf?: string | { queryKey?: unknown }) => {
    const date = typeof asOf === 'string' ? asOf : ''
    return request<{ as_of: string | null; rows: MarketSnapshotRow[] }>(
      date
        ? `/api/screener/market-snapshot?as_of=${encodeURIComponent(date)}`
        : '/api/screener/market-snapshot',
    )
  },
  overviewMarket: (asOf?: string) => request<OverviewMarket>(`/api/overview/market${asOf ? `?as_of=${asOf}` : ''}`),

  // 概念涨幅轮动矩阵: 每列(日期)各自把所有概念按当天涨幅从高到低排序
  rpsRotation: (days: number, kind?: 'concept' | 'industry', level?: number) =>
    request<RpsRotationData>(`/api/rps/rotation?days=${days}${kind ? `&kind=${kind}` : ''}${level ? `&level=${level}` : ''}`),

  // 仓位艺术
  positionArt: (confirmDays: number) =>
    request<PositionArtPayload>(`/api/position-art?confirm_days=${confirmDays}`),
  positionArtTail: () => request<PositionArtTail>('/api/position-art/tail'),

  // 市场环境(Regime)
  regimeHistory: (start?: string, end?: string, limit?: number) => {
    const params = new URLSearchParams()
    if (start) params.set('start', start)
    if (end) params.set('end', end)
    if (limit) params.set('limit', String(limit))
    const qs = params.toString()
    return request<RegimeHistory>(`/api/regime/history${qs ? `?${qs}` : ''}`)
  },
  /** 3 根 K 线形态 × 生命周期 × 近 3 个月小样本趋势（按数据日按需计算，非定时任务）。 */
  klinePatterns: (opts?: { quiet?: boolean }) =>
    request<K3Snapshot>('/api/kline-patterns', { quiet: opts?.quiet ?? false }),
  /** 手动重建快照：唯一强制刷新口子；成功后直接返回新快照。 */
  refreshKlinePatterns: () =>
    request<K3Snapshot>('/api/kline-patterns/refresh', { method: 'POST', timeoutMs: 120_000 }),
  /** ETF 信号：主题合成 K 线 × 小样本超额 × 历史基线分层（按数据日按需计算）。 */
  etfSignals: (opts?: { quiet?: boolean }) =>
    request<EtfSignalsSnapshot>('/api/etf-signals', { quiet: opts?.quiet ?? false }),
  /** 手动重建 ETF 信号快照：唯一强制刷新口子；成功后直接返回新快照。 */
  refreshEtfSignals: () =>
    request<EtfSignalsSnapshot>('/api/etf-signals/refresh', { method: 'POST', timeoutMs: 120_000 }),
  /** ETF 短交易：T 日盘后信号池 + 前向账本；只读快照，页面不重算。 */
  etfShortTrade: (opts?: { quiet?: boolean }) =>
    request<EtfShortTradeSnapshot>('/api/etf-short-trade', { quiet: opts?.quiet ?? false }),
  /** 手动重建短交易快照（同时幂等登记当前池并结算到期记录）。 */
  refreshEtfShortTrade: () =>
    request<EtfShortTradeSnapshot>('/api/etf-short-trade/refresh', { method: 'POST', timeoutMs: 120_000 }),
  lifecycle: (opts?: { symbol?: string; peer?: string; threshold?: number; quiet?: boolean }) => {
    const p = new URLSearchParams()
    if (opts?.symbol) p.set('symbol', opts.symbol)
    // 对照指数必须显式传：后端默认 peer 是 000905.SH，与页面默认主指数相同，
    // 不传就等于「中证500 与中证500 比」。
    if (opts?.peer) p.set('peer', opts.peer)
    if (opts?.threshold != null) p.set('threshold', String(opts.threshold))
    const qs = p.toString()
    return request<LifecyclePayload>(`/api/lifecycle${qs ? `?${qs}` : ''}`, { quiet: opts?.quiet ?? false })
  },
  /** 个股明细：谱的分段 × 行业 × 个股（约 1MB，进「个股」视图才拉）。 */
  lifecycleStocks: () => request<LifecycleStocksDetail>('/api/lifecycle/stocks', { quiet: true }),
  /** 单股状态转换轨迹（个股行展开，懒加载）。 */
  lifecycleStockTrail: (symbol: string) =>
    request<LifecycleStockTrail>(`/api/lifecycle/stock-trail?symbol=${encodeURIComponent(symbol)}`, { quiet: true }),
  /** 五条跟踪信号：判断在什么条件下该被推翻。与主接口分开取，各自有各自的延迟。 */
  lifecycleSignals: (opts?: { symbol?: string; threshold?: number }) => {
    const p = new URLSearchParams()
    if (opts?.symbol) p.set('symbol', opts.symbol)
    if (opts?.threshold != null) p.set('threshold', String(opts.threshold))
    const qs = p.toString()
    return request<LifecycleSignals>(`/api/lifecycle/signals${qs ? `?${qs}` : ''}`)
  },
  /** 筹码博弈层：参与度/出清/券商先行 + 历史校准。与主接口分开取（扫 2005 起全市场日线）。 */
  lifecycleChips: (opts?: { symbol?: string; threshold?: number }) => {
    const p = new URLSearchParams()
    if (opts?.symbol) p.set('symbol', opts.symbol)
    if (opts?.threshold != null) p.set('threshold', String(opts.threshold))
    const qs = p.toString()
    return request<LifecycleChipsPayload>(`/api/lifecycle/chips${qs ? `?${qs}` : ''}`, { quiet: true })
  },
  regimeLatest: () => request<{ row: RegimeRow | null }>('/api/regime/latest'),
  /** 参照系：各指标历史分位 + 同类日子的次日表现 */
  regimeContext: (window?: number) =>
    request<RegimeContext>(`/api/regime/context${window ? `?window=${window}` : ''}`),
  regimeStates: (days = 60) => request<RegimeStates>(`/api/regime/states?days=${days}`),
  regimeCoverage: () => request<RegimeCoverage>('/api/regime/coverage'),
  regimeRecompute: (start?: string, end?: string) => {
    const params = new URLSearchParams()
    if (start) params.set('start', start)
    if (end) params.set('end', end)
    const qs = params.toString()
    // 补算需扫 enriched 全市场数据, 大区间耗时超过默认超时, 放宽到 5 分钟
    return request<{ ok: boolean; computed: number; phase_days?: number; mainline_rows?: number }>(`/api/regime/recompute${qs ? `?${qs}` : ''}`, { method: 'POST', timeoutMs: 300_000 })
  },
  regimePhases: (start?: string, end?: string) => {
    const params = new URLSearchParams()
    if (start) params.set('start', start)
    if (end) params.set('end', end)
    const qs = params.toString()
    return request<PhaseSegments>(`/api/regime/phases${qs ? `?${qs}` : ''}`)
  },
  regimeMainline: (start?: string, end?: string, top = 10, kind: 'concept' | 'industry' = 'concept') => {
    const params = new URLSearchParams({ top: String(top), kind })
    if (start) params.set('start', start)
    if (end) params.set('end', end)
    return request<MainlineResult>(`/api/regime/mainline?${params.toString()}`)
  },
  regimeMainlineRecompute: () =>
    request<{ ok: boolean; rows: number }>('/api/regime/mainline/recompute', { method: 'POST' }),

  mainlineFilterUpdate: (payload: { min_members?: number; max_members?: number; blacklist?: string[]; exclude_st?: boolean }) =>
    request<MainlineFilter>('/api/settings/preferences/mainline-filter', {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),

  /** 情绪评分口径: 当前配置 + 出厂默认 (表单完全由返回值渲染, 前端不硬编码权重) */
  emotionScoreConfig: () =>
    request<EmotionScoreConfigPayload>('/api/settings/emotion-score/config'),

  /** 保存情绪评分口径; config 传 null = 恢复出厂口径 */
  emotionScoreConfigUpdate: (config: EmotionScoreConfig | null) =>
    request<EmotionScoreConfigPayload>('/api/settings/emotion-score/config', {
      method: 'PUT',
      body: JSON.stringify({ config }),
    }),

  limitLadder: (asOf?: string, extColumns?: string, direction?: 'up' | 'down') => {
    const params = new URLSearchParams()
    if (asOf) params.set('as_of', asOf)
    if (extColumns) params.set('ext_columns', extColumns)
    if (direction === 'down') params.set('direction', 'down')
    const qs = params.toString()
    return request<LimitLadderResult>(
      `/api/screener/limit-ladder${qs ? `?${qs}` : ''}`,
    )
  },

  backtestStatus: () => request<{ available: boolean }>('/api/backtest/status'),

  /** 策略/因子候选 (回测报告的持久化摘要, 模拟盘对比用) */
  backtestCandidates: () =>
    request<{ items: BacktestCandidate[] }>('/api/backtest/candidates'),

  backtestRun: (payload: {
    symbols: string[]
    entries: string[]
    exits: string[]
    start?: string
    end?: string
    stop_loss_pct?: number
    max_hold_days?: number
    matching?: 'close_t' | 'open_t+1'
    asset_type?: 'stock' | 'etf' | 'index'
  }) =>
    request<BacktestResult>('/api/backtest/run', {
      method: 'POST',
      timeoutMs: COMPUTE_REQUEST_TIMEOUT_MS,
      body: JSON.stringify(payload),
    }),

  factorColumns: () =>
    request<{ columns: FactorColumn[] }>('/api/backtest/factor/columns'),

  factorLibrary: (assetType?: 'stock' | 'etf') =>
    request<{ factors: FactorLibraryItem[] }>(
      `/api/factors${assetType ? `?asset_type=${assetType}` : ''}`,
    ),

  factorValidate: (formula: string) =>
    request<FactorValidateResponse>('/api/factors/validate', {
      method: 'POST',
      body: JSON.stringify({ formula }),
    }),

  factorTrial: (payload: { formula: string; asset_type?: 'stock' | 'etf'; days?: number }) =>
    request<FactorTrialResponse>('/api/factors/trial', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  factorCustomCreate: (payload: {
    id?: string
    label: string
    group?: string
    formula: string
    description?: string
    direction?: 'high' | 'low' | 'none'
  }) =>
    request<{ ok: boolean; id: string; version: number }>('/api/factors/custom', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  factorCustomUpdate: (factorId: string, payload: {
    label: string
    group?: string
    formula: string
    description?: string
    direction?: 'high' | 'low' | 'none'
  }) =>
    request<{ ok: boolean; id: string; version: number; status: string }>(
      `/api/factors/custom/${encodeURIComponent(factorId)}/update`,
      { method: 'POST', body: JSON.stringify(payload) },
    ),

  factorCompositeCreate: (payload: {
    id?: string
    label: string
    group?: string
    members: Record<string, number>
    description?: string
    direction?: 'high' | 'low' | 'none'
  }) =>
    request<{ ok: boolean; id: string; version: number }>('/api/factors/composite', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  factorDelete: (factorId: string, force = false) =>
    request<{ ok: boolean; id: string; removed_references?: string[] }>(
      `/api/factors/custom/${encodeURIComponent(factorId)}${force ? '?force=true' : ''}`,
      { method: 'DELETE', quiet: true },
    ),

  factorSetStatus: (factorId: string, status: 'draft' | 'active' | 'watch' | 'retired') =>
    request<{ ok: boolean; id: string; status: string }>(
      `/api/factors/custom/${encodeURIComponent(factorId)}/status`,
      { method: 'POST', body: JSON.stringify({ status }) },
    ),

  factorSetGroup: (factorId: string, group: string) =>
    request<{ ok: boolean; id: string; group: string }>(
      `/api/factors/custom/${encodeURIComponent(factorId)}/group`,
      { method: 'POST', body: JSON.stringify({ group }) },
    ),

  factorRun: (payload: {
    factor_name: string
    symbols?: string[] | null
    start?: string | null
    end?: string | null
    n_groups?: number
    rebalance?: 'daily' | 'weekly' | 'monthly'
    weight?: 'equal' | 'factor_weight'
    fees_pct?: number
    slippage_bps?: number
    asset_type?: 'stock' | 'etf' | 'index'
  }) =>
    request<FactorBacktestResult>('/api/backtest/factor/run', {
      method: 'POST',
      timeoutMs: COMPUTE_REQUEST_TIMEOUT_MS,
      body: JSON.stringify(payload),
    }),

  factorBatch: (payload: {
    factor_names: string[]
    symbols?: string[] | null
    start?: string | null
    end?: string | null
    n_groups?: number
    rebalance?: 'daily' | 'weekly' | 'monthly'
    weight?: 'equal' | 'factor_weight'
    fees_pct?: number
    slippage_bps?: number
    asset_type?: 'stock' | 'etf' | 'index'
  }, signal?: AbortSignal) =>
    request<FactorBatchResult>('/api/backtest/factor/batch', {
      method: 'POST',
      timeoutMs: COMPUTE_REQUEST_TIMEOUT_MS,
      body: JSON.stringify(payload),
      // 调用方持有 signal (界面「取消」按钮) 时由其自行中止, 跳过默认超时
      ...(signal ? { signal } : {}),
    }),

  miningLockStatus: () =>
    request<MiningLockStatus>('/api/backtest/mining/lock', { quiet: true }),

  miningRecoverLock: () =>
    request<MiningLockStatus>('/api/backtest/mining/lock/recover', { method: 'POST', quiet: true }),

  miningForceReleaseLock: (expectedPid?: number) =>
    request<{ released: boolean; terminated_pid: number; reacquired: boolean }>(
      '/api/backtest/mining/lock/force-release', {
        method: 'POST', quiet: true,
        ...(expectedPid == null ? {} : { body: JSON.stringify({ expected_pid: expectedPid }) }),
      },
    ),

  miningRuns: () =>
    request<{ items: MiningRun[] }>('/api/backtest/mining/runs'),

  miningAvailability: (params: {
    assetType: 'stock' | 'etf'
    budgetProfile: MiningBudgetProfile
    start?: string
    end?: string
  }) => {
    const query = new URLSearchParams({
      asset_type: params.assetType,
      budget_profile: params.budgetProfile,
    })
    if (params.start) query.set('start', params.start)
    if (params.end) query.set('end', params.end)
    return request<MiningAvailability>(`/api/backtest/mining/availability?${query}`, {
      quiet: true,
    })
  },

  miningRun: (runId: string) =>
    request<MiningRun>(`/api/backtest/mining/runs/${encodeURIComponent(runId)}`),

  miningAutoStart: (payload: MiningAutoStartPayload) =>
    request<MiningAutoStartResponse>('/api/backtest/mining/auto', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  miningStart: (payload: MiningRequestV1) =>
    request<MiningRun>('/api/backtest/mining/runs', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  miningResult: (runId: string) =>
    request<MiningResult>(`/api/backtest/mining/runs/${encodeURIComponent(runId)}/result`),

  miningCancel: (runId: string) =>
    request<MiningRun>(`/api/backtest/mining/runs/${encodeURIComponent(runId)}/cancel`, {
      method: 'POST',
    }),

  miningPromote: (runId: string, signature: string) =>
    request<ResearchCandidate>(
      `/api/backtest/mining/runs/${encodeURIComponent(runId)}/candidates/${encodeURIComponent(signature)}/promote`,
      { method: 'POST' },
    ),

  miningPublish: (runId: string, signature: string) =>
    request<{ ok: boolean; strategy_id: string }>(
      `/api/backtest/mining/runs/${encodeURIComponent(runId)}/candidates/${encodeURIComponent(signature)}/publish`,
      { method: 'POST' },
    ),

  miningConfig: () =>
    request<MiningScheduleConfig>('/api/backtest/mining/config'),

  updateMiningConfig: (payload: Partial<MiningScheduleConfig>) =>
    request<MiningScheduleConfig>('/api/backtest/mining/config', {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),

  researchCandidates: () =>
    request<{ items: ResearchCandidate[] }>('/api/backtest/candidates'),

  researchCandidateCreate: (payload: ResearchCandidateCreate) =>
    request<ResearchCandidate>('/api/backtest/candidates', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  researchCandidateUpdate: (
    id: string,
    payload: { name?: string; status?: ResearchCandidateStatus },
  ) =>
    request<ResearchCandidate>(`/api/backtest/candidates/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),

  researchCandidateDelete: (id: string) =>
    request<{ ok: boolean }>(`/api/backtest/candidates/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    }),

  strategyBacktestEvidence: (runId: string) =>
    request<BacktestEvidence>(`/api/backtest/strategy/runs/${encodeURIComponent(runId)}/evidence`),

  strategyBacktestRun: (payload: {
    strategy_id: string
    symbols?: string[] | null
    start?: string | null
    end?: string | null
    params?: Record<string, any> | null
    overrides?: Record<string, any> | null
    matching?: 'close_t' | 'open_t+1'
    entry_fill?: 'close_t' | 'open_t+1' | null
    exit_fill?: 'close_t' | 'open_t+1' | 'signal_next_minute' | null
    fees_pct?: number
    commission_pct?: number
    stamp_tax_pct?: number
    slippage_bps?: number
    max_positions?: number
    initial_capital?: number
    position_sizing?: 'equal' | 'score_weight' | 'policy'
    position_policy?: string | null
    position_policy_params?: Record<string, number | boolean | string> | null
    asset_type?: 'stock' | 'etf' | 'index'
    minute_fill?: boolean
  }) =>
    request<StrategyBacktestResult>('/api/backtest/strategy/run', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  positionPolicyList: () => request<{
    policies: PositionPolicyInfo[]
    errors: Record<string, string>
  }>('/api/backtest/position-policies'),
  positionPolicyTemplates: () => request<{ templates: PositionPolicyTemplate[] }>(
    '/api/backtest/position-policies/templates',
  ),
  positionPolicyGet: (id: string) => request<{ id: string; meta: PositionPolicyMeta; code: string }>(
    `/api/backtest/position-policies/${id}`,
  ),
  positionPolicyValidate: (payload: PositionPolicySavePayload) => request<{
    ok: boolean
    issues: string[]
    smoke: { weights: number[]; budget_scale: number } | null
  }>('/api/backtest/position-policies/validate', {
    method: 'POST',
    body: JSON.stringify(payload),
  }),
  positionPolicySave: (payload: PositionPolicySavePayload) => request<{ ok: boolean; id: string; issues: string[] }>(
    '/api/backtest/position-policies', {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  ),
  positionPolicyDelete: (id: string) => request<{ ok: boolean }>(
    `/api/backtest/position-policies/${id}`, { method: 'DELETE' },
  ),

  pipelineRun: () => request<{ job_id: string; reused: boolean }>(
    '/api/pipeline/run', { method: 'POST' },
  ),
  /** 独立同步除权因子 (全历史 + 受影响个股 enriched 局部重算), 与管道共用任务槽 */
  pipelineAdjFactorRun: () => request<{ job_id: string; reused: boolean }>(
    '/api/pipeline/adj-factor/run', { method: 'POST' },
  ),
  pipelineJob: (id: string) => request<PipelineJob>(`/api/pipeline/jobs/${id}`),
  /** 手动停止一个 running/pending 的同步任务 (协作式: 当前分块完成后线程自行退出) */
  pipelineJobCancel: (id: string) =>
    request<{ cancelled: string }>(`/api/pipeline/jobs/${id}/cancel`, { method: 'POST' }),
  pipelineJobs: (limit = 20) =>
    request<{ active_id: string | null; active_kind: JobKind | null; jobs: PipelineJobSummary[] }>(
      `/api/pipeline/jobs?limit=${limit}`,
    ),
  /** 今日自动化时刻表（纯读）：只回答「各在几点」，不参与状态合成。 */
  pipelineSchedule: () => request<PipelineSchedule>('/api/pipeline/schedule'),
  /** 今日自动化读模型：时刻表 + 判据驱动产出物 + 任务记录，后端已合成。 */
  pipelineToday: () => request<TodayView>('/api/pipeline/today'),

  /** 数据维护：行情 + 投资手册两条链的合并状态与单飞更新。 */
  maintenance: () => request<MaintenanceStatus>('/api/maintenance'),
  maintenanceRun: () => request<{
    job_id?: string
    reused?: boolean
    skipped?: boolean
    status: MaintenanceStatus
  }>('/api/maintenance/run', { method: 'POST' }),

  dataStatus: () => request<DataStatus>('/api/data/status'),
  dataIntegrity: () => request<{
    report: IntegrityReport | null
    blocking_assets?: IntegrityAsset[]
    /** 具体到「哪一天、哪一类、什么毛病」，横幅据此说清去修什么 */
    blocking_entries?: IntegrityBlockingEntry[]
    blocking_total?: number
    data_revisions?: DailyDataRevisions
  }>('/api/data/integrity'),
  scanDataIntegrity: (lookbackDays: number, assetTypes: IntegrityAsset[]) =>
    request<{ job_id: string }>('/api/data/integrity/scan', {
      method: 'POST', body: JSON.stringify({ lookback_days: lookbackDays, asset_types: assetTypes }),
    }),
  repairDataIntegrity: (reportId: string) =>
    request<{ job_id: string }>('/api/data/integrity/repair', {
      method: 'POST', body: JSON.stringify({ report_id: reportId }),
    }),
  /** 清库已任务化：返回 job_id，轮询 /pipeline/jobs/{id} 拿阶段与进度，可取消。 */
  dataClear: () => request<{ job_id: string }>('/api/data/clear', { method: 'POST' }),
  refreshCache: () => request<{ ok: boolean }>('/api/data/refresh-cache', { method: 'POST' }),
  enrichedSchema: (table: string) => request<EnrichedField[]>(`/api/data/schema/${table}`),

  testEndpoint: (url: string, rounds?: number) =>
    request<{
      ok: boolean
      url: string
      rounds: number
      success: number
      median_ms: number | null
      min_ms?: number | null
      max_ms?: number | null
      /** 兼容旧字段,等于 median_ms */
      latency_ms?: number | null
      error?: string
    }>(
      '/api/settings/test_endpoint', {
        method: 'POST',
        body: JSON.stringify({ url, rounds }),
      },
    ),

  // 端点发现 —— 后端代理拉取 tickflow.org/endpoints.json(前端无法跨域直连)
  listEndpoints: () =>
    request<EndpointManifest>('/api/settings/endpoints'),

  switchEndpoint: (url: string) =>
    request<{ ok: boolean; current_endpoint: string; error?: string }>(
      '/api/settings/switch_endpoint', {
        method: 'POST',
        body: JSON.stringify({ url }),
      },
    ),

  // ===== 扩展数据 =====
  extDataList: () =>
    request<{ items: ExtDataConfig[] }>('/api/ext-data'),

  extDataRows: (id: string, opts?: { date?: string; limit?: number; columns?: string[] }) => {
    const qs = new URLSearchParams()
    if (opts?.date) qs.set('date', opts.date)
    if (opts?.limit) qs.set('limit', String(opts.limit))
    if (opts?.columns?.length) qs.set('columns', opts.columns.join(','))
    const suffix = qs.toString()
    return request<ExtDataRowsResult>(`/api/ext-data/${encodeURIComponent(id)}/rows${suffix ? `?${suffix}` : ''}`)
  },

  dimensionMembers: (id: string, opts: { field: string; value: string; date?: string; limit?: number }) => {
    const qs = new URLSearchParams({ field: opts.field, value: opts.value })
    if (opts.date) qs.set('date', opts.date)
    if (opts.limit) qs.set('limit', String(opts.limit))
    return request<DimensionMembersResult>(`/api/ext-data/${encodeURIComponent(id)}/dimension-members?${qs.toString()}`)
  },

  // ===== 板块切换 (盘中轮动) =====
  sectorRotation: (params: { kind: 'concept' | 'industry'; flow?: string; top?: number; bucket?: number; seriesNames?: string[]; autoRows?: number; excludeSectors?: string[]; sortBy?: 'activity' | 'score' | 'pct' | 'rank_change' | 'momentum' | 'flow' }) => {
    const query = new URLSearchParams({ kind: params.kind })
    if (params.flow) query.set('flow', params.flow)
    if (params.top != null) query.set('top', String(params.top))
    if (params.bucket != null) query.set('bucket', String(params.bucket))
    if (params.seriesNames?.length) query.set('series_names', JSON.stringify(params.seriesNames))
    // autoRows/excludeSectors/sortBy 仅自动模式生效; excludeSectors 传空数组 = 清空名称过滤
    if (params.autoRows != null) query.set('auto_rows', String(params.autoRows))
    if (params.excludeSectors != null) query.set('exclude_sectors', JSON.stringify(params.excludeSectors))
    if (params.sortBy) query.set('sort_by', params.sortBy)
    return request<SectorRotation>(`/api/sector-rotation?${query}`)
  },

  dimensionIntraday: (id: string, opts: { field: string; value: string; date?: string }) => {
    const qs = new URLSearchParams({ field: opts.field, value: opts.value })
    if (opts.date) qs.set('date', opts.date)
    return request<DimensionIntradayResult>(`/api/ext-data/${encodeURIComponent(id)}/dimension-intraday?${qs.toString()}`)
  },

  analysisMenus: () =>
    request<{ items: AnalysisMenu[] }>('/api/analysis-menus'),

  // ===== 页面插件 (运行时扩展页面, 见 docs/page-sdk.md) =====
  extPagesList: () =>
    request<RuntimePagePack[]>('/api/ext-pages'),

  extPagesUpload: (id: string, file: File) => {
    const fd = new FormData()
    fd.append('id', id)
    fd.append('file', file)
    return request<RuntimePagePack>('/api/ext-pages/upload', { method: 'POST', body: fd })
  },

  extPagesPutManifest: (id: string, body: { label: string; path: string; error: string }) =>
    request<RuntimePagePack>(`/api/ext-pages/${encodeURIComponent(id)}/manifest`, {
      method: 'PUT',
      body: JSON.stringify(body),
    }),

  extPagesPutEnabled: (id: string, enabled: boolean) =>
    request<RuntimePagePack>(`/api/ext-pages/${encodeURIComponent(id)}/enabled`, {
      method: 'PUT',
      body: JSON.stringify({ enabled }),
    }),

  extPagesDelete: (id: string) =>
    request<{ ok: boolean }>(`/api/ext-pages/${encodeURIComponent(id)}`, { method: 'DELETE' }),

  // ===== 源码导入: .tsx → 后端 esbuild 编译+契约适配 → 标准页面插件 =====
  // 编译可能耗时数秒 (全依赖自包含打包), 走计算型超时; 仅源码/桌面部署可用 (409)
  extPagesImportSource: (file: File, id?: string) => {
    const fd = new FormData()
    fd.append('file', file)
    if (id) fd.append('id', id)
    return request<RuntimePagePack>('/api/ext-pages/import-source', {
      method: 'POST',
      body: fd,
      timeoutMs: COMPUTE_REQUEST_TIMEOUT_MS,
    })
  },

  extPagesImportFromProject: (namespace: string) =>
    request<RuntimePagePack>('/api/ext-pages/import-source/from-project', {
      method: 'POST',
      body: JSON.stringify({ namespace }),
      timeoutMs: COMPUTE_REQUEST_TIMEOUT_MS,
    }),

  extPagesSourceNamespaces: () =>
    request<string[]>('/api/ext-pages/import-source/namespaces'),

  // ===== 页面管理 — 源码扩展页删除 =====
  // 物理删除 frontend/src/custom/<ns>/; 后端先备份 zip 到 data/backups/pages/ 再删,
  // 返回备份文件名。仅源码部署可用 (Docker/桌面产物部署后端 409)。
  pageAdminDeleteSourceExtension: (namespace: string) =>
    request<{ deleted: string; backup: string }>(`/api/pages-admin/source-extensions/${encodeURIComponent(namespace)}`, { method: 'DELETE' }),

  // 备份下载走浏览器原生下载 (同源 /api, dev 由 Vite 代理), 存到用户下载文件夹
  pageAdminBackupUrl: (filename: string) =>
    `/api/pages-admin/backups/${encodeURIComponent(filename)}`,

  // 配置备份 (切换设备迁移配置; 导出直链下载, 导入先 inspect 预览再 apply)
  // categories: 勾选的类别键 (后端 config_backup._CATEGORY_LABELS 的键);
  // 含 'secrets' 才导出/导入密钥, 不含则该类别跳过。
  configBackupExportUrl: (categoryKeys: readonly string[]) =>
    `/api/config-backup/export?categories=${encodeURIComponent(categoryKeys.join(','))}`,

  configBackupInspect: (file: File) => {
    const fd = new FormData()
    fd.append('file', file)
    return request<ConfigBackupInspect>('/api/config-backup/inspect', {
      method: 'POST',
      body: fd,
    })
  },

  configBackupApply: (file: File, allowOverwrite: boolean, categoryKeys: readonly string[]) => {
    const fd = new FormData()
    fd.append('file', file)
    fd.append('allow_overwrite', allowOverwrite ? 'true' : 'false')
    fd.append('categories', categoryKeys.join(','))
    return request<ConfigBackupApplyResult>('/api/config-backup/apply', {
      method: 'POST',
      body: fd,
      timeoutMs: 120_000,
    })
  },

  // ── 统一定义目录 / 导入冒烟 (P4) ──
  resourcesList: () => request<{ items: TransferResource[] }>('/api/definitions/resources'),
  resourcesExportPreview: (resources: ResourceRef[], signal?: AbortSignal) =>
    request<ResourceTransferPreview>('/api/definitions/resources/export/preview', {
      method: 'POST', body: JSON.stringify({ resources }), signal, quiet: true,
    }),
  resourcesExport: (resources: ResourceRef[], revision?: string) =>
    request<Blob>('/api/definitions/resources/export', {
      method: 'POST', body: JSON.stringify({ resources, revision }), responseType: 'blob', quiet: true,
    }),
  resourcesInspect: (files: File[]) => {
    const body = new FormData()
    files.forEach(file => body.append('files', file))
    return request<ResourceTransferPreview>('/api/definitions/resources/inspect', { method: 'POST', body, quiet: true })
  },
  resourcesApply: (files: File[], selected: string[], overwrite: string[], revision: string) => {
    const body = new FormData()
    files.forEach(file => body.append('files', file))
    body.append('selected', JSON.stringify(selected))
    body.append('overwrite', JSON.stringify(overwrite))
    body.append('revision', revision)
    return request<ResourceTransferResult>('/api/definitions/resources/apply', { method: 'POST', body, quiet: true })
  },

  definitionsList: () =>
    request<{ items: DefinitionsCatalogItem[] }>('/api/definitions'),

  /** 逐条冒烟: 按 id 复检已存定义 (definition 与 id 二选一) */
  definitionsSmoke: (kind: 'signal' | 'factor', id: string) =>
    request<DefinitionSmokeResult & { file?: string }>('/api/definitions/smoke', {
      method: 'POST',
      body: JSON.stringify({ kind, id }),
    }),

  analysisMenu: (id: string) =>
    request<AnalysisMenu>(`/api/analysis-menus/${encodeURIComponent(id)}`),

  analysisMenuSave: (id: string, body: Omit<AnalysisMenu, 'id' | 'created_at' | 'updated_at' | 'builtin'>) =>
    request<AnalysisMenu>(`/api/analysis-menus/${encodeURIComponent(id)}`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  analysisMenuReorder: (ids: string[]) =>
    request<{ items: AnalysisMenu[] }>('/api/analysis-menus/reorder', {
      method: 'POST',
      body: JSON.stringify({ ids }),
    }),

  analysisMenuDelete: (id: string) =>
    request<{ status: string }>(`/api/analysis-menus/${encodeURIComponent(id)}`, { method: 'DELETE' }),

  extDataCreate: (body: { id: string; label: string; mode: 'snapshot' | 'timeseries'; fields: { name: string; dtype: string; label: string }[]; description?: string; symbol_map?: Record<string, string>; code_map?: Record<string, string>; market_level?: boolean }) =>
    request<ExtDataConfig>('/api/ext-data', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  extDataUpdate: (id: string, body: { label?: string; fields?: { name: string; dtype: string; label: string }[]; description?: string; symbol_map?: Record<string, string>; code_map?: Record<string, string>; market_level?: boolean }) =>
    request<ExtDataConfig>(`/api/ext-data/${id}`, {
      method: 'PUT',
      body: JSON.stringify(body),
    }),

  /** 字段取值枚举 (filter 配套): 去重 + 计数, 按出现次数降序 */
  extDataValues: (id: string, field: string, opts?: { date?: string; start_date?: string; end_date?: string; limit?: number }) => {
    const qs = new URLSearchParams({ field })
    if (opts?.date) qs.set('date', opts.date)
    if (opts?.start_date) qs.set('start_date', opts.start_date)
    if (opts?.end_date) qs.set('end_date', opts.end_date)
    if (opts?.limit) qs.set('limit', String(opts.limit))
    return request<{ id: string; field: string; date: string | null; total: number; distinct: number; values: { value: string | number | null; count: number }[] }>(
      `/api/ext-data/${id}/values?${qs.toString()}`,
    )
  },

  extDataDelete: (id: string) =>
    request<{ status: string }>(`/api/ext-data/${id}`, { method: 'DELETE' }),

  extDataUpload: (id: string, file: File, snapshotDate?: string) => {
    const fd = new FormData()
    fd.append('file', file)
    return request<{ status: string; rows: number; date: string }>(
      `/api/ext-data/${id}/upload${snapshotDate ? `?snapshot_date=${snapshotDate}` : ''}`,
      { method: 'POST', body: fd },
    )
  },

  extDataIngest: (id: string, body: { date?: string; rows: Record<string, unknown>[] }) =>
    request<{ status: string; rows: number; date: string }>(
      `/api/ext-data/${id}/ingest`,
      { method: 'POST', body: JSON.stringify(body) },
    ),

  extDataSchemaAll: () =>
    request<{ items: { id: string; label: string; mode: string; time_field?: string | null; granularity?: 'intraday' | 'daily' | null; columns: { name: string; type: string; label: string }[] }[] }>('/api/ext-data/schema-all'),

  /** 日内多盘序列 (列表迷你图列): 每标的一天的 [HH:MM:SS, value] 点列 */
  extDataSeries: (configId: string, field: string, date?: string | null, symbols?: string[], days?: number) =>
    request<{ config_id: string; field: string; date: string | null; granularity?: 'intraday' | 'daily'; days?: number; items: Record<string, [string, number][]> }>(
      `/api/ext-data/${configId}/series?field=${encodeURIComponent(field)}`
        + (date ? `&date=${date}` : '')
        + (symbols?.length ? `&symbols=${encodeURIComponent(symbols.join(','))}` : '')
        + (days ? `&days=${days}` : ''),
    ),

  extDataPullConfig: (id: string, body: {
    url: string; method?: string; headers?: Record<string, string>; body?: string;
    response_path?: string; field_map?: Record<string, string>;
    schedule_minutes?: number; enabled?: boolean;
    schedule_time?: string | null;
    schedule_period?: 'daily' | 'weekly' | 'monthly' | null;
    schedule_day?: number | null;
    schedule_trading_only?: boolean;
    time_window_start?: string | null; time_window_end?: string | null;
    date_param?: string | null;
    time_field?: string | null;
    since_param?: string | null;
    granularity?: 'auto' | 'intraday' | 'daily';
    auth?: ExtPullAuth;
    timeout_seconds?: number;
    page_param?: string | null;
    page_size_param?: string | null;
    page_size?: number;
    page_start?: number;
    max_pages?: number;
  }) =>
    request<{ status: string; pull: PullConfig }>(
      `/api/ext-data/${id}/pull`,
      { method: 'PUT', body: JSON.stringify(body) },
    ),

  /** 查询拉取接口 API Key 状态 (脱敏, 不返回明文) */
  extDataApiKey: (id: string) =>
    request<{ key_set: boolean; masked_key: string }>(
      `/api/ext-data/${encodeURIComponent(id)}/api-key`,
    ),

  /** 设置 (或空串清除) 拉取接口的 API Key */
  extDataApiKeySet: (id: string, key: string) =>
    request<{ status: string; key_set: boolean; masked_key: string }>(
      `/api/ext-data/${encodeURIComponent(id)}/api-key`,
      { method: 'PUT', body: JSON.stringify({ key }) },
    ),

  extDataPullTest: (id: string, timeoutSeconds?: number) =>
    request<{ status: string; total_rows: number; preview: Record<string, unknown>[]; has_symbol: boolean }>(
      `/api/ext-data/${id}/pull/test`,
      { method: 'POST', timeoutMs: extPullTimeoutMs(timeoutSeconds) },
    ),

  extDataPullRun: (id: string, timeoutSeconds?: number) =>
    request<{ status: string; rows: number; date: string }>(
      `/api/ext-data/${id}/pull/run`,
      { method: 'POST', timeoutMs: extPullTimeoutMs(timeoutSeconds) },
    ),

  /** 历史回补: 按本地交易日逐日拉取写入 timeseries 分区 (需 pull.date_param)。
   *  timeoutMs 由调用方按 天数×单日超时 估算传入 (服务端逐日串行, 总耗时随天数线性)。 */
  extDataBackfill: (id: string, start: string, end: string, timeoutMs?: number) =>
    request<ExtDataBackfillResult>(
      `/api/ext-data/${encodeURIComponent(id)}/backfill?start=${start}&end=${end}`,
      { method: 'POST', timeoutMs: timeoutMs ?? 600_000 },
    ),

  extDataDetectFields: (file: File) => {
    const fd = new FormData()
    fd.append('file', file)
    return request<{ fields: { name: string; dtype: string; label: string }[]; rows: number; symbol_candidates: string[]; code_candidates: string[] }>(
      '/api/ext-data/detect-fields',
      { method: 'POST', body: fd },
    )
  },

  extDataDetectUrl: (body: ExtDataDetectUrlRequest) =>
    request<ExtDataDetectUrlResult>('/api/ext-data/detect-url', {
      method: 'POST',
      body: JSON.stringify(body),
      timeoutMs: extPullTimeoutMs(body.timeout_seconds),
    }),

  extDataFixSymbol: (id: string) =>
    request<{ status: string; fixed_files: number }>(
      `/api/ext-data/${id}/fix-symbol`,
      { method: 'POST' },
    ),

  // ===== Financials =====
  financialStatus: () =>
    request<FinancialStatus>('/api/financials/status'),

  financialMetrics: (symbol?: string) =>
    request<{ data: FinancialMetricRecord[] }>(
      `/api/financials/metrics${symbol ? `?symbol=${encodeURIComponent(symbol)}` : ''}`,
    ),

  financialIncome: (symbol?: string) =>
    request<{ data: FinancialIncomeRecord[] }>(
      `/api/financials/income${symbol ? `?symbol=${encodeURIComponent(symbol)}` : ''}`,
    ),

  financialBalanceSheet: (symbol?: string) =>
    request<{ data: FinancialBalanceSheetRecord[] }>(
      `/api/financials/balance-sheet${symbol ? `?symbol=${encodeURIComponent(symbol)}` : ''}`,
    ),

  financialCashFlow: (symbol?: string) =>
    request<{ data: FinancialCashFlowRecord[] }>(
      `/api/financials/cash-flow${symbol ? `?symbol=${encodeURIComponent(symbol)}` : ''}`,
    ),

  financialShares: (symbol?: string) =>
    request<{ data: FinancialSharesRecord[] }>(
      `/api/financials/shares${symbol ? `?symbol=${encodeURIComponent(symbol)}` : ''}`,
    ),

  /** 触发财务数据同步(后台异步执行,接口立即返回 started 状态) */
  financialSync: (table: string) =>
    request<{ status: string; synced: { started: boolean; reason?: string } }>(
      `/api/financials/sync/${table}`, { method: 'POST' },
    ),

  /** AI 分析报告 CRUD */
  financialReportsList: () =>
    request<{ reports: AiFinancialReport[] }>('/api/financials/reports'),

  financialReportSave: (r: {
    symbol: string; name?: string; focus?: string; content: string
    periods?: number; summary?: string
  }) =>
    request<{ ok: boolean; report: AiFinancialReport }>('/api/financials/reports', {
      method: 'POST', body: JSON.stringify(r),
    }),

  financialReportDelete: (reportId: string) =>
    request<{ ok: boolean }>(`/api/financials/reports/${encodeURIComponent(reportId)}`, { method: 'DELETE' }),

  /**
   * AI 财务分析 — 流式调用。
   *
   * 返回一个可逐行读取的 async generator,每行是 JSON:
   *   {type:"meta",symbol,summary,periods}
   *   {type:"delta",content:"..."}    ← 文本片段,逐个累加
   *   {type:"error",message:"..."}
   *   {type:"done"}
   *
   * 用 ReadableStream 解析(而非 SSE EventSource),支持 POST body 且更简单。
   */
  async *financialAnalyzeStream(symbol: string, focus?: string): AsyncGenerator<{
    type: 'meta' | 'delta' | 'error' | 'done' | 'ping'
    symbol?: string
    summary?: string
    periods?: number
    content?: string
    message?: string
  }> {
    const res = await fetch('/api/financials/analyze', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ symbol, focus: focus ?? '' }),
    })
    if (!res.ok) {
      let detail = ''
      try { const j = JSON.parse(await res.text()); detail = j.detail ?? j.message ?? '' } catch { /* ignore */ }
      const msg = detail || `${res.status} ${res.statusText}`
      toast(msg, 'error')
      throw new Error(msg)
    }
    if (!res.body) throw new Error('响应无 body')

    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    let buf = ''
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buf += decoder.decode(value, { stream: true })
      // 按行分割(保留最后不完整的行在 buf)
      const lines = buf.split('\n')
      buf = lines.pop() ?? ''
      for (const line of lines) {
        const s = line.trim()
        if (!s) continue
        try {
          yield JSON.parse(s)
        } catch {
          // 忽略无法解析的行
        }
      }
    }
    // 处理残余
    if (buf.trim()) {
      try { yield JSON.parse(buf.trim()) } catch { /* ignore */ }
    }
  },

  // ===== 个股分析 =====
  stockAnalysisLevels: (symbol: string, days = 120) =>
    request<StockLevels>(`/api/stock-analysis/levels?symbol=${encodeURIComponent(symbol)}&days=${days}`),

  /** 简称轨迹（龙虎榜快照里的历史简称观测）。没有证据时返回空 bands。 */
  stockAnalysisNameHistory: (symbol: string) =>
    request<StockNameHistory>(`/api/stock-analysis/name-history?symbol=${encodeURIComponent(symbol)}`),

  /**
   * 退市红线诊断：面值 / 市值按不复权原始价逐日数连续天数，财务类只认年报。
   * 算不出来的项返回 status="unknown"，不拿前复权价或季报冒充。
   */
  stockAnalysisRiskGuard: (symbol: string) =>
    request<StockRiskGuard>(`/api/stock-analysis/risk-guard?symbol=${encodeURIComponent(symbol)}`),

  /** 股东结构：户数趋势（含全市场同期分位）、十大流通股东、解禁日程、抛压象限。 */
  stockAnalysisShareholder: (symbol: string) =>
    request<ShareholderProfile>(`/api/stock-analysis/shareholder?symbol=${encodeURIComponent(symbol)}`),

  /** 买点体检：当前风险档位 + 该档历史兑现 + 判定记录/结算状态。 */
  stockAnalysisEntryPoint: (symbol: string) =>
    request<EntryPoint>(`/api/stock-analysis/entry-point?symbol=${encodeURIComponent(symbol)}`),

  /**
   * 长区间日K：本地优先，本地没有的头部用上游**前复权**补齐（只读，不落盘）。
   * 返回 segments 标明哪一段来自哪里 —— 图上必须能看出"这一段是临时取来的"。
   */
  stockAnalysisHistory: (symbol: string, start: string, end: string) =>
    request<ChartSeries>(
      `/api/stock-analysis/history?symbol=${encodeURIComponent(symbol)}`
      + `&start_date=${start}&end_date=${end}`,
    ),

  stockAnalysisReportsList: () =>
    request<{ reports: AiStockReport[] }>('/api/stock-analysis/reports'),

  stockAnalysisReportSave: (r: {
    symbol: string; name?: string; focus?: string; content: string
    summary?: string; close?: number | null
    levels?: Record<LevelType, PriceLevel[]>
  }) =>
    request<{ ok: boolean; report: AiStockReport }>('/api/stock-analysis/reports', {
      method: 'POST', body: JSON.stringify(r),
    }),

  stockAnalysisReportDelete: (reportId: string) =>
    request<{ ok: boolean }>(`/api/stock-analysis/reports/${encodeURIComponent(reportId)}`, { method: 'DELETE' }),

  /**
   * AI 个股四维分析 — 流式调用(NDJSON,与财务分析同协议)。
   * meta 里额外带 levels(关键价位)供图表回放。
   */
  async *stockAnalyzeStream(symbol: string, focus?: string): AsyncGenerator<{
    type: 'meta' | 'delta' | 'error' | 'done' | 'ping'
    symbol?: string
    summary?: string
    levels?: Record<LevelType, PriceLevel[]>
    close?: number | null
    content?: string
    message?: string
  }> {
    const res = await fetch('/api/stock-analysis/analyze', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ symbol, focus: focus ?? '' }),
    })
    if (!res.ok) {
      let detail = ''
      try { const j = JSON.parse(await res.text()); detail = j.detail ?? j.message ?? '' } catch { /* ignore */ }
      const msg = detail || `${res.status} ${res.statusText}`
      toast(msg, 'error')
      throw new Error(msg)
    }
    if (!res.body) throw new Error('响应无 body')

    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    let buf = ''
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buf += decoder.decode(value, { stream: true })
      const lines = buf.split('\n')
      buf = lines.pop() ?? ''
      for (const line of lines) {
        const s = line.trim()
        if (!s) continue
        try { yield JSON.parse(s) } catch { /* ignore */ }
      }
    }
    if (buf.trim()) {
      try { yield JSON.parse(buf.trim()) } catch { /* ignore */ }
    }
  },

  // ===== 大盘复盘 =====
  reviewReportsList: () =>
    request<{ reports: AiReviewReport[] }>('/api/market-recap/reports'),

  /** 龙虎榜三榜 (fuyao 专有; 历史日按服务端缓存, 当日未发布自动回退上一期) */
  dragonTiger: (date?: string) =>
    request<DragonTigerPayload>(
      `/api/market-recap/dragon-tiger${date ? `?date=${encodeURIComponent(date)}` : ''}`,
    ),

  /** 盘前风向标 (fuyao 专有; 同花顺竞价筛选名单, 含当日/次日真实收益) */
  auctionBenchmark: (date?: string) =>
    request<AuctionBenchmarkPayload>(
      `/api/market-recap/auction-benchmark${date ? `?date=${encodeURIComponent(date)}` : ''}`,
    ),

  // 短线雷达：全市场博弈角色主场分类 + 资金位次标签（旧口径，研究脚本与历史书签仍在用）
  shortlineRadar: (asOf?: string) =>
    request<ShortlineRadarData>(`/api/shortline-radar${asOf ? `?as_of=${encodeURIComponent(asOf)}` : ''}`),

  // 短线雷达：当日题材战场 + 战场内角色 + 游资席位（页面唯一数据源）
  shortlineField: (asOf?: string) =>
    request<ShortlineFieldData>(`/api/shortline-radar/battlefield${asOf ? `?as_of=${encodeURIComponent(asOf)}` : ''}`),

  // 主线龙头图谱：热点行业 → 产业链节点 → 核心龙头 + 逻辑链（页面唯一数据源）
  leaderChain: (asOf?: string) =>
    request<LeaderChainData>(`/api/leader-chain${asOf ? `?as_of=${encodeURIComponent(asOf)}` : ''}`),

  // 低位潜伏：个股五态机低位分段 + 历史基线（页面唯一数据源）
  lowPosition: () => request<LowPositionData>('/api/low-position'),
  // 行业核心 · 价格纪律（只读盘后快照；研究口径）
  industryCore: () => request<IndustryCoreData>('/api/industry-core'),

  // 套路裁决：三个当前流行套路的每日滚动读数（页面唯一数据源）
  playbook: (asOf?: string) =>
    request<PlaybookData>(`/api/playbook${asOf ? `?as_of=${encodeURIComponent(asOf)}` : ''}`),

  // 北交所 30cm：三档涨停对照 + 长尾分布（页面唯一数据源）
  bj30: (asOf?: string) =>
    request<Bj30Data>(`/api/bj30${asOf ? `?as_of=${encodeURIComponent(asOf)}` : ''}`),

  reviewReportSave: (r: {
    as_of: string; focus?: string; content: string
    summary?: string; emotion_score?: number | null; emotion_label?: string
    push?: boolean
  }) =>
    request<{ ok: boolean; report: AiReviewReport }>('/api/market-recap/reports', {
      method: 'POST', body: JSON.stringify(r),
    }),

  reviewReportDelete: (reportId: string) =>
    request<{ ok: boolean }>(`/api/market-recap/reports/${encodeURIComponent(reportId)}`, { method: 'DELETE' }),

  /**
   * AI 大盘复盘 — 流式调用(NDJSON,与个股/财务分析同协议)。
   * meta 里带 as_of / emotion_score / emotion_label / summary,供前端先渲染信号灯。
   */
  async *reviewStream(asOf?: string, focus?: string): AsyncGenerator<{
    type: 'meta' | 'delta' | 'error' | 'done' | 'ping'
    as_of?: string
    emotion_score?: number
    emotion_label?: string
    summary?: string
    content?: string
    message?: string
  }> {
    const res = await fetch('/api/market-recap/analyze', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ as_of: asOf ?? null, focus: focus ?? '' }),
    })
    if (!res.ok) {
      let detail = ''
      try { const j = JSON.parse(await res.text()); detail = j.detail ?? j.message ?? '' } catch { /* ignore */ }
      const msg = detail || `${res.status} ${res.statusText}`
      toast(msg, 'error')
      throw new Error(msg)
    }
    if (!res.body) throw new Error('响应无 body')

    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    let buf = ''
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buf += decoder.decode(value, { stream: true })
      const lines = buf.split('\n')
      buf = lines.pop() ?? ''
      for (const line of lines) {
        const s = line.trim()
        if (!s) continue
        try { yield JSON.parse(s) } catch { /* ignore */ }
      }
    }
    if (buf.trim()) {
      try { yield JSON.parse(buf.trim()) } catch { /* ignore */ }
    }
  },

  /** AI 概念轮动分析 — 流式 NDJSON。 */
  async *rotationAnalyzeStream(days: number, focus?: string, kind?: 'concept' | 'industry', level?: number): AsyncGenerator<{
    type: 'meta' | 'delta' | 'error' | 'done' | 'ping'
    days?: number
    summary?: string
    content?: string
    message?: string
  }> {
    const res = await fetch('/api/rps/rotation-analyze', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ days, focus: focus ?? '', kind: kind ?? 'concept', level: level ?? null }),
    })
    if (!res.ok) {
      let detail = ''
      try { const j = JSON.parse(await res.text()); detail = j.detail ?? j.message ?? '' } catch { /* ignore */ }
      const msg = detail || `${res.status} ${res.statusText}`
      toast(msg, 'error')
      throw new Error(msg)
    }
    if (!res.body) throw new Error('响应无 body')

    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    let buf = ''
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buf += decoder.decode(value, { stream: true })
      const lines = buf.split('\n')
      buf = lines.pop() ?? ''
      for (const line of lines) {
        const s = line.trim()
        if (!s) continue
        try { yield JSON.parse(s) } catch { /* ignore */ }
      }
    }
    if (buf.trim()) {
      try { yield JSON.parse(buf.trim()) } catch { /* ignore */ }
    }
  },

  // ===== Strategy Engine =====
  strategyList: (assetType?: 'stock' | 'etf', timeframe: '1d' | '1m' | 'all' = '1d', includeResearch = false) => {
    const params = new URLSearchParams()
    if (assetType) params.set('asset_type', assetType)
    if (timeframe && timeframe !== 'all') params.set('timeframe', timeframe)
    if (includeResearch) params.set('include_research', 'true')
    const qs = params.toString()
    return request<{ strategies: StrategyDetail[]; load_errors?: StrategyLoadError[] }>(
      `/api/strategies${qs ? `?${qs}` : ''}`,
    )
  },

  strategyGet: (id: string) =>
    request<StrategyDetail>(`/api/strategies/${id}`),

  /** 发布 research_only 的 AI 草稿策略(翻转为公开) */
  strategyPublish: (strategyId: string) =>
    request<{ ok: boolean; strategy_id: string }>(`/api/strategies/${encodeURIComponent(strategyId)}/publish`, { method: 'POST' }),

  /** 策略池(后端持久化): 读取当前池 */
  strategyPoolGet: () =>
    request<{ ids: string[]; updated_at: string | null; revision: number }>('/api/strategy-pool'),

  /** 策略池(后端持久化): 整体覆盖池 */
  strategyPoolPut: (ids: string[], reason?: string) =>
    request<{ ids: string[]; updated_at: string | null; revision: number }>('/api/strategy-pool', {
      method: 'PUT',
      body: JSON.stringify({ ids, reason: reason ?? '' }),
    }),

  /** 策略池历史(可回查) */
  strategyPoolHistory: (limit = 50) =>
    request<{ items: any[] }>(`/api/strategy-pool/history?limit=${limit}`),

  /** 策略自动捕获: 提交社区文本, 后台执行全链 */
  strategyCaptureSubmit: (text: string) =>
    request<{ status: string; uuid: string }>('/api/strategy-capture', {
      method: 'POST',
      body: JSON.stringify({ text }),
    }),

  /** 策略自动捕获: 列出历史采集 */
  strategyCaptureList: (limit = 50) =>
    request<{ items: any[] }>(`/api/strategy-capture?limit=${limit}`),

  /** 策略自动捕获: 查询单个采集详情 */
  strategyCaptureGet: (uuid: string) =>
    request<any>(`/api/strategy-capture/${encodeURIComponent(uuid)}`),

  strategyRun: (strategyId: string, params?: Record<string, any>, asOf?: string, pool?: string[]) =>
    request<ScreenerResult>('/api/strategies/run', {
      method: 'POST',
      body: JSON.stringify({ strategy_id: strategyId, params, as_of: asOf ?? null, pool }),
    }),

  strategyRunAll: (asOf?: string) =>
    request<{ as_of: string | null; results: Record<string, { total: number; as_of: string }> }>(
      '/api/strategies/run-all',
      { method: 'POST', body: JSON.stringify({ as_of: asOf ?? null }) },
    ),

  /** 稳健优化折预览: 运行前查看 K 段验证窗切分与告警 (不回测)。 */
  robustOptimizePreview: (start: string, end: string, kSegments: number) =>
    request<{ k_segments: number; windows: { start: string; end: string; days: number }[]; warnings: string[] }>(
      `/api/backtest/optimize-robust/preview?${new URLSearchParams({ start, end, k_segments: String(kSegments) })}`,
    ),

  /** 滚动样本外检验折预览: 运行前查看折数/窗口切分与告警 (不回测)。 */
  walkforwardPreview: (start: string, end: string, trainDays: number, testDays: number, stepDays: number) =>
    request<{ n_folds: number; folds: { index: number; train_start: string; train_end: string; test_start: string; test_end: string }[]; warnings: string[] }>(
      `/api/backtest/walkforward/preview?${new URLSearchParams({
        start, end,
        train_days: String(trainDays), test_days: String(testDays), step_days: String(stepDays),
      })}`,
    ),

  // ── 策略守护 (发布后持续复验) ──────────────────────────────
  guardianOverview: () =>
    request<GuardianOverview>('/api/backtest/guardian/overview'),

  guardianAdopt: (strategyId: string, objective: string) =>
    request<{ ok: boolean; strategy_id: string; run_id: string }>(
      `/api/backtest/guardian/${encodeURIComponent(strategyId)}/adopt`,
      { method: 'POST', body: JSON.stringify({ objective }) },
    ),

  guardianDrop: (strategyId: string) =>
    request<{ ok: boolean; strategy_id: string }>(
      `/api/backtest/guardian/${encodeURIComponent(strategyId)}/drop`,
      { method: 'POST' },
    ),

  guardianRerun: (strategyId: string) =>
    request<{ ok: boolean; strategy_id: string; run_id: string }>(
      `/api/backtest/guardian/${encodeURIComponent(strategyId)}/rerun`,
      { method: 'POST' },
    ),

  guardianRunAll: () =>
    request<{ ok: boolean; run_id: string }>('/api/backtest/guardian/run', { method: 'POST' }),

  guardianRuns: (limit = 20) =>
    request<{ items: GuardianRun[] }>(`/api/backtest/guardian/runs?limit=${limit}`),

  guardianConfig: () => request<GuardianConfig>('/api/backtest/guardian/config'),

  guardianPatchConfig: (
    patch: Partial<Pick<GuardianConfig, 'guardian_schedule_enabled' | 'guardian_watch_pct' | 'guardian_retire_pct' | 'guardian_k_max' | 'lab_mined_slot_limit'>>,
  ) =>
    request<GuardianConfig>('/api/backtest/guardian/config', {
      method: 'PATCH',
      body: JSON.stringify(patch),
    }),

  guardianScanCombinations: () =>
    request<{ ok: boolean; run_id: string }>('/api/backtest/guardian/combinations/scan', { method: 'POST' }),

  guardianCreateCombination: (a: string, b: string) =>
    request<{ ok: boolean; strategy_id: string; created: boolean }>('/api/backtest/guardian/combinations/create', {
      method: 'POST',
      body: JSON.stringify({ a, b }),
    }),

  labReport: () => request<LabReport>('/api/backtest/lab/report'),

  labAlphaStatus: () =>
    request<LabAlphaStatus>('/api/backtest/lab/alpha-search/status'),

  /** 手工触发一次主动搜索：立即返回，搜索在后台跑（360 公式本地 4 分钟、容器内更慢）。
   *  `status=already_running` 表示没起新任务 —— 同一时间只允许一个。 */
  labAlphaRun: (asOf?: string) =>
    request<{ status: string; claim: string; as_of?: string; started_at?: string }>(
      '/api/backtest/lab/alpha-search/run',
      { method: 'POST', body: JSON.stringify(asOf ? { as_of: asOf } : {}) },
    ),

  labAlphaConfig: (cfg: LabAlphaConfig) =>
    request<LabAlphaConfig>('/api/backtest/lab/alpha-search/config', {
      method: 'PUT',
      body: JSON.stringify(cfg),
    }),

  strategySaveConfig: (strategyId: string, overrides: Record<string, any>) =>
    request<{ ok: boolean }>('/api/strategies/config', {
      method: 'POST',
      body: JSON.stringify({ strategy_id: strategyId, overrides }),
    }),

  strategyPatchConfig: (strategyId: string, overrides: Record<string, any>) =>
    request<{ ok: boolean }>('/api/strategies/config', {
      method: 'PATCH',
      body: JSON.stringify({ strategy_id: strategyId, overrides }),
    }),

  strategyResetConfig: (strategyId: string) =>
    request<{ ok: boolean }>(`/api/strategies/config/${strategyId}`, { method: 'DELETE' }),

  /** 删除自定义策略（内置策略不可删除） */
  strategyDelete: (strategyId: string) =>
    request<{ ok: boolean }>(`/api/strategies/${strategyId}`, { method: 'DELETE' }),

  strategyReload: () =>
    request<{ ok: boolean; count: number }>('/api/strategies/reload', { method: 'POST' }),

  // ===== Custom Signals (自定义信号) =====
  customSignalsList: () =>
    request<{ signals: CustomSignal[] }>('/api/custom-signals'),

  customSignalsOptions: () =>
    request<CustomSignalOptions>('/api/custom-signals/options'),

  customSignalSave: (signal: CustomSignal) =>
    request<{ ok: boolean; signal: CustomSignal }>('/api/custom-signals', {
      method: 'POST',
      body: JSON.stringify(signal),
    }),

  customSignalDelete: (id: string) =>
    request<{ ok: boolean }>(`/api/custom-signals/${encodeURIComponent(id)}`, { method: 'DELETE' }),

  customSignalsAiGenerate: (description: string) =>
    request<CustomSignalAIGenerateResult>('/api/custom-signals/ai/generate', {
      method: 'POST',
      body: JSON.stringify({ description }),
    }),

  // ===== Abnormal Moves (异动监控: 竞价/盘中/偏移) =====
  abnormalOverview: (minCloseness = 0.5, limit = 200) =>
    request<AbnormalOverview>(
      `/api/abnormal/overview?min_closeness=${minCloseness}&limit=${limit}`,
    ),

  /** 盘中异动: enriched 当日信号命中行 (涨停/炸板/翘板/跌停/新高/新低/放量) */
  abnormalIntraday: (limit = 500) =>
    request<AbnormalIntradayPayload>(`/api/abnormal/intraday?limit=${limit}`),

  // ===== Monitor Rules (监控规则) =====
  monitorRulesList: () =>
    request<{ rules: MonitorRule[] }>('/api/monitor-rules'),

  monitorRuleOptions: () =>
    request<MonitorRuleOptions>('/api/monitor-rules/options'),

  monitorRuleSave: (rule: MonitorRule) => {
    // 读取时派生的展示字段不参与持久化; 后端 Pydantic 会忽略未知键,
    // 这里显式剥离, 避免编辑回写把旧派生状态带进请求。
    const {
      runtime_warning: _runtimeWarning,
      runnable: _runnable,
      unsupported_reason: _unsupportedReason,
      ...persisted
    } = rule
    return request<{ ok: boolean; rule: MonitorRule }>('/api/monitor-rules', {
      method: 'POST',
      body: JSON.stringify(persisted),
    })
  },

  monitorRuleDelete: (id: string) =>
    request<{ ok: boolean }>(`/api/monitor-rules/${encodeURIComponent(id)}`, { method: 'DELETE' }),

  // ===== Lots (批次登记, 页面名"持仓提醒"; 保存/删除自动同步监控规则) =====
  lotsList: () =>
    request<{ lots: Lot[] }>('/api/lots'),

  lotSave: (lot: Lot) =>
    request<{ ok: boolean; lot: Lot }>('/api/lots', {
      method: 'POST',
      body: JSON.stringify(lot),
    }),

  lotDelete: (id: string) =>
    request<{ ok: boolean }>(`/api/lots/${encodeURIComponent(id)}`, { method: 'DELETE' }),

  /** 持仓排雷：批量查席位锁仓状态。symbols 为空时后端返回空 items。 */
  lotsSeatRisk: (symbols: string[]) =>
    request<SeatRiskResponse>(
      `/api/lots/seat-risk?symbols=${encodeURIComponent(symbols.join(','))}`,
    ),

  // ===== Paper (虚拟账户/模拟盘: 虚拟资金 + 真实行情价格模拟撮合, 多账户) =====
  paperAccounts: () =>
    request<{ accounts: PaperAccountSummary[] }>('/api/paper/accounts'),

  paperOverview: (account?: string) =>
    request<PaperOverview>(accUrl('/api/paper/overview', account)),

  paperCreateAccount: (body: { initial_cash: number; account_id?: string; name?: string; commission_pct?: number; stamp_tax_pct?: number; slippage_bps?: number; queue_limit_orders?: boolean }) =>
    request<{ account: PaperAccount }>('/api/paper/account', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  paperSettings: (body: { queue_limit_orders?: boolean; commission_pct?: number; stamp_tax_pct?: number; slippage_bps?: number }, account?: string) =>
    request<{ account: PaperAccount }>(accUrl('/api/paper/settings', account), {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  paperOrderCreate: (body: { symbol: string; side: 'buy' | 'sell'; qty?: number; amount?: number; order_type: 'market' | 'next_open' | 'close'; ref_price?: number }, account?: string) =>
    request<{ order: PaperOrder }>(accUrl('/api/paper/orders', account), {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  paperOrders: (status?: string, account?: string) => {
    const p = new URLSearchParams()
    if (status) p.set('status', status)
    if (account) p.set('account', account)
    const q = p.toString()
    return request<{ orders: PaperOrder[] }>(`/api/paper/orders${q ? `?${q}` : ''}`)
  },

  paperOrderCancel: (id: string, account?: string) =>
    request<{ order: PaperOrder }>(accUrl(`/api/paper/orders/${encodeURIComponent(id)}`, account), { method: 'DELETE' }),

  paperTrades: (account?: string) =>
    request<{ fills: PaperFill[] }>(accUrl('/api/paper/trades', account)),

  paperNav: (account?: string) =>
    request<{ nav: Array<{ date: string; cash: number; mv: number; nav: number }> }>(accUrl('/api/paper/nav', account)),

  paperStats: (account?: string) =>
    request<{ rounds: number; win_rate: number; profit_loss_ratio: number | null; avg_holding_days: number; realized_pnl: number; max_drawdown: number | null }>(accUrl('/api/paper/stats', account)),

  paperRounds: (account?: string) =>
    request<{ rounds: PaperRound[] }>(accUrl('/api/paper/rounds', account)),

  paperCompare: () =>
    request<{ accounts: PaperCompareRow[] }>('/api/paper/compare'),

  paperFreeze: (frozen: boolean, account?: string) =>
    request<{ account: PaperAccount }>(accUrl('/api/paper/freeze?frozen=' + frozen, account), { method: 'POST' }),

  /** 删除账户及其全部数据 (不可恢复); 有持仓/待成交订单时后端拒绝, force=true 强删 */
  paperDeleteAccount: (force: boolean, account?: string) =>
    request<{ ok: boolean; deleted: string; holdings?: number; pending_orders?: number }>(accUrl(`/api/paper/account?force=${force}`, account), { method: 'DELETE' }),

  paperAutoRules: (account?: string) =>
    request<{ rules: PaperAutoRule[] }>(accUrl('/api/paper/auto_rules', account)),

  paperAutoRuleCreate: (body: Omit<PaperAutoRule, 'id' | 'created_at'>, account?: string) =>
    request<{ rule: PaperAutoRule }>(accUrl('/api/paper/auto_rules', account), {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  paperAutoRuleSetEnabled: (id: string, enabled: boolean, account?: string) =>
    request<{ rule: PaperAutoRule }>(accUrl(`/api/paper/auto_rules/${encodeURIComponent(id)}/enabled?enabled=${enabled}`, account), { method: 'POST' }),

  paperAutoRuleDelete: (id: string, account?: string) =>
    request<{ ok: boolean }>(accUrl(`/api/paper/auto_rules/${encodeURIComponent(id)}`, account), { method: 'DELETE' }),

  /** 对比批量创建: 同本金/同费率一次开 N 个账户, 各绑一条自动跟单规则 */
  paperArenaCreate: (body: { initial_cash: number; sources: PaperArenaSource[]; name_prefix?: string; commission_pct?: number; stamp_tax_pct?: number; slippage_bps?: number }) =>
    request<{ created: Array<{ account: string; name: string; rule_id: string }> }>('/api/paper/arena/batch_create', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  /** 模拟触发 ladder 封单监控 (Dev 调试, 不落盘不推送) */
  monitorRuleTestLadder: () =>
    request<{
      ok: boolean
      as_of: string
      sealed_count: number
      triggered: Array<{
        rule_id: string; rule_name: string; symbol: string; name?: string
        type: string; message: string; severity: string
        sealed_value: number; sealed_metric: string
        current_sealed_vol?: number; current_sealed_amount?: number
      }>
      not_triggered: Array<{
        rule_id: string; rule_name: string; symbol: string
        metric: string; threshold: number; current_value: number | null
        current_sealed_vol?: number; current_sealed_amount?: number | null
        reason: string
      }>
    }>('/api/monitor-rules/test-ladder', { method: 'POST' }),

  /** 真实触发 ladder 预警 (落盘+飞书+SSE), Dev 调试用 */
  monitorRuleTriggerLadder: () =>
    request<{
      ok: boolean
      triggered: number
      events: Array<{ symbol: string; name: string; message: string }>
    }>('/api/monitor-rules/trigger-ladder', { method: 'POST' }),

  /** 生成演示监控规则 (Dev 页用) */
  monitorRuleSeed: () =>
    request<{ ok: boolean; generated: number }>('/api/monitor-rules/seed', { method: 'POST' }),

  // ===== Alerts (触发记录) =====
  alertsList: (params?: { days?: number; limit?: number; source?: string; type?: string; extColumns?: string }) => {
    const qs = new URLSearchParams()
    if (params?.days) qs.set('days', String(params.days))
    if (params?.limit) qs.set('limit', String(params.limit))
    if (params?.source) qs.set('source', params.source)
    if (params?.type) qs.set('type', params.type)
    if (params?.extColumns) qs.set('ext_columns', params.extColumns)
    const s = qs.toString()
    return request<{ alerts: AlertEvent[]; total: number }>(`/api/alerts${s ? `?${s}` : ''}`)
  },

  alertsClear: () =>
    request<{ ok: boolean; cleared: number }>('/api/alerts', { method: 'DELETE' }),

  alertDelete: (ts: number) =>
    request<{ ok: boolean }>(`/api/alerts/${ts}`, { method: 'DELETE' }),

  /** 生成演示触发记录 (Dev 页用) */
  alertSeed: (count = 12, recent = true) =>
    request<{ ok: boolean; generated: number }>(`/api/alerts/seed?count=${count}&recent=${recent}`, { method: 'POST' }),

  /** 检查 AI 配置状态 */
  strategyAiStatus: () =>
    request<{ configured: boolean; has_key: boolean; has_model: boolean; provider?: string }>('/api/strategies/ai/status'),

  /** 测试 AI 连通性 */
  strategyAiTest: () =>
    request<{ ok: boolean; error?: string; model?: string; response?: string; usage?: { prompt: number; completion: number } }>(
      '/api/strategies/ai/test',
      { method: 'POST' },
    ),

  /** 获取策略源文件内容 */
  strategyGetSource: (id: string) =>
    request<{ code: string; source: string }>(`/api/strategies/${id}/source`),

  strategyBuild: (step: number, payload: Record<string, any>) =>
    request<StrategyBuildResult>(
      '/api/strategies/build',
      { method: 'POST', body: JSON.stringify({ step, ...payload }) },
    ),

  async *strategyBuildStream(step: number, payload: Record<string, any>): AsyncGenerator<StrategyBuildStreamEvent> {
    const res = await fetch('/api/strategies/build/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ step, ...payload }),
    })
    if (!res.ok) {
      let detail = ''
      try { const j = JSON.parse(await res.text()); detail = j.detail ?? j.message ?? '' } catch { /* ignore */ }
      const msg = detail || `${res.status} ${res.statusText}`
      toast(msg, 'error')
      throw new Error(msg)
    }
    if (!res.body) throw new Error('响应无 body')

    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    let buf = ''
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buf += decoder.decode(value, { stream: true })
      const lines = buf.split('\n')
      buf = lines.pop() ?? ''
      for (const line of lines) {
        const s = line.trim()
        if (!s) continue
        try { yield JSON.parse(s) } catch { /* ignore */ }
      }
    }
    if (buf.trim()) {
      try { yield JSON.parse(buf.trim()) } catch { /* ignore */ }
    }
  },

  strategyValidateCode: (payload: { code: string; strategy_id?: string; name?: string; description?: string }) =>
    request<StrategyBuildResult>('/api/strategies/code/validate', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  strategySaveCodeV2: (payload: {
    strategy_id: string
    code: string
    target_source: 'ai' | 'custom'
    mode: 'create' | 'update'
    name?: string
    description?: string
  }) =>
    request<StrategyCodeSaveResult>('/api/strategies/code/save', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  /** 创建/更新叠加策略(composite): 声明式引用多个子策略 */
  strategySaveComposite: (payload: {
    strategy_id: string
    name: string
    description?: string
    children: { strategy_id: string; weight: number }[]
    merge_mode: 'union' | 'intersect'
    min_confirm?: number
    mode: 'create' | 'update'
  }) =>
    request<StrategyCodeSaveResult>('/api/strategies/composite/save', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  /** 保存 AI 生成的策略文件 */
  strategySaveCode: (strategyId: string, code: string, meta?: { name?: string; description?: string }) =>
    request<{ ok: boolean; path: string }>('/api/strategies/ai/save', {
      method: 'POST',
      body: JSON.stringify({ strategy_id: strategyId, code, name: meta?.name ?? '', description: meta?.description ?? '' }),
    }),

  /** AI 迭代: 生成 v1 → 跑回测 → 诊断 → 修改 的有界闭环, 草稿已落盘 data/strategies/ai/ */
  strategyAiIterate: (payload: {
    name?: string
    description?: string
    direction?: string
    rules?: string
    execution_backend?: 'polars_expr' | 'matrix_native' | 'minute_filter'
    max_rounds?: number
  }) =>
    request<AiIterateResult>('/api/strategies/ai/iterate', {
      method: 'POST',
      timeoutMs: null,
      body: JSON.stringify(payload),
    }),
}

// ===== Pipeline =====
/** 行情域里一张产物的新鲜度（日K/增强/ETF/指数）。stale=true 表示落后于最近交易日。 */
export interface MaintenancePart {
  id: string
  label: string
  asof: string | null
  stale: boolean
}

/** 一个数据域的新鲜度。stale 为 true 表示「落后于最近交易日」。 */
export interface MaintenanceDomain {
  id: 'kline' | 'handbook'
  label: string
  asof: string | null
  stale: boolean
  detail: string
  /** 行情域按数据集拆分的新鲜度（日K/增强/ETF/指数），仅 kline 域返回。 */
  parts?: MaintenancePart[]
}

/** 正在跑的重任务（任意来源）。页面据此接管而不是再开一个。 */
export interface MaintenanceJob {
  id: string
  status: 'pending' | 'running'
  stage: string
  /** 阶段展示三件套：后端阶段词汇表（app/jobs/stages.py）给，页面不查表。 */
  stage_key?: string
  stage_label?: string
  stage_card?: string | null
  /** 该阶段归属的全部数据卡（多卡阶段如 sync_index）；旧 payload 回退 stage_card。 */
  stage_cards?: string[] | null
  progress: number
  message: string
  started_at: string | null
}

export interface MaintenanceStatus {
  now: string | null
  /** 按交易日历算出的「现在应该覆盖到哪一天」。 */
  expected: string | null
  phase: 'closed' | 'pre_close' | 'holiday' | 'unknown'
  stale: boolean
  domains: MaintenanceDomain[]
  job: MaintenanceJob | null
  /** 最近一次失败（成功时为 null）。失败原因要留在页面上，不能只剩「又变旧了」。 */
  last?: { id: string; status: 'succeeded' | 'failed'; error: string | null; finished_at: string | null } | null
}

/** 今日自动化时刻表里的一条任务。kind 关联 job_store 的执行记录（同 kind 即同一类任务）。 */
export interface ScheduleTask {
  job_id: string
  label: string
  kind: string
  /** "HH:MM"（北京时间）。跨日的任务进 dropped，不出现在 tasks 里。 */
  at: string
  /** 阶梯任务相对管道启动的分钟偏移（绝对时刻任务无此字段）。 */
  offset_min?: number
  /**
   * 是否写 job 执行记录。盘口定稿 / 龙虎榜是纯 cron 回调，从不落记录；
   * 前端据此显示「不记录」而不是永远「待运行」。
   */
  tracked?: boolean
}

/**
 * GET /api/pipeline/today —— 今日自动化的读模型。
 *
 * 页面只渲染 rows，不再拿「时刻表 + 任务列表」在浏览器里 join：判据驱动的产出物
 * 可能没有任务记录，join 不出来。
 */
export type TodayRowState =
  | 'done' | 'running' | 'waiting' | 'retrying'
  | 'failed' | 'skipped' | 'missing' | 'unrecorded' | 'closed'

export interface TodayRow {
  id: string
  label: string
  origin: 'clock' | 'criterion' | 'manual'
  /** 绝对时刻任务的时间 "HH:MM"；判据驱动/手动为空。 */
  at?: string | null
  state: TodayRowState
  /** waiting/retrying 的原因（「今日 enriched 未落盘」这类），页面直接显示。 */
  reason?: string | null
  job_id?: string | null
  started_at?: string | null
  finished_at?: string | null
  duration_s?: number | null
  summary?: string | null
  error?: string | null
  produced_at?: string | null
  /**
   * 这份成品是**哪一天**产出的（ISO 日期）。
   * 只在「已完成但不是今天产的」时给值 —— 判据驱动按「应覆盖的交易日」验收，
   * 盘前那一刻成立的产出其实是上一交易日的，不能读成「今天已经跑完了」。
   */
  carried_from?: string | null
  retry_in_s?: number | null
}

export interface TodaySwitches {
  realtime_quotes_enabled?: boolean
  minute_refresh_enabled?: boolean
  minute_sync_enabled?: boolean
  limit_ladder_monitor_enabled?: boolean
  financial_auto_sync?: boolean
  analysis_memory_limit_gib?: number | null
  review_schedule?: { enabled?: boolean }
  mining_schedule?: { mining_schedule_enabled?: boolean }
  alpha_search_schedule?: { enabled?: boolean }
  guardian_schedule?: { enabled?: boolean }
  error?: string
  [key: string]: unknown
}

export interface TodayView {
  day: string
  /** null = 交易日历不可用（按「判断不了」处理，不报「无记录」）。 */
  trading_day: boolean | null
  pipeline_at: string
  generated_at: string
  /** 判据巡检是否已注册；false = 调度器没起来，判据驱动整组无法判断。 */
  reconciler_ready?: boolean
  reconciler_tick_at?: string | null
  rows: TodayRow[]
  /** 各状态行数（服务端汇总，与 rows 同源）。 */
  state_counts?: Record<string, number>
  /** 自动化面板的 effective config（为什么某任务没跑）。 */
  switches?: TodaySwitches
}

/** GET /api/pipeline/schedule —— 今日自动化时刻表（纯读）。 */
export interface PipelineSchedule {
  today: string
  pipeline_at: string
  /** 交易日；null = 日历不可用（按交易日处理）。 */
  trading_day?: boolean | null
  tasks: ScheduleTask[]
  /** 跨日未注册的阶梯任务 job_id（管道时刻太晚时）。 */
  dropped: string[]
}

export type JobKind =
  | 'pipeline' | 'adj_factor' | 'instruments' | 'handbook'
  | 'clear' | 'integrity' | 'minute' | 'extend' | 'repair' | 'rebuild' | 'slate'
  | 'five_min' | 'limit_up_pool' | 'etf_watch' | 'etf_intraday'

export interface PipelineJob {
  id: string
  /** 任务类别：历史列表与进度面板按它分流（清库不能挂在盘后同步上）。 */
  kind: JobKind
  /** 触发来源：调度 job_id（如 daily_pipeline）、"manual"、reconciler item id。 */
  source?: string | null
  status: 'pending' | 'running' | 'succeeded' | 'failed'
  stage: string
  /** 阶段展示三件套：由后端 app/jobs/stages.py 在写入时定死，前端不再维护映射表。 */
  stage_key?: string
  stage_label?: string
  /** 该阶段归属的数据卡片 id（数据画像高亮用）；null = 不归属任何卡。 */
  stage_card?: string | null
  /** 该阶段归属的**全部**数据卡（sync_index 同时驱动指数与 ETF 两张）；旧记录回退 stage_card。 */
  stage_cards?: string[] | null
  progress: number          // 0-100 整体进度
  stage_pct: number         // 0-100 当前阶段内进度
  log: { ts: string; stage: string; /** 阶段中文名（旧记录缺省，回退 stage） */ label?: string; msg: string }[]
  started_at: string | null
  finished_at: string | null
  duration_s: number | null
  /** 最后一次进度心跳：停滞判定的基准（旧记录可能缺省） */
  last_progress_at?: string | null
  /** 停滞阈值（秒）：普通任务 1200，分钟K等长任务 1800；超时自动取消 */
  timeout_s?: number | null
  result: {
    integrity_report?: IntegrityReport
    universe_size?: number
    daily_days?: number
    adj_factor_symbols?: number
    /** 独立除权因子同步: 本轮写入/合并的因子行数 */
    adj_written?: number
    enriched_days?: number
    index_count?: number
    index_daily_rows?: number
    minute_rows?: number
    skipped_stages?: string[]
    /** skipped_stages 对应的数据卡片 id，后端按同一份阶段词汇表算出。 */
    skipped_cards?: string[]
  } | null
  error: string | null
}

export type PipelineJobSummary = Omit<PipelineJob, 'log'>

// ===== Data status =====
export type IntegrityAsset = 'stock' | 'etf' | 'index'
export type DailyDataRevisions = Partial<Record<IntegrityAsset, string>>

/** 一条阻断计算的待修补记录（日K某一天某一类） */
export interface IntegrityBlockingEntry {
  asset_type: IntegrityAsset
  day: string
  kind: string
  reason: string
  needs_raw: boolean
}

export interface IntegrityReport {
  version: 1
  id: string
  checked_at: string
  start_date: string
  end_date: string
  lookback_days: number
  asset_types: IntegrityAsset[]
  status: 'clean' | 'issues' | 'uncertain' | 'empty'
  repairable_count: number
  uncertain_count: number
  no_data_assets: IntegrityAsset[]
  backup_dir?: string
  repair_error?: string
  data_revisions?: DailyDataRevisions
  issues: {
    asset_type: IntegrityAsset
    asset_label: string
    date: string
    kind: string
    kind_label: string
    reason: string
    repairable: boolean
    symbols: string[]
    symbol_count: number
  }[]
}

interface TableStats {
  rows: number
  earliest_date: string | null
  latest_date: string | null
  symbols_covered: number
  trading_days: number
}

interface InstrumentsStats {
  rows: number
  symbols_covered: number
  latest_as_of: string | null
  named: number
}

export interface DataStatus {
  daily: TableStats | null
  enriched: TableStats | null
  index_daily: TableStats | null
  index_enriched: TableStats | null
  index_instruments: InstrumentsStats | null
  etf_daily: TableStats | null
  etf_enriched: TableStats | null
  etf_instruments: InstrumentsStats | null
  minute: TableStats | null
  adj_factor: TableStats | null
  instruments: InstrumentsStats | null
  financials: { rows: number; tables: Record<string, { rows: number; symbols: number }> } | null
  storage: {
    daily_files: number
    daily_size_mb: number
    enriched_files: number
    enriched_size_mb: number
    index_daily_files?: number
    index_daily_size_mb?: number
    index_enriched_files?: number
    index_enriched_size_mb?: number
    index_instruments_files?: number
    index_instruments_size_mb?: number
    etf_daily_files?: number
    etf_daily_size_mb?: number
    etf_enriched_files?: number
    etf_enriched_size_mb?: number
    etf_instruments_files?: number
    etf_instruments_size_mb?: number
    etf_adj_factor_files?: number
    etf_adj_factor_size_mb?: number
    minute_files: number
    minute_size_mb: number
    // 多周期分钟归档与日K前复权归档: 只读资产, 不参与"清空数据", 但占用要如实计入
    minute_5m_files?: number
    minute_5m_size_mb?: number
    minute_15m_files?: number
    minute_15m_size_mb?: number
    minute_30m_files?: number
    minute_30m_size_mb?: number
    minute_60m_files?: number
    minute_60m_size_mb?: number
    daily_qfq_archive_files?: number
    daily_qfq_archive_size_mb?: number
    adj_factor_files: number
    adj_factor_size_mb: number
    instruments_files: number
    instruments_size_mb: number
    financials_files?: number
    financials_size_mb?: number
    ext_data_files?: number
    ext_data_size_mb?: number
    total_size_mb: number
  } | null  // busy 降级 (预热/同步/修复期间) 且冷启动缓存未热时为 null, 不代表无数据
  next_pipeline_run: string | null
  next_instruments_run: string | null
  last_pipeline_run: string | null
  last_instruments_run: string | null
  checked_at: string
  /** 预热/同步/修复期间统计暂不可用或仅为旧缓存, 空值不代表无数据。 */
  stats_pending?: boolean
  indicators_ready?: boolean
}

export interface EnrichedField {
  name: string
  type: string
  desc: string
}

// ===== 扩展数据 =====
export interface ExtDataField {
  name: string
  dtype: string
  label: string
}

/** 拉取接口鉴权方式; Key 本体存 secrets_store, 不出现在配置里 */
export interface ExtPullAuth {
  type: 'none' | 'bearer' | 'header' | 'query'
  header?: string
  param?: string
  /**
   * 复用已有凭据而非本表专属 Key: 值为 secrets.json 的字段名
   * (如 "fuyao_api_key")。UI 不暴露, 但保存时必须原样带回, 否则会把
   * 出厂配方里的凭据引用抹掉。
   */
  key_ref?: string
}

export interface PullConfig {
  url: string
  method: string
  headers?: Record<string, string>
  body?: string | null
  response_path: string
  field_map?: Record<string, string>
  schedule_minutes: number
  enabled: boolean
  /** 每日固定拉取时刻 "HH:MM" (北京时间): 配置后忽略间隔, 每天该时刻拉一次; null=间隔制 */
  schedule_time?: string | null
  /** 固定时刻重复周期: daily=每天 | weekly=每周 | monthly=每月 (仅 schedule_time 生效) */
  schedule_period?: 'daily' | 'weekly' | 'monthly' | null
  /** weekly: 1=周一..7=周日; monthly: 1..31 (短月无该日则该月跳过) */
  schedule_day?: number | null
  /** 仅交易日: 跳过周六日 (节假日无法离线判定, 仍会按期尝试) */
  schedule_trading_only?: boolean
  last_run?: string | null
  last_status?: string | null
  last_message?: string | null
  last_rows?: number | null
  next_run?: string | null
  time_window_start?: string | null
  time_window_end?: string | null
  /** 接口按日查询的参数名 (如 "date"): 配置后支持历史回补 */
  date_param?: string | null
  /** 日期参数值的格式: iso=YYYY-MM-DD / compact=YYYYMMDD / ts_s=unix秒 / ts_ms=unix毫秒 (该交易日北京 00:00) */
  date_format?: string
  /** 日内序列表时间列名 (如 "ts"): 配置后同 symbol 允许多行 (按 symbol+时间列去重), 用于集合竞价等多盘数据 */
  time_field?: string | null
  /** 序列粒度: auto=按数据形态自动判断 | intraday=日内多盘 | daily=日级别 (决定 series 口径与列表迷你图形态) */
  granularity?: 'auto' | 'intraday' | 'daily'
  /** 增量续传参数名 (如 "since"): 每次拉取自动带上本地目标日分区时间列最大值, 源只返回其后数据; 需先配置 time_field */
  since_param?: string | null
  auth?: ExtPullAuth | null
  /** 单次拉取请求超时 (秒), 默认 30 */
  timeout_seconds?: number
  /** 分页协议 (仅 GET): 页码参数名 (如 "page"), 配置后按页循环拉取 */
  page_param?: string | null
  /** 每页条数参数名 (如 "pageSize"), 配合 page_size 一起发送 */
  page_size_param?: string | null
  /** 每页条数值 (>0 且配置 page_size_param 才发送); 也用于短页判停 */
  page_size?: number
  /** 起始页码 (有的接口从 0 计数), 默认 1 */
  page_start?: number
  /** 分页安全上限, 默认 20 (防接口永远返回数据拖死循环) */
  max_pages?: number
  /**
   * 两级拉取配方 (目录 → 逐条目明细): 数据源只给「类别清单」+「单类别成员」,
   * 需要扇出请求再反转行方向时使用 (如同花顺概念/行业)。配置后通用拉取
   * 自动走上这条路径, 无需任何按表硬编码。
   */
  fanout?: PullFanout | null
}

export interface PullFanout {
  /** 第二级请求地址 */
  url: string
  /** 第二级请求的查询参数名, 取值为第一级条目的 id_field */
  param: string
  /** 第一级条目中作为第二级参数的字段 */
  id_field: string
  /** 第一级条目中作展示名的字段 (可选, 仅用于告警文案) */
  label_field?: string
  /** 第二级响应里成员数组的 dot-path (留空 = 响应本身即数组) */
  items_path?: string
  /** 成员对象里取标的代码的字段 */
  member_id_field: string
  /** 成员对象里取标的名称的字段 (可选) */
  member_label_field?: string
  /** 输出列名: 标的代码 */
  symbol_col: string
  /** 输出列名: 标的名称 */
  name_col: string
  /** 输出列名: 拼接后的类别 */
  value_col: string
  /** 多类别拼接符 (概念用 ";", 行业层级用 "-") */
  separator?: string
  concurrency?: number
  retries?: number
}

export interface ExtDataBackfillResult {
  status: string
  total_days: number
  fetched: number
  skipped_existing: number
  empty: number
  failed: { date: string; reason: string }[]
  rows_written: number
}

export interface ExtDataDetectUrlRequest {
  url: string
  method?: string
  headers?: Record<string, string>
  body?: string
  response_path?: string
  field_map?: Record<string, string>
  /** 探测超时 (秒), 默认 30 */
  timeout_seconds?: number
}

export interface ExtDataDetectUrlResult {
  status: string
  total_rows: number
  response_path: string
  response_path_candidates: string[]
  fields: ExtDataField[]
  symbol_candidates: string[]
  code_candidates: string[]
  preview: Record<string, unknown>[]
}

export interface ExtDataConfig {
  id: string
  label: string
  mode: 'snapshot' | 'timeseries'
  fields: ExtDataField[]
  description?: string
  symbol_map?: Record<string, string>
  code_map?: Record<string, string>
  created_at: string
  updated_at: string
  latest_sync_date?: string | null
  date_range?: string[] | null
  /** 日内多盘表最新分区的盘次概览; 非多盘表为 null */
  plate?: { date: string; plates: number; from: string; to: string; granularity: 'intraday' | 'daily' } | null
  /** 生效序列粒度 (显式声明 > 数据形态判断): intraday | daily; snapshot 表为 null */
  granularity_effective?: 'intraday' | 'daily' | null
  pull?: PullConfig | null
}

export interface ExtDataRowsResult {
  id: string
  label: string
  mode: 'snapshot' | 'timeseries'
  date: string | null
  total: number
  limit: number
  fields: ExtDataField[]
  rows: Record<string, any>[]
}

export interface DimensionMembersResult {
  id: string
  label: string
  date: string | null
  field: string
  value: string
  total: number
  limit: number
  rows: Record<string, any>[]
}

export interface DimensionIntradayPoint {
  time: string
  sector: number | null
  market: number | null
}

export interface DimensionIntradayResult {
  status: 'ok' | 'no_data' | 'empty'
  reason?: string | null
  date?: string | null
  basis?: 'prev_close' | 'first_close' | 'mixed' | null
  member_count?: number
  members_with_minute?: number
  points: DimensionIntradayPoint[]
}

export interface AnalysisColumn {
  field: string
  label?: string
  type?: 'string' | 'number' | 'percent' | 'amount' | 'date'
  width?: number | null
  sortable?: boolean
  precision?: number | null
  format?: string | null
  aggregate?: 'count' | 'avg' | 'sum' | 'min' | 'max' | null
  visible?: boolean
}

export interface AnalysisMenu {
  id: string
  label: string
  icon: string
  data_source: string
  template: 'dimension_rank' | 'ranking' | 'table' | 'url'
  /** url 嵌入型模板: 内嵌的 http(s) 地址 (仅 template='url' 有值) */
  url?: string | null
  dimension_field?: string | null
  rank_field?: string | null
  group_columns: AnalysisColumn[]
  detail_columns: AnalysisColumn[]
  default_sort?: { field: string; order: 'asc' | 'desc' } | null
  visible: boolean
  order: number
  created_at?: string | null
  updated_at?: string | null
  builtin?: boolean
}

// ===== 行业 ETF 盘后扫描（analysis/etf_watch.py 的产出物，后端只读不改）=====
export type EtfWatchStatus = 'CANDIDATE' | 'BLOCKED' | 'BLOCKED_F1' | 'HIGH' | 'NEUTRAL'

export interface EtfWatchIndustry {
  industry: string
  /** 距 250 日高点的回撤（小数，<=0） */
  dd: number
  /** 20 日已实现波动的 500 日分位 */
  vol_pct: number | null
  stale_days: number | null
  n_etf: number
  best_symbol: string | null
  best_name: string | null
  /** 同行业成交额最大那只的 20 日均额（元） */
  amt20: number
  r1: boolean
  r2: boolean
  r3: boolean
  f6: boolean
  status: EtfWatchStatus
  reasons: string[]
}

export interface EtfWatchEvent {
  type: 'event'
  id: string
  date: string
  industry: string
  dd: number
  vol_pct: number | null
  state: string
  /** signal = R1 且 R2（V1 的计数口径）；qualified = 四条全过 */
  signal: boolean
  qualified: boolean
  /** F3（市场状态 ≠ 上行·低波）与 F6（载体成交额达标）随事件行下发，仅账本展示用；前端不消费，兼容旧账本缺字段 */
  r3?: boolean
  f6?: boolean
  best_symbol?: string | null
  best_name: string | null
  amt20: number
  reasons: string[]
  /** 'live' = 扫描端记录的事件 */
  source?: string
}

export interface EtfWatchSettle {
  type: 'settle'
  id: string
  entry: string
  exit: string
  ret20: number
  rel20: number
  mae: number
  mfe: number
}

export interface EtfWatchPending {
  id: string
  status: 'WAITING_ENTRY' | 'PENDING' | 'UNAVAILABLE'
  /** t+1 进场日；尚未观察到下一交易日时为 null。 */
  entry: string | null
  /** 从 t+1 收盘进场起已经走过的交易日数，不用自然日推算。 */
  elapsed: number
  hold: number
  reason?: string
}

export interface EtfWatchVerdict {
  rule: string
  counting: string
  left_tail_mapping: string
  required: number
  state: 'WAITING' | 'PASS' | 'FAIL' | 'RETIRED'
  progress?: string
  signal_events?: number
  signal_clusters?: number
  settled?: number
  settled_clusters?: number
  mean_rel_bp?: number | null
  left_tail_ok?: number
  why?: string
}

export interface EtfWatchPayload {
  meta: {
    asof: string
    generated_at: string
    mode: string
    note: string
    dd_convention: string
    vol_convention: string
    /** 本地 ETF 日线覆盖到的最后一个交易日。由后端读分区目录给出；只用于判断页面是否落后。 */
    store_last_session?: string | null
    thresholds: { low: number; deep: number; vol_hi: number; min_amt20: number; cooldown: number; hold: number }
  }
  market: { state: string; hs300_close: number; ma60: number; vol_pct: number | null; trend_up: boolean; f3_active: boolean }
  counts: { industries: number; in_band: number; signal: number; candidate: number; deep: number; clusters_today: number; note: string }
  industries: EtfWatchIndustry[]
  ledger: {
    events: EtfWatchEvent[]
    settles: EtfWatchSettle[]
    pending?: EtfWatchPending[]
    v1: EtfWatchVerdict
    /** 下行·低波影子门；旧快照没有该字段。 */
    regime_shadow?: EtfRegimeShadow
    low_vol_band_entries: number
  }
  data: {
    etf: { base: string; base_last: string; part_days_added: string[]; last: string; rows: number }
    index: { base: string; base_last: string; part_days_added: string[]; last: string }
    lag_sessions: number
  }
  warnings?: string[]
}

// ===== 历史买点回放（analysis/etf_watch_replay.py 产出，API 只读） =====

export interface EtfWatchReplayMeta {
  generated_at: string
  end: string
  start: string
  sessions: number
  lookback: number
  rule_version: string
  mode: string
  note: string
  dd_convention: string
  vol_convention: string
  thresholds: EtfWatchPayload['meta']['thresholds']
  /** 盘中极值口径说明；缺失表示旧版 replay.json，需重跑脚本 */
  mae_convention?: string
  mae_gap?: {
    n: number
    median_delta_bp: number | null
    worst: { industry: string; mae: number; mae_close: number; delta_bp: number } | null
  }
  point_in_time: Record<string, string>
}

export interface EtfWatchReplaySnapshot {
  meta: EtfWatchPayload['meta'] & {
    asof: string
    replay?: boolean
    rule_version?: string
    point_in_time?: Record<string, string>
  }
  market: EtfWatchPayload['market']
  counts: EtfWatchPayload['counts']
  industries: EtfWatchIndustry[]
}

export interface EtfWatchTrackDay {
  date: string
  status: EtfWatchStatus
  dd: number
  vol_pct: number | null
  amt20: number
  best_symbol: string | null
  best_name: string | null
  r1: boolean
  r2: boolean
  r3: boolean
  f6: boolean
  reasons: string[]
  market_state: string
}

export interface EtfWatchTrackSegment {
  start: string
  end: string
  days: number
}

export interface EtfWatchTrack {
  industry: string
  name: string
  symbol: string | null
  first_trigger: string | null
  last_trigger: string | null
  trigger_count: number
  max_consecutive: number
  left_censored: boolean
  carrier_at_first: string | null
  carrier_at_first_symbol: string | null
  carrier_changed: boolean
  segments: EtfWatchTrackSegment[]
  days: EtfWatchTrackDay[]
}

export interface EtfWatchOutcome {
  industry: string
  name: string
  /** 算收益用的载体＝首次触发日 F6 选出的那只 */
  symbol: string | null
  /** 最新载体；与 symbol 不同说明中途换过 */
  symbol_now?: string | null
  first_trigger: string | null
  entry: string | null
  carrier: string | null
  to_end: number | null
  entry_to_end: number | null
  ret5: number | null
  ret10: number | null
  ret20: number | null
  mae: number | null
  mfe: number | null
  /** 收盘口径，仅用于审计盘中/收盘差多少 */
  mae_close: number | null
  mfe_close: number | null
  note: string
}

export interface EtfWatchAccountInstruction {
  no: number
  action: 'BUY' | 'SELL' | 'HOLD'
  what: string
  est_amount: number
  why: string
  when: string
  /** 次日开盘限价（信号收盘 ×1.03）；没有则为收盘市价旧口径。 */
  limit_price?: number
}

export interface EtfWatchAccount {
  meta: {
    generated_at: string
    policy: string
    engine: string
    adoption: string
    init: number
    /** 腿 1 的格数（引擎 `etf_watch_portfolio.SLOTS` 的产物）。页面不写死 6；缺该字段 = 老快照，不画容量。 */
    slots?: number
    defensive: { symbol: string; name: string; window?: string[]; method?: string; n_div?: number | null }
    rules: Record<string, string>
    /** 执行叠加（2026-11-23）：次日开盘限价，页面不重复定义。 */
    entry?: { mode: string; cap_pct: number; valid_until: string; note: string }
    /** 段首口径（2026-11-28）：只有账户脚本这一份，页面不自己推。 */
    segment?: { definition: string; ledger_is_not?: string }
    /** 账户被人工清空买入记录的时点。存在 = `state.leg1` 与 `defensive` 已不代表真实仓位。 */
    cleared_at?: string
    cleared_note?: string
    /** 待核销的腿被核销入账的时点与口径（谁判的成交、载体怎么选、费用怎么算）。 */
    settled_at?: string
    settled_note?: string
    /**
     * 待回写的事实账：已挂出的腿还没核销（symbol/shares/price 未记）。
     * 存在 = 账户读数不可全信、`etf_strategy` 会锁住新格；回写后本字段被删除。
     */
    pending_fills?: { asof: string; legs: number; industries: string[]; note?: string }
  }
  asof: string
  /**
   * 当日候选段首的行业（status 首过四条 + 60 日冷却），与 `instructions` 里非债券的 BUY 同集合。
   * 旧快照没有该字段 —— 缺它就是「不知道」，不要退回账本口径猜。
   */
  seg_first?: string[]
  state: {
    equity: number
    cash: number
    defensive: { value: number; weight: number }
    /** 两套口径（见 docs/structural-edge/account-runbook.md §0.2）：
     *  entry_px/cost/value 复权价，只算收益；entry_price/last_price 原始市价，只做展示。
     *  hold/held/remaining 是持有期时钟（交易日数，来自引擎的 pf.HOLD），页面不自己数。 */
    leg1: { value: number; positions: Array<{ industry: string; symbol: string; entry: string; exit: string | null; value: number; entry_px?: number; entry_price?: number | null; last_price?: number | null; cost?: number; fill?: string; exit_i?: number; hold?: number; held?: number; remaining?: number }> }
    trades_closed: number
  }
  instructions: EtfWatchAccountInstruction[]
  equity_tail: Array<[string, number]>
}

/**
 * 现金腿（短融打底 + 国债锚）的下单计划。
 *
 * 由 analysis/etf_watch_cash_leg.py 计算并落盘，账户脚本同一次运行顺带产出。
 * 份数/金额/佣金都是产出物里算好的值 —— 页面不做任何取整，否则同一笔单会有两个数字。
 */
export interface EtfWatchCashLegOrder {
  no: number
  action: 'BUY' | 'SELL'
  symbol: string
  name: string
  shares: number
  price: number
  amount: number
  fee: number
  why: string
}

export interface EtfWatchCashLeg {
  meta: {
    generated_at: string
    asof: string
    policy: string
    engine: string
    bond: { symbol: string; name: string; duration: number; weight: number }
    short: { symbol: string; name: string }
    rules: Record<string, string>
    prices: Record<string, { close: number; asof: string }>
  }
  equity: number
  leg1: number
  available: number
  bond_w: number
  bond_target: number
  bond_amount: number
  short_amount: number
  residual: number
  deviation: number
  need_rebalance: boolean
  rebalance_min: number
  duration_years: number
  orders: EtfWatchCashLegOrder[]
}

export interface EtfWatchReplay {
  meta: EtfWatchReplayMeta
  sessions: string[]
  snapshots: Record<string, EtfWatchReplaySnapshot>
  tracks: EtfWatchTrack[]
  outcomes: EtfWatchOutcome[]
}

// ===== 行业 ETF 日内执行（analysis/etf_intraday.py 产出，API 只读） =====
export interface EtfIntradayByTime {
  hm: string
  mean: number
  med: number
  p10: number
  p90: number
}

export interface EtfIntradaySeg {
  seg: string
  hi: number
  lo: number
  bars?: number
  share?: number
}

export interface EtfIntradayShapeCell {
  tag: string
  n: number
  mean_bp: number
  med_bp: number
  win: number
  lo_bp: number
  hi_bp: number
  months: number
  pos_months: number
}

/** 「T 形状四格」的机制交叉验证：full=个股 27 个月全样本，etf_period_sub=与 ETF 样本同期（2026-09 后）。 */
export interface EtfTShapeStock {
  full: {
    n: number
    months: number
    start: string
    end: string
    cells: EtfIntradayShapeCell[]
    by_month: { mth: string; n: number; d_bp: number }[]
  }
  etf_period_sub: {
    n: number
    months: number
    start: string
    end: string
    cells: EtfIntradayShapeCell[]
  }
  note: string
}

export interface EtfIntradayPoolRow {
  symbol: string
  name: string
  industry: string | null
  amt_yi: number
  rng_bp: number
  up_bp: number
  down_bp: number
  ret_45d_bp: number
  close: number | null
  last_date: string | null
  t_days: number
  d_mean_bp: number | null
  d_win: number | null
  score: number
}

/** 行业指数五态 + 状态年龄（analysis/industry_lifecycle.py）。 */
export interface EtfIntradayLifecycle {
  industry: string
  symbol: string
  available: boolean
  reason?: string
  state?: string | null
  state_label?: string | null
  since?: string | null
  age_days?: number | null
  since_months?: number | null
  stale?: boolean
  as_of?: string | null
  last?: number | null
  drawdown?: number | null
  bounce?: number | null
  toward_px?: number | null
  back_px?: number | null
  ref_date?: string | null
  ref_px?: number | null
  age_pct?: number | null
  /** 进入当前状态 ≤ fresh_days（暂定 30）个交易日。 */
  fresh?: boolean
}

/** 五态 × 新鲜度同一格的 20 日历史证据（按月簇 bootstrap）。 */
export interface EtfIntradayEvidence {
  istate: string
  fresh: boolean
  period?: string
  n: number
  industries: number
  months: number
  mean_bp: number
  med_bp: number
  win_pct: number
  ci_lo: number
  ci_hi: number
}

/** 买点标的：同行业成交额前 2 只（F6 ≥5,000 万）。 */
export interface EtfIntradayTarget {
  symbol: string
  name: string
  close: number | null
  amt_yi: number | null
  rng_bp?: number | null
  d_mean_bp?: number | null
  d_win?: number | null
  score?: number | null
}

export interface EtfIntradayTodayRow {
  industry: string
  dd: number
  vol_pct: number | null
  amt_yi: number
  carrier: string | null
  carrier_name: string | null
  trend: number
  cyc: number
  z: number
  quad: string
  bucket: string
  hold: string
  /** 最终判定：五态降级后可能从核心/卫星变成观察。 */
  verdict: string
  /** 五态介入前的基础判定（用于说明「被降级」而不是凭空出现）。 */
  base_verdict?: string
  reason: string
  old_status: string | null
  close?: number | null
  /** 行业指数五态；缺失时页面显式标「无五态」。 */
  lifecycle?: EtfIntradayLifecycle | null
  /** 分辨率档：A 高分辨 / B 样本薄或冲突 / C 状态陈旧 / — 无五态。 */
  resolution?: string
  resolution_label?: string
  resolution_reason?: string
  fresh?: boolean
  /** 同格（五态 × 新鲜度）的候选层 / 段首事件层 20 日证据。 */
  state_evidence?: EtfIntradayEvidence | null
  state_event_evidence?: EtfIntradayEvidence | null
  /** 买点标的（代码/名称/现价/成交额），不含股数、金额、限价。 */
  targets?: EtfIntradayTarget[]
}

export interface EtfIntradayLayerRule {
  quad: string
  bucket: string
  dd_lo: number | null
  dd_hi: number | null
  hold: string
  /** 旧研究层的参考仓位；已从策略规则中移除（仅兼容旧快照）。 */
  pos?: number
  note: string
}

export interface EtfIntradayMapRow {
  ind: string
  trend_ann: number
  cyc: number
  z: number
  quad: string
  dd10: number
  years: number
  state?: string | null
  state_label?: string | null
  age_days?: number | null
}

export interface EtfIntradayQuadrant {
  quad: string
  n_ind: number
  win: number
  med: number
  f2_med: number | null
  industries: string[]
}

export interface EtfIntradayToday {
  asof: string | null
  rows: EtfIntradayTodayRow[]
  counts: Record<string, number>
  rules: EtfIntradayLayerRule[]
  quadrants: EtfIntradayQuadrant[]
  map: EtfIntradayMapRow[]
  /** 状态新鲜度阈值（交易日）；研究快照的 fresh_days。 */
  fresh_days?: number
  resolution_counts?: Record<string, number>
  seg_first_today?: string[]
  note?: string
}

export interface EtfIntradayStat {
  n?: number
  mean_pct?: number
  med_pct?: number
  win?: number
  p10?: number
  p90?: number
  mae_med?: number
  mae_p10?: number
  mdd_ratio?: number | null
}

export interface EtfIntradayRecoveryRow {
  tag: string
  n: number
  fail_pct: number
  r20_med: number
  r200_med: number | null
  r200_win: number | null
  mae200_med: number | null
  mae200_p10: number | null
}

export interface EtfIntradayIndD {
  ind: string
  n: number
  rng: number
  d_bp: number
  d_win: number
  best_n: number
  best_bp: number | null
  best_win: number | null
}

/** 行业级买/卖点：hm=时点，bp=该时点相对收盘的偏离，edge=相对整体最佳时点的改善，CI 为 date-block bootstrap 95% 区间。 */
export interface EtfIndustryTimingPoint {
  hm: string
  bp: number
  edge_bp: number
  ci_lo: number
  ci_hi: number
  significant: boolean
}

export interface EtfIndustryTimingRow {
  industry: string
  n_unit: number
  curve: { hm: string; mean: number }[]
  buy: EtfIndustryTimingPoint
  sell: EtfIndustryTimingPoint
}

export interface EtfIndustryTiming {
  pooled_buy: { hm: string; bp: number }
  pooled_sell: { hm: string; bp: number }
  industries: EtfIndustryTimingRow[]
}

export interface EtfIntradayResearch {
  recovery: {    source: string
    all?: EtfIntradayRecoveryRow
    by_depth?: EtfIntradayRecoveryRow[]
    by_f2?: EtfIntradayRecoveryRow[]
    tail?: {
      n: number
      daily_pct: Record<string, number>
      share_lt_8: number
      share_lt_9_5: number
      share_gt_8: number
      share_intra_lt_8: number
      intraday_open_low: Record<string, number>
    }
    max_down_streak?: { med: number; p95: number; max: number; n: number }
  } | null
  halfgrid: {
    source: string
    meta?: { n: number; hold: number; grid: number; grid_hit: number; fly_pct: number }
    A_full?: EtfIntradayStat
    B_half_cash?: EtfIntradayStat
    C_half_grid?: EtfIntradayStat
    split_20日上涨?: { n: number; A_mean: number; C_mean: number; A_mae: number; C_mae: number }
    split_20日下跌?: { n: number; A_mean: number; C_mean: number; A_mae: number; C_mae: number }
  } | null
  intraday_industry: { source: string; data: EtfIntradayIndD[] } | null
  /** 策略分层的证据（analysis/etf_strategy_research.py 产出，固定快照）。 */
  strategy?: { source: string; data: EtfStrategyResearch } | null
  /** 「T 形状四格」的个股 27 个月机制交叉验证（analysis/_diag_t_shape_stock.py 产出）。 */
  t_shape_stock?: { source: string; data: EtfTShapeStock } | null
  /** 行业五态 × 候选信号：状态新鲜度研究（analysis/_diag_etf_industry_lifecycle.py 产出）。 */
  lifecycle?: { source: string; data: EtfIndustryLifecycleResearch } | null
}

/** 行业五态研究快照：候选/事件/指数三个口径的 state × fresh 证据。 */
export interface EtfIndustryLifecycleResearch {
  meta: {
    built_at: string
    fresh_days: number
    cost_bp: number
    definition: Record<string, string>
    caveats: string[]
  }
  counts: {
    candidate_rows: number
    candidate_dates: [string, string]
    event_count: number
    event_fresh: number
    index_signal_rows: number
  }
  candidate: Record<string, EtfIntradayEvidence[]>
  candidate_by_fresh: Record<string, EtfIntradayEvidence[]>
  events: Record<string, EtfIntradayEvidence[]>
  events_by_fresh: Record<string, EtfIntradayEvidence[]>
  candidate_by_period: EtfIntradayEvidence[]
  events_by_period: EtfIntradayEvidence[]
  index_signal: Record<string, EtfIntradayEvidence[]>
  index_signal_by_period: EtfIntradayEvidence[]
  fresh_sensitivity: {
    fresh_days: number
    candidate_fwd20: EtfIntradayEvidence[]
    candidate_bottom_forming: EtfIntradayEvidence[]
    candidate_downtrend: EtfIntradayEvidence[]
  }[]
  state_only_candidate: EtfIntradayEvidence[]
}

// ===== 策略预算与执行计划（analysis/etf_strategy.py 产出） =====
/** 一笔单的一个载体腿：同行业拆 2 只，各半格。 */
export interface EtfStrategyLeg {
  symbol: string
  name: string
  close: number
  /** 次日开盘限价 = 信号收盘 × 1.03。 */
  limit: number
  shares: number
  amount: number
  amt_yi: number
}

export interface EtfStrategyOrder {
  industry: string
  tier: string
  quad: string
  dd: number | null
  vol_pct: number | null
  held_days_expected: number
  /** 占总权益的比例（一格 = 1/6 ≈ 16.7%）。 */
  slot_pct: number
  amount: number
  legs: EtfStrategyLeg[]
  entry: string
  exit: string
  why: string
}

export interface EtfStrategyBudget {
  equity: number
  slots: number
  slot_amount: number
  used_slots: number
  free_slots: number
  free_amount: number
  leg1_value: number
  defensive_target: number
  /** 非空 = 今天不开新格（如事实账待回写），页面直接展示原因。 */
  frozen?: string
}

export interface EtfStrategyPosition {
  industry: string
  symbol: string
  value: number
  cost: number
  entry: string | null
  held: number | null
  remaining: number | null
}

/** 账户绩效：产地是 `analysis/etf_watch_account.py` 写进 account.json 的 performance，
 *  `etf_strategy.plan` 只透传。带 `*_pct` 后缀的都是百分数（-0.32 = −0.32%）；
 *  缺样本一律 null —— 页面显示「—」，不要补 0（0 会被读成"平盘"）。 */
export interface EtfAccountPerf {
  init: number | null
  equity: number | null
  /** 账户启用日（meta.adoption）：累计收益的分母从这里算。 */
  since: string | null
  asof: string | null
  /** 日权益序列起点：回撤只在这个窗口内有效，更早的点没有留存。 */
  nav_from: string | null
  nav_points: number
  total_return_pct: number | null
  /** 启用日 → asof 的交易日数。 */
  sessions: number | null
  annual_pct: number | null
  /** 年化缺席的原因（样本不足），给页面显示依据。 */
  annual_note?: string
  max_drawdown_pct: number | null
  /** 已平仓回合数（不是持仓数）。 */
  rounds: number
  win_rate_pct: number | null
  profit_loss_ratio: number | null
  avg_holding_days: number | null
  realized_pnl: number
}

/** 在途委托：目标驱动下「已挂单」不在账本里（账本只有成交后的持仓），
 *  由 `etf_portfolio_run` 从 paper 的 pending orders 投影进视图。 */
export interface EtfPendingOrder {
  symbol: string
  side: string
  shares: number
  order_type: string
  limit: number | null
  ref_price: number | null
  created_at: string | null
}

/** 闲置资金的去处：GC001（沪市 1 天期国债逆回购）。它不是持仓 ——
 *  T 日卖出（出借）、T+1 资金自动回笼，所以这里只有金额与手数，没有市值。 */
export interface EtfIdle {
  vehicle: string
  symbol: string
  label: string
  /** 今天有多少钱该出借（= 权益 − 策略腿市值）。 */
  target: number
  /** 可出借手数（1000 元一手）。 */
  lots: number
  /** 费率：万 0.1/天（十万分之一），30 元封顶。 */
  fee_bp: number
  min: number
}

export interface EtfStrategyPlan {
  version: string
  error?: string
  identity?: { policy: string; contract: string; account_asof: string | null }
  budget: EtfStrategyBudget
  /** 挂出未成交的委托（次日开盘判定）。空数组 = 账本与目标已收敛。 */
  pending?: EtfPendingOrder[]
  /** 闲置资金（GC001）：替代原来的「剩余资金买国债」。 */
  idle?: EtfIdle | null
  /** 账户绩效（累计/年化/回撤/回合胜率）；老账户没有这个字段时为 null。 */
  account_perf?: EtfAccountPerf | null
  positions?: EtfStrategyPosition[]
  defensive?: { value: number; weight: number | null }
  orders: EtfStrategyOrder[]
  skipped: { industry: string; why: string }[]
  counts?: { actionable: number; planned: number; skipped: number; planned_pct: number }
  rules?: { slots: number; hold_days: number; limit_premium: number; carriers: number; lot: number }
  notes?: Record<string, string>
}

/** 排序力检验的一行：同日 rank IC + 月度 block bootstrap。 */
export interface EtfStrategySorterRow {
  score: string
  label: string
  ic: number
  lo: number
  hi: number
  p_neg: number
  months: number
  n_days: number
  half_a: number | null
  half_b: number | null
  month_hit: number
}

export interface EtfStrategyResearch {
  built_at?: string
  source?: string
  status?: string
  sorter?: {
    pool: { rule: string; rows: number; days: number; months: number }
    rows: EtfStrategySorterRow[]
    negative_control: { score: string; ic: number; lo: number; hi: number }[]
    top1: { score: string; months: number | null; n_days: number; excess_bp: number | null; lo_bp: number | null; hi_bp: number | null }[]
    sub35?: { rule: string; rows: number; months: number; rows_ic: EtfStrategySorterRow[] }
  }
  carrier?: {
    n_pairs: number
    sd_med_bp: number
    sd_p90_bp: number
    range_med_bp: number
    range_p90_bp: number
    largest_vs_mean: { mean_bp: number; med_bp: number; win: number; n: number }
    carrier_ic: { score: string; label: string; ic: number; n_days: number }[]
    note: string
  }
  exit?: {
    events: number
    clusters: number
    window: string[]
    holding: { days: number; n: number; ev_bp: number; med_bp: number; p10_bp: number; win: number; ev_over_p10: number | null }[]
    stops: { stop_pct: number; n: number; ev_bp: number; med_bp: number; p10_bp: number; win: number; fired: number }[]
    mae60_med_pct: number
    note: string
  }
  t_spread?: {
    days: number
    units: number
    d_mean_bp: number
    d_med_bp: number
    d_win: number
    corr_day_ret: number
    up: { n: number; mean_bp: number; win: number }
    down: { n: number; mean_bp: number; win: number }
    daily_mean_bp: number
    daily_neg_days: number
    round_trip_cost_bp: number
    verdict: string
  }
  execution?: {
    days: number
    window: string[]
    by_time: { hm: string; dev_bp: number; vshare: number }[]
    halves: { half: string; start: string; cut: string; cheapest: { hm: string; dev_bp: number }[] }[]
    note: string
  }
  conclusion?: Record<string, string>
}

// ===== 意向表（analysis/etf_intents.py 产出，跨日累积） =====
/** 意向状态。「open」= 策略主张买入、账户未持有，这是「未入场」的唯一含义。 */
export type EtfIntentState = 'open' | 'filled' | 'closed' | 'invalidated' | 'expired'

export interface EtfIntentSnapshot {
  dd: number | null
  vol_pct: number | null
  amt_yi: number | null
  quad: string | null
  trend: number | null
  cyc: number | null
  close: number | null
}

export interface EtfIntentRow {
  id: string
  industry: string
  symbol: string | null
  name: string | null
  tier: string
  state: EtfIntentState
  hold_days: number | null
  seen_days: number
  /** 实际被扫描确认的次数；漏跑时 < seen_days（数据质量信号，不是策略信号）。 */
  scan_count: number
  first_seen: string
  fill_date: string | null
  /** 相对成交价的浮动收益（%），未成交时 null。 */
  ret_pct: number | null
  /** 决策侧已结案、但模拟盘仍有仓 —— 超期未平。 */
  paper_still_held: boolean | null
}

export interface EtfIntentSummary {
  asof: string | null
  updated_at: string | null
  by_state: Record<string, number>
  rows: EtfIntentRow[]
  orphans: { symbol: string; accounts: string[]; note: string }[]
}

/** 「下行·低波」影子门的前向预注册账本：到期前只有进度，没有收益。 */
export interface EtfRegimeShadowGroup {
  /** 最早 12 个登记月簇内的事件数（超过终点的后续样本不计入本次裁决）。 */
  events: number
  observed_months: number
  complete_months: number
  pending_months: number
  pending_events: number
  progress: string
  state?: string
  states?: string[]
}

export interface EtfRegimeShadow {
  version: string
  frozen_at: string | null
  protocol_sha256: string | null
  required_months_per_group: number
  status: 'COLLECTING' | 'DECIDED' | 'ERROR'
  target: EtfRegimeShadowGroup
  control: EtfRegimeShadowGroup
  excluded: Record<string, number>
  read_policy: string
  decision?: 'PROMOTE' | 'REJECT' | 'UNRESOLVED'
  why?: string
  /** 协议哈希漂移等原因导致实验停止；V1 账本仍继续记录。 */
  error?: string
  analysis?: {
    clusters_used: { target: string[]; control: string[] }
    target_ret20_bp: number
    target_ci95_bp: [number, number]
    control_ret20_bp: number
    difference_bp: number
    difference_ci95_bp: [number, number]
    bootstrap: { resamples: number; seed: number; confidence: number }
  }
}

/** 市场状态门：把 F3 的五档 regime + 历史低位买 EV 翻成「今天能不能出手」的可读判定。 */
export interface EtfMarketGateState {
  state: string
  ev_bp: number | null
  p_neg: number | null
  win: number | null
  months: number | null
  event: string | null
}

export interface EtfMarketGate {
  asof: string | null
  state: string | null
  hs300: number | null
  ma60: number | null
  vol_pct: number | null
  trend_up: boolean | null
  f3_active: boolean | null
  ev: { ev_bp: number | null; p_neg: number | null; win: number | null; months: number | null; n: number | null } | null
  verdict: string | null
  reason: string | null
  states: EtfMarketGateState[]
  /** 下行·低波影子门的前向确认进度；缺席表示账本尚未由新脚本重建。 */
  forward?: EtfRegimeShadow | null
}

export interface EtfIvVolRow {
  underlying: string
  name: string
  /** ATM 隐含波动率（小数，0.288 = 28.8%）。 */
  atm_iv: number
  /** 该 IV 在同一标的历史快照里的经验分位（0~1）。 */
  iv_pct: number
  /** 20 日跟踪波动，年化；缺失为 null。 */
  rv20: number | null
  /** IV / RV20；<1 表示期权比真实波动便宜。 */
  ratio: number | null
  front_expiry: string
  n_hist: number
  /** 同位置之后的波动路径：该标的自己历史上的同类快照（比值相差 ≤0.10）。 */
  path: {
    n: number
    /** 之后 20 个交易日的 IV÷RV 中位；>1 表示当时的卖方最终收得回。 */
    fwd_ratio_med: number
    /** 未来 RV 低于当时 IV 的比例。 */
    iv_wins: number
    episodes: string[]
  } | null
  /** 自身快照不足时的池化代理：其它标的高波状态下「之后 RV 降到几倍」。 */
  proxy: { kind: string; n: number; rv_ratio_med: number; fell: number } | null
}

export interface EtfIvVol {
  as_of: string
  rows: EtfIvVolRow[]
  /** 同类高波状态下市场普遍给的 IV÷RV（判断「便宜」的参照）。 */
  state_ref: { n: number; median: number; p25: number; p75: number } | null
  hist_note: string
  limits: string[]
}

export interface EtfLifecycleIndexState {
  symbol: string
  available: boolean
  state?: string
  label?: string
  since?: string | null
  age_days?: number | null
  /** 本状态的指数数据日（产出链自己的新鲜度；与 /lifecycle 面板独立） */
  as_of?: string | null
  /** 结构过期（停留超同态 p90）：label 已写「区间」，颜色跟标签走 */
  stale?: boolean
  last?: number
  dist_from_low?: number | null
  drawdown?: number | null
  toward_pct?: number | null
}

export interface EtfLifecycleItem {
  symbol: string
  name: string
  state: string
  state_label: string
  since: string | null
  age_days: number | null
  last: number
  /** 当日成交额（元，官方 enriched 当日分区） */
  amount: number | null
  /** 近 60 交易日收益（自身份额拆分前复权收盘） */
  ret_60d: number | null
  /** 近 60 交易日年化波动率（样本标准差 × √244）；低波动 <15% 不入池 */
  vol_60d?: number | null
  /** 60 日收益 − 上证同期 */
  excess_60d: number | null
  /** 超额的截面百分位：0=全市场最弱，1=最强 */
  rs_pct: number | null
  /** 从基金简称剥掉管理人后缀后的标的主题，如「有色金属」「沪深300」 */
  theme: string
  /** broad=宽基指数，sector=行业/主题 */
  category: 'broad' | 'sector'
  day_chg: number | null
  dist_from_low: number
  drawdown: number
  toward_pct: number | null
  /** 前十大重仓（按占比降序，无权重数值）；未抓取到时为 null */
  holdings: { codes: string[]; names: string[] } | null
  stale: boolean
  bars: number
  first: string
  /** 最后一根日K的日期；早于快照 as_of 说明停牌/缺数据（data_stale） */
  last_date?: string
  /** 数据停更：不是状态机的结构过期（stale）；今日/超额/百分位不可读 */
  data_stale?: boolean
}

/** 折叠视图里的一只成员。`amount_20d` 与 `te_bp` 都与组内龙头同口径，可横向比。 */
export interface EtfLifecycleGroupMember {
  symbol: string
  name: string
  /** 近 20 交易日 `close × volume(股)` 均值（元） */
  amount_20d: number
  amount_today: number
  /** 近 60 交易日收益（自身份额拆分前复权收盘） */
  ret_60d: number | null
  /** 距 250 日低点：纯描述，没有排序入口 */
  dist_from_low: number
  drawdown: number
  /** 相对组内龙头的日收益差**稳健 σ**（MAD→σ，非年化）；历史不足 60 日为 null */
  te_bp: number | null
  bars: number
  /** 最后一根日K的日期；早于 as_of 说明停牌/缺数据 */
  last_date?: string
  data_stale?: boolean
  is_leader: boolean
  /** 管理费 + 托管费（年化小数，如 0.20% → 0.0020）；缺失为 null */
  fee_rate: number | null
  /** 最新份额 × 最新不复权收盘（元，近似 AUM）；份额通常滞后几天 */
  scale: number | null
  /** 最新份额 / 20 个披露日前 - 1；缺失为 null */
  share_chg20_pct: number | null
}

/** 同一指数（`theme`）下的一簇 ETF。`n` 是组内只数，等于 `members.length`。 */
export interface EtfLifecycleGroup {
  theme: string
  category: 'broad' | 'sector'
  n: number
  leader: string
  leader_name: string
  amount_20d: number
  /** 组内 60 日收益极差（bp）；含除息跳空，只标「同指数也会差多少」 */
  spread_60d_bp: number | null
  /** 组内相对龙头的日偏差稳健 σ 的中位数（bp，非年化） */
  te_median_bp: number | null
  members: EtfLifecycleGroupMember[]
}

/** `GET /api/etf-lifecycle` 的 `groups` 键；缺失时页面降级为平铺表。 */
export interface EtfLifecycleGroups {
  as_of?: string
  built_at?: string
  cost_note?: string
  /** 份额日（etf_shares 最新可得日期，通常早于 as_of） */
  shares_as_of?: string | null
  fee_as_of?: string | null
  /** 组内成员总数（不含单只主题） */
  members?: number
  summary?: {
    etfs: number
    groups: number
    /** 只含 1 只、不生成组行的主题数 */
    singletons: number
    /** 组内成员总数（不含单只主题） */
    members?: number
    max_group: number
    spread_60d_median_bp: number | null
    spread_60d_p90_bp: number | null
    te_median_bp: number | null
    /** 有费率/规模的成员数（分母 = 成员数，不含单只主题） */
    fee_covered?: number
    scale_covered?: number
    shares_as_of?: string | null
    data_stale?: number
  }
  groups?: EtfLifecycleGroup[]
  /** groups.json 不可读时的降级原因，原样显示给读者 */
  error?: string
}

export interface EtfLifecyclePayload {
  as_of: string
  generated_at: string
  coverage: {
    classified: number; fetched: number; computed: number; insufficient: number
    /** 60 日年化波动率 <15% 或名称低波/高股息等被剔除的只数 */
    low_vol?: number
    /** 可判标的中最后交易日早于 as_of 的只数（停牌/缺数据） */
    data_stale?: number
  }
  market: { sse: EtfLifecycleIndexState; nonferrous: EtfLifecycleIndexState }
  distribution: Record<string, number>
  states: Record<string, string>
  takeprofit: {
    as_of: string
    universe: string
    cost_bp: number
    grid: Array<{ x: number } & Record<string, number>>
    rule: { state: string; x: number; bp: number; t: number; n: number; note: string }
    caveat: string
  }
  /** 前十大重仓的抓取来源与覆盖（与 ETf 决策台共用 holdings.json） */
  holdings_meta: { source: string | null; built_at: string | null; covered: number }
  /** 相对强弱基准：上证近 60 交易日收益 */
  benchmark: { symbol: string; window: string; ret_60d: number | null }
  items: EtfLifecycleItem[]
  /** 折叠用的主题组；老快照没有这个键，页面按「无分组」降级 */
  groups?: EtfLifecycleGroups
  caveats: string[]
}

export interface EtfGridTier {
  tier: number
  /** 相对昨收的跌幅，如 -0.04 */
  level: number
  price: number
  weight: number
  take_profit: number
  label: string
}

export interface EtfGridPlan {
  tiers: EtfGridTier[]
  stop_loss: number
  /** 收盘站回这一价才允许重启一轮 */
  resume_price: number
  max_adds: number
  window: { start: string; end: string; half_after: string; no_new_after: string }
}

export interface EtfGridDipWatch {
  symbol: string
  name: string | null
  theme: string | null
  category: 'broad' | 'sector' | null
  since: string | null
  age_days: number | null
  last: number
  /** 触发上沿 = 收盘 × (1 − 2%)；跌到这里可以先买第一笔 */
  trig_hi: number
  /** 触发下沿 = 收盘 × (1 − 3%)；跌破它不做 */
  trig_lo: number
  /** 入场后的止盈价 = 触发上沿 × (1 + 1.5%) */
  take_profit: number
  dist_from_low: number | null
  drawdown: number | null
  /** 份额 20 日变化：>0 = 净申购（真出清），<0 = 净赎回 */
  share_chg20: number | null
  /** 20/60 量比：只做参考，不作筛选（实测叠加它会把命中率打下来） */
  vol_ratio: number | null
  /** 20 日均振幅 (high-low)/prev_close：门槛 ≥2% */
  amp20: number | null
  /** 20 日收益：门槛 <0，即「底部形成但仍在跌」 */
  r20: number | null
  amount: number | null
  /** 该主题在本口径下的历史命中率；样本 <40 时为 null */
  theme_hit: number | null
  theme_n: number | null
  /**
   * 当日 `/etf-intraday` 池里该载体的档位。**只影响排序，不影响入池**：
   * 它是「加分项」不是「准入项」，缺读数时为 null。
   */
  intraday?: { industry: string | null; verdict: string | null; boost: boolean } | null
  /** 四档软网格方案：等额、不加倍、跌破 -10% 硬止损 */
  grid: EtfGridPlan
}

export interface EtfGridDipRecent {
  date: string
  symbol: string
  name: string | null
  theme: string | null
  entry: number
  exit: number
  ret: number
  win: boolean
  mae: number
}

export interface EtfGridDipStats {
  available: boolean
  window?: [string, string] | null
  n?: number
  hit?: number
  e_raw?: number
  /** 扣 9bp 后的单次期望 */
  e_net?: number
  mae_med?: number
  mae_p10?: number
  by_theme?: Record<string, { n: number; hit: number; e_net: number; mae_med: number }>
  generated_at?: string
  reason?: string
}

export interface EtfGridGate {
  blocked: boolean
  reasons: string[]
  bf_share: number | null
  event_verdict: string | null
  event_date: string | null
  as_of: string | null
  note: string
}

export interface EtfGridDipPayload {
  gate?: EtfGridGate | null
  as_of: string
  generated_at: string
  rule: {
    state: string
    dip_lo: number
    dip_hi: number
    take_profit: number
    size: number
    cost: number
    min_amount: number
    min_amp: number
    require_down: boolean
    require_share_positive: boolean
    note: string
    grid?: {
      tiers: number[]
      weights: number[]
      stop_loss: number
      resume_level: number
      window: { start: string; end: string; half_after: string; no_new_after: string }
    }
  }
  stats: EtfGridDipStats
  watch: EtfGridDipWatch[]
  recent: EtfGridDipRecent[]
  caveats: string[]
}

export interface EtfIntradayPayload {
  built_at: string
  /** 5min 面板覆盖到的最后一个交易日（形状/时点表的样本末日）。 */
  data_date: string
  /** 本地 ETF 日线覆盖到的最后一个交易日（池子的报价日）。 */
  daily_last: string
  /** data_date 之后还有几个交易日（日线已到、5min 未覆盖）。 */
  lag_sessions: number
  meta: {
    n_sym: number; n_days: number; n_unit: number; n_bars: number
    start: string; end: string; min_amt: number; per_day: number
  }
  by_time: EtfIntradayByTime[]
  by_industry: EtfIndustryTiming
  by_time_up: EtfIntradayByTime[]
  by_time_down: EtfIntradayByTime[]
  segments: EtfIntradaySeg[]
  dist_up: EtfIntradaySeg[]
  dist_down: EtfIntradaySeg[]
  windows: Record<string, { mean: number; lo: number; hi: number; p_le0: number; months: number; n: number }>
  range: { rng_bp: number; close_off_low_bp: number; open_off_low_bp: number; close_pos: number; up_share: number }
  limit_buy: { x: number; hit: number; imp_filled: number | null; post_med_bp: number | null; net_bp: number | null }[]
  limit_sell?: { x: number; hit: number; vs_close_med: number | null; vs_close_mean: number | null; win: number | null }[]
  f30_cond: {
    tag: string; n: number; f30_bp: number; dev10_bp: number
    rest_mean_bp: number; rest_med_bp: number; rest_win: number; rest_p10: number; rest_p90: number
  }[]
  month_consistency: Record<string, { n_month: number; same_sign: number; pct: number; ref: number }>
  shape: {
    n: number; months: number; start: string; end: string; q_bp: number[]
    cells: EtfIntradayShapeCell[]
    extremes: EtfIntradayShapeCell[]
  }
  stock: {
    meta: Record<string, unknown>
    by_time: EtfIntradayByTime[]
    segments: EtfIntradaySeg[]
    range: Record<string, number>
    paired: Record<string, { mean: number; lo: number; hi: number; p_le0: number; months: number; n: number }>
    month_consistency: Record<string, { n_month: number; same_sign: number; pct: number; ref: number }>
  } | null
  today: EtfIntradayToday
  /** 策略身份：只回答信号与买点标的；仓位/下单/现金腿不在策略内。 */
  strategy_meta?: {
    name: string
    version: string
    scope: string
    excludes: string
    fresh_days: number
  }
  /** 市场状态门（F3 分辨率升级）：五档 regime + 历史低位买 EV + 今天能否出手。 */
  market_gate?: EtfMarketGate | null
  /** 旧执行层的预算与持仓计划：已从策略产出链移除，仅兼容旧快照。 */
  strategy?: EtfStrategyPlan | null
  /** 旧执行层的买点主张账本：已从策略产出链解耦，仅兼容旧快照。 */
  intents?: EtfIntentSummary
  research: EtfIntradayResearch
  etf_pool: EtfIntradayPoolRow[]
  liquidity_ladder: { bucket: string; n: number; d_mean: number; d_med: number; win: number }[]
  notes: Record<string, string>
}

// ===== ETF 前十大重仓股（analysis/etf_holdings.py 产出） =====
export interface EtfHoldingItem {
  codes: string[]
  names: string[]
  fund: string | null
}

export interface EtfHoldingsPayload {
  built_at: string
  source: string
  items: Record<string, EtfHoldingItem>
}

// ===== 前向预注册实验「全 20 日 vs 3 核心 + 3 卫星」=====
// 协议与进度是两个文件、两个产出脚本；后端合成一份给页面。页面只读，不重算。
export interface EtfPreregMetrics {
  /** 年化（小数：0.0739 = 7.39%）。 */
  ann: number
  /** 最大回撤（负数）。 */
  mdd: number
  /** 最差 20 日滚动收益（负数）。 */
  worst20: number
  ratio: number
  years: number
}

export interface EtfPreregForward {
  asof: string
  built_at?: string
  status: string
  protocol_sha256?: string
  forward_start?: string
  required_clusters?: number
  /** 「2027-12-05 或 ≥3 个新簇（取较晚）」这类描述，页面原文展示。 */
  evaluation_after?: string
  events?: number
  settled20?: number
  settled200?: number
  excluded?: number
  closed_clusters?: number
  /** 「0/3」。 */
  progress?: string
  corrupt_lines?: number
  decision?: string | null
}

export interface EtfIntradayPrereg {
  registered_at: string
  status: string
  required_clusters: number
  evaluation_after: string
  forward_start: string
  protocol: string
  /** 协议封签哈希：改一个字对不上，这是「不中途改口径」的唯一证据。 */
  protocol_sha256: string
  configs: Record<string, string>
  /** 年化代价预算（百分点）。 */
  cost_budget_pct: number
  /** 全样本基线：all20 / 3+3。页面上的收益数字一律从这来，不写死。 */
  baseline: Record<string, EtfPreregMetrics>
  /** OOS 干跑按哪个簇切前后半样本（只作基线，不作证据）。 */
  oos_split_cluster?: number
  oos_dry_run?: Record<string, Record<string, EtfPreregMetrics>>
  verdict?: { tail_ok: boolean; cost_ok: boolean; switch: boolean }
  decision?: string | null
  note?: string
  forward_progress?: string
  /** 后端合成：进度文件缺席时为 null（协议已封签、尚未开始收账）。 */
  forward: EtfPreregForward | null
}
