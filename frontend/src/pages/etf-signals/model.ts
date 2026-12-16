import type { EtfSignal, EtfSignalsSnapshot, EtfTier, EtfListingRow } from '@/lib/api'

export type { EtfSignal, EtfSignalsSnapshot, EtfTier, EtfListingRow }

export const TIER_ORDER: EtfTier[] = ['executable', 'candidate', 'avoid', 'watch']

export const TIER_META: Record<EtfTier, { label: string; tone: 'accent' | 'warn' | 'danger' | 'neutral' }> = {
  executable: { label: '可执行信号', tone: 'accent' },
  candidate: { label: '候选观察', tone: 'warn' },
  avoid: { label: '回避候选', tone: 'danger' },
  watch: { label: '观察', tone: 'neutral' },
}

export const REASON_LABEL: Record<string, string> = {
  full_confirmed: '历史全样本确认',
  state_confirmed: '历史当前态确认',
  baseline_missing: '基线缺失',
  baseline_overlap: '基线与窗口重叠',
  baseline_gap: '基线与窗口之间有缺口',
  bl_mean_neg: '基线均值为负',
  bl_weak_t: '基线 t 不足',
  bl_median_neg: '基线中位为负',
  bl_low_n: '基线样本少',
  bl_low_days: '基线事件日少',
  no_complete_cycles: '无完整轮次',
  cycle_inconsistent: '轮次不一致',
  bl_insufficient: '基线证据不足',
  half2_unconfirmed: '后半段未确认',
  half_missing: '某一半段无事件',
  hist_neg_confirmed: '历史显著负确认',
  recent_strong_neg: '近期强负',
}

export const RULE_LABEL: Record<string, string> = {
  pool: '观察池',
  signal_object: '信号对象',
  execution: '执行载体',
  benchmark: '基准',
  entry: '入场/退出',
  small_n: '近端窗口事件数区间',
  min_days: '最小事件日',
  recent_gate: '近端窗口门槛',
  tiers: '分层标签',
}

export const GATE_LABEL: Record<string, string> = {
  bl_t_min: '基线全样本 t 下限',
  bl_state_t_min: '当前态 t 下限',
  bl_state_days_min: '当前态最小事件日',
  bl_n_min: '基线全样本最小事件数',
  bl_days_min: '基线全样本最小事件日',
  cycle_pos_ratio: '完整轮次正占比下限',
  recent_strong_neg: '近期强负阈值（n/日/t）',
  hist_neg_t: '历史显著负 t 阈值',
  window_days: '近端窗口交易日数',
  amt20_days: '均额窗口（交易日）',
  min_amount: '观察池成交额门槛',
  small_n: '近端窗口事件数区间',
  min_days: '最小事件日',
  pattern_count: '形态组合数',
  min_history_days: '最少有效 K 线根数',
  non_adj_extreme_threshold: '非复权单日跳变阈值',
}

/** 后端 rules 可能嵌套对象（如 tiers）；不要用 String(obj) 渲染成 [object Object]。 */
export function formatRuleValue(v: unknown): string {
  if (Array.isArray(v)) return v.map(formatRuleValue).join(' / ')
  if (v && typeof v === 'object') {
    return Object.entries(v as Record<string, unknown>)
      .map(([k, val]) => {
        if (k in TIER_META) return `${TIER_META[k as EtfTier].label}（${k}）`
        return `${k}=${formatRuleValue(val)}`
      })
      .join('；')
  }
  if (v == null) return '—'
  return String(v)
}

export function formatGateValue(key: string, v: number | number[]): string {
  if (key === 'min_amount' && typeof v === 'number') return `${(v / 1e8).toFixed(0)} 亿`
  if (Array.isArray(v)) return v.join(' / ')
  return String(v)
}

export function gateNum(snap: EtfSignalsSnapshot, key: string, fallback: number): number {
  const v = snap.gates[key]
  return typeof v === 'number' ? v : fallback
}

export function gateArr(snap: EtfSignalsSnapshot, key: string, fallback: number[]): number[] {
  const v = snap.gates[key]
  return Array.isArray(v) && v.every(n => typeof n === 'number') ? v as number[] : fallback
}

export function tierHint(tier: EtfTier, snap: EtfSignalsSnapshot): string {
  const windowDays = snap.window.trading_days
  const tMin = gateNum(snap, 'bl_t_min', 2).toFixed(1)
  const stateT = gateNum(snap, 'bl_state_t_min', 2).toFixed(1)
  const stateDays = gateNum(snap, 'bl_state_days_min', 60)
  const nMin = gateNum(snap, 'bl_n_min', 200)
  const daysMin = gateNum(snap, 'bl_days_min', 50)
  const cyclePct = Math.round(gateNum(snap, 'cycle_pos_ratio', 0.6) * 100)
  const neg = gateArr(snap, 'recent_strong_neg', [8, 3, -1.5])
  const histT = gateNum(snap, 'hist_neg_t', -2)
  if (tier === 'executable') {
    return `近 ${windowDays} 个交易日双门槛 × 历史基线确认（全样本 t≥${tMin}/中位>0/n≥${nMin}/事件日≥${daysMin}/轮次正≥${cyclePct}%，或当前态 t≥${stateT}/状态日≥${stateDays}）。`
  }
  if (tier === 'candidate') {
    return `近 ${windowDays} 个交易日双门槛但历史证据不足/缺失——未被充分证明的小样本，保留跟踪、不构成买点。`
  }
  if (tier === 'avoid') {
    return `近 ${windowDays} 个交易日为负（后半段≤0）且历史显著负（t≤${histT}）确认，或近期强负（n≥${neg[0]}、事件日≥${neg[1]}、t≤${neg[2]}）。`
  }
  return `近 ${windowDays} 个交易日为正但后半段未确认或某一半段无事件；只记录，不构成信号。`
}

const STATE_CN: Record<string, string> = {
  uptrend: '上行',
  top_forming: '顶部形成',
  downtrend: '下行',
  bottom_forming: '底部形成',
  range: '区间',
}

export function stateCn(state: string | null | undefined): string {
  if (!state) return '—'
  return STATE_CN[state] ?? state
}

export function reasonLabel(r: string): string {
  return REASON_LABEL[r] ?? r
}

export function fmtExc(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return '—'
  const x = Object.is(v, -0) ? 0 : v
  const s = x.toFixed(2)
  return `${x > 0 ? '+' : ''}${s}%`
}

export function fmtNum(v: number | null | undefined, digits = 2): string {
  if (v == null || Number.isNaN(v)) return '—'
  const x = Object.is(v, -0) ? 0 : v
  return x.toFixed(digits)
}

export function fmtShare(v: number | null | undefined, digits = 0): string {
  if (v == null || Number.isNaN(v)) return '—'
  return `${fmtNum(v, digits)}%`
}

export function toneOf(v: number | null | undefined): string {
  if (v == null) return 'text-muted'
  return v > 0 ? 'text-bull' : v < 0 ? 'text-bear' : 'text-muted'
}

export interface SignalRow extends EtfSignal { /* 一行 = 一个 (形态,H,主题) */ }

export function allSignalRows(snap: EtfSignalsSnapshot): SignalRow[] {
  return TIER_ORDER.flatMap(t => snap.signals[t] ?? [])
}

export function filterSignals(
  rows: SignalRow[],
  opts: { category: 'all' | 'broad' | 'sector'; query: string },
): SignalRow[] {
  const q = opts.query.trim().toLowerCase()
  return rows.filter(r => {
    if (opts.category !== 'all' && r.category !== opts.category) return false
    if (!q) return true
    const hay = `${r.theme} ${r.exec.name} ${r.exec.symbol} ${r.pattern_cn} ${r.reasons.join(' ')} ${r.reasons.map(reasonLabel).join(' ')}`.toLowerCase()
    return hay.includes(q)
  })
}

export function groupByTier(rows: SignalRow[]): Record<EtfTier, SignalRow[]> {
  const out: Record<EtfTier, SignalRow[]> = { executable: [], candidate: [], avoid: [], watch: [] }
  for (const r of rows) out[r.tier].push(r)
  return out
}

export function overview(snap: EtfSignalsSnapshot, rows?: SignalRow[]) {
  const source = rows ?? allSignalRows(snap)
  const counts = Object.fromEntries(
    TIER_ORDER.map(t => [t, source.filter(r => r.tier === t).length]),
  ) as Record<EtfTier, number>
  return {
    counts,
    total: source.length,
    universe: snap.universe_count,
    themes: snap.theme_count,
  }
}

export function filterListing(
  rows: EtfListingRow[],
  opts: { category: 'all' | 'broad' | 'sector'; query: string },
): EtfListingRow[] {
  const q = opts.query.trim().toLowerCase()
  return rows.filter(x => {
    if (opts.category !== 'all' && x.category !== opts.category) return false
    if (!q) return true
    return `${x.symbol} ${x.name} ${x.theme}`.toLowerCase().includes(q)
  })
}

/** 基线轮次明细 → 表行 */
export function baselineCycleRows(bl: NonNullable<EtfSignal['baseline']>): Array<{ cycle: string; mean: number | null; days: number; n: number }> {
  return Object.entries(bl.cycles ?? {}).map(([cycle, v]) => ({ cycle, mean: v[0], days: v[1], n: v[2] }))
}

/** 基线状态明细 → 表行 */
export function baselineStateRows(bl: NonNullable<EtfSignal['baseline']>): Array<{ state: string; mean: number | null; days: number; n: number; t: number | null }> {
  return Object.entries(bl.states ?? {}).map(([state, v]) => ({ state, mean: v[0], days: v[1], n: v[2], t: v[3] ?? null }))
}
