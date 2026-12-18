/**
 * 低位潜伏 `/low-position`。
 *
 * 用生命周期五态机找「低位 + 接近状态切换」的观察池。页面顺序按提问顺序：
 * - 首屏：三段潜伏候选（左侧临界 / 底部早段 / 确认前夜）+ 当前筛选的体检计数；
 * - 其下：行业分布（点行业名写回候选筛选并滚回候选表）；
 * - 背景：五个指数五态 + 全市场个股五态分布 + 出清进度谱 + 底部事件/H2 判定；
 * - 参考区（默认折叠，摘要常显、内容仍在 DOM 里可搜）：历史基线（分段 × 5/20/60 日、
 *   回撤分桶、年度稳定性）、条件基线（同段 × 指数五态 / H2 翻档 / 早批-落后批）+ 预注册
 *   组合的 walk-forward 与成本检验、口径。
 *
 * 候选每行给出 gap_pp（再涨几个百分点触发下一状态）、状态年龄、前低参考、250 日回撤、
 * 5/20 日收益、成交额/换手、市值与连板；质量/估值体检合并为一列，只作描述、不参与默认筛选/排序。
 * 页面不输出买卖判定：阶段、gap、基线都只是事实；候选是观察名单，不是买入清单。
 * 前端不做跨行聚合（阶段/行业/年度统计都在后端或基线产物里算完）。
 */
import { useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { RefreshCw, RotateCcw } from 'lucide-react'
import {
  Badge,
  Button,
  Callout,
  Card,
  CatBadge,
  Footnote,
  PageFrame,
  SearchField,
  SectionHeading,
  Segmented,
  StatStrip,
  Table,
  TableCell,
  TableHeaderCell,
  TableRow,
  Toolbar,
} from '@/components/ui'
import { StockPreviewDialog } from '@/components/StockPreviewDialog'
import {
  api,
  type LowPositionBaseline,
  type LowPositionCandidate,
  type LowPositionComboPeriod,
  type LowPositionConditional,
  type LowPositionConditionalCell,
  type LowPositionData,
  type LowPositionStat,
  type LowPositionValue,
} from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { fmtBigNum, fmtPct, fmtPctPoint, priceColorClass } from '@/lib/format'
import { cn } from '@/lib/cn'
import { STATE_CN, STATE_TONE } from '@/lib/etfLifecycleState'

const STATE_ORDER = ['bottom_forming', 'downtrend', 'range', 'top_forming', 'uptrend'] as const

const DRAWDOWN_FILTERS = [
  { key: '10', label: '回撤 ≥10%', min: -0.10 },
  { key: '25', label: '回撤 ≥25%', min: -0.25 },
  { key: '40', label: '回撤 ≥40%', min: -0.40 },
  { key: 'all', label: '全部', min: null },
] as const
type DrawdownKey = (typeof DRAWDOWN_FILTERS)[number]['key']

const AMOUNT_FILTERS = [
  { key: '0', label: '成交额不限', min: 0 },
  { key: '50000000', label: '成交额 ≥5000万', min: 5e7 },
  { key: '100000000', label: '成交额 ≥1亿', min: 1e8 },
  { key: '300000000', label: '成交额 ≥3亿', min: 3e8 },
] as const
type AmountKey = (typeof AMOUNT_FILTERS)[number]['key']

const SORTS = [
  { key: 'gap', label: '距触发最近' },
  { key: 'dd', label: '回撤最深' },
  { key: 'ret20', label: '20日最强' },
  { key: 'amount', label: '成交额最大' },
  { key: 'age', label: '状态年龄最短' },
] as const
type SortKey = (typeof SORTS)[number]['key']

const PAGE_STEP = 60

function Pct({
  value,
  digits = 2,
  colored = true,
  className,
}: {
  value: number | null | undefined
  digits?: number
  /** 收益/涨跌用 bull/bear；结构距离（gap、回撤、距前低）只看数值，不上涨跌色 */
  colored?: boolean
  className?: string
}) {
  return (
    <span className={cn('font-mono tabular-nums', colored ? priceColorClass(value) : 'text-secondary', className)}>
      {fmtPct(value, digits)}
    </span>
  )
}

function stateBadge(state: string | null | undefined, label?: string | null) {
  if (!state) return <span className="text-meta text-muted">—</span>
  return (
    <CatBadge tone={STATE_TONE[state] ?? 6}>
      {label ?? STATE_CN[state] ?? state}
    </CatBadge>
  )
}

function scoreText(v: number | null | undefined, digits = 2): string {
  return v == null ? '—' : v.toFixed(digits)
}

/** 体检列合并为「质量 / 估值」一列：徽标一行，质量与估值各一行，省出候选表宽度。 */
function ValueCell({ c }: { c: LowPositionCandidate }) {
  const v = c.value
  if (!v) return <TableCell muted>—</TableCell>
  const hasBadge = v.core || v.good_company || v.good_price
  return (
    <TableCell>
      <div className="flex flex-wrap items-center gap-1">
        {v.core && (
          <Badge tone="accent" variant="dot" title="行业核心：行业内市值前20% + 营收前40% + TTM盈利 + ROE不低于行业中位">
            核心
          </Badge>
        )}
        {v.good_company && (
          <Badge tone="accent" variant="dot" title="好公司：质量分位于当日全市场前30%">
            好公司
          </Badge>
        )}
        {v.good_price && (
          <Badge tone="accent" variant="dot" title="好价格：估值分位于当日全市场前30%（PE_TTM>0 且盈利）">
            好价格
          </Badge>
        )}
        {!hasBadge && <span className="text-meta text-muted">—</span>}
      </div>
      <div className="mt-0.5 text-label text-muted">
        质量分 <span className="font-mono tabular-nums">{scoreText(v.quality_score)}</span> · ROE{' '}
        <span className="font-mono tabular-nums">{v.roe == null ? '—' : fmtPct(v.roe)}</span>
      </div>
      <div className="text-label text-muted">
        估值分 <span className="font-mono tabular-nums">{scoreText(v.value_score)}</span> · PE{' '}
        <span className="font-mono tabular-nums">{scoreText(v.pe_ttm, 1)}</span> · PB{' '}
        <span className="font-mono tabular-nums">{scoreText(v.pb, 2)}</span>
      </div>
    </TableCell>
  )
}

function MarketClock({ data }: { data: LowPositionData }) {
  const ss = data.market.stock_state
  const ev = ss?.event ?? null
  const h2 = ss?.event_h2 ?? null
  const shares = ss?.shares ?? {}
  const indexes = data.market.indexes
  const ladder = ss?.ladder ?? []
  const stageKeys = new Set(data.stage_meta.map(m => m.key))

  const eventTone = ev?.verdict === '成立' ? 'accent' : ev?.verdict === '失败' ? 'danger' : 'warn'
  const h2Tone = h2?.kind === 'low_revert' ? 'accent' : h2?.kind === 'high_revert' ? 'danger' : 'warn'
  const h2Text = h2?.kind === 'low_revert'
    ? '低翻回（≤15% 为成立侧）'
    : h2?.kind === 'high_revert'
      ? '高翻回（≥57% 为失败侧）'
      : '中间带（待验证）'

  return (
    <section className="space-y-3">
      <SectionHeading
        title="市场五态时钟"
        lead="五个指数的五态来自 /lifecycle 同一个 Lifecycle（θ=25%）；个股分布是 5000+ 只各自跑五态机再聚合。指数是权重层的投影，个股宽度才是多数股票的位置——背离时以个股五态为主。"
        right={<span className="font-mono tabular-nums">数据日 {ss?.as_of ?? data.as_of ?? '—'}</span>}
      />

      {indexes.length > 0 && (
        <div className="grid grid-cols-2 gap-2 md:grid-cols-5">
          {indexes.map(ix => (
            <Card key={ix.symbol} className="p-2.5">
              <div className="flex items-center justify-between gap-2">
                <span className="truncate text-body font-medium text-foreground">{ix.name}</span>
                {stateBadge(ix.state, ix.state_label)}
              </div>
              <div className="mt-1 flex flex-wrap items-baseline gap-x-2 text-label text-muted" title={`数据日 ${ix.as_of ?? '—'}`}>
                <span className="font-mono tabular-nums">{ix.symbol}</span>
                {ix.since && <span>自 {ix.since}</span>}
                {ix.age_days != null && <span>{ix.age_days} 日</span>}
                {ix.stale && <Badge tone="warn" variant="dot">陈旧</Badge>}
              </div>
            </Card>
          ))}
        </div>
      )}

      {ss && ss.n > 0 ? (
        <Card className="p-3">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <span className="text-body font-medium text-foreground">全市场个股五态</span>
            <span className="font-mono text-label tabular-nums text-muted">
              {ss.n.toLocaleString()} 只 · 各自跑五态机再聚合 · 截至 {ss.as_of}
            </span>
          </div>
          <div className="mt-2 flex h-2.5 overflow-hidden rounded-chip bg-elevated" aria-label="全市场个股五态占比条">
            {STATE_ORDER.map(s => {
              const v = shares[s] ?? 0
              if (v <= 0) return null
              return (
                <div
                  key={s}
                  className={`h-full bg-cat${STATE_TONE[s] ?? 6}`}
                  style={{ width: `${(v * 100).toFixed(2)}%` }}
                  title={`${STATE_CN[s]} ${(v * 100).toFixed(1)}%`}
                />
              )
            })}
          </div>
          <div className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 sm:grid-cols-5">
            {STATE_ORDER.map(s => (
              <div key={s} className="flex items-center gap-1.5 text-meta">
                <span aria-hidden className={`h-1.5 w-1.5 shrink-0 rounded-full bg-cat${STATE_TONE[s] ?? 6}`} />
                <span className="text-muted">{STATE_CN[s]}</span>
                <span className="font-mono tabular-nums text-foreground">
                  {fmtPctPoint((shares[s] ?? 0) * 100, 1)}
                </span>
              </div>
            ))}
          </div>

          {ladder.length > 0 && (
            <div className="mt-3 border-t border-border/60 pt-2">
              <div className="text-label font-medium tracking-[0.08em] text-muted">
                出清进度谱 · 距下一次状态转换还差几个百分点（全部股票，含 ST；候选区已剔除 ST/退市，数量以候选区为准）
              </div>
              <div className="mt-1.5 grid grid-cols-2 gap-x-4 gap-y-1 sm:grid-cols-4 lg:grid-cols-7">
                {ladder.map(seg => {
                  const isStage = stageKeys.has(seg.key)
                  return (
                    <div key={seg.key} className="min-w-0">
                      <div className="flex items-baseline justify-between gap-2">
                        <span className={cn('truncate text-meta', isStage ? 'font-medium text-foreground' : 'text-secondary')}>
                          {seg.label}
                        </span>
                        <span className="shrink-0 font-mono text-label tabular-nums text-muted">
                          {seg.n.toLocaleString()}
                        </span>
                      </div>
                      <div className="mt-0.5 font-mono text-label tabular-nums text-muted">
                        {(seg.share == null ? '—' : `${(seg.share * 100).toFixed(1)}%`)}
                        {isStage && <span className="ml-1 text-accent">· 候选分段</span>}
                      </div>
                    </div>
                  )
                })}
              </div>
            </div>
          )}

          <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-border/60 pt-2 text-meta">
            {ev ? (
              <>
                <span className="text-secondary">
                  最近底部放量事件：波首 <span className="font-mono tabular-nums">{ev.first_date}</span>
                  {' '}· 峰值 <span className="font-mono tabular-nums">{ev.peak}</span> 只
                  {' '}· 持续窗口 <span className="font-mono tabular-nums">{ev.window_days}/10</span>
                </span>
                <Badge tone={eventTone}>{ev.verdict}</Badge>
              </>
            ) : (
              <span className="text-muted">没有底部放量事件记录</span>
            )}
            {h2 && (
              <>
                <span className="text-secondary">
                  H2 早批 20 个自然日翻回率{' '}
                  <span className="font-mono tabular-nums text-foreground">
                    {fmtPctPoint(h2.revert_rate * 100, 1)}
                  </span>
                  {' '}（早批 {h2.early_n} 只）
                </span>
                <Badge tone={h2Tone}>{h2Text}</Badge>
                {h2.complete === false && (
                  <Badge tone="warn" title={`窗口到 ${h2.window_end ?? '—'} 才满`}>窗口未满</Badge>
                )}
              </>
            )}
          </div>
        </Card>
      ) : (
        <Callout tone="warn" title="个股五态快照缺失">
          只有 stock_state_progress.parquet 的进度；分布/事件/H2 需要 stock_state_history / events / transitions 三个文件，等 18:30 的 reconciler 跑完。
        </Callout>
      )}
    </section>
  )
}

function CandidateRow({
  c,
  onOpenStock,
}: {
  c: LowPositionCandidate
  onOpenStock: (symbol: string) => void
}) {
  return (
    <TableRow>
      <TableCell>
        <button
          type="button"
          onClick={() => onOpenStock(c.symbol)}
          className="flex min-w-0 flex-col text-left transition-colors hover:text-accent"
          title={`${c.name} ${c.symbol} · ${c.board}${c.market_cap != null ? ` · 市值 ${fmtBigNum(c.market_cap)}` : ''}`}
        >
          <span className="text-body font-medium text-foreground">{c.name || c.symbol}</span>
          <span className="font-mono text-label tabular-nums text-muted">
            {c.symbol} · {c.board}
            {c.market_cap != null && <> · 市值 {fmtBigNum(c.market_cap)}</>}
          </span>
        </button>
      </TableCell>
      <TableCell muted>{c.industry}</TableCell>
      <TableCell>
        <div className="flex flex-wrap items-center gap-1.5">
          {stateBadge(c.state, c.state_label)}
          <span className="text-meta text-secondary">
            {c.gap_pp != null && c.gap_pp <= 0 ? (
              <>
                已越过{c.next_label}{' '}
                <span className="font-mono tabular-nums text-foreground">
                  {Math.abs(c.gap_pp).toFixed(2)}pp
                </span>
                （待次日确认）
              </>
            ) : (
              <>
                距{c.next_label}{' '}
                <span className="font-mono tabular-nums text-foreground">
                  {c.gap_pp == null ? '—' : `${c.gap_pp.toFixed(2)}pp`}
                </span>
                {c.trigger_pct != null && (
                  <span className="text-muted">（再涨 {fmtPct(c.trigger_pct)}）</span>
                )}
              </>
            )}
          </span>
        </div>
        <div className="mt-0.5 text-label text-muted">
          前低参考 <Pct value={c.to_low_pct} colored={false} /> · 自转入 <Pct value={c.chg_since} colored={false} />
        </div>
      </TableCell>
      <ValueCell c={c} />
      <TableCell align="right" numeric>
        {c.age_days == null ? '—' : `${c.age_days} 日`}
        <div className="text-label font-normal text-muted">{c.since ?? '—'}</div>
      </TableCell>
      <TableCell align="right" numeric>
        <Pct value={c.dd250} colored={false} />
        <div className="text-label font-normal text-muted">{c.dd_bucket ?? '—'}</div>
      </TableCell>
      <TableCell align="right" numeric><Pct value={c.ret20} /></TableCell>
      <TableCell align="right" numeric><Pct value={c.ret5} /></TableCell>
      <TableCell align="right" numeric>
        <div className="flex flex-wrap items-baseline justify-end gap-x-2">
          <span>{fmtBigNum(c.amount)}</span>
          <span className="text-label font-normal text-muted">
            换手 {c.turnover_rate == null ? '—' : fmtPctPoint(c.turnover_rate, 1)}
          </span>
        </div>
      </TableCell>
      <TableCell align="right" numeric>
        <Pct value={c.change_pct} />
        {c.limit_up && (
          <Badge tone="warn" variant="dot" className="ml-1">
            {c.boards > 1 ? `${c.boards}连板` : '涨停'}
          </Badge>
        )}
      </TableCell>
    </TableRow>
  )
}

function CandidatePool({
  data,
  stage,
  setStage,
  industry,
  setIndustry,
  onOpenStock,
}: {
  data: LowPositionData
  stage: string
  setStage: (s: string) => void
  industry: string
  setIndustry: (s: string) => void
  onOpenStock: (symbol: string) => void
}) {
  const [query, setQuery] = useState('')
  const [drawdown, setDrawdown] = useState<DrawdownKey>('10')
  const [minAmount, setMinAmount] = useState<AmountKey>('0')
  const [excludeLimitUp, setExcludeLimitUp] = useState(true)
  const [sortKey, setSortKey] = useState<SortKey>('gap')
  const [visible, setVisible] = useState(PAGE_STEP)

  const dirty = query !== '' || industry !== '' || drawdown !== '10' || minAmount !== '0'
    || !excludeLimitUp || sortKey !== 'gap'
  const resetFilters = () => {
    setQuery('')
    setIndustry('')
    setDrawdown('10')
    setMinAmount('0')
    setExcludeLimitUp(true)
    setSortKey('gap')
  }

  const meta = data.stage_meta.find(m => m.key === stage) ?? data.stage_meta[0]
  const stageAll = useMemo(
    () => data.candidates.filter(c => c.stage === stage),
    [data.candidates, stage],
  )

  useEffect(() => {
    setVisible(PAGE_STEP)
  }, [stage, query, industry, drawdown, minAmount, excludeLimitUp, sortKey])

  const filtered = useMemo(() => {
    const ddMin = DRAWDOWN_FILTERS.find(d => d.key === drawdown)?.min ?? null
    const amtMin = AMOUNT_FILTERS.find(a => a.key === minAmount)?.min ?? 0
    const k = query.trim().toLowerCase()
    const arr = stageAll.filter(c => {
      if (excludeLimitUp && c.limit_up) return false
      if (industry && c.industry !== industry) return false
      if (ddMin != null && (c.dd250 == null || c.dd250 > ddMin)) return false
      if (amtMin > 0 && (c.amount == null || c.amount < amtMin)) return false
      if (k && !c.name.toLowerCase().includes(k) && !c.symbol.toLowerCase().includes(k) && !c.industry.toLowerCase().includes(k)) {
        return false
      }
      return true
    })
    const copy = [...arr]
    if (sortKey === 'gap') copy.sort((a, b) => (a.gap_pp ?? 1e9) - (b.gap_pp ?? 1e9) || a.symbol.localeCompare(b.symbol))
    else if (sortKey === 'dd') copy.sort((a, b) => (a.dd250 ?? 1e9) - (b.dd250 ?? 1e9) || a.symbol.localeCompare(b.symbol))
    else if (sortKey === 'ret20') copy.sort((a, b) => (b.ret20 ?? -1e9) - (a.ret20 ?? -1e9) || a.symbol.localeCompare(b.symbol))
    else if (sortKey === 'amount') copy.sort((a, b) => (b.amount ?? -1) - (a.amount ?? -1) || a.symbol.localeCompare(b.symbol))
    else copy.sort((a, b) => (a.age_days ?? 1e9) - (b.age_days ?? 1e9) || a.symbol.localeCompare(b.symbol))
    return copy
  }, [stageAll, excludeLimitUp, industry, drawdown, minAmount, query, sortKey])

  const valueCounts = useMemo(() => {
    const rows = filtered
      .map(c => c.value)
      .filter((v): v is LowPositionValue => v != null)
    return {
      total: filtered.length,
      withData: rows.length,
      core: rows.filter(v => v.core).length,
      good_company: rows.filter(v => v.good_company).length,
      good_price: rows.filter(v => v.good_price).length,
      good_company_not_price: rows.filter(v => v.good_company && !v.good_price).length,
    }
  }, [filtered])

  const base20 = data.baseline?.segments?.[stage]?.['20']?.fwd ?? null
  const yearMap = data.baseline?.segments_by_year?.[stage]
  const yearKeys = yearMap ? Object.keys(yearMap).sort() : []
  const latestYear = yearKeys.length > 0 ? yearKeys[yearKeys.length - 1] : null
  const latestYearStat = latestYear && yearMap ? (yearMap[latestYear]?.['20'] ?? null) : null
  const shown = filtered.slice(0, visible)

  return (
    <section id="candidate-pool" className="scroll-mt-24 space-y-2.5">
      <SectionHeading
        title="潜伏候选"
        lead={meta ? `${meta.label}：${meta.rule}。${meta.note}` : '按五态分段筛选个股。'}
        right={<span className="font-mono tabular-nums">当前阶段 {stageAll.length} 只</span>}
      />

      <Toolbar
        left={(
          <>
            <Segmented
              size="sm"
              items={data.stage_meta.map(m => ({
                key: m.key,
                label: m.label,
                count: data.summary.stage_counts[m.key] ?? 0,
              }))}
              value={stage}
              onChange={setStage}
            />
            <SearchField value={query} onChange={setQuery} placeholder="名称 / 代码 / 行业" width="w-44" />
            <select
              value={industry}
              onChange={e => setIndustry(e.target.value)}
              aria-label="按行业筛选"
              className="h-7 rounded-btn border border-border bg-surface px-2 text-meta text-foreground"
            >
              <option value="">全部行业</option>
              {data.industries.map(i => (
                <option key={i.industry} value={i.industry}>
                  {i.industry}（{i.total}）
                </option>
              ))}
            </select>
            <select
              value={drawdown}
              onChange={e => setDrawdown(e.target.value as DrawdownKey)}
              aria-label="按 250 日回撤筛选"
              className="h-7 rounded-btn border border-border bg-surface px-2 text-meta text-foreground"
            >
              {DRAWDOWN_FILTERS.map(d => (
                <option key={d.key} value={d.key}>{d.label}</option>
              ))}
            </select>
            <select
              value={minAmount}
              onChange={e => setMinAmount(e.target.value as AmountKey)}
              aria-label="按成交额筛选"
              className="h-7 rounded-btn border border-border bg-surface px-2 text-meta text-foreground"
            >
              {AMOUNT_FILTERS.map(a => (
                <option key={a.key} value={a.key}>{a.label}</option>
              ))}
            </select>
            <select
              value={sortKey}
              onChange={e => setSortKey(e.target.value as SortKey)}
              aria-label="排序方式"
              className="h-7 rounded-btn border border-border bg-surface px-2 text-meta text-foreground"
            >
              {SORTS.map(s => (
                <option key={s.key} value={s.key}>{s.label}</option>
              ))}
            </select>
            <label className="inline-flex items-center gap-1.5 text-meta text-secondary">
              <input
                type="checkbox"
                checked={excludeLimitUp}
                onChange={e => setExcludeLimitUp(e.target.checked)}
                className="h-3.5 w-3.5"
              />
              排除今日涨停
            </label>
          </>
        )}
        right={dirty ? (
          <Button size="sm" variant="outline" icon={RotateCcw} onClick={resetFilters} title="恢复默认：回撤 ≥10%、排除今日涨停、成交额不限、按距触发最近排序（阶段不变）">
            重置筛选
          </Button>
        ) : undefined}
      />

      <p className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-meta text-muted">
        <span>
          当前阶段 <span className="font-mono tabular-nums text-secondary">{stageAll.length}</span> 只，
          筛选后 <span className="font-mono tabular-nums text-secondary">{filtered.length}</span> 只，
          显示前 <span className="font-mono tabular-nums text-secondary">{Math.min(visible, filtered.length)}</span> 只。
        </span>
        {base20 && (
          <span>
            历史同段 20 日基线：中位 <span className="font-mono tabular-nums text-secondary">{fmtPct(base20.median)}</span>
            {' '}· 胜率 <span className="font-mono tabular-nums text-secondary">{fmtPctPoint(base20.win * 100, 1)}</span>
            {' '}（n={base20.n}，全窗口，见下方回放）
          </span>
        )}
        {latestYear && latestYearStat && (
          <span className="text-warning">
            最近年度 {latestYear}：中位{' '}
            <span className="font-mono tabular-nums">{fmtPct(latestYearStat.median)}</span>
            {' '}· 胜率{' '}
            <span className="font-mono tabular-nums">{fmtPctPoint(latestYearStat.win * 100, 1)}</span>
            {' '}（n={latestYearStat.n}）—— 分年度不稳，别只看全窗口
          </span>
        )}
      </p>

      {data.value_screen?.available ? (
        <p className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-meta text-muted">
          <span className="text-warning">质量/估值体检（描述性，不参与默认候选/排序）</span>
          <span>
            当前筛选 {valueCounts.total} 只（有体检数据 {valueCounts.withData}）：核心{' '}
            <span className="font-mono tabular-nums text-secondary">{valueCounts.core}</span> ·
            好公司 <span className="font-mono tabular-nums text-secondary">{valueCounts.good_company}</span> ·
            好价格 <span className="font-mono tabular-nums text-secondary">{valueCounts.good_price}</span> ·
            好公司但不好价格{' '}
            <span className="font-mono tabular-nums text-secondary">{valueCounts.good_company_not_price}</span>
          </span>
        </p>
      ) : (
        <p className="text-meta text-muted">
          质量/估值体检暂不可用（财务/行情数据缺失）；不影响上方候选与默认排序。
        </p>
      )}

      {filtered.length === 0 ? (
        <Callout tone="warn" title="当前筛选下没有候选">
          放宽回撤/成交额/行业筛选，或切到别的阶段；不要把「没有结果」当成「没有机会」。
        </Callout>
      ) : (
        <>
          <Table>
            <thead>
              <tr>
                <TableHeaderCell>名称 / 代码</TableHeaderCell>
                <TableHeaderCell>行业</TableHeaderCell>
                <TableHeaderCell>五态分段 · 距下一状态</TableHeaderCell>
                <TableHeaderCell>质量 / 估值体检</TableHeaderCell>
                <TableHeaderCell align="right">状态年龄</TableHeaderCell>
                <TableHeaderCell align="right">距250日高</TableHeaderCell>
                <TableHeaderCell align="right">20日</TableHeaderCell>
                <TableHeaderCell align="right">5日</TableHeaderCell>
                <TableHeaderCell align="right">成交额 / 换手</TableHeaderCell>
                <TableHeaderCell align="right">今日</TableHeaderCell>
              </tr>
            </thead>
            <tbody>
              {shown.map(c => (
                <CandidateRow key={c.symbol} c={c} onOpenStock={onOpenStock} />
              ))}
            </tbody>
          </Table>
          <Footnote>
            体检口径：好公司 = 质量分（ROE、毛利率、经营现金流÷净利润、营收同比、低杠杆，行业内分位等权）
            当日全市场前 30%；好价格 = 估值分（PE_TTM、PB、FCF 收益率，行业内便宜度）当日全市场前 30%；
            核心 = 行业内市值前 20% 且营收前 40%，TTM 盈利且 ROE 不低于行业中位。财务按法定披露截止日合成
            TTM。「质量 / 估值体检」列是当前截面描述，不参与默认筛选/排序；2023-10→2026-12 与
            2015-2023.09 两轮预注册检验均未通过，不是买卖判定。
          </Footnote>
          {filtered.length > shown.length && (
            <div className="flex items-center justify-center">
              <Button size="sm" variant="outline" onClick={() => setVisible(v => v + PAGE_STEP)}>
                再显示 {PAGE_STEP} 只（还有 {filtered.length - shown.length} 只）
              </Button>
            </div>
          )}
        </>
      )}
    </section>
  )
}

function IndustryPanel({
  data,
  active,
  onPick,
}: {
  data: LowPositionData
  /** 当前候选池生效的行业筛选（唯一状态在 LowPosition，本区只读）。 */
  active: string
  onPick: (industry: string) => void
}) {
  // 行业筛选在 CandidatePool 内部；这里只做展示与快捷入口。
  const top = data.industries.slice(0, 12)
  if (top.length === 0) return null
  return (
    <section className="space-y-2.5">
      <SectionHeading
        title="行业分布"
        lead="候选（三个潜伏阶段）按同花顺一级行业聚合，只列前 12 个行业；中位回撤/中位 20 日/中位成交额帮助判断拥挤度。点行业名会写入候选池筛选并滚回候选表。"
        right={<span className="font-mono tabular-nums">共 {data.industries.length} 个行业 · 显示前 {top.length}</span>}
      />
      <Table>
        <thead>
          <tr>
            <TableHeaderCell>行业</TableHeaderCell>
            <TableHeaderCell align="right">合计</TableHeaderCell>
            <TableHeaderCell align="right">左侧临界</TableHeaderCell>
            <TableHeaderCell align="right">底部早段</TableHeaderCell>
            <TableHeaderCell align="right">确认前夜</TableHeaderCell>
            <TableHeaderCell align="right">中位回撤250</TableHeaderCell>
            <TableHeaderCell align="right">中位20日</TableHeaderCell>
            <TableHeaderCell align="right">中位成交额</TableHeaderCell>
          </tr>
        </thead>
        <tbody>
          {top.map(ind => {
            const on = ind.industry === active
            return (
              <TableRow key={ind.industry} className={on ? 'bg-elevated/40' : undefined}>
                <TableCell>
                  <button
                    type="button"
                    onClick={() => onPick(ind.industry)}
                    aria-pressed={on}
                    className={cn(
                      'text-body transition-colors hover:text-accent',
                      on ? 'font-medium text-accent' : 'text-foreground',
                    )}
                    title="用该行业筛选候选池"
                  >
                    {ind.industry}
                  </button>
                  {on && <span className="ml-2 text-label text-accent">筛选中</span>}
                </TableCell>
                <TableCell align="right" numeric>{ind.total}</TableCell>
                <TableCell align="right" numeric>{ind.stage_counts.dt_ready ?? 0}</TableCell>
                <TableCell align="right" numeric>{ind.stage_counts.bf_early ?? 0}</TableCell>
                <TableCell align="right" numeric>{ind.stage_counts.bf_ready ?? 0}</TableCell>
                <TableCell align="right" numeric><Pct value={ind.med_dd250} colored={false} /></TableCell>
                <TableCell align="right" numeric><Pct value={ind.med_ret20} /></TableCell>
                <TableCell align="right" numeric>{fmtBigNum(ind.med_amount)}</TableCell>
              </TableRow>
            )
          })}
        </tbody>
      </Table>
      <Footnote>点行业名把该行业写入候选池筛选（并滚回候选表）；候选池的行业下拉是唯一筛选状态，重置筛选会一并清空。</Footnote>
    </section>
  )
}

function StatCells({ s }: { s: LowPositionStat | null | undefined }) {
  if (!s) return <TableCell align="right" numeric muted>—</TableCell>
  return (
    <TableCell align="right" numeric>
      <Pct value={s.median} />
      <div className="text-label font-normal text-muted">胜 {fmtPctPoint(s.win * 100, 1)} · n={s.n}</div>
    </TableCell>
  )
}

const BASELINE_ROWS = [
  { key: 'dt_ready', label: '左侧临界' },
  { key: 'bf_early', label: '底部早段' },
  { key: 'bf_ready', label: '确认前夜' },
  { key: 'dt_far', label: '下行 · 远' },
  { key: 'uptrend', label: '上行' },
  { key: 'top_forming', label: '顶部形成' },
] as const

const DRAWDOWN_LABELS: Record<string, string> = {
  'dd<=-40': '回撤 ≥40%',
  '-40<dd<=-25': '回撤 25%~40%',
  '-25<dd<=-10': '回撤 10%~25%',
  'dd>-10': '回撤 <10%',
}

function BaselinePanel({
  baseline,
  stage,
  currentN,
}: {
  baseline: LowPositionBaseline | null
  stage: string
  currentN?: number | null
}) {
  if (!baseline) {
    return (
      <Callout tone="warn" title="尚未回放基线">
        还没有 <span className="font-mono">data/low_position/baseline.json</span>。在 backend 目录运行
        <span className="font-mono"> .venv/Scripts/python.exe -m scripts.low_position_baseline </span>
        生成后刷新本页。缺失显示为「未验证」，不补零。
      </Callout>
    )
  }
  const win = baseline.window
  const base20 = baseline.baseline['20']?.fwd ?? null
  const stageName = BASELINE_ROWS.find(r => r.key === stage)?.label ?? stage
  const dd = baseline.segments_by_drawdown?.[stage] ?? null
  const years = baseline.segments_by_year?.[stage] ?? null
  const yearEntries = years
    ? Object.entries(years)
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([year, horizons]) => ({ year, stat: horizons['20'] ?? null }))
    : []

  return (
    <div className="space-y-3">
      <p className="max-w-[100ch] text-body leading-[1.7] text-secondary">
        问的是：五态机处于某分段时，之后 5 / 20 / 60 个交易日的复权收益分布是什么？
        每 {win.sample_every} 个交易日抽样一天，股票池 = 历史 ≥{win.min_days} 日且当日有数据的股票；
        五态机固定 θ={fmtPctPoint(win.theta * 100, 0)}、band={fmtPctPoint(win.band * 100, 0)}；
        窗口 <span className="font-mono tabular-nums">{win.start} → {win.end}</span>，
        历史窗口内出现过的股票 {win.symbols_done} 只（跳过 {win.symbols_skipped} 只；当前五态快照 {currentN ?? '—'} 只，
        差额来自当日无行情/未通过门槛）。表中「胜率」= 区间收益 &gt; 0 的占比。
      </p>

      <Table>
        <thead>
          <tr>
            <TableHeaderCell>五态分段</TableHeaderCell>
            <TableHeaderCell align="right">5 日中位收益</TableHeaderCell>
            <TableHeaderCell align="right">20 日中位收益</TableHeaderCell>
            <TableHeaderCell align="right">60 日中位收益</TableHeaderCell>
          </tr>
        </thead>
        <tbody>
          {BASELINE_ROWS.map(row => {
            const seg = baseline.segments?.[row.key]
            return (
              <TableRow key={row.key} className={row.key === stage ? 'bg-elevated/40' : undefined}>
                <TableCell>
                  <span className={cn('text-body', row.key === stage ? 'font-medium text-foreground' : 'text-secondary')}>
                    {row.label}
                  </span>
                  {row.key === stage && <Badge tone="accent" variant="dot" className="ml-2">当前阶段</Badge>}
                </TableCell>
                <StatCells s={seg?.['5']?.fwd} />
                <StatCells s={seg?.['20']?.fwd} />
                <StatCells s={seg?.['60']?.fwd} />
              </TableRow>
            )
          })}
          <TableRow>
            <TableCell>
              <span className="text-body text-muted">全样本（无条件基线）</span>
            </TableCell>
            <StatCells s={baseline.baseline['5']?.fwd} />
            <StatCells s={base20} />
            <StatCells s={baseline.baseline['60']?.fwd} />
          </TableRow>
        </tbody>
      </Table>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div>
          <div className="text-label font-medium tracking-[0.08em] text-muted">
            {stageName} · 按 250 日回撤分桶（20 日）
          </div>
          {dd ? (
            <Table className="mt-1">
              <thead>
                <tr>
                  <TableHeaderCell>回撤桶</TableHeaderCell>
                  <TableHeaderCell align="right">20 日中位</TableHeaderCell>
                  <TableHeaderCell align="right">胜率 / 样本</TableHeaderCell>
                </tr>
              </thead>
              <tbody>
                {Object.keys(DRAWDOWN_LABELS).map(bucket => {
                  const s = dd[bucket]?.['20'] ?? null
                  return (
                    <TableRow key={bucket}>
                      <TableCell muted>{DRAWDOWN_LABELS[bucket]}</TableCell>
                      <TableCell align="right" numeric>
                        {s ? <Pct value={s.median} /> : '—'}
                      </TableCell>
                      <TableCell align="right" numeric>
                        {s ? `${fmtPctPoint(s.win * 100, 1)} · n=${s.n}` : '—'}
                      </TableCell>
                    </TableRow>
                  )
                })}
              </tbody>
            </Table>
          ) : (
            <p className="mt-1 text-meta text-muted">该阶段没有回撤分桶基线。</p>
          )}
        </div>
        <div>
          <div className="text-label font-medium tracking-[0.08em] text-muted">
            {stageName} · 分年度（20 日中位 / 胜率 / 样本）
          </div>
          {yearEntries.length > 0 ? (
            <div className="mt-1 space-y-1">
              {yearEntries.map(({ year, stat }) => (
                <div key={year} className="flex flex-wrap items-baseline gap-x-3 text-meta">
                  <span className="w-12 font-mono tabular-nums text-muted">{year}</span>
                  {stat ? (
                    <>
                      <Pct value={stat.median} />
                      <span className="text-muted">胜 {fmtPctPoint(stat.win * 100, 1)}</span>
                      <span className="font-mono text-label tabular-nums text-muted">n={stat.n}</span>
                    </>
                  ) : (
                    <span className="text-muted">—</span>
                  )}
                </div>
              ))}
            </div>
          ) : (
            <p className="mt-1 text-meta text-muted">该阶段没有年度基线。</p>
          )}
        </div>
      </div>

      <Callout tone="warn" title="读法与边界">
        {baseline.caveat} 本基线为全样本（含 ST）；下方条件基线与预注册组合按当前简称剔除 ST/退市
        （历史 ST 状态不可得），分母会略小。分段/年度/回撤分桶都是历史描述；某段中位数为正不等于未来为正——
        2026 年样本里低位分段并不稳定（见分年度表）。这一页是观察名单与状态机读数，不是买入清单。
      </Callout>
    </div>
  )
}

function MethodNotes({ data }: { data: LowPositionData }) {
  return (
    <Footnote>
      <div>
        五态机：上行 / 顶部形成 / 下行 / 底部形成 / 区间五态，θ=25%（确认线），形成带 band=0.4θ=10%。
        个股逐日只用当日及以前已确认的极值重放（与 /lifecycle「个股」视图同一实现
        analysis/build_stock_state_history.py → stock_state.py）。指数五态来自
        market_lifecycle.Lifecycle（阈值同为 25%）。
      </div>
      <div className="mt-1">
        分段：bottom_forming 按 gap_pp 分「底部早段」（gap &gt; 5pp）与「确认前夜」（gap ≤ 5pp）；
        downtrend 按 gap_pp 分「左侧临界」（gap ≤ 3pp）与「下行 · 远」（gap &gt; 3pp）。
        gap_pp = 距下一状态确认线还差几个百分点；对底部形成 = 25 − 自低点反弹幅度，对下行 =
        10 − 自低点反弹幅度（单位 pp）。所以「再涨 gap_pp%」≈ 触发下一状态。
      </div>
      <div className="mt-1">
        前低参考：由 gap 反推自低点反弹幅度 bounce（底部形成 = 25 − gap；下行 = 10 − gap），
        低点价 ≈ 现价 ÷ (1 + bounce)，前低参考 = 低点价 ÷ 现价 − 1。它是状态机的低点近似，
        不是交易价位；跌破前低 → 底部形成退回下行（假设作废）/ 下行段刷新低点。
        注意：底部形成只有在跌破前低时才退出，进入后可以回落到低点附近（bounce 接近 0）仍保持该状态——
        所以「底部早段」不是「自低点反弹 10%~20%」，而是「距确认仍 &gt;5pp」，包含这类失败反弹。
      </div>
      <div className="mt-1">
        指标：距250日高 用前复权收盘（enriched close）对过去 250 个交易日滚动最高；5/20日 是
        前复权收盘比值，按实际交易日；成交额/换手/涨跌幅/连板取最新 enriched 分区（指标日
        {data.metrics_as_of ?? '—'}）；市值 = 不复权价 × 维表股本。ST / 退市整理剔除
        （低位两态中共剔除 {data.summary.st_excluded} 只，候选池 {data.summary.n_candidates} 只），
        北交所保留并标注板块。
      </div>
      <div className="mt-1">
        数据日：五态进度 {data.data.progress_as_of ?? '—'}，指标日 {data.data.metrics_as_of ?? '—'}
        {data.data.aligned ? '（已对齐）' : '（未对齐：不要跨日使用指标）'}；状态进度由盘后 reconciler
        每日重放产出，盘中不更新。
      </div>
      {data.caveats.length > 0 && (
        <div className="mt-1">边界：{data.caveats.join(' ')}</div>
      )}
    </Footnote>
  )
}

const COND_DIMS = [
  { key: 'index_sse', label: '指数·上证' },
  { key: 'index_csi500', label: '指数·中证500' },
  { key: 'h2', label: 'H2 翻档' },
  { key: 'batch', label: '早批/落后批' },
] as const
type CondDim = (typeof COND_DIMS)[number]['key']

const COND_ORDER: Record<CondDim, string[]> = {
  index_sse: [...STATE_ORDER],
  index_csi500: [...STATE_ORDER],
  h2: ['low_revert', 'mid', 'high_revert', 'stale', 'none'],
  batch: ['early', 'late', 'other'],
}

const COND_LABEL: Record<string, string> = {
  low_revert: '低翻回（≤15%）',
  mid: '中间（15%~57%）',
  high_revert: '高翻回（≥57%）',
  stale: '过期（完成 >30 交易日）',
  none: '无已完成波',
  early: '早批',
  late: '落后批',
  other: '其他',
}

const COMBO_LABEL: Record<string, string> = {
  dt_liq: '左侧临界·流动',
  dt_idx: '左侧临界·指数',
  bf_early_liq: '底部早段·流动',
  bf_early_h2: '底部早段·H2低翻',
  bf_early_early: '底部早段·早批',
  bf_early_late: '底部早段·落后批',
  bf_ready_idx: '确认前夜·指数',
}

function condLabel(dim: CondDim, val: string): string {
  if (dim === 'index_sse' || dim === 'index_csi500') return STATE_CN[val] ?? val
  return COND_LABEL[val] ?? val
}

function ConditionalPanel({
  conditional,
  stage,
}: {
  conditional: LowPositionConditional
  stage: string
}) {
  const [dim, setDim] = useState<CondDim>('index_sse')
  const table = conditional.conditional?.[stage]?.[dim] ?? {}
  const order = COND_ORDER[dim]
  const keys = [...order, ...Object.keys(table).filter(k => !order.includes(k))]
  const rows = keys
    .map(key => ({ key, cell: table[key] as LowPositionConditionalCell | undefined }))
    .filter(r => r.cell?.['20']?.fwd)

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Segmented
          size="sm"
          items={COND_DIMS.map(d => ({ key: d.key, label: d.label }))}
          value={dim}
          onChange={k => setDim(k as CondDim)}
        />
        <span className="text-label text-muted">20 日 · 收盘→收盘 · 每 5 交易日抽样</span>
      </div>
      {rows.length === 0 ? (
        <Callout tone="warn" title="该条件下没有样本">
          {dim === 'batch' && stage === 'dt_ready'
            ? '左侧临界属于下行态，没有底部形成的批次。'
            : '这个分段/维度在当前产物里没有 20 日样本。'}
        </Callout>
      ) : (
        <Table>
          <thead>
            <tr>
              <TableHeaderCell>条件</TableHeaderCell>
              <TableHeaderCell align="right">20 日中位</TableHeaderCell>
              <TableHeaderCell align="right">20 日胜率</TableHeaderCell>
              <TableHeaderCell align="right">样本（股票-日）</TableHeaderCell>
              <TableHeaderCell align="right">信号日</TableHeaderCell>
              <TableHeaderCell align="right">波数</TableHeaderCell>
            </tr>
          </thead>
          <tbody>
            {rows.map(({ key, cell }) => {
              const h = cell?.['20']
              if (!h) return null
              return (
                <TableRow key={key}>
                  <TableCell>{condLabel(dim, key)}</TableCell>
                  <TableCell align="right" numeric><Pct value={h.fwd.median} /></TableCell>
                  <TableCell align="right" numeric>{fmtPctPoint(h.fwd.win * 100, 1)}</TableCell>
                  <TableCell align="right" numeric>{h.fwd.n.toLocaleString()}</TableCell>
                  <TableCell align="right" numeric>{h.n_dates}</TableCell>
                  <TableCell align="right" numeric>{h.n_waves > 0 ? h.n_waves : '—'}</TableCell>
                </TableRow>
              )
            })}
          </tbody>
        </Table>
      )}
      <Footnote>
        条件基线：同段 × 指数五态 / H2 翻档 / 早批-落后批，20 日收盘→收盘（与上方基线同口径）。
        H2 翻档取「最近一个已完成 20 个自然日窗的底部事件波」：低翻回 ≤15%、高翻回 ≥57%、中间 15%~57%；
        完成超过 30 个交易日记「过期」，从未完成记「无」；页头 H2 可能是未完成波。早批/落后批只用于底部形成两段：
        早批 = 波首 −2~+3 自然日转入，落后批 = +3~+20 自然日，其余记「其他」；同一波会先计入标签桶、30 交易日后计入「过期」。
        主口径为上证，中证500 为对照。每 5 交易日抽样、样本高度重叠；这是描述性条件基线，不是显著性结论。
      </Footnote>
    </div>
  )
}

function PreregPanel({ conditional }: { conditional: LowPositionConditional }) {
  const dec = conditional.decision
  const folds = conditional.walk_forward ?? []
  const combos = Object.entries(conditional.combos ?? {})
  const periods = ['2024', '2025', '2026', 'all'] as const

  return (
    <div className="space-y-4">
      <Callout
        tone={dec.passed ? 'accent' : 'danger'}
        title={dec.passed ? '预注册检验：通过' : '预注册检验：未通过'}
      >
        <div className="font-medium">{dec.conclusion}</div>
        <div className="mt-1 text-label text-secondary">判据：{dec.rule}</div>
      </Callout>

      <div className="overflow-x-auto">
        <Table>
          <thead>
            <tr>
              <TableHeaderCell>测试折</TableHeaderCell>
              <TableHeaderCell>训练选中</TableHeaderCell>
              <TableHeaderCell align="right">测试样本（股票-日 / 信号日）</TableHeaderCell>
              <TableHeaderCell align="right">净超额中位（0.20%）</TableHeaderCell>
              <TableHeaderCell align="right">净收益胜率</TableHeaderCell>
              <TableHeaderCell align="right">成本 0.30% 净超额</TableHeaderCell>
              <TableHeaderCell>结果</TableHeaderCell>
            </tr>
          </thead>
          <tbody>
            {folds.map(f => (
              <TableRow key={f.name}>
                <TableCell><span className="font-mono tabular-nums">{f.name}</span> 年</TableCell>
                <TableCell>
                  {f.selected ? (
                    <span title={f.description}>
                      <span className="font-mono text-label">{f.selected}</span>
                      <div className="text-label text-muted">{COMBO_LABEL[f.selected] ?? f.description ?? ''}</div>
                    </span>
                  ) : '—'}
                </TableCell>
                <TableCell align="right" numeric>
                  {f.test ? `${f.test.n.toLocaleString()} / ${f.test.n_dates}` : '—'}
                </TableCell>
                <TableCell align="right" numeric>
                  {f.test ? <Pct value={f.test.net_excess_median} /> : '—'}
                </TableCell>
                <TableCell align="right" numeric>
                  {f.test ? fmtPctPoint(f.test.net_win * 100, 1) : '—'}
                </TableCell>
                <TableCell align="right" numeric>
                  {f.test_cost_030 ? <Pct value={f.test_cost_030.net_excess_median} /> : '—'}
                </TableCell>
                <TableCell>
                  <span className={f.passed ? 'text-accent' : 'text-danger'}>{f.passed ? '通过' : '未通过'}</span>
                  {(f.reasons ?? []).length > 0 && (
                    <div className="text-label text-muted">{f.reasons!.join('；')}</div>
                  )}
                  {f.reason && <div className="text-label text-muted">{f.reason}</div>}
                </TableCell>
              </TableRow>
            ))}
          </tbody>
        </Table>
      </div>

      <div className="overflow-x-auto">
        <Table>
          <thead>
            <tr>
              <TableHeaderCell>预注册组合</TableHeaderCell>
              {periods.map(p => (
                <TableHeaderCell key={p} align="right">{p === 'all' ? '全窗口' : `${p} 年`}</TableHeaderCell>
              ))}
            </tr>
          </thead>
          <tbody>
            {combos.map(([key, c]) => (
              <TableRow key={key}>
                <TableCell>
                  <span className="font-mono text-label">{key}</span>
                  <div className="text-label text-muted">{COMBO_LABEL[key] ?? c.description}</div>
                </TableCell>
                {periods.map(p => {
                  const x: LowPositionComboPeriod | null = c.periods?.[p] ?? null
                  const base = x?.costs?.['0.002'] ?? null
                  return (
                    <TableCell key={p} align="right" numeric>
                      {x && base ? (
                        <div>
                          <Pct value={base.net_excess_median} />
                          <div className="text-label font-normal text-muted">
                            胜 {fmtPctPoint(base.net_win * 100, 1)} · n={x.n.toLocaleString()}
                          </div>
                        </div>
                      ) : '—'}
                    </TableCell>
                  )
                })}
              </TableRow>
            ))}
          </tbody>
        </Table>
      </div>

      <Footnote>
        预注册：docs/low-position-prereg-20261217.md（组合、成本、切分与判据先写定，跑完不回改）。
        基础条件 = 信号日成交额 ≥1 亿 + 当日非涨停 + 当前简称 ST/退市剔除；
        可执行收益 = t+1 开盘买 → t+1+20 开盘卖；市场 = 同日同法全样本等权。
        成本基准 0.20%（佣金 0.05% + 卖出印花税 0.05% + 滑点 0.10%），敏感 0.10% / 0.30%。
        walk-forward：测试 2025、2026 两折，训练期选 base 0.20% 净超额中位最高的组合（n≥200、信号日≥10），
        测试期不回头改规则。2024–2026 所有组合-年度的毛超额中位均为负——扣成本前已跑输等权市场，成本不是决定因素。
        两折均未通过，因此不接策略/监控；产物中另含全窗口、分年度与成本敏感性明细。
      </Footnote>
    </div>
  )
}

/** 折叠摘要行里的关键读数：当前阶段 20 日中位/胜率 + 最近年度，避免展开才看见。 */
function baselineHint(baseline: LowPositionBaseline | null, stage: string): string {
  if (!baseline) return '尚未回放'
  const seg20 = baseline.segments?.[stage]?.['20']?.fwd ?? null
  const yearMap = baseline.segments_by_year?.[stage]
  const years = yearMap ? Object.keys(yearMap).sort() : []
  const latestYear = years.length > 0 ? years[years.length - 1] : null
  const latest = latestYear && yearMap ? (yearMap[latestYear]?.['20'] ?? null) : null
  const parts: string[] = []
  if (seg20) parts.push(`20 日中位 ${fmtPct(seg20.median)} · 胜率 ${fmtPctPoint(seg20.win * 100, 1)}`)
  if (latest && latestYear) parts.push(`${latestYear} 年 ${fmtPct(latest.median)} / ${fmtPctPoint(latest.win * 100, 1)}`)
  return parts.length > 0 ? parts.join(' · ') : '点开看明细'
}

export function LowPosition() {
  const [preview, setPreview] = useState<string | null>(null)
  const [stage, setStage] = useState('dt_ready')
  const [industry, setIndustry] = useState('')
  const q = useQuery({
    queryKey: QK.lowPosition,
    queryFn: () => api.lowPosition(),
    staleTime: 60_000,
  })
  const data = q.data

  /** 行业表点选：写入候选池筛选，并滚回候选表（行业下拉是唯一筛选状态）。 */
  const pickIndustry = (next: string) => {
    setIndustry(next)
    const el = document.getElementById('candidate-pool')
    if (el && typeof el.scrollIntoView === 'function') el.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  return (
    <PageFrame
      width="full"
      title="低位潜伏"
      eyebrow="低位潜伏 · 个股五态机 · 距状态切换还有多远"
      subtitle="用个股自己的五态机找低位、接近状态切换的观察池；指数五态、全市场宽度与历史回放只作背景与校准。"
      meta={(
        <>
          <span className="font-mono tabular-nums">五态日 {data?.as_of ?? '—'}</span>
          <span aria-hidden className="text-border">·</span>
          <span className="font-mono tabular-nums">指标日 {data?.metrics_as_of ?? '—'}</span>
          <span aria-hidden className="text-border">·</span>
          <span>五态 θ=25% · band=10%</span>
        </>
      )}
      actions={(
        <Button
          size="sm"
          variant="outline"
          icon={RefreshCw}
          onClick={() => q.refetch()}
          disabled={q.isFetching}
          title="刷新（服务端按输入指纹缓存）"
        />
      )}
    >
      {q.isLoading ? (
        <div className="py-16 text-center text-meta text-muted">正在读取五态进度…</div>
      ) : q.isError ? (
        <Callout tone="danger" title="接口读取失败">
          后端未响应或数据目录不可读。先点「刷新」重试；持续失败请检查后端日志。
        </Callout>
      ) : !data || data.state !== 'ok' ? (
        <Callout tone="warn" title="暂无低位潜伏数据">
          {data?.reason ?? '先在「数据」页同步日 K，并等个股五态重放（reconciler 18:30 兜底）。'}
        </Callout>
      ) : (
        <div className="space-y-6">
          {!data.data.aligned && (
            <Callout tone="warn" title="数据日未对齐">
              五态进度日 {data.data.progress_as_of ?? '—'} 与指标日 {data.data.metrics_as_of ?? '—'} 不一致：
              行情分区还没跟上或缺失，回撤/收益/成交额请勿跨日使用。
            </Callout>
          )}

          <StatStrip
            cols={4}
            divider
            items={[
              {
                label: '市场底确认（事件）',
                value: data.market.stock_state?.event?.verdict ?? '—',
                tone: data.market.stock_state?.event?.verdict === '成立'
                  ? 'accent'
                  : data.market.stock_state?.event?.verdict === '失败' ? 'danger' : 'warn',
                sub: data.market.stock_state?.event
                  ? `波首 ${data.market.stock_state.event.first_date} · 峰值 ${data.market.stock_state.event.peak} 只`
                  : '没有事件记录',
              },
              {
                label: '个股底部形成占比',
                value: fmtPctPoint((data.market.stock_state?.shares?.bottom_forming ?? 0) * 100, 1),
                sub: data.market.stock_state
                  ? `${data.market.stock_state.n.toLocaleString()} 只各自跑五态 · 下行 ${fmtPctPoint((data.market.stock_state.shares?.downtrend ?? 0) * 100, 1)}`
                  : '个股五态快照缺失',
              },
              {
                label: '潜伏候选（三阶段）',
                value: data.summary.n_candidates.toLocaleString(),
                sub: `左侧 ${data.summary.stage_counts.dt_ready ?? 0} · 早段 ${data.summary.stage_counts.bf_early ?? 0} · 前夜 ${data.summary.stage_counts.bf_ready ?? 0}`,
              },
              {
                label: 'H2 早批翻回率',
                value: data.market.stock_state?.event_h2
                  ? fmtPctPoint(data.market.stock_state.event_h2.revert_rate * 100, 1)
                  : '—',
                tone: data.market.stock_state?.event_h2?.complete === false
                  ? 'warn'
                  : data.market.stock_state?.event_h2?.kind === 'low_revert'
                    ? 'accent'
                    : data.market.stock_state?.event_h2?.kind === 'high_revert' ? 'danger' : 'warn',
                sub: data.market.stock_state?.event_h2
                  ? `早批 ${data.market.stock_state.event_h2.early_n} 只 · 20 个自然日窗${data.market.stock_state.event_h2.complete === false ? `（窗口未满，至 ${data.market.stock_state.event_h2.window_end ?? '—'}）` : ''}`
                  : '无 H2 记录',
              },
            ]}
          />

          <CandidatePool
            data={data}
            stage={stage}
            setStage={setStage}
            industry={industry}
            setIndustry={setIndustry}
            onOpenStock={setPreview}
          />

          <IndustryPanel data={data} active={industry} onPick={pickIndustry} />

          <MarketClock data={data} />

          <SectionHeading
            collapsible
            defaultOpen={!data.baseline}
            title="历史基线 · 五态分段回放"
            hint={baselineHint(data.baseline, stage)}
            lead={data.baseline
              ? `不是页面自评：用 ${data.baseline.window.start} 以来 ${data.baseline.window.symbols_done} 只股票的逐日五态重放，抽样统计每个分段之后 5/20/60 个交易日的中位收益、胜率与样本，并给出回撤分桶与分年度稳定性。`
              : '不是页面自评：五态分段回放基线（尚未生成）。'}
            right={<span className="font-mono tabular-nums">未扣成本 · 描述性</span>}
          >
            <div className="mt-3">
              <BaselinePanel
                baseline={data.baseline}
                stage={stage}
                currentN={data.market.stock_state?.n ?? null}
              />
            </div>
          </SectionHeading>

          <SectionHeading
            collapsible
            defaultOpen={!data.conditional}
            title="条件基线与预注册检验"
            hint={data.conditional
              ? (data.conditional.decision.passed ? '预注册检验：通过' : '预注册检验：未通过 · 不接策略/监控')
              : '尚未回放'}
            lead="同段 × 指数五态 / H2 翻档 / 早批-落后批的条件基线，以及预注册组合的 walk-forward 与成本检验。"
            right={<span className="font-mono tabular-nums">可执行 · 含成本</span>}
          >
            <div className="mt-3">
              {data.conditional ? (
                <div className="space-y-6">
                  <ConditionalPanel conditional={data.conditional} stage={stage} />
                  <PreregPanel conditional={data.conditional} />
                </div>
              ) : (
                <Callout tone="warn" title="尚未回放条件基线与预注册检验">
                  还没有 <span className="font-mono">data/low_position/conditional.json</span>。在 backend 目录运行
                  <span className="font-mono"> .venv/Scripts/python.exe -m scripts.low_position_conditional </span>
                  生成后刷新本页。缺失显示为「未验证」，不补零。
                </Callout>
              )}
            </div>
          </SectionHeading>

          <SectionHeading
            collapsible
            title="口径"
            hint="五态机 · 分段 · 指标 · 数据日"
          >
            <div className="mt-3">
              <MethodNotes data={data} />
            </div>
          </SectionHeading>
        </div>
      )}

      <StockPreviewDialog symbol={preview} onClose={() => setPreview(null)} />
    </PageFrame>
  )
}
