/**
 * 形态组合页 —— 3 根 K 线形态 × 生命周期轮次 × 轮内状态 × 近 3 个月小样本趋势。
 *
 * 页面只读后端快照（`/api/kline-patterns`）：历史全样本底牌是慢变量，近 3 个月
 * 周度趋势按数据日按需算好；前端不做跨行聚合，只做筛选、排序和展示。
 * 三条纪律：
 *   1) 小样本不是结论：`watch / turn` 与 `buy` 分开，规则写在页内可复查；
 *   2) 买点与风险回避并排：同一套形态既有正向建筑块，也有反向回避清单；
 *   3) 毛超额与成本分开写：往返成本从 snapshot.cost_rt 派生，在数值上直接减 pp。
 */
import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { BookOpen, Coins, Loader2, RefreshCw, Target, TrendingUp } from 'lucide-react'
import {
  api,
  type K3Cell,
  type K3Snapshot,
} from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { toast } from '@/components/Toast'
import {
  Badge,
  Button,
  Callout,
  PageFrame,
  Panel,
  SearchField,
  SectionHeading,
  Segmented,
  StatStrip,
  Tabs,
} from '@/components/ui'
import { cn } from '@/lib/cn'
import {
  FAMILY_LABEL,
  USAGE_META,
  USAGE_ORDER,
  allRows,
  buildingLists,
  cellOf,
  chipBandLabel,
  costBp,
  costPp,
  filterRows,
  fmtExc,
  fmtNum,
  latestExamplesText,
  latestSignalOf,
  overview,
  reasonLabel,
  sortRows,
  toneOf,
  type K3FamilyFilter,
  type K3Row,
  type K3Scope,
  type K3SortKey,
} from './model'
import { TrendBars, TrendLegend, TrendSparkline } from './Trend'
import { ChipStageView } from './ChipStage'

type Tab = 'trend' | 'building' | 'handbook' | 'chip'

const BOARD_FALLBACK = [
  { id: 0, name: '主板' },
  { id: 1, name: '创业板' },
  { id: 2, name: '科创板' },
  { id: 3, name: '北交所' },
]

const HORIZON_OPTIONS = [3, 5, 10, 20]

const SORT_DEFAULT_DIR: Record<K3SortKey, 'asc' | 'desc'> = {
  mean: 'desc', delta: 'desc', n: 'desc', hist: 'desc', cn: 'asc',
}

function usageBadge(cell: K3Cell, variant: 'soft' | 'dot' = 'dot') {
  const meta = USAGE_META[cell.usage]
  const missing = cell.reason === 'baseline_missing' || cell.reason === 'baseline_overlap'
  return (
    <Badge
      tone={missing ? 'warn' : meta.tone}
      variant={variant}
      title={cell.reason ? `${meta.hint}｜原因：${reasonLabel(cell.reason)}` : meta.hint}
    >
      {missing ? reasonLabel(cell.reason) : meta.label}
    </Badge>
  )
}

function boardName(snapshot: K3Snapshot, board: number): string {
  return snapshot.boards.find(b => b.id === board)?.name ?? String(board)
}

/** 表格排序表头：点击切列/方向，空值永远沉底（model.sortRows）。 */
function SortTh({
  k, label, sort, onSort, className,
}: {
  k: K3SortKey
  label: string
  sort: { key: K3SortKey; dir: 'asc' | 'desc' }
  onSort: (k: K3SortKey) => void
  className?: string
}) {
  const on = sort.key === k
  return (
    <th className={cn('whitespace-nowrap px-2 py-2 text-right font-medium', className)}>
      <button
        type="button"
        onClick={() => onSort(k)}
        className={cn(
          'inline-flex items-center gap-0.5 rounded px-0.5 transition-colors hover:text-foreground',
          on ? 'text-foreground' : 'text-muted',
        )}
        title="点击切换排序"
      >
        {label}
        {on && <span aria-hidden className="font-mono text-[10px]">{sort.dir === 'desc' ? '↓' : '↑'}</span>}
      </button>
    </th>
  )
}

function DetailPanel({
  snapshot, row, board, horizon,
}: { snapshot: K3Snapshot; row: K3Row; board: number; horizon: number }) {
  const { pattern, cell } = row
  const b = cell.baseline
  const latest = latestSignalOf(snapshot, pattern.code, board)
  const bp = costBp(snapshot.cost_rt)
  const pp = costPp(snapshot.cost_rt)
  const items: Array<{ label: string; value: string; tone?: string }> = [
    { label: '近 3 月中位', value: fmtExc(cell.median), tone: toneOf(cell.median) },
    { label: '后半段 Δ', value: fmtExc(cell.delta), tone: toneOf(cell.delta) },
    { label: '历史全样本', value: b ? fmtExc(b.mean) : '—', tone: b ? toneOf(b.mean) : 'text-muted' },
    {
      label: '当前状态均值',
      value: b ? `${fmtExc(b.state_mean)}${b.state_t != null ? ` (t ${fmtNum(b.state_t)})` : ''}` : '—',
      tone: b ? toneOf(b.state_mean) : 'text-muted',
    },
  ]
  return (
    <Panel
      title="周度超额"
      hint={`${pattern.cn} · ${boardName(snapshot, board)} · H${horizon}`}
      actions={usageBadge(cell)}
    >
      <div className="flex items-end justify-between gap-3">
        <div className="min-w-0">
          <div className={cn('font-mono text-[22px] font-semibold leading-none tabular-nums tracking-[-0.02em]', toneOf(cell.mean))}>
            {fmtExc(cell.mean)}
          </div>
          <div className="mt-1 text-[10px] leading-4 text-muted">
            近 3 月日均超额 · 毛值（扣 {bp} 往返成本减 {pp}）
          </div>
        </div>
        <div className="shrink-0 text-right font-mono text-[10px] leading-4 text-muted tabular-nums">
          {cell.n} 次 / {cell.days} 日 / {cell.stocks} 只
        </div>
      </div>
      <div className="mt-1">
        <TrendBars cell={cell} weeks={snapshot.weeks} />
        <TrendLegend />
      </div>
      <dl className="mt-2 grid grid-cols-2 gap-x-4 gap-y-2 border-t border-border/60 pt-2">
        {items.map(it => (
          <div key={it.label}>
            <dt className="text-[10px] leading-4 text-muted">{it.label}</dt>
            <dd className={cn('font-mono text-[12px] tabular-nums', it.tone ?? 'text-foreground')}>{it.value}</dd>
          </div>
        ))}
      </dl>
      {b && b.chips && Object.keys(b.chips).length > 0 && (() => {
        const bands = (snapshot.chip_bands && snapshot.chip_bands.length > 0)
          ? snapshot.chip_bands
          : Object.keys(b.chips).map(k => ({ key: k, label: chipBandLabel(k), lo: 0, hi: 0 }))
        return (
          <div className="mt-2 border-t border-border/60 pt-2">
            <div className="flex items-center justify-between text-[10px] leading-4 text-muted">
              <span>筹码档条件均值 · 历史全样本 · 成交额 3 年分位</span>
              <span>当前 {chipBandLabel(b.chip_band ?? snapshot.chip_band)}</span>
            </div>
            <div className="mt-1 grid grid-cols-5 gap-1">
              {bands.filter(band => b.chips?.[band.key]).map(band => {
                const st = b.chips![band.key]
                const on = band.key === b.chip_band
                return (
                  <div
                    key={band.key}
                    className={cn(
                      'rounded-chip border px-1 py-0.5 text-center',
                      on ? 'border-accent/50 bg-accent/[0.06]' : 'border-border/60',
                    )}
                    title={`${band.label}档 · ${st[2]} 次 / ${st[1]} 事件日 · 轮次正 ${st[4]}/${st[5]}`}
                  >
                    <div className="text-[10px] leading-4 text-muted">{band.label}</div>
                    <div className={cn('font-mono text-[11px] tabular-nums', toneOf(st[0]))}>{fmtExc(st[0])}</div>
                    <div className="font-mono text-[10px] leading-4 tabular-nums text-muted">{st[2]}次 · t{fmtNum(st[3])}</div>
                  </div>
                )
              })}
            </div>
            {b.state_chip && (
              <div className="mt-1.5 font-mono text-[10px] leading-4 tabular-nums text-muted">
                当前状态×档（{snapshot.lifecycle.state_cn} × {chipBandLabel(b.chip_band)}）：
                {fmtExc(b.state_chip[0])} · 事件日 {b.state_chip[1]} · n {b.state_chip[2]} · t {fmtNum(b.state_chip[3])}
              </div>
            )}
          </div>
        )
      })()}
      <div className="mt-2 border-t border-border/60 pt-2 text-[11px] leading-[1.65] text-secondary">
        {pattern.definition}
      </div>
      <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-0.5 font-mono text-[10px] tabular-nums text-muted">
        {b && (
          <>
            <span>历史 n={b.n}</span>
            <span>t={fmtNum(b.t)}</span>
            <span>轮次正 {b.pos_cycles}/{b.n_cycles}</span>
            <span>当前态事件日 {b.state_days}</span>
            {b.state_t != null && <span>状态 t {fmtNum(b.state_t)}</span>}
          </>
        )}
        <span>原因 {reasonLabel(cell.reason)}</span>
        <span>近3月小样本 {cell.recent_small ? '是' : '否'}（n≤30）</span>
      </div>
      {latest && latest.count > 0 && (
        <div className="mt-2 rounded-chip border border-border/70 bg-elevated/40 px-2 py-1.5 text-[10px] leading-4 text-secondary">
          <span className="font-medium text-foreground">最新交易日命中 {latest.count} 只</span>
          <span className="ml-2 text-muted">{latestExamplesText(latest, 4)}</span>
        </div>
      )}
    </Panel>
  )
}

function BuildingItem({
  snapshot, row, board, onOpen,
}: { snapshot: K3Snapshot; row: K3Row; board: number; onOpen: (code: string) => void }) {
  const { pattern, cell } = row
  const b = cell.baseline
  const meta = USAGE_META[cell.usage]
  const latest = latestSignalOf(snapshot, pattern.code, board)
  return (
    <button
      type="button"
      onClick={() => onOpen(pattern.code)}
      title={`${pattern.definition}\n点击看周度趋势`}
      className="block w-full border-b border-border/60 py-2 text-left transition-colors last:border-0 hover:bg-elevated/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/30"
    >
      <div className="flex items-center gap-1.5">
        <span className="truncate text-[12px] font-medium text-foreground">{pattern.cn}</span>
        <Badge tone={meta.tone} variant="dot" title={meta.hint}>{meta.label}</Badge>
        <span className="text-[10px] text-muted">{FAMILY_LABEL[pattern.family]}</span>
        {latest && latest.count > 0 && (
          <span className="ml-auto shrink-0 font-mono text-[10px] tabular-nums text-accent">
            今日 {latest.count} 只
          </span>
        )}
      </div>
      <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 font-mono text-[10px] tabular-nums text-secondary">
        <span>近3月 <span className={toneOf(cell.mean)}>{fmtExc(cell.mean)}</span></span>
        <span className="text-muted">· {cell.n}次/{cell.days}日</span>
        <span className="text-muted">· Δ <span className={toneOf(cell.delta)}>{fmtExc(cell.delta)}</span></span>
        <span className="text-muted">· 历史 {b ? fmtExc(b.mean) : '—'} {b ? `(t ${fmtNum(b.t)})` : ''}</span>
        {b && (
          <span className="text-muted">
            · 轮 {b.pos_cycles}/{b.n_cycles} · 状态 {fmtExc(b.state_mean)}
            {b.state_t != null ? ` (t ${fmtNum(b.state_t)})` : ''}
          </span>
        )}
      </div>
      {latest && latest.count > 0 && (
        <div className="mt-0.5 truncate font-mono text-[10px] leading-4 text-muted">
          {latestExamplesText(latest, 3)}
        </div>
      )}
    </button>
  )
}

function BuildingView({
  snapshot, board, horizon, rows, onOpen,
}: {
  snapshot: K3Snapshot
  board: number
  horizon: number
  rows: K3Row[]
  onOpen: (code: string) => void
}) {
  const lists = useMemo(() => buildingLists(rows), [rows])
  const hitRows = useMemo(() => lists.latestHits
    .map(r => ({ row: r, sig: latestSignalOf(snapshot, r.pattern.code, board) }))
    .filter(x => (x.sig?.count ?? 0) > 0)
    .sort((a, b) => USAGE_ORDER[a.row.cell.usage] - USAGE_ORDER[b.row.cell.usage] ||
      (b.sig?.count ?? 0) - (a.sig?.count ?? 0)), [lists, snapshot, board])
  const totalHitStocks = hitRows.reduce((s, x) => s + (x.sig?.count ?? 0), 0)
  return (
    <div className="space-y-5">
      <StatStrip
        divider
        items={[
          { label: '买点观察', value: lists.buy.length, sub: '显著正向背景 · 近3月 n≥3 转正' },
          { label: '转折观察', value: lists.turn.length, sub: '历史显著负 · 近3月转正（逆势，待验证）' },
          { label: '风险回避', value: lists.avoid.length, sub: '近3月为负或有历史负向支持', tone: lists.avoid.length ? 'danger' : 'neutral' },
          {
            label: '今日命中组合', value: hitRows.length,
            sub: `${snapshot.as_of} 收盘 · ${totalHitStocks} 只次 · 未计次日成交`,
          },
        ]}
      />

      <Callout tone="neutral" title="分层规则（后端 k3_snapshot._classify 统一计算，页面不重算）">
        <span className="text-foreground">买点观察</span>：近 3 月 n≥3、≥2 个事件日、日均超额 &gt;0 且后半段 &gt;0；且正向背景成立——历史全样本 mean&gt;0、t≥1.5、轮次正≥60%，或当前状态 mean&gt;0、状态 t≥1.5、状态事件日≥60；
        {' '}<span className="text-foreground">转折观察</span>：历史显著负（t≤−2）但近 3 月转正且无正向背景——只作逆势异动观察，不并入正向建筑块；
        {' '}<span className="text-foreground">风险回避</span>：近 3 月（n≥3、≥2 日）为负且后半段≤0，并有历史显著负或近期强负（n≥8、≥3 日、t≤−1.5）；或历史显著负且近 3 月无正向证据（含无信号）。
        其余归入「只观察」（基线缺失/重叠单列原因码「基线缺失」「基线重叠被拒」，不冒充无证据）。门槛只看证据强度，不是收益承诺；n≤30 才叫小样本，卡片直接标 n / 事件日 / 状态均值与状态 t。
      </Callout>

      <div className="grid gap-3 xl:grid-cols-2">
        <Panel title="买点观察" hint={`buy ${lists.buy.length} · turn ${lists.turn.length}`} actions={<Target className="h-3.5 w-3.5 text-accent" />}>
          {(lists.buy.length + lists.turn.length) === 0 ? (
            <p className="py-3 text-[11px] leading-[1.7] text-muted">
              当前板块/H 没有达到规则的买点观察项。宁可空着，也不把「证据不足」写成买点。
            </p>
          ) : (
            <>
              {lists.buy.slice(0, 10).map(r => (
                <BuildingItem key={`b-${r.pattern.code}`} snapshot={snapshot} row={r} board={board} onOpen={onOpen} />
              ))}
              {lists.turn.slice(0, 6).map(r => (
                <BuildingItem key={`t-${r.pattern.code}`} snapshot={snapshot} row={r} board={board} onOpen={onOpen} />
              ))}
              {(lists.buy.length > 10 || lists.turn.length > 6) && (
                <p className="pt-2 text-[10px] leading-4 text-muted">
                  按近 3 月超额列前 10 / 前 6；完整清单在「形态手册」按用法查。
                </p>
              )}
            </>
          )}
        </Panel>
        <Panel title="风险回避" hint={`avoid ${lists.avoid.length}`} actions={<Badge tone="danger" variant="dot">负超额≠可做空</Badge>}>
          {lists.avoid.length === 0 ? (
            <p className="py-3 text-[11px] leading-[1.7] text-muted">当前板块/H 没有达到回避规则的组合。</p>
          ) : (
            <>
              {lists.avoid.slice(0, 10).map(r => (
                <BuildingItem key={`a-${r.pattern.code}`} snapshot={snapshot} row={r} board={board} onOpen={onOpen} />
              ))}
              {lists.avoid.length > 10 && (
                <p className="pt-2 text-[10px] leading-4 text-muted">
                  按近 3 月超额从最负起列前 10；A 股做空受限，这里用于回避追买/持仓检查，不是空头收益承诺。
                </p>
              )}
            </>
          )}
        </Panel>
      </div>

      <Panel
        title={`最新交易日命中 · ${snapshot.as_of}`}
        hint={`${boardName(snapshot, board)} · H${horizon} · 收盘形态，未计次日开盘涨停与 ${costBp(snapshot.cost_rt)} 成本`}
        flush
      >
        {hitRows.length === 0 ? (
          <p className="p-3 text-[11px] leading-4 text-muted">
            最新交易日，买点/转折/回避池在这些形态上没有命中。
          </p>
        ) : (
          <div className="max-h-[420px] overflow-auto">
            <table className="w-full min-w-[820px] border-collapse text-[11px]">
              <thead className="sticky top-0 z-10 bg-surface/95 backdrop-blur">
                <tr className="text-[10px] tracking-[0.06em] text-muted">
                  <th className="px-2 py-2 text-left font-medium">组合</th>
                  <th className="px-2 py-2 text-left font-medium">用法</th>
                  <th className="px-2 py-2 text-right font-medium">今日只数</th>
                  <th className="px-2 py-2 text-left font-medium">示例（简称/代码）</th>
                  <th className="px-2 py-2 text-right font-medium">近3月</th>
                  <th className="px-2 py-2 text-right font-medium">历史全样本</th>
                </tr>
              </thead>
              <tbody>
                {hitRows.map(({ row, sig }) => {
                  const { pattern, cell } = row
                  const b = cell.baseline
                  return (
                    <tr
                      key={`hit-${pattern.code}`}
                      className="cursor-pointer border-t border-border/60 transition-colors hover:bg-elevated/50"
                      onClick={() => onOpen(pattern.code)}
                      title={pattern.definition}
                    >
                      <td className="px-2 py-1.5">
                        <div className="font-medium text-foreground">{pattern.cn}</div>
                        <div className="text-[10px] text-muted">{FAMILY_LABEL[pattern.family]} · {pattern.code}</div>
                      </td>
                      <td className="px-2 py-1.5">{usageBadge(cell)}</td>
                      <td className="px-2 py-1.5 text-right font-mono tabular-nums text-accent">{sig?.count ?? 0}</td>
                      <td className="max-w-[280px] truncate px-2 py-1.5 font-mono text-[10px] text-muted">
                        {latestExamplesText(sig, 4)}
                      </td>
                      <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', toneOf(cell.mean))}>
                        {fmtExc(cell.mean)}
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono tabular-nums text-secondary">
                        {b ? `${fmtExc(b.mean)} · t ${fmtNum(b.t)}` : '—'}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </div>
  )
}

export function KlinePatterns() {
  const [tab, setTab] = useState<Tab>('trend')
  const [board, setBoard] = useState(0)
  const [horizon, setHorizon] = useState(5)
  const [scope, setScope] = useState<K3Scope>('recent_small')
  const [family, setFamily] = useState<K3FamilyFilter>('all')
  const [query, setQuery] = useState('')
  const [sort, setSort] = useState<{ key: K3SortKey; dir: 'asc' | 'desc' }>(
    { key: 'mean', dir: 'desc' },
  )
  const [selected, setSelected] = useState<string | null>(null)

  const qc = useQueryClient()
  const q = useQuery({
    queryKey: QK.klinePatterns,
    queryFn: () => api.klinePatterns(),
    staleTime: 5 * 60_000,
    retry: false,
  })
  const refresh = useMutation({
    mutationFn: () => api.refreshKlinePatterns(),
    onSuccess: data => {
      qc.setQueryData(QK.klinePatterns, data)
      toast('形态快照已按最新数据重建')
    },
    onError: err => {
      toast(err instanceof Error ? err.message : '重建形态快照失败', 'error')
    },
  })

  const snapshot = q.data
  const rows = useMemo(
    () => (snapshot ? allRows(snapshot, board, horizon) : []),
    [snapshot, board, horizon],
  )
  const stats = useMemo(() => overview(rows), [rows])
  const trendRows = useMemo(() => {
    const filtered = filterRows(rows, { scope, query })
    return sortRows(filtered, sort.key, sort.dir)
  }, [rows, scope, query, sort])
  const trendStats = useMemo(() => overview(trendRows), [trendRows])
  const handbookRows = useMemo(
    () => sortRows(filterRows(rows, { family, query }), 'cn', 'asc'),
    [rows, family, query],
  )
  const activeRow = useMemo(
    () => trendRows.find(r => r.pattern.code === selected) ?? trendRows[0] ?? null,
    [trendRows, selected],
  )

  const onSort = (key: K3SortKey) => {
    setSort(prev => prev.key === key
      ? { key, dir: prev.dir === 'desc' ? 'asc' : 'desc' }
      : { key, dir: SORT_DEFAULT_DIR[key] })
  }
  /** 跨 tab 跳转：清掉搜索，并把范围放宽到包含目标组合，避免 activeRow 回退到第一行。 */
  const openInTrend = (code: string) => {
    setQuery('')
    const target = snapshot?.patterns.find(p => p.code === code) ?? null
    const cell = target ? cellOf(target, board, horizon) : null
    const visible = scope === 'all'
      || (scope === 'recent_small' && cell?.recent_small === true)
      || (scope === 'history_small' && cell?.baseline?.history_small === true)
    if (!visible) setScope('all')
    setSelected(code)
    setTab('trend')
  }

  const baseFrame = {
    title: '形态组合',
    eyebrow: '形态组合 · 3 根 K 线 × 生命周期 × 状态 × 筹码阶段',
    subtitle: '先看历史把谁证伪，再看近 3 个月小样本往哪走。正超额相对同板块可交易池，毛值另标往返成本。',
    width: 'wide' as const,
  }

  if (q.isLoading) {
    return (
      <PageFrame {...baseFrame}>
        <div className="flex min-h-[240px] flex-col items-center justify-center gap-3 text-muted">
          <Loader2 className="h-5 w-5 animate-spin text-accent" />
          <div className="text-[11px] leading-5">
            按最新数据日计算近 3 个月形态趋势（首次约 1 秒；无定时任务，按需缓存）
          </div>
        </div>
      </PageFrame>
    )
  }
  if (q.isError || !snapshot) {
    return (
      <PageFrame {...baseFrame}>
        <Callout tone="danger" title="读取失败">
          {q.error instanceof Error ? q.error.message : '形态组合快照不可用'}
          <div className="mt-1 text-muted">
            数据不足时先到「数据」页同步日 K；若只想手动重算，可调用 POST /api/kline-patterns/refresh。
          </div>
        </Callout>
      </PageFrame>
    )
  }

  const boards = snapshot.boards.length ? snapshot.boards : BOARD_FALLBACK
  const matured = snapshot.matured_through[String(horizon)]
  const lifecycle = snapshot.lifecycle
  const completeCycles = snapshot.complete_cycles ?? []
  const partialCycles = snapshot.partial_cycles ?? []
  const cycleSpan = completeCycles.length
    ? `#${completeCycles[0]}–#${completeCycles[completeCycles.length - 1]}（${completeCycles.length} 轮）`
    : '—'
  const partialText = partialCycles.length ? partialCycles.map(c => `#${c}`).join('、') : '—'
  const refreshBtn = (
    <Button
      icon={refresh.isPending ? Loader2 : RefreshCw}
      variant="outline"
      onClick={() => refresh.mutate()}
      disabled={refresh.isPending}
      title="按当前数据强制重建快照（平时按数据日自动命中缓存，无定时任务）"
    >
      {refresh.isPending ? '重建中…' : '重建快照'}
    </Button>
  )

  return (
    <PageFrame
      {...baseFrame}
      subtitle={`先看历史把谁证伪，再看近 3 个月小样本往哪走。正超额相对同板块可交易池，毛值另标往返成本（${costBp(snapshot.cost_rt)}）。`}
      meta={(
        <>
          <span className="font-mono tabular-nums">数据 {snapshot.as_of}</span>
          <span aria-hidden className="text-border">·</span>
          <span className="font-mono tabular-nums">{snapshot.window.start} → {snapshot.window.end}（{snapshot.window.trading_days}日）</span>
          <span aria-hidden className="text-border">·</span>
          <span className="font-mono tabular-nums">H{horizon} 成熟至 {matured ?? '—'}</span>
          <span aria-hidden className="text-border">·</span>
          <span>生命周期 #{lifecycle.cycle ?? '—'} {lifecycle.state_cn}</span>
          {snapshot.chip?.available && snapshot.chip.now && (
            <>
              <span aria-hidden className="text-border">·</span>
              <span className="font-mono tabular-nums">
                筹码 {chipBandLabel(snapshot.chip_band)}
                {snapshot.chip.now.amount_pct != null ? ` ${(snapshot.chip.now.amount_pct * 100).toFixed(0)}%分位` : ''}
                {snapshot.chip.now.shrink != null ? ` · 量能${snapshot.chip.now.shrink.toFixed(2)}×` : ''}
                {snapshot.chip.now.cum_turn_since_top != null ? ` · 自顶换手${snapshot.chip.now.cum_turn_since_top.toFixed(2)}次` : ''}
              </span>
            </>
          )}
          {snapshot.baseline_as_of && (
            <>
              <span aria-hidden className="text-border">·</span>
              <span className="font-mono tabular-nums">
                历史基线 {snapshot.baseline_as_of}
                {snapshot.baseline_aligned === false ? '（重叠/需重建）' : '（截窗口前）'}
              </span>
            </>
          )}
        </>
      )}
      actions={refreshBtn}
      tabs={(
        <Tabs
          idPrefix="k3"
          value={tab}
          onChange={k => setTab(k as Tab)}
          items={[
            { key: 'trend', label: '近3月趋势', icon: TrendingUp },
            { key: 'building', label: '买点与风控', icon: Target },
            { key: 'handbook', label: '形态手册', icon: BookOpen },
            { key: 'chip', label: '筹码阶段', icon: Coins },
          ]}
        />
      )}
      toolbar={(
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <div className="flex items-center gap-2">
            <span className="text-[10px] font-medium tracking-[0.08em] text-muted">板块</span>
            <Segmented
              size="sm"
              value={String(board)}
              onChange={v => { setBoard(Number(v)); setSelected(null) }}
              items={boards.map(b => ({ key: String(b.id), label: b.name }))}
            />
          </div>
          <div className="flex items-center gap-2">
            <span className="text-[10px] font-medium tracking-[0.08em] text-muted">持有期</span>
            <Segmented
              size="sm"
              value={String(horizon)}
              onChange={v => { setHorizon(Number(v)); setSelected(null) }}
              items={HORIZON_OPTIONS.map(h => ({ key: String(h), label: `H${h}` }))}
            />
          </div>
          <span className="ml-auto hidden text-[10px] leading-4 text-muted lg:inline">
            不新增定时任务：首次请求按数据日按需计算，约 {snapshot.meta.elapsed_s}s，之后命中缓存
          </span>
        </div>
      )}
    >
      {tab === 'trend' && (
        <div className="space-y-4">
          <StatStrip
            divider
            items={[
              {
                label: '筛选结果', value: trendRows.length,
                sub: `${scope === 'recent_small'
                  ? '近3月小样本 1–30 次'
                  : scope === 'history_small' ? '历史小样本 n<500' : '全部组合'} · 共 ${stats.total}`,
              },
              {
                label: '正向建筑块', value: trendStats.buy + trendStats.turn,
                sub: `买点 ${trendStats.buy} · 转折 ${trendStats.turn}（当前筛选）`,
              },
              {
                label: '风险回避', value: trendStats.avoid,
                sub: '当前筛选内', tone: trendStats.avoid ? 'danger' : 'neutral',
              },
              {
                label: '当前生命周期', value: lifecycle.state_cn,
                sub: `#${lifecycle.cycle ?? '—'} · H${horizon} 已成熟至 ${matured ?? '—'}`,
              },
            ]}
          />
          <SectionHeading
            no="01"
            title="近 3 个月小样本趋势"
            lead={`把近 ${snapshot.window.trading_days} 个交易日按周切开：每个点是该周事件日的等权组合超额均值，点/柱大小=当周事件数；只统计已走完 H 日的信号（截至 ${matured ?? '—'}）。默认只看近 3 月 1–30 次的小样本——样本少，趋势只作观察，不是胜率承诺。顶部统计随范围/搜索变化；买点/转折/回避分层使用近 3 月全部样本量（不限 1–30 次）。`}
            right={`${trendRows.length} / ${stats.total} 个组合`}
          />
          <div className="flex flex-wrap items-center gap-2">
            <Segmented
              size="sm"
              value={scope}
              onChange={k => { setScope(k as K3Scope); setSelected(null) }}
              items={[
                { key: 'recent_small', label: '近3月小样本', count: stats.recentSmall },
                { key: 'history_small', label: '历史小样本', count: stats.historySmall },
                { key: 'all', label: '全部', count: stats.total },
              ]}
            />
            <SearchField value={query} onChange={setQuery} placeholder="搜索组合名 / 代码 / 定义" width="w-52" />
            <span className="text-[10px] leading-4 text-muted">
              点击行看周度柱；历史小样本 = 全样本 n&lt;500
            </span>
          </div>

          <div className="grid items-start gap-3 xl:grid-cols-[minmax(0,1fr)_360px]">
            <div className="overflow-hidden rounded-card border border-border bg-surface/60">
              {trendRows.length === 0 ? (
                <div className="p-4 text-[11px] leading-5 text-muted">
                  当前筛选下没有形态。放宽到「全部」或用更短的搜索词。
                </div>
              ) : (
                <div className="max-h-[640px] overflow-auto">
                  <table className="w-full min-w-[880px] border-collapse text-[11px]">
                    <thead className="sticky top-0 z-10 bg-surface/95 backdrop-blur">
                      <tr className="text-[10px] tracking-[0.06em] text-muted">
                        <th className="px-2 py-2 text-left font-medium">组合</th>
                        <SortTh k="mean" label="近3月超额" sort={sort} onSort={onSort} />
                        <SortTh k="n" label="样本 n/日" sort={sort} onSort={onSort} />
                        <SortTh k="delta" label="后半Δ" sort={sort} onSort={onSort} />
                        <th className="px-2 py-2 text-left font-medium">周度趋势</th>
                        <SortTh k="hist" label="历史全样本" sort={sort} onSort={onSort} />
                        <th className="px-2 py-2 text-left font-medium">用法</th>
                      </tr>
                    </thead>
                    <tbody>
                      {trendRows.map(row => {
                        const { pattern, cell } = row
                        const b = cell.baseline
                        const active = activeRow?.pattern.code === pattern.code
                        return (
                          <tr
                            key={pattern.code}
                            onClick={() => setSelected(pattern.code)}
                            aria-selected={active}
                            className={cn(
                              'cursor-pointer border-t border-border/60 transition-colors hover:bg-elevated/50',
                              active && 'bg-accent/[0.07]',
                            )}
                            title={pattern.definition}
                          >
                            <td className="max-w-[190px] px-2 py-1.5">
                              <div className="flex items-center gap-1.5">
                                <span className="truncate font-medium text-foreground">{pattern.cn}</span>
                                {cell.recent_small && (
                                  <span className="shrink-0 rounded-chip border border-border px-1 text-[10px] leading-4 text-muted">小样本</span>
                                )}
                              </div>
                              <div className="mt-0.5 text-[10px] text-muted">
                                {FAMILY_LABEL[pattern.family]} · {pattern.code}
                              </div>
                            </td>
                            <td className="px-2 py-1.5 text-right">
                              <div className={cn('font-mono tabular-nums', toneOf(cell.mean))}>{fmtExc(cell.mean)}</div>
                              <div className="font-mono text-[10px] tabular-nums text-muted">中位 {fmtExc(cell.median)}</div>
                            </td>
                            <td className="px-2 py-1.5 text-right font-mono tabular-nums">
                              <span className="text-foreground">{cell.n}</span>
                              <span className="text-muted"> / {cell.days}日</span>
                            </td>
                            <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', toneOf(cell.delta))}>
                              {fmtExc(cell.delta)}
                            </td>
                            <td className="px-2 py-1.5">
                              <TrendSparkline cell={cell} weeks={snapshot.weeks} width={96} height={26} />
                            </td>
                            <td className="px-2 py-1.5 text-right">
                              {b ? (
                                <>
                                  <div className={cn('font-mono tabular-nums', toneOf(b.mean))}>{fmtExc(b.mean)}</div>
                                  <div className="font-mono text-[10px] tabular-nums text-muted">
                                    t {fmtNum(b.t)} · 轮 {b.pos_cycles}/{b.n_cycles}
                                  </div>
                                  <div className="font-mono text-[10px] tabular-nums text-muted">
                                    状态 {fmtExc(b.state_mean)}
                                    {b.state_t != null ? ` (t ${fmtNum(b.state_t)})` : ''}
                                  </div>
                                  {b.chip_band && b.chip_mean != null && (
                                    <div className="font-mono text-[10px] tabular-nums text-muted">
                                      筹码{chipBandLabel(b.chip_band)} {fmtExc(b.chip_mean)}
                                      {b.chip_t != null ? ` (t ${fmtNum(b.chip_t)})` : ''}
                                    </div>
                                  )}
                                </>
                              ) : (
                                <span className="text-muted">—</span>
                              )}
                            </td>
                            <td className="whitespace-nowrap px-2 py-1.5">{usageBadge(cell)}</td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </div>

            <div className="space-y-3">
              {activeRow ? (
                <DetailPanel snapshot={snapshot} row={activeRow} board={board} horizon={horizon} />
              ) : (
                <Panel title="周度超额"><p className="py-4 text-[11px] text-muted">选一个形态查看周度趋势。</p></Panel>
              )}
              <Callout tone="warn" title="小样本 ≠ 结论">
                近 3 月 1–30 次的组合是观察池：点数少时一根周柱就能翻转均值。历史全样本与研究结论显示，
                负向回避效应的样本外持续性远高于正向效应（主板 H5：训练段为负→检验仍负 90%，为正→仍正 39%）。
                正向只当前向观察，不当作已验证的 alpha；「买点与风控」的分层使用近 3 月全部样本量，
                其中 n&gt;30 的不是小样本，n≤30 的才带「小样本」标记。
              </Callout>
            </div>
          </div>
        </div>
      )}

      {tab === 'building' && (
        <BuildingView snapshot={snapshot} board={board} horizon={horizon} rows={rows} onOpen={openInTrend} />
      )}

      {tab === 'chip' && (
        <ChipStageView
          snapshot={snapshot}
          boardName={boardName(snapshot, board)}
          horizon={horizon}
          rows={rows}
          onOpen={openInTrend}
        />
      )}

      {tab === 'handbook' && (
        <div className="space-y-4">
          <SectionHeading
            no="02"
            title="形态手册与全样本底牌"
            lead={`151 个组合 = 18 个经典命名 + 8 个阴阳序列 + 125 个实体语法组合；定义来自后端同一套计算函数。历史基线截至 ${snapshot.baseline_as_of ?? '—'}（窗口前一日，已去重叠），近 3 月窗口 ${snapshot.window.start} → ${snapshot.window.end}；完整轮次 ${cycleSpan}（年轻板块覆盖更少），另有 ${partialText} 残段只覆盖尾部、不计入逐轮统计。`}
            right={`${handbookRows.length} / ${stats.total} 个组合`}
          />
          <div className="flex flex-wrap items-center gap-2">
            <Segmented
              size="sm"
              value={family}
              onChange={k => setFamily(k as K3FamilyFilter)}
              items={[
                { key: 'all', label: '全部', count: rows.length },
                { key: 'classic', label: '经典', count: rows.filter(r => r.pattern.family === 'classic').length },
                { key: 'vocab', label: '阴阳', count: rows.filter(r => r.pattern.family === 'vocab').length },
                { key: 'grammar', label: '语法', count: rows.filter(r => r.pattern.family === 'grammar').length },
              ]}
            />
            <SearchField value={query} onChange={setQuery} placeholder="搜索组合名 / 代码 / 定义" width="w-52" />
          </div>

          <div className="overflow-hidden rounded-card border border-border bg-surface/60">
            <div className="max-h-[620px] overflow-auto">
              <table className="w-full min-w-[980px] border-collapse text-[11px]">
                <thead className="sticky top-0 z-10 bg-surface/95 backdrop-blur">
                  <tr className="text-[10px] tracking-[0.06em] text-muted">
                    <th className="px-2 py-2 text-left font-medium">组合 / 定义</th>
                    <th className="px-2 py-2 text-left font-medium">层</th>
                    <th className="px-2 py-2 text-right font-medium">近3月</th>
                    <th className="px-2 py-2 text-right font-medium">n / 日</th>
                    <th className="px-2 py-2 text-right font-medium">后半Δ</th>
                    <th className="px-2 py-2 text-right font-medium">历史超额</th>
                    <th className="px-2 py-2 text-right font-medium">t · 轮次正</th>
                    <th className="px-2 py-2 text-right font-medium">当前态均值</th>
                    <th className="px-2 py-2 text-left font-medium">用法</th>
                  </tr>
                </thead>
                <tbody>
                  {handbookRows.map(({ pattern, cell }) => {
                    const b = cell.baseline
                    return (
                      <tr
                        key={pattern.code}
                        className="cursor-pointer border-t border-border/60 transition-colors hover:bg-elevated/50"
                        title={pattern.definition}
                        onClick={() => openInTrend(pattern.code)}
                      >
                        <td className="max-w-[300px] px-2 py-1.5">
                          <div className="flex items-center gap-1.5">
                            <span className="font-medium text-foreground">{pattern.cn}</span>
                            <span className="font-mono text-[10px] text-muted">{pattern.code}</span>
                          </div>
                          <div className="truncate text-[10px] text-muted">{pattern.definition}</div>
                        </td>
                        <td className="whitespace-nowrap px-2 py-1.5 text-[10px] text-muted">{FAMILY_LABEL[pattern.family]}</td>
                        <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', toneOf(cell.mean))}>{fmtExc(cell.mean)}</td>
                        <td className="px-2 py-1.5 text-right font-mono tabular-nums text-secondary">{cell.n} / {cell.days}</td>
                        <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', toneOf(cell.delta))}>{fmtExc(cell.delta)}</td>
                        <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', b ? toneOf(b.mean) : 'text-muted')}>
                          {b ? fmtExc(b.mean) : '—'}
                        </td>
                        <td className="whitespace-nowrap px-2 py-1.5 text-right font-mono tabular-nums text-secondary">
                          {b ? `t ${fmtNum(b.t)} · ${b.pos_cycles}/${b.n_cycles}` : '—'}
                        </td>
                        <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', b ? toneOf(b.state_mean) : 'text-muted')}>
                          {b ? fmtExc(b.state_mean) : '—'}
                        </td>
                        <td className="whitespace-nowrap px-2 py-1.5">{usageBadge(cell)}</td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </div>

          <div className="grid gap-4 md:grid-cols-2">
            <div>
              <div className="border-b border-border pb-1.5 text-[11px] font-medium text-foreground">18 个经典组合的定义</div>
              <dl className="mt-2 space-y-1.5">
                {snapshot.patterns.filter(p => p.family === 'classic').map(p => (
                  <div key={p.code} className="text-[11px] leading-[1.6]">
                    <dt className="inline font-medium text-foreground">{p.cn}</dt>
                    <dd className="inline text-muted"> — {p.definition}</dd>
                  </div>
                ))}
              </dl>
              {snapshot.classic_overlaps && snapshot.classic_overlaps.length > 0 && (
                <div className="mt-3 border-t border-border/60 pt-2 text-[10px] leading-[1.65] text-muted">
                  <div className="font-medium text-foreground">经典组合可重叠（不是互斥分区）</div>
                  <ul className="mt-1 space-y-0.5">
                    {snapshot.classic_overlaps.map(line => <li key={line}>· {line}</li>)}
                  </ul>
                </div>
              )}
            </div>
            <div className="space-y-3">
              <Callout tone="neutral" title="形态语法（125 个）与阴阳序列（8 个）">
                每根 K 线按实体分互斥五类：大阳/小阳/十字/小阴/大阴。大实体 = |ln(close/open)| ≥ 1.5×scale，
                十字 ≤ 0.15×scale，其余为小实体；scale = 前 20 个交易日 |ret| 均值（不含当日）。
                阴阳序列只看 close vs open。所有阈值事前固定，不做网格搜索。
              </Callout>
              <Callout tone="neutral" title="口径与维护">
                <ul className="space-y-0.5">
                  <li>入场：t 收盘出信号 → t+1 开盘；出场：t+H 收盘；T+1 与开盘涨停买不到剔除；出场日无价记未知。</li>
                  <li>基准：同板块、同日、同规则可交易池等权买入持有（留一法）；毛超额扣 {costBp(snapshot.cost_rt)} 往返成本在数值上减 {costPp(snapshot.cost_rt)}。</li>
                  <li>历史基线：2005-01 ~ {snapshot.baseline_as_of ?? '—'}（去重叠：截至近 3 月窗口前一日，窗口 {snapshot.window.start} 起不再计入历史），毛超额；完整轮次 {cycleSpan}（年轻板块覆盖更少），全样本均值另含 {partialText} 残段（只覆盖采样起点尾部）。{snapshot.baseline_aligned === false ? '当前基线未对齐（重叠或缺失），分层已拒绝使用，需按文档重建。' : ''} 当前状态取上证五态机 #{lifecycle.cycle ?? '—'} {lifecycle.state_cn}；筹码档 = 全市场 20 日均成交额的 3 年分位档，与 /lifecycle 同一口径，只作分辨率展示、不进入买点/回避分层。</li>
                  <li>维护：右上角「重建快照」强制重算近 3 个月（约 1 秒）；平时按数据日自动失效重算，无定时任务。历史基线由 <code className="font-mono text-[10px]">analysis/_k3_lifecycle_batch.py</code>（K3_EXCLUDE_WINDOW_DAYS=63 截到窗口前一日）→ <code className="font-mono text-[10px]">analysis/_k3_export_baseline.py</code> 手动重建。</li>
                  <li>快照生成于 {snapshot.meta.built_at ?? '—'} · 窗口 {snapshot.window.start} → {snapshot.window.end} · 已成熟 H{horizon} 至 {matured ?? '—'}。</li>
                </ul>
              </Callout>
            </div>
          </div>
        </div>
      )}
    </PageFrame>
  )
}
