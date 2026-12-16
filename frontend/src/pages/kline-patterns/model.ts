import type { K3Cell, K3ChipStat, K3LatestSignal, K3Pattern, K3Snapshot, K3Usage } from '@/lib/api'

export type K3Scope = 'recent_small' | 'history_small' | 'all'
export type K3FamilyFilter = 'all' | 'classic' | 'vocab' | 'grammar'
export type K3SortKey = 'mean' | 'delta' | 'n' | 'hist' | 'cn'

export interface K3Row {
  pattern: K3Pattern
  cell: K3Cell
}

export const USAGE_META: Record<K3Usage, {
  label: string
  tone: 'accent' | 'warn' | 'danger' | 'neutral'
  hint: string
}> = {
  buy: {
    label: '买点观察',
    tone: 'accent',
    hint: '近 3 月 n≥3、≥2 事件日、均值>0 且后半段>0；历史全样本 t≥1.5 且轮次正≥60%，或当前状态均值>0 且状态 t≥1.5、状态日≥60。仍需前向确认。',
  },
  turn: {
    label: '转折观察',
    tone: 'warn',
    hint: '历史显著为负（t≤−2）但近 3 月转正且无正向历史/状态背景——与负向持续性相反，只作逆势异动，不并入正向建筑块。',
  },
  avoid: {
    label: '风险回避',
    tone: 'danger',
    hint: '近 3 月（n≥3、≥2 日）为负且后半段不高于 0，并有历史显著负（t≤−2）或近期强负（n≥8、≥3 日、t≤−1.5）；或历史显著负且近 3 月无正向证据（含无信号）。',
  },
  watch: {
    label: '只观察',
    tone: 'neutral',
    hint: '样本/独立日不足、后半段未确认、无显著历史或状态背景、基线缺失等；只记录，不构成买点。',
  },
}

export const USAGE_ORDER: Record<K3Usage, number> = { buy: 0, turn: 1, avoid: 2, watch: 3 }

export const REASON_LABEL: Record<string, string> = {
  history_full_confirmed: '全样本显著+轮次确认',
  history_state_confirmed: '状态条件显著确认',
  historical_negative_rebound: '历史显著负→近期转正（逆势）',
  recent_negative_hist_neg: '近期负+历史显著负',
  recent_negative_strong: '近期强负',
  historical_negative_no_reverse: '历史显著负且近期无正向证据',
  baseline_missing: '基线缺失',
  baseline_overlap: '基线重叠被拒',
  insufficient_recent: '近期样本/独立日不足',
  half2_unconfirmed: '后半段未确认',
  weak_history: '缺显著正向背景',
  half2_rebound: '后半段转正（证据混合）',
  recent_negative_unconfirmed: '近期负但未达回避门槛',
  no_edge: '无明确证据',
}

export function reasonLabel(code: string | null | undefined): string {
  if (!code) return '—'
  return REASON_LABEL[code] ?? code
}

export const FAMILY_LABEL: Record<K3Pattern['family'], string> = {
  classic: '经典',
  vocab: '阴阳',
  grammar: '语法',
}

export function cellOf(pattern: K3Pattern, board: number, horizon: number): K3Cell | null {
  return pattern.boards[String(board)]?.horizons[String(horizon)] ?? null
}

export function allRows(snapshot: K3Snapshot, board: number, horizon: number): K3Row[] {
  const out: K3Row[] = []
  for (const pattern of snapshot.patterns) {
    const cell = cellOf(pattern, board, horizon)
    if (cell) out.push({ pattern, cell })
  }
  return out
}

export function filterRows(
  rows: K3Row[],
  opts: { scope?: K3Scope; family?: K3FamilyFilter; query?: string } = {},
): K3Row[] {
  const q = (opts.query ?? '').trim().toLowerCase()
  return rows.filter(({ pattern, cell }) => {
    if (opts.scope === 'recent_small' && !cell.recent_small) return false
    if (opts.scope === 'history_small' && cell.baseline?.history_small !== true) return false
    if (opts.family && opts.family !== 'all' && pattern.family !== opts.family) return false
    if (q) {
      const hay = `${pattern.cn} ${pattern.code} ${pattern.definition}`.toLowerCase()
      if (!hay.includes(q)) return false
    }
    return true
  })
}

function sortableValue(row: K3Row, key: K3SortKey): number | string | null {
  const c = row.cell
  if (key === 'mean') return c.mean
  if (key === 'delta') return c.delta
  if (key === 'n') return c.n
  if (key === 'hist') return c.baseline?.mean ?? null
  return row.pattern.cn
}

/** 排序：数值列的空值永远沉底；同值按组合名稳定排序，避免切换方向时抖动。 */
export function sortRows(rows: K3Row[], key: K3SortKey, dir: 'asc' | 'desc'): K3Row[] {
  const sign = dir === 'asc' ? 1 : -1
  return [...rows].sort((a, b) => {
    if (key === 'cn') return sign * a.pattern.cn.localeCompare(b.pattern.cn, 'zh')
    const va = sortableValue(a, key)
    const vb = sortableValue(b, key)
    if (va == null && vb == null) return a.pattern.cn.localeCompare(b.pattern.cn, 'zh')
    if (va == null) return 1
    if (vb == null) return -1
    if (va !== vb) return sign * (Number(va) - Number(vb))
    return a.pattern.cn.localeCompare(b.pattern.cn, 'zh')
  })
}

export function overview(rows: K3Row[]): {
  total: number
  active: number
  recentSmall: number
  historySmall: number
  buy: number
  turn: number
  avoid: number
  watch: number
} {
  const counts = { buy: 0, turn: 0, avoid: 0, watch: 0 }
  let active = 0
  let recentSmall = 0
  let historySmall = 0
  for (const { cell } of rows) {
    counts[cell.usage] += 1
    if (cell.n > 0) active += 1
    if (cell.recent_small) recentSmall += 1
    if (cell.baseline?.history_small) historySmall += 1
  }
  return { total: rows.length, active, recentSmall, historySmall, ...counts }
}

/** 买点/回避建筑块：按可读的强度排序，限制面板长度。 */
export function buildingLists(rows: K3Row[]): {
  buy: K3Row[]
  turn: K3Row[]
  avoid: K3Row[]
  latestHits: K3Row[]
} {
  const byMeanDesc = (a: K3Row, b: K3Row) =>
    (b.cell.mean ?? -Infinity) - (a.cell.mean ?? -Infinity)
  const buy = rows.filter(r => r.cell.usage === 'buy').sort(byMeanDesc)
  const turn = rows.filter(r => r.cell.usage === 'turn').sort(byMeanDesc)
  // 回避：近 3 月越负越靠前；近 3 月无样本时用历史全样本均值兜底
  const avoidKey = (r: K3Row) => r.cell.mean ?? r.cell.baseline?.mean ?? 0
  const avoid = rows.filter(r => r.cell.usage === 'avoid')
    .sort((a, b) => avoidKey(a) - avoidKey(b))
  const latestHits = rows
    .filter(r => r.cell.usage !== 'watch')
    .sort((a, b) => USAGE_ORDER[a.cell.usage] - USAGE_ORDER[b.cell.usage] ||
      a.pattern.cn.localeCompare(b.pattern.cn, 'zh'))
  return { buy, turn, avoid, latestHits }
}

export function latestSignalOf(
  snapshot: K3Snapshot,
  code: string,
  board: number,
): K3LatestSignal | null {
  return snapshot.latest_signals[code]?.[String(board)] ?? null
}

export function fmtExc(v: number | null | undefined, digits = 2): string {
  if (v == null || Number.isNaN(v)) return '—'
  return `${v >= 0 ? '+' : ''}${(v * 100).toFixed(digits)}%`
}

export function fmtNum(v: number | null | undefined, digits = 1): string {
  if (v == null || Number.isNaN(v)) return '—'
  return v.toFixed(digits)
}

/** 往返成本展示统一从 snapshot.cost_rt 派生，避免前后端两套数字。 */
export function costBp(costRt: number): string {
  const bp = costRt * 10000
  const text = Number.isInteger(bp) ? bp.toFixed(0) : bp.toFixed(1)
  return `${text}bp`
}

export function costPp(costRt: number): string {
  return `${(costRt * 100).toFixed(2)}pp`
}

export function fmtSigned(v: number | null | undefined, digits = 2): string {
  if (v == null || Number.isNaN(v)) return '—'
  return `${v >= 0 ? '+' : ''}${v.toFixed(digits)}`
}

export function toneOf(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return 'text-muted'
  if (v > 0) return 'text-bull'
  if (v < 0) return 'text-bear'
  return 'text-foreground'
}

export const CHIP_BAND_LABEL: Record<string, string> = {
  ice: '冰点', cool: '冷清', mid: '中性', warm: '活跃', hot: '过热',
}

export function chipBandLabel(key: string | null | undefined): string {
  if (!key) return '—'
  return CHIP_BAND_LABEL[key] ?? key
}

export const VOLUME_LABEL: Record<string, string> = {
  up: '放量递增', down: '缩量递减', peak: '先放后缩', trough: '先缩后放', flat: '平量/温和',
}

export function volumeLabel(key: string | null | undefined): string {
  if (!key) return '—'
  return VOLUME_LABEL[key] ?? key
}

/** 当前筹码档（成交额 3 年分位档）下的条件统计；没有基线或该档无数据返回 null，不补 0。 */
export function chipStatOf(row: K3Row): K3ChipStat | null {
  const b = row.cell.baseline
  if (!b) return null
  const band = b.chip_band
  if (band && b.chips && b.chips[band]) return b.chips[band]
  if (b.chip_n) {
    return [
      b.chip_mean ?? null, b.chip_days ?? 0, b.chip_n, b.chip_t ?? null,
      b.chip_pos_cycles ?? 0, b.chip_n_cycles ?? 0,
    ]
  }
  return null
}

/** 筹码阶段表的排序：当前档条件均值降序，空值永远沉底；同值按组合名稳定排序。 */
export function sortRowsByChip(rows: K3Row[], dir: 'asc' | 'desc' = 'desc'): K3Row[] {
  const sign = dir === 'asc' ? 1 : -1
  return [...rows].sort((a, b) => {
    const va = chipStatOf(a)?.[0] ?? null
    const vb = chipStatOf(b)?.[0] ?? null
    if (va == null && vb == null) return a.pattern.cn.localeCompare(b.pattern.cn, 'zh')
    if (va == null) return 1
    if (vb == null) return -1
    if (va !== vb) return sign * (va - vb)
    return a.pattern.cn.localeCompare(b.pattern.cn, 'zh')
  })
}

export type K3StockPool = 'buy' | 'turn' | 'avoid'

export interface K3StockPattern {
  code: string
  cn: string
  definition: string
}

/** 股票标的中心视图的一行：同一标的命中的多个组合按用法归档、报价来自最新交易日快照。 */
export interface K3StockRow {
  symbol: string
  name: string
  board: number
  close: number | null
  changePct: number | null
  amountYi: number | null
  turnoverRate: number | null
  /** 最新交易日 3 根成交额比例关系（up/down/peak/trough/flat） */
  volClass: string | null
  buy: K3StockPattern[]
  turn: K3StockPattern[]
  avoid: K3StockPattern[]
}

/**
 * 把「组合 → 命中股票」翻成「股票 → 命中组合」。
 * 只收非 watch 的组合（买点/转折/回避池）；最新交易日信号缺 symbols 时回退 examples（老快照兼容）。
 */
export function stockRows(snapshot: K3Snapshot, board: number, horizon: number): K3StockRow[] {
  const map = new Map<string, K3StockRow>()
  const bKey = String(board)
  for (const pattern of snapshot.patterns) {
    const cell = cellOf(pattern, board, horizon)
    if (!cell || cell.usage === 'watch') continue
    const sig = snapshot.latest_signals[pattern.code]?.[bKey]
    if (!sig) continue
    const syms = sig.symbols && sig.symbols.length > 0
      ? sig.symbols
      : sig.examples.map(e => e.symbol)
    if (syms.length === 0) continue
    const def: K3StockPattern = { code: pattern.code, cn: pattern.cn, definition: pattern.definition }
    for (const symbol of syms) {
      let row = map.get(symbol)
      if (!row) {
        const q = snapshot.latest_quotes?.[symbol]
        const ex = sig.examples.find(e => e.symbol === symbol)
        row = {
          symbol,
          name: q?.name ?? ex?.name ?? symbol,
          board: q?.board ?? board,
          close: q?.close ?? null,
          changePct: q?.change_pct ?? null,
          amountYi: q?.amount_yi ?? null,
          turnoverRate: q?.turnover_rate ?? null,
          volClass: q?.volume_class ?? null,
          buy: [], turn: [], avoid: [],
        }
        map.set(symbol, row)
      }
      row[cell.usage].push(def)
    }
  }
  return [...map.values()].sort((a, b) => a.symbol.localeCompare(b.symbol))
}

export function stockPoolOf(row: K3StockRow, pool: K3StockPool): K3StockPattern[] {
  return row[pool]
}

/** 多空信号并存：同一标的既命中正向池（买点/转折）又命中回避池。 */
export function hasStockConflict(row: K3StockRow): boolean {
  return row.avoid.length > 0 && (row.buy.length > 0 || row.turn.length > 0)
}

export function fmtAmountYi(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return '—'
  return `${v >= 100 ? v.toFixed(0) : v.toFixed(2)}亿`
}

export function fmtTurnover(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return '—'
  return `${v.toFixed(2)}%`
}

export function latestExamplesText(signal: K3LatestSignal | null, cap = 3): string {
  if (!signal || signal.examples.length === 0) return ''
  const shown = signal.examples.slice(0, cap).map(e => `${e.symbol} ${e.name}`).join(' · ')
  return signal.count > cap ? `${shown} · +${signal.count - cap}` : shown
}
