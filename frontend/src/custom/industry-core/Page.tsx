/**
 * 行业核心 `/industry-core`。
 *
 * 每个同花顺行业（分类首段）一个「绝对核心」，用三档估值价格带 + 7 项条件回答：
 * 现在贵不贵、为什么是它、如果恐慌下跌缺哪几项。
 *
 * 全部是研究口径：价格带来自身历史估值分布，不是目标价；条件满足不等于买入。
 * 数据只读盘后产物 `data/industry_core/latest.json`，不在请求路径重算。
 */
import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { RefreshCw } from 'lucide-react'
import {
  Badge,
  Button,
  Callout,
  Card,
  Footnote,
  Metric,
  MetricGrid,
  PageFrame,
  SearchField,
  SectionHeading,
  Segmented,
  StatStrip,
  SubHeading,
  Table,
  TableCell,
  TableHeaderCell,
  TableRow,
} from '@/components/ui'
import {
  api,
  type IndustryCoreCheck,
  type IndustryCoreData,
  type IndustryCoreForward,
  type IndustryCorePriceBands,
  type IndustryCoreRow,
  type IndustryCoreZone,
} from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { cn } from '@/lib/cn'
import { fmtBigNum, fmtBp, fmtPct, fmtPctPoint, fmtPrice } from '@/lib/format'
import { STATE_CN } from '@/lib/etfLifecycleState'

const ZONE_LABEL: Record<IndustryCoreZone, string> = {
  extreme: '极端带', cheap: '便宜带', fair: '合理带',
  expensive: '偏贵', unavailable: '无法锚定',
}
const ZONE_TONE: Record<IndustryCoreZone, 'accent' | 'neutral' | 'warn'> = {
  extreme: 'accent', cheap: 'accent', fair: 'neutral',
  expensive: 'warn', unavailable: 'warn',
}
const ZONE_RANK: Record<IndustryCoreZone, number> = {
  extreme: 0, cheap: 1, fair: 2, expensive: 3, unavailable: 4,
}
const METHOD_LABEL: Record<string, string> = {
  norm_pe: '正常化 PE', ttm_pe: 'TTM PE', norm_fcf_yield: 'FCF 收益率',
}
const STATUS_RANK: Record<string, number> = {
  '条件满足（研究口径）': 0, '接近（研究口径）': 1, '观察': 2, '无法锚定': 3,
}
const FIN_INDUSTRIES = new Set(['银行', '保险', '证券', '多元金融'])

type CoreFilter = 'all' | 'cheap' | 'near' | 'unavailable'
type CoreSort = 'chance' | 'industry'

function zoneOf(row: IndustryCoreRow): IndustryCoreZone {
  return row.price_bands?.zone ?? 'unavailable'
}

function verdictTone(row: IndustryCoreRow): 'accent' | 'warn' | 'neutral' {
  if (row.verdict.condition_met) return 'accent'
  if (row.verdict.status.startsWith('接近') || row.verdict.status === '无法锚定') return 'warn'
  return 'neutral'
}

function isNear(row: IndustryCoreRow): boolean {
  return row.verdict.condition_met || row.verdict.status.startsWith('接近')
}

function isUnanchorable(row: IndustryCoreRow): boolean {
  return !row.price_bands || row.price_bands.zone === 'unavailable'
    || row.verdict.status === '无法锚定'
}

function methodValue(key: string, value: number | null): string {
  if (value == null) return '—'
  if (key === 'norm_fcf_yield') return fmtPctPoint(value * 100, 1)
  return `${fmtPrice(value)}×`
}

function pctText(pct: number | null | undefined): string {
  return pct == null ? '—' : fmtPctPoint(pct * 100, 0)
}

function PriceRuler({
  bands, price, showLabels = true, compact = false,
}: {
  bands: IndustryCorePriceBands
  price: number | null
  showLabels?: boolean
  compact?: boolean
}) {
  const lo = Math.min(bands.extreme, bands.cheap[0], bands.fair[0],
    price ?? bands.extreme) * 0.92
  const hi = Math.max(bands.fair[1], price ?? bands.fair[1]) * 1.08
  const span = Math.max(hi - lo, 1e-9)
  const pos = (v: number) => Math.max(0, Math.min(100, ((v - lo) / span) * 100))
  const cheapL = pos(bands.cheap[0])
  const cheapR = pos(bands.cheap[1])
  const fairL = pos(bands.fair[0])
  const fairR = pos(bands.fair[1])
  const extremeR = pos(bands.extreme)
  const current = price != null ? pos(price) : null
  const title = `现价 ${fmtPrice(price)}；合理带 ${fmtPrice(bands.fair[0])}–${fmtPrice(bands.fair[1])}；`
    + `便宜带 ${fmtPrice(bands.cheap[0])}–${fmtPrice(bands.cheap[1])}；极端 ≤ ${fmtPrice(bands.extreme)}`
  return (
    <div
      role="img"
      aria-label={title}
      title={title}
      className={compact ? 'w-full' : 'w-full'}
    >
      <div className={cn('relative rounded-chip bg-elevated', compact ? 'h-2' : 'h-3')}>
        <div className="absolute inset-y-0 left-0 rounded-l-chip bg-accent/55"
          style={{ width: `${extremeR}%` }} />
        <div className="absolute inset-y-0 bg-accent/30"
          style={{ left: `${cheapL}%`, width: `${Math.max(cheapR - cheapL, 0)}%` }} />
        <div className="absolute inset-y-0 bg-foreground/10"
          style={{ left: `${fairL}%`, width: `${Math.max(fairR - fairL, 0)}%` }} />
        {current != null && (
          <div className="absolute -top-1 bottom-[-2px] w-[2px] -translate-x-1/2 bg-foreground"
            style={{ left: `${current}%` }} />
        )}
      </div>
      {showLabels && (
        <div className="mt-1 flex flex-wrap items-baseline gap-x-2 gap-y-0.5 font-mono text-label tabular-nums text-muted">
          <span>极端 ≤ {fmtPrice(bands.extreme)}</span>
          <span>便宜带 {fmtPrice(bands.cheap[0])}–{fmtPrice(bands.cheap[1])}</span>
          <span>合理带 {fmtPrice(bands.fair[0])}–{fmtPrice(bands.fair[1])}</span>
        </div>
      )}
    </div>
  )
}

function ConditionList({ checks, full = false }: { checks: IndustryCoreCheck[]; full?: boolean }) {
  return (
    <ul className="space-y-1">
      {checks.map(c => (
        <li key={c.key} className="flex items-start gap-1.5 text-label leading-[1.5]">
          <span
            aria-hidden
            className={cn('mt-[5px] h-1.5 w-1.5 shrink-0 rounded-full',
              c.ok ? 'bg-accent' : 'bg-danger')}
          />
          <span className={c.ok ? 'text-secondary' : 'text-muted'}>
            {c.label}
            {full && (
              <span className="block font-mono text-label leading-[1.5] text-muted">{c.detail}</span>
            )}
          </span>
        </li>
      ))}
    </ul>
  )
}

function MethodList({ bands }: { bands: IndustryCorePriceBands }) {
  const entries = Object.entries(bands.methods)
  if (!entries.length) return <Footnote>历史估值样本不足，没有可用的估值锚。</Footnote>
  return (
    <div className="space-y-1">
      {entries.map(([key, m]) => (
        <div key={key} className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 border-b border-border/50 py-1 text-label last:border-b-0">
          <span className="text-muted">
            {METHOD_LABEL[key] ?? key}
            {m.cheap_side === 'high' ? '（越高越便宜）' : '（越低越便宜）'}
          </span>
          <span className="font-mono tabular-nums text-secondary">
            {methodValue(key, m.current)} · {pctText(m.percentile)} 分位 · {ZONE_LABEL[m.zone]} · n={m.samples}
          </span>
        </div>
      ))}
    </div>
  )
}

function PriorityCard({ row }: { row: IndustryCoreRow }) {
  const bands = row.price_bands
  const failed = row.verdict.failed
  return (
    <Card tone={row.verdict.condition_met ? 'accent' : 'warn'} className="p-3">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge tone="neutral" variant="soft">{row.industry}</Badge>
            <Badge tone={row.core.stable ? 'accent' : 'warn'} variant="dot">
              {row.core.stable ? '核心稳固' : '核心待确认'}
            </Badge>
            {row.state && (
              <Badge tone="neutral" variant="dot">{STATE_CN[row.state] ?? row.state}</Badge>
            )}
            {row.trap_flags.length > 0 && (
              <Badge tone="warn" variant="dot">陷阱提示 {row.trap_flags.length}</Badge>
            )}
          </div>
          <div className="mt-1 truncate text-title font-medium text-foreground">
            {row.name ?? row.symbol}
          </div>
          <div className="font-mono text-label text-muted">{row.symbol}</div>
        </div>
        <Badge tone={verdictTone(row)}>{row.verdict.status}</Badge>
      </div>

      {bands ? (
        <div className="mt-3">
          <PriceRuler bands={bands} price={row.price} />
        </div>
      ) : (
        <div className="mt-3 text-label text-muted">价格带无法锚定</div>
      )}

      <div className="mt-2 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-label text-muted">
        <span>现价 <span className="font-mono text-foreground">{fmtPrice(row.price)}</span></span>
        {bands && (
          <span>
            主锚 <span className="font-mono">{METHOD_LABEL[bands.primary] ?? bands.primary}</span>
            {' '}· {pctText(bands.current_percentile)} 分位
          </span>
        )}
        <span>条件 <span className="font-mono text-foreground">{row.verdict.passed}/{row.verdict.total}</span></span>
      </div>

      <div className="mt-3 border-t border-border/60 pt-2">
        <SubHeading right={`${row.verdict.passed}/${row.verdict.total}`}>买入理由（研究口径）</SubHeading>
        <div className="mt-1.5">
          <ConditionList checks={row.conditions} />
        </div>
      </div>
      <Footnote className="mt-2">
        {failed.length ? `缺口：${failed.join('、')}。` : '7 项条件齐备，仍只是研究口径，不是买入判定。'}
      </Footnote>
    </Card>
  )
}

function DetailCard({
  row, trapGaps, trapNote, expectationNote,
}: {
  row: IndustryCoreRow
  trapGaps: string[]
  trapNote: string
  expectationNote: string
}) {
  const bands = row.price_bands
  const f = row.fundamentals
  const stress = row.stress
  const isFin = FIN_INDUSTRIES.has(row.industry)
  const cycleCheck = row.conditions.find(c => c.key === 'cycle')
  return (
    <Card tone={row.verdict.condition_met ? 'accent' : undefined} className="p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge tone="neutral">{row.industry}</Badge>
            <Badge tone={row.core.stable ? 'accent' : 'warn'} variant="dot">
              {row.core.stable ? '核心稳固' : '核心待确认'}
            </Badge>
            <Badge tone="warn" variant="dot">研究口径 · 未验证</Badge>
            {row.trap_flags.length > 0 && (
              <Badge tone="warn" variant="dot">陷阱提示 {row.trap_flags.length}</Badge>
            )}
          </div>
          <div className="mt-1 text-heading font-medium text-foreground">
            {row.name ?? row.symbol}
            <span className="ml-2 font-mono text-meta font-normal text-muted">{row.symbol}</span>
          </div>
          <div className="mt-1 text-label text-muted">
            核心分 {row.core.score ?? '—'}（行业组内）· 市值 #{row.core.mcap_rank} · 营收 #{row.core.rev_rank}
            {' '}· 近 5 年营收前三 {row.core.rev_top3_years}/5、净利前三 {row.core.ni_top3_years}/5
            {' '}· {row.core.n_years} 年账
          </div>
        </div>
        <Badge tone={verdictTone(row)}>{row.verdict.status}</Badge>
      </div>

      {bands ? (
        <div className="mt-4">
          <PriceRuler bands={bands} price={row.price} />
          <div className="mt-1 text-label text-muted">
            主锚：{METHOD_LABEL[bands.primary] ?? bands.primary}；自身历史
            {' '}{pctText(bands.current_percentile)} 分位；距便宜带上沿
            {' '}<span className="font-mono">{fmtPct(bands.distance_to_cheap_pct, 1)}</span>
          </div>
        </div>
      ) : (
        <div className="mt-4">
          <Callout tone="warn" title="价格带无法锚定">
            {row.anchor_reason ?? '盈利/FCF 历史样本不足，或者现价/股本缺失。页面不补零、不给假价格。'}
          </Callout>
        </div>
      )}

      <MetricGrid cols={4} divided className="mt-4">
        <Metric label="现价" value={fmtPrice(row.price)} />
        <Metric label="便宜带上沿" value={bands ? fmtPrice(bands.cheap[1]) : '—'} />
        <Metric label="极端价" value={bands ? `≤ ${fmtPrice(bands.extreme)}` : '—'} />
        <Metric label="条件通过" value={`${row.verdict.passed}/${row.verdict.total}`} />
        <Metric label="正常化 ROE"
          value={f.norm_roe == null ? '—' : fmtPctPoint(f.norm_roe * 100, 1)}
          tone={f.norm_roe != null && f.norm_roe >= 0.10 ? 'accent' : 'warn'} />
        <Metric label="OCF / NI" value={isFin || f.ocf_ni == null ? '—' : f.ocf_ni.toFixed(2)}
          title={isFin ? '金融业不套用 OCF/NI 阈值' : undefined} />
        <Metric label="负债率" value={isFin || f.debt == null ? '—' : fmtPctPoint(f.debt * 100, 1)}
          title={isFin ? '金融业负债率与其他行业不可比，本页不用于判定' : undefined} />
        <Metric label="周期位置" value={f.cycle_pos == null ? '—' : `${fmtPrice(f.cycle_pos)}×`}
          tone={cycleCheck?.ok ? 'accent' : (f.cycle_pos == null ? 'muted' : 'warn')}
          title={cycleCheck?.ok && f.cycle_pos != null && f.cycle_pos > 1.5
            ? 'TTM PE 主锚（长周期成长），不套用周期位置阈值' : undefined} />
        <Metric label="TTM 营收同比" value={fmtPct(f.rev_yoy)} />
        <Metric label="TTM 净利同比" value={fmtPct(f.ni_yoy)} />
        <Metric label="最新单季净利同比" value={fmtPct(f.q_ni_yoy)} />
        <Metric label="近 20 日" value={fmtPct(stress.ret20)} />
        <Metric label="自身 20 日分位" value={pctText(stress.ret20_pct)} />
        <Metric label="距 250 日高" value={fmtPct(stress.dd250)} />
        <Metric label="市值" value={fmtBigNum(row.mcap)} />
        <Metric label="五态" value={row.state ? (STATE_CN[row.state] ?? row.state) : '—'} />
      </MetricGrid>

      <div className="mt-4 grid gap-4 border-t border-border/60 pt-3 lg:grid-cols-2">
        <div>
          <SubHeading>买入理由 / 缺口（7 项）</SubHeading>
          <div className="mt-1.5">
            <ConditionList checks={row.conditions} full />
          </div>
        </div>
        <div>
          <SubHeading>估值锚交叉</SubHeading>
          <div className="mt-1.5">
            {bands ? <MethodList bands={bands} /> : <Footnote>没有可用估值锚。</Footnote>}
          </div>
          {bands && bands.warnings.length > 0 && (
            <div className="mt-2 space-y-1">
              {bands.warnings.map((w, i) => (
                <div key={i} className="text-label leading-[1.6] text-warning">· {w}</div>
              ))}
            </div>
          )}
        </div>
      </div>

      <div className="mt-3 border-t border-border/60 pt-2">
        <SubHeading right="研究诊断">预期差（简化反向 DCF）</SubHeading>
        {row.expectations ? (
          <>
            <div className="mt-1.5 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-label text-muted">
              <span>正常化 FCF 收益率 <span className="font-mono text-foreground">{fmtPct(row.expectations.fcf_yield, 1)}</span></span>
              <span>历史 10 年营收 CAGR <span className="font-mono text-foreground">{fmtPct(row.expectations.historical_revenue_cagr, 1)}</span></span>
            </div>
            <div className="mt-1.5 space-y-1">
              {row.expectations.scenarios.map(s => (
                <div key={s.required_return}
                  className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 border-b border-border/50 py-1 text-label last:border-b-0">
                  <span className="text-muted">{fmtPctPoint(s.required_return * 100, 0)} 要求回报</span>
                  <span className="font-mono tabular-nums text-secondary">
                    简化 EPV/市值 {s.epv_ratio == null ? '—' : s.epv_ratio.toFixed(2)}
                    {' '}· 隐含永续增速 {fmtPct(s.implied_growth, 1)}
                  </span>
                </div>
              ))}
            </div>
            <Footnote className="mt-1.5">{expectationNote}</Footnote>
          </>
        ) : (
          <Footnote className="mt-1.5">无正正常化 FCF，或金融业未建模，未做预期诊断。</Footnote>
        )}
      </div>

      <div className="mt-3 border-t border-border/60 pt-2">
        <SubHeading right={`${row.trap_flags.length} 项`}>陷阱雷达（数据可用项）</SubHeading>
        {row.trap_flags.length > 0 ? (
          <ul className="mt-1.5 space-y-1">
            {row.trap_flags.map(f => (
              <li key={f.key} className="text-label leading-[1.6] text-warning">
                · {f.label}
                <span className="block font-mono text-label text-muted">{f.detail}</span>
              </li>
            ))}
          </ul>
        ) : (
          <Footnote>本地可用数据没有触发陷阱提示。</Footnote>
        )}
        <Footnote className="mt-1.5">
          {trapNote}
          {trapGaps.length > 0 && ` 尚未接入：${trapGaps.join('、')}。`}
        </Footnote>
      </div>

      <div className="mt-3 border-t border-border/60 pt-2">
        <Footnote>
          估值口径：{bands?.method ?? '—'}。价格带是历史估值分布，不是目标价或收益预测；
          证据等级={row.evidence.level}、verified={String(row.evidence.verified)}；
          预注册：{row.evidence.prereg_doc}。{row.evidence.note}
        </Footnote>
      </div>
    </Card>
  )
}

function marketStateText(state: string | null): string {
  if (state === 'risk_off') return '风险规避（20 日广度 < 50%）'
  if (state === 'risk_on') return '风险偏好正常（20 日广度 ≥ 50%）'
  return '环境未知'
}

function forwardStatusText(status: string): string {
  if (status === 'pending_entry') return '待入场'
  if (status === 'tracking') return '跟踪中'
  if (status === 'matured') return '已到期'
  return status
}

function forwardStatusTone(status: string): 'neutral' | 'accent' | 'warn' {
  if (status === 'matured') return 'accent'
  if (status === 'tracking') return 'warn'
  return 'neutral'
}

function ForwardLedger({ forward }: { forward: IndustryCoreForward }) {
  const summary = forward.summary
  const entries = [...forward.entries].sort((a, b) => b.signal_as_of.localeCompare(a.signal_as_of))
  if (!entries.length) {
    return (
      <Callout tone="neutral" title="尚未出现 7/7 信号">
        账本从 {summary.started_as_of ?? '—'} 开始，每日盘后跟随快照更新；截至
        {' '}{summary.last_evaluated_as_of ?? '—'} 仍为 0 条信号。
        「条件满足（研究口径）」才入账，接近或价格带内不入账。
      </Callout>
    )
  }
  const h20 = summary.horizons['20']
  const h60 = summary.horizons['60']
  return (
    <>
      <div className="mb-2 flex flex-wrap items-baseline gap-x-4 gap-y-1 text-label text-muted">
        <span>信号 <span className="font-mono text-foreground">{summary.signals}</span></span>
        <span>待入场 <span className="font-mono text-foreground">{summary.pending_entry}</span></span>
        <span>跟踪中 <span className="font-mono text-foreground">{summary.tracking}</span></span>
        <span>已到期 <span className="font-mono text-foreground">{summary.matured}</span></span>
        <span>
          20 日 n=<span className="font-mono text-foreground">{h20.n_done}</span>，净超额中位
          {' '}<span className="font-mono text-foreground">{fmtPct(h20.net_excess_median, 2)}</span>
        </span>
        <span>
          60 日 n=<span className="font-mono text-foreground">{h60.n_done}</span>，净超额中位
          {' '}<span className="font-mono text-foreground">{fmtPct(h60.net_excess_median, 2)}</span>
        </span>
      </div>
      <Table>
        <thead>
          <tr>
            <TableHeaderCell>信号</TableHeaderCell>
            <TableHeaderCell>核心</TableHeaderCell>
            <TableHeaderCell>入场</TableHeaderCell>
            <TableHeaderCell align="right">20 日净超额</TableHeaderCell>
            <TableHeaderCell align="right">60 日净超额</TableHeaderCell>
            <TableHeaderCell>状态</TableHeaderCell>
          </tr>
        </thead>
        <tbody>
          {entries.map(e => {
            const h20e = e.horizons['20']
            const h60e = e.horizons['60']
            return (
              <TableRow key={e.id}>
                <TableCell numeric>
                  <div>{e.signal_as_of}</div>
                  <div className="text-label text-muted">收 {fmtPrice(e.signal_price)}</div>
                </TableCell>
                <TableCell>
                  <div className="text-body text-foreground">{e.name ?? e.symbol}</div>
                  <div className="font-mono text-label text-muted">{e.industry} · {e.symbol}</div>
                </TableCell>
                <TableCell numeric>
                  {e.entry.date ? (
                    <>
                      <div>{e.entry.date}</div>
                      <div className="text-label text-muted">开 {fmtPrice(e.entry.open)}</div>
                    </>
                  ) : '待入场'}
                </TableCell>
                <TableCell numeric>
                  {h20e.status === 'done' ? (
                    <>
                      <div>{fmtPct(h20e.net_excess_base, 2)}</div>
                      <div className="text-label text-muted">
                        {h20e.net_excess_base == null ? '无基准'
                          : h20e.benchmark_used === 'industry_size' ? '行业×市值' : '全市场'}
                      </div>
                    </>
                  ) : '—'}
                </TableCell>
                <TableCell numeric>
                  {h60e.status === 'done' ? (
                    <>
                      <div>{fmtPct(h60e.net_excess_base, 2)}</div>
                      <div className="text-label text-muted">
                        {h60e.net_excess_base == null ? '无基准'
                          : h60e.benchmark_used === 'industry_size' ? '行业×市值' : '全市场'}
                      </div>
                    </>
                  ) : '—'}
                </TableCell>
                <TableCell>
                  <Badge tone={forwardStatusTone(e.status)}>{forwardStatusText(e.status)}</Badge>
                </TableCell>
              </TableRow>
            )
          })}
        </tbody>
      </Table>
    </>
  )
}

export function IndustryCore() {
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<CoreFilter>('all')
  const [sort, setSort] = useState<CoreSort>('chance')
  const [selected, setSelected] = useState<string | null>(null)
  const q = useQuery({
    queryKey: QK.industryCore,
    queryFn: api.industryCore,
    staleTime: 60_000,
  })
  const data: IndustryCoreData | undefined = q.data
  const cores = data?.cores ?? []

  const priority = useMemo(() => {
    const near = cores.filter(isNear)
    if (near.length) return near.slice(0, 6)
    return [...cores].sort((a, b) => b.verdict.passed - a.verdict.passed).slice(0, 6)
  }, [cores])

  const filterCounts = useMemo(() => ({
    all: cores.length,
    cheap: cores.filter(c => ['extreme', 'cheap'].includes(zoneOf(c))).length,
    near: cores.filter(isNear).length,
    unavailable: cores.filter(isUnanchorable).length,
  }), [cores])

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase()
    let rows = cores.filter(c => {
      if (needle && !`${c.industry} ${c.name ?? ''} ${c.symbol}`.toLowerCase().includes(needle)) {
        return false
      }
      if (filter === 'cheap') return ['extreme', 'cheap'].includes(zoneOf(c))
      if (filter === 'near') return isNear(c)
      if (filter === 'unavailable') return isUnanchorable(c)
      return true
    })
    rows = [...rows].sort((a, b) => {
      if (sort === 'industry') {
        return a.industry.localeCompare(b.industry, 'zh-Hans-CN')
          || (a.name ?? a.symbol).localeCompare(b.name ?? b.symbol, 'zh-Hans-CN')
      }
      const sa = STATUS_RANK[a.verdict.status] ?? 4
      const sb = STATUS_RANK[b.verdict.status] ?? 4
      if (sa !== sb) return sa - sb
      const za = ZONE_RANK[zoneOf(a)]
      const zb = ZONE_RANK[zoneOf(b)]
      if (za !== zb) return za - zb
      if (b.verdict.passed !== a.verdict.passed) return b.verdict.passed - a.verdict.passed
      return (a.price_bands?.distance_to_cheap_pct ?? 999)
        - (b.price_bands?.distance_to_cheap_pct ?? 999)
    })
    return rows
  }, [cores, query, filter, sort])

  const detail = useMemo(() => {
    if (selected) {
      const picked = cores.find(c => c.symbol === selected)
      if (picked) return picked
    }
    return priority[0] ?? filtered[0] ?? null
  }, [selected, cores, priority, filtered])

  const header = (
    <PageFrame
      width="full"
      wrapSubtitle
      title="行业核心"
      eyebrow="行业核心 · 价格纪律 · 研究口径"
      subtitle="每个同花顺行业（分类首段）一个绝对核心：用自身 10 年 PE/FCF 估值给出合理/便宜/极端三档价格带（PB 不作价格参考），再用 7 项条件检查「为什么是它、为什么现在、还缺什么」，并单列陷阱雷达。这是研究口径，不是买入判定。"
      meta={(
        <>
          <span className="font-mono tabular-nums">数据日 {data?.as_of ?? '—'}</span>
          <span aria-hidden className="text-border">·</span>
          <span className="font-mono tabular-nums">口径 {data?.config_hash ?? '—'}</span>
          {data?.generated_at && (
            <>
              <span aria-hidden className="text-border">·</span>
              <span className="font-mono tabular-nums">生成 {data.generated_at}</span>
            </>
          )}
          {data?.stale && (
            <>
              <span aria-hidden className="text-border">·</span>
              <span className="text-warning">落后于五态日 {data.page_as_of ?? '—'}</span>
            </>
          )}
        </>
      )}
      actions={(
        <Button
          size="sm"
          variant="outline"
          icon={RefreshCw}
          onClick={() => q.refetch()}
          disabled={q.isFetching}
          title="刷新（重读盘后产物，不重算）"
        />
      )}
    >
      {q.isLoading ? (
        <div className="py-16 text-center text-meta text-muted">正在读取行业核心清单…</div>
      ) : q.isError ? (
        <Callout tone="danger" title="接口读取失败">
          后端未响应或行业核心快照不可读。先点「刷新」重试；持续失败请检查后端日志。
        </Callout>
      ) : !data || !data.available ? (
        <Callout tone="warn" title="行业核心清单尚未生成">
          {data?.reason ?? '盘后任务 industry_core 会在个股五态进度更新后自动生成。'}
        </Callout>
      ) : (
        <div className="space-y-6">
          <Callout tone="warn" title="研究口径 · 不是买入建议">
            {data.caveat} 预注册口径见 <span className="font-mono">{data.prereg_doc}</span>。
          </Callout>

          {data.stale && (
            <Callout tone="warn" title="行业核心清单落后于五态日">
              盘后清单任务会在个股五态更新后自动重算；若持续落后，请查看盘后任务记录中的「行业核心清单」。
            </Callout>
          )}

          <StatStrip
            cols={5}
            divider
            items={[
              { label: '覆盖行业', value: data.summary.industries },
              {
                label: '识别核心', value: data.summary.cores,
                sub: data.summary.missing_industries.length
                  ? `未识别：${data.summary.missing_industries.join('、')}` : '每行业 1 个',
              },
              { label: '可锚定价', value: data.summary.anchorable },
              {
                label: '便宜 / 极端', value: data.summary.cheap_or_extreme,
                tone: data.summary.cheap_or_extreme > 0 ? 'accent' : 'neutral',
              },
              {
                label: '条件满足', value: data.summary.conditions_met,
                tone: data.summary.conditions_met > 0 ? 'accent' : 'neutral',
                sub: `接近（研究口径）${data.summary.near}`,
              },
            ]}
          />

          <Footnote>
            陷阱雷达：{data.summary.trap_flagged} 个核心有本地可复核提示；
            {data.trap_gaps.join('、')}尚未接入，不能据此判定「不是陷阱」。
          </Footnote>

          {data.market && (
            <Callout tone="neutral" title="市场环境（只作背景，不参与条件判定）">
              {marketStateText(data.market.state)}；20 日广度
              <span className="font-mono"> {data.market.breadth_20d == null ? '—' : fmtPctPoint(data.market.breadth_20d * 100, 1)}</span>；
              等权日均 <span className="font-mono">{fmtBp(data.market.eq_ma20_bp, 1)}bp</span>
              {data.market.index && (
                <>
                  ；上证近 20 日 <span className="font-mono">{fmtPct(data.market.index.ret20, 1)}</span>、距 250 日高
                  {' '}<span className="font-mono">{fmtPct(data.market.index.dd250, 1)}</span>
                </>
              )}
              。{data.market.note}
            </Callout>
          )}

          {data.forward && (
            <Footnote>
              前向纸面账本自 {data.forward.summary.started_as_of ?? '—'} 起记录，当前
              {' '}<span className="font-mono text-foreground">{data.forward.summary.signals}</span> 条 7/7 信号
              （待入场 {data.forward.summary.pending_entry} · 跟踪中 {data.forward.summary.tracking}
              {' '}· 已到期 {data.forward.summary.matured}）；样本远未到判据前只记录事实。
            </Footnote>
          )}

          <SectionHeading
            title="优先看"
            hint={priority.some(isNear) ? '条件最接近 / 已满足' : '通过项最多（当前没有接近条件的核心）'}
            lead="条件满足只是研究口径下 7 项齐备；下面仍是研究观察，不是买入判定。"
          />
          {priority.length === 0 ? (
            <Callout tone="neutral" title="没有可用的行业核心">
              行业核心任务尚未产出，或数据不足。
            </Callout>
          ) : (
            <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
              {priority.map(row => <PriorityCard key={row.symbol} row={row} />)}
            </div>
          )}

          <SectionHeading
            title="全部行业核心"
            hint={`${filtered.length} / ${cores.length}`}
            lead="每行给出价格尺、主锚估值、7 项条件通过数和结论；点「明细」查看估值锚交叉与完整缺口。"
          />
          <div className="flex flex-wrap items-center gap-2">
            <SearchField
              value={query}
              onChange={setQuery}
              placeholder="行业 / 名称 / 代码"
              width="w-56"
            />
            <Segmented<CoreFilter>
              items={[
                { key: 'all', label: '全部', count: filterCounts.all },
                { key: 'cheap', label: '便宜/极端', count: filterCounts.cheap },
                { key: 'near', label: '接近/满足', count: filterCounts.near },
                { key: 'unavailable', label: '无法锚定', count: filterCounts.unavailable },
              ]}
              value={filter}
              onChange={setFilter}
            />
            <Segmented<CoreSort>
              items={[
                { key: 'chance', label: '机会优先' },
                { key: 'industry', label: '行业顺序' },
              ]}
              value={sort}
              onChange={setSort}
              size="sm"
            />
          </div>

          {filtered.length === 0 ? (
            <Callout tone="neutral" title="没有匹配的行业核心">
              换一个筛选条件或搜索词。
            </Callout>
          ) : (
            <Table>
              <thead>
                <tr>
                  <TableHeaderCell>行业 / 核心</TableHeaderCell>
                  <TableHeaderCell align="right">现价</TableHeaderCell>
                  <TableHeaderCell>价格尺</TableHeaderCell>
                  <TableHeaderCell>便宜带 / 极端价</TableHeaderCell>
                  <TableHeaderCell>主锚 · 分位</TableHeaderCell>
                  <TableHeaderCell>条件</TableHeaderCell>
                  <TableHeaderCell>结论</TableHeaderCell>
                  <TableHeaderCell>明细</TableHeaderCell>
                </tr>
              </thead>
              <tbody>
                {filtered.map(row => {
                  const bands = row.price_bands
                  const on = detail?.symbol === row.symbol
                  return (
                    <TableRow key={row.symbol} className={on ? 'bg-elevated/50' : undefined}>
                      <TableCell>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="text-body text-foreground">{row.name ?? row.symbol}</span>
                          <Badge tone={row.core.stable ? 'accent' : 'warn'} variant="dot">
                            {row.core.stable ? '核心稳固' : '核心待确认'}
                          </Badge>
                        </div>
                        <div className="font-mono text-label text-muted">
                          {row.industry} · {row.symbol}
                        </div>
                      </TableCell>
                      <TableCell numeric>{fmtPrice(row.price)}</TableCell>
                      <TableCell>
                        {bands ? (
                          <div className="min-w-[150px] max-w-[220px]">
                            <PriceRuler bands={bands} price={row.price} showLabels={false} compact />
                            <div className="mt-1">
                              <Badge tone={ZONE_TONE[zoneOf(row)]}>{ZONE_LABEL[zoneOf(row)]}</Badge>
                            </div>
                          </div>
                        ) : (
                          <Badge tone="warn">无法锚定</Badge>
                        )}
                      </TableCell>
                      <TableCell numeric>
                        {bands ? `${fmtPrice(bands.cheap[0])}–${fmtPrice(bands.cheap[1])} / ≤${fmtPrice(bands.extreme)}` : '—'}
                      </TableCell>
                      <TableCell>
                        {bands ? (
                          <>
                            <div>{METHOD_LABEL[bands.primary] ?? bands.primary}</div>
                            <div className="font-mono text-label tabular-nums text-muted">
                              {pctText(bands.current_percentile)} 分位
                            </div>
                          </>
                        ) : '—'}
                      </TableCell>
                      <TableCell>
                        <div className="font-mono tabular-nums">{row.verdict.passed}/{row.verdict.total}</div>
                        {row.verdict.failed.length > 0 && (
                          <div className="max-w-[180px] truncate text-label text-muted"
                            title={row.verdict.failed.join('、')}>
                            差 {row.verdict.failed.join('、')}
                          </div>
                        )}
                      </TableCell>
                      <TableCell>
                        <Badge tone={verdictTone(row)}>{row.verdict.status}</Badge>
                        {row.trap_flags.length > 0 && (
                          <div className="mt-1">
                            <Badge tone="warn" variant="dot">陷阱提示 {row.trap_flags.length}</Badge>
                          </div>
                        )}
                      </TableCell>
                      <TableCell>
                        <Button size="sm" onClick={() => setSelected(row.symbol)}>
                          明细
                        </Button>
                      </TableCell>
                    </TableRow>
                  )
                })}
              </tbody>
            </Table>
          )}

          <Footnote>
            价格尺：深色段 = 极端带，浅色段 = 便宜带，灰段 = 合理带，黑色竖线 = 现价；
            颜色与长度只表达价格相对自身历史估值的位置，不表达涨跌，也不是买卖信号。
            主锚优先：非金融盈利公司中，当前盈利高于 10 年均值 1.5 倍且长周期营收 CAGR ≥10%
            时用 TTM PE，其余用正常化 PE；再以 FCF 收益率回退。本版不使用 PB；
            金融业缺少行业专用模型时不提供价格带。完整口径与阈值见 {data.prereg_doc}。
            TTM PE 主锚的长周期成长核心不套用「周期位置 ≤1.5」条件。
          </Footnote>

          <SectionHeading
            title="前向纸面账本"
            hint={data.forward
              ? `${data.forward.summary.signals} 条信号`
              : '尚未生成'}
            lead="只在 7 项条件全过时登记；t+1 开盘进入、20/60 交易日开盘评估。样本未到判据前只记录事实。"
          />
          {data.forward ? (
            <ForwardLedger forward={data.forward} />
          ) : (
            <Callout tone="neutral" title="前向账本尚未生成">
              盘后行业核心任务下次更新时会写入 `data/industry_core/forward.json`。
            </Callout>
          )}

          {detail && (
            <div id="core-detail" className="scroll-mt-24">
              <SectionHeading
                title={`明细 · ${detail.name ?? detail.symbol}`}
                hint="7 项条件 / 估值锚交叉 / 口径"
                lead="这只是同一份研究口径的展开，不是买入判定。"
              />
              <DetailCard
                row={detail}
                trapGaps={data.trap_gaps}
                trapNote={data.trap_note}
                expectationNote={data.expectation_note}
              />
            </div>
          )}
        </div>
      )}
    </PageFrame>
  )
  return header
}
