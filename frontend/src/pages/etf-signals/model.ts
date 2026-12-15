import type { EtfSignal, EtfSignalsSnapshot, EtfTier, EtfListingRow } from '@/lib/api'

export type { EtfSignal, EtfSignalsSnapshot, EtfTier, EtfListingRow }

export const TIER_ORDER: EtfTier[] = ['executable', 'candidate', 'avoid', 'watch']

export const TIER_META: Record<EtfTier, { label: string; tone: 'accent' | 'warn' | 'danger' | 'neutral'; hint: string }> = {
  executable: {
    label: '可执行信号',
    tone: 'accent',
    hint: '近 3 月双门槛 × 历史基线确认（全样本 t≥2/中位>0/n≥200/日≥50/轮次正≥60%，或当前态 t≥2/状态日≥60）。',
  },
  candidate: {
    label: '候选观察',
    tone: 'warn',
    hint: '近 3 月双门槛但历史证据不足/缺失——未被充分证明的小样本，保留跟踪、不构成买点。',
  },
  avoid: {
    label: '回避候选',
    tone: 'danger',
    hint: '近 3 月为负（后半段≤0）且历史显著负（t≤−2）确认，或近期强负（n≥8、日≥3、t≤−1.5）。',
  },
  watch: {
    label: '观察',
    tone: 'neutral',
    hint: '近 3 月为正但后半段未确认或某一半段无事件；只记录，不构成信号。',
  },
}

export const REASON_LABEL: Record<string, string> = {
  full_confirmed: '历史全样本确认',
  state_confirmed: '历史当前态确认',
  baseline_missing: '基线缺失',
  baseline_overlap: '基线与窗口重叠',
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
  const s = v.toFixed(2)
  return `${v > 0 ? '+' : ''}${s}%`
}

export function fmtNum(v: number | null | undefined, digits = 2): string {
  if (v == null || Number.isNaN(v)) return '—'
  return v.toFixed(digits)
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
    const hay = `${r.theme} ${r.exec.name} ${r.exec.symbol} ${r.pattern_cn} ${r.reasons.join(' ')}`.toLowerCase()
    return hay.includes(q)
  })
}

export function groupByTier(rows: SignalRow[]): Record<EtfTier, SignalRow[]> {
  const out: Record<EtfTier, SignalRow[]> = { executable: [], candidate: [], avoid: [], watch: [] }
  for (const r of rows) out[r.tier].push(r)
  return out
}

export function overview(snap: EtfSignalsSnapshot) {
  const counts = Object.fromEntries(TIER_ORDER.map(t => [t, (snap.signals[t] ?? []).length])) as Record<EtfTier, number>
  return {
    counts,
    total: Object.values(counts).reduce((a, b) => a + b, 0),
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
