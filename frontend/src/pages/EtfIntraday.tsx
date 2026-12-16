/**
 * 行业 ETF 策略页 —— 信号与买点标的，不含仓位、下单与执行。
 *
 * 口径（2026-12-16 重构）：
 *   1) 策略只回答两件事：今天哪些行业信号分辨率高；如果要买，买点标的是哪只 ETF。
 *   2) 分辨率 = 基础位置/波动/市场门 × 行业指数五态新鲜度（进入状态 ≤30 交易日）。
 *      五态只降级、不升级：基础候选只有落在「底部形成/下行 + 状态新鲜」才保留核心/卫星，
 *      其余改判观察，并把原因和同格证据摊开。
 *   3) 仓位、股数、限价、挂单、执行卡、账户结算、现金/债券腿与行业 ETF 策略无关，
 *      本页不展示，也不从本页计算。
 */
import { useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { AlertTriangle, Loader2, RefreshCw } from 'lucide-react'
import {
  api,
  type EtfIntradayEvidence,
  type EtfIntradayLayerRule,
  type EtfIntradayMapRow,
  type EtfIntradayPayload,
  type EtfIntradayTarget,
  type EtfIntradayTodayRow,
  type EtfIvVol,
  type EtfMarketGate,
  type EtfMarketGateState,
} from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import {
  Badge, Button, Callout, Label, PageFrame, Panel, SectionHeading, StatStrip, Tabs,
} from '@/components/ui'
import { cn } from '@/lib/cn'
import { StockPreviewDialog } from '@/components/StockPreviewDialog'

const TABS = [
  { key: 'today', label: '信号', note: '分辨率与买点' },
  { key: 'rules', label: '规则', note: '五态与证据' },
  { key: 'map', label: '行业地图', note: '趋势 × 周期' },
  { key: 'data', label: '数据', note: '来源与局限' },
] as const
type TabKey = (typeof TABS)[number]['key']

const TAB_HASHES: Record<string, TabKey> = {
  today: 'today',
  rules: 'rules',
  strategy: 'rules',
  timing: 'rules',
  shape: 'rules',
  map: 'map',
  data: 'data',
  notes: 'data',
}
function tabFromHash(): TabKey {
  const h = window.location.hash.replace(/^#/, '')
  return TAB_HASHES[h] ?? (h ? 'data' : 'today')
}

const STATE_LABEL: Record<string, string> = {
  bottom_forming: '底部形成', downtrend: '下行', top_forming: '顶部形成',
  uptrend: '上行', range: '区间',
}
const STATE_TONE: Record<string, 'accent' | 'warn' | 'danger' | undefined> = {
  bottom_forming: 'accent', downtrend: undefined, top_forming: 'warn',
  uptrend: undefined, range: undefined,
}
const RES_TONE: Record<string, 'accent' | 'warn' | 'danger' | undefined> = {
  A: 'accent', B: 'warn', C: 'danger',
}
const VERDICT_DOT: Record<string, 'accent' | 'neutral' | 'warn' | 'danger'> = {
  核心: 'accent', 卫星: 'neutral', 位置不够: 'neutral', 形态不够: 'warn', 容量不够: 'warn', 禁入: 'danger',
}
const BUCKET_TONE: Record<string, 'accent' | 'warn' | 'danger' | undefined> = {
  核心: 'accent', 卫星: undefined, 观察: 'warn', 禁入: 'danger',
}
const isActionable = (r: EtfIntradayTodayRow) => r.verdict === '核心' || r.verdict === '卫星'
const verdictRank = (r: EtfIntradayTodayRow) => (r.verdict === '核心' ? 0 : 1)
/** 深度尺量程：0 → −55%。 */
const DD_MAX = 55

function bp(v: number | null | undefined, digits = 1) {
  if (v == null || Number.isNaN(v)) return '--'
  return `${v > 0 ? '+' : ''}${v.toFixed(digits)}`
}
function pct(v: number | null | undefined, digits = 1) {
  if (v == null || Number.isNaN(v)) return '--'
  return `${v.toFixed(digits)}%`
}
function Signed({ v, digits = 1 }: { v: number | null | undefined; digits?: number }) {
  if (v == null || Number.isNaN(v)) return <span className="text-muted">--</span>
  return (
    <span className={cn('tabular-nums', v > 0 ? 'text-bull' : v < 0 ? 'text-bear' : 'text-muted')}>
      {bp(v, digits)}
    </span>
  )
}
function thresholdOf(rule: EtfIntradayLayerRule | undefined): number | null {
  return rule?.dd_hi == null ? null : Math.abs(Math.round(rule.dd_hi * 100))
}
function stateLabelOf(r: EtfIntradayTodayRow): string {
  const lc = r.lifecycle
  if (!lc || !lc.available) return '无五态'
  return lc.state_label || STATE_LABEL[lc.state ?? ''] || '无五态'
}

/** 深度尺：门槛前灰、门槛后蓝，蓝长＝富余点数，刻线＝该象限门槛。 */
function DepthBar({
  dd, threshold, passed, size = 'md', label, className,
}: {
  dd: number
  threshold: number | null
  passed: boolean
  size?: 'sm' | 'md'
  label?: string
  className?: string
}) {
  const span = Math.min(1, Math.abs(dd) / DD_MAX)
  const tick = threshold == null ? null : Math.min(1, Math.abs(threshold) / DD_MAX)
  return (
    <div
      className={cn('relative w-full shrink-0', className)}
      role={label ? 'img' : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
    >
      <div className={cn('relative w-full overflow-hidden rounded-[1px] bg-muted/15', size === 'sm' ? 'h-1.5' : 'h-2')}>
        <div
          className="absolute inset-y-0 left-0 bg-muted/55"
          style={{ width: `${(passed && tick != null ? tick : span) * 100}%` }}
        />
        {passed && tick != null && (
          <div
            className="absolute inset-y-0 bg-accent"
            style={{ left: `${tick * 100}%`, width: `${Math.max(0, (span - tick) * 100)}%` }}
          />
        )}
      </div>
      {tick != null && (
        <span
          className={cn('absolute w-px bg-foreground/60', size === 'sm' ? '-top-[2px] -bottom-[2px]' : '-top-[3px] -bottom-[3px]')}
          style={{ left: `${tick * 100}%` }}
        />
      )}
    </div>
  )
}

// ---------- 证据 ----------
/** 同格证据：候选层与段首事件层并排，样本量必须显式出现。 */
function EvidenceText({ cand, event }: { cand?: EtfIntradayEvidence | null; event?: EtfIntradayEvidence | null }) {
  if (!cand && !event) return <span className="text-muted">同格证据：研究快照缺失或无匹配样本</span>
  const part = (tag: string, e?: EtfIntradayEvidence | null) => e ? (
    <span>
      {tag} 20 日 n={e.n} · 中位 <Signed v={e.med_bp} /> · 胜率 {pct(e.win_pct, 0)}
      <span className="text-muted"> [{bp(e.ci_lo)}, {bp(e.ci_hi)}] · {e.months} 月 / {e.industries} 行业</span>
    </span>
  ) : null
  return (
    <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-[10px] leading-4 text-secondary">
      {part('候选', cand)}
      {part('段首事件', event)}
    </div>
  )
}

// ---------- 买点标的 ----------
function TargetList({ targets, onPreview }: {
  targets?: EtfIntradayTarget[]
  onPreview: (symbol: string, name?: string) => void
}) {
  if (!targets?.length) {
    return <div className="text-[11px] leading-5 text-muted">同行业没有成交额达标的买点标的（F6 ≥5,000 万）</div>
  }
  return (
    <div className="space-y-1">
      {targets.map((t, i) => (
        <div key={t.symbol} className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
          <span className="w-8 shrink-0 text-[10px] leading-4 text-muted">{i === 0 ? '主' : '备'}</span>
          <button
            type="button"
            onClick={() => onPreview(t.symbol, t.name)}
            className="truncate text-left text-[11px] text-foreground transition-colors hover:text-accent hover:underline"
            title="打开个券详情"
          >
            {t.name}
          </button>
          <span className="font-mono text-[10px] tabular-nums text-muted">{t.symbol}</span>
          <span className="ml-auto font-mono text-[11px] tabular-nums text-secondary">
            {t.close == null ? '--' : t.close.toFixed(3)}
          </span>
          <span className="font-mono text-[10px] tabular-nums text-muted">
            {t.amt_yi == null ? '--' : `${t.amt_yi.toFixed(1)} 亿`}
          </span>
        </div>
      ))}
    </div>
  )
}

// ---------- 候选卡 ----------
function CandidateCard({
  row, rule, holdings, onPreview,
}: {
  row: EtfIntradayTodayRow
  rule?: EtfIntradayLayerRule
  holdings?: { codes: string[]; names: string[] }
  onPreview: (symbol: string, name?: string) => void
}) {
  const [openHoldings, setOpenHoldings] = useState(false)
  const threshold = thresholdOf(rule)
  const passed = threshold != null && Math.abs(row.dd) >= threshold
  const margin = threshold == null ? null : Math.abs(row.dd) - threshold
  const lc = row.lifecycle
  const age = lc?.age_days
  const tone = row.verdict === '核心' ? 'accent' : undefined

  return (
    <article className="flex flex-col overflow-hidden rounded-card border border-border bg-surface/70 transition-colors hover:border-foreground/20">
      <div className="px-3 pt-3">
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge tone={tone} variant="dot">{row.verdict}</Badge>
          <Badge tone={STATE_TONE[lc?.state ?? '']} variant="dot">{stateLabelOf(row)}</Badge>
          {row.resolution && (
            <Badge tone={RES_TONE[row.resolution]}>{row.resolution_label ?? row.resolution}</Badge>
          )}
          {age != null && (
            <span
              className={cn('font-mono text-[10px] tabular-nums', lc?.fresh ? 'text-accent' : 'text-warning')}
              title="行业指数进入当前五态后的交易日数，不是你的持仓/买入记录"
            >
              状态持续 {age} 日
            </span>
          )}
        </div>
        <div className="mt-1.5 flex items-start justify-between gap-3">
          <div className="min-w-0">
            <h3 className="flex items-baseline gap-2 text-[14px] font-semibold leading-5 text-foreground">
              {row.industry}
              <span className="text-[10px] font-normal leading-4 text-muted">信号周期 {row.hold}</span>
            </h3>
            <div className="mt-0.5 truncate text-[10px] leading-4 text-muted">{row.quad}</div>
          </div>
          <div className="shrink-0 text-right">
            <div className="font-mono text-[18px] font-semibold leading-5 tabular-nums text-foreground">
              {row.dd.toFixed(1)}%
            </div>
            <div className="text-[10px] leading-4 text-muted">位置深度</div>
          </div>
        </div>

        <div className="mt-2.5">
          <DepthBar
            dd={row.dd}
            threshold={threshold}
            passed={passed}
            label={`${row.industry} 位置深度 ${row.dd.toFixed(1)}%，门槛 ${threshold == null ? '不适用' : `−${threshold}%`}`}
          />
          <div className="mt-1.5 flex items-baseline justify-between gap-2 text-[10px] leading-4">
            <span className="text-muted">0</span>
            <span className={cn('tabular-nums', passed ? 'text-accent' : 'text-muted')}>
              {threshold == null
                ? '该象限不做'
                : `门槛 −${threshold}% · ${passed ? `富余 ${margin!.toFixed(1)}pp` : `差 ${Math.abs(margin!).toFixed(1)}pp`}`}
            </span>
            <span className="text-muted">−{DD_MAX}%</span>
          </div>
        </div>

        <div className="mt-3 grid grid-cols-3 gap-x-3 border-t border-border/60 pt-2">
          <div className="min-w-0">
            <div className="truncate text-[10px] leading-4 text-muted">波动分位</div>
            <div className="mt-1 font-mono text-[13px] font-semibold leading-none tabular-nums text-foreground">
              {row.vol_pct == null ? '--' : `${row.vol_pct}%`}
            </div>
          </div>
          <div className="min-w-0">
            <div className="truncate text-[10px] leading-4 text-muted">20 日均额</div>
            <div className="mt-1 font-mono text-[13px] font-semibold leading-none tabular-nums text-foreground">
              {row.amt_yi.toFixed(1)} 亿
            </div>
          </div>
          <div className="min-w-0">
            <div className="truncate text-[10px] leading-4 text-muted">现价</div>
            <div className="mt-1 font-mono text-[13px] font-semibold leading-none tabular-nums text-foreground">
              {row.close == null ? '--' : row.close.toFixed(3)}
            </div>
          </div>
        </div>
      </div>

      <div className="mt-3 space-y-2 border-t border-border/60 px-3 py-2.5">
        <div>
          <Label>五态分辨率</Label>
          <p className="mt-1 text-[11px] leading-[1.6] text-secondary">{row.resolution_reason ?? row.reason}</p>
        </div>
        <div>
          <Label>历史同格</Label>
          <div className="mt-1"><EvidenceText cand={row.state_evidence} event={row.state_event_evidence} /></div>
        </div>
        <div className="border-t border-border/60 pt-2">
          <Label>买点标的</Label>
          <div className="mt-1"><TargetList targets={row.targets} onPreview={onPreview} /></div>
        </div>
        <div className="flex items-end justify-between gap-2 border-t border-border/60 pt-2">
          <div className="min-w-0 text-[10px] leading-4 text-muted">
            载体不选 alpha：同行业取成交额前 2 只降方差；不足 2 只就单只
          </div>
          <button
            type="button"
            onClick={() => setOpenHoldings(o => !o)}
            className={cn(
              'shrink-0 rounded-chip border px-1.5 py-[1px] text-[10px] leading-4 transition-colors',
              openHoldings ? 'border-accent/40 text-accent' : 'border-border text-muted hover:text-foreground',
            )}
            title="前十大重仓股"
          >
            重仓 {openHoldings ? '▴' : '▾'}
          </button>
        </div>
      </div>

      {openHoldings && (
        <div className="border-t border-border/60 bg-elevated/30 px-3 py-2">
          {holdings && holdings.codes.length > 0 ? (
            <>
              <div className="text-[10px] leading-4 text-muted">前十大重仓 · 天天基金（无权重，按占比降序）</div>
              <div className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1">
                {holdings.codes.map((c, i) => (
                  <button
                    key={c}
                    type="button"
                    onClick={() => onPreview(c, holdings.names[i])}
                    className="text-left text-[11px] text-secondary transition-colors hover:text-accent"
                  >
                    {holdings.names[i]}
                    <span className="ml-1 font-mono text-[10px] text-muted">{c}</span>
                  </button>
                ))}
              </div>
            </>
          ) : (
            <div className="text-[11px] text-muted">没有持仓数据（新基金建仓期，或前十大重仓尚未抓取）。</div>
          )}
        </div>
      )}
    </article>
  )
}

// ---------- 市场状态门（参考） ----------
function EvLadder({ states, current }: { states: EtfMarketGateState[]; current: string | null }) {
  const rows = useMemo(
    () => [...states].sort((a, b) => (b.ev_bp ?? -1e9) - (a.ev_bp ?? -1e9)),
    [states],
  )
  const vals = rows.map(r => r.ev_bp ?? 0)
  const lo = Math.min(0, ...vals)
  const hi = Math.max(0, ...vals)
  const span = hi - lo || 1
  const zero = (-lo / span) * 100
  const pos = (v: number) => ((v - lo) / span) * 100
  return (
    <div>
      <div className="flex items-baseline justify-between text-[10px] leading-4 text-muted">
        <span>五档 regime · 低位买 20 日 EV</span>
        <span>0 线左侧为负</span>
      </div>
      <div className="mt-1.5 grid grid-cols-[76px_minmax(0,1fr)_62px] items-baseline gap-x-2 border-b border-border/60 pb-1 text-[10px] leading-4 text-muted sm:grid-cols-[92px_minmax(0,1fr)_68px_56px_48px]">
        <span>状态</span>
        <span>条长 = |EV|</span>
        <span className="text-right">EV</span>
        <span className="hidden text-right sm:block">p_neg</span>
        <span className="hidden text-right sm:block">胜率</span>
      </div>
      <div className="grid grid-cols-[76px_minmax(0,1fr)_62px] items-center gap-x-2 sm:grid-cols-[92px_minmax(0,1fr)_68px_56px_48px]">
        {rows.map(r => {
          const v = r.ev_bp
          const cur = r.state === current
          const left = v == null ? zero : Math.min(zero, pos(v))
          const width = v == null ? 0 : Math.abs(pos(v) - zero)
          return (
            <div key={r.state} className="contents">
              <div className={cn('truncate py-1 text-[11px] leading-5', cur ? 'font-medium text-foreground' : 'text-muted')}>
                {r.state}
              </div>
              <div
                className="relative h-7"
                style={{
                  backgroundImage: 'linear-gradient(hsl(var(--border)), hsl(var(--border)))',
                  backgroundRepeat: 'no-repeat',
                  backgroundSize: '1px 100%',
                  backgroundPosition: `${zero}% 0`,
                }}
              >
                <span
                  className={cn(
                    'absolute top-1/2 h-2 -translate-y-1/2 rounded-[1px]',
                    v == null ? 'bg-muted/30' : v >= 0 ? 'bg-bull' : 'bg-bear',
                    cur ? '' : 'opacity-40',
                  )}
                  style={{ left: `${left}%`, width: `${Math.max(width, v == null ? 0 : 0.8)}%` }}
                />
              </div>
              <div className={cn('text-right font-mono text-[11px] leading-5 tabular-nums', cur ? '' : 'opacity-60')}>
                <Signed v={v} />
              </div>
              <div className={cn('hidden text-right font-mono text-[10px] leading-5 tabular-nums text-muted sm:block', cur ? '' : 'opacity-60')}>
                {r.p_neg == null ? '--' : `${r.p_neg}%`}
              </div>
              <div className={cn('hidden text-right font-mono text-[10px] leading-5 tabular-nums text-muted sm:block', cur ? '' : 'opacity-60')}>
                {r.win == null ? '--' : `${r.win}%`}
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}

function MarketGate({ g }: { g: EtfMarketGate | null | undefined }) {
  if (!g || !g.state) return null
  const tone = g.verdict === '空仓' ? 'danger' : g.verdict === '降仓观察' ? 'warn' : 'accent'
  const gap = g.hs300 != null && g.ma60 != null ? (g.hs300 / g.ma60 - 1) * 100 : null
  return (
    <Panel title="市场状态门（参考）" hint={`asof ${g.asof ?? '--'} · 五档 regime · 基础信号的环境条件`}>
      <div className="grid gap-4 lg:grid-cols-[minmax(0,0.9fr)_minmax(0,1fr)] lg:gap-6">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
            <Label>今日市场</Label>
            <span className="text-[14px] font-semibold leading-5 text-foreground">{g.state}</span>
            <Badge tone={tone}>{g.verdict}</Badge>
            {g.f3_active && <Badge tone="warn">F3 拦截中</Badge>}
          </div>
          <div className="mt-3 grid grid-cols-3 gap-x-3">
            <div className="min-w-0 border-t border-border/60 pt-2">
              <div className="truncate text-[10px] leading-4 text-muted">沪深300</div>
              <div className="mt-1 font-mono text-[13px] font-semibold leading-none tabular-nums text-foreground">
                {g.hs300?.toFixed(2) ?? '--'}
              </div>
            </div>
            <div className="min-w-0 border-t border-border/60 pt-2">
              <div className="truncate text-[10px] leading-4 text-muted">MA60</div>
              <div className="mt-1 flex items-baseline gap-1.5">
                <span className="font-mono text-[13px] font-semibold leading-none tabular-nums text-foreground">
                  {g.ma60?.toFixed(2) ?? '--'}
                </span>
                {gap != null && (
                  <span className={cn('font-mono text-[10px] tabular-nums', gap < 0 ? 'text-bear' : 'text-bull')}>
                    {bp(gap, 1)}%
                  </span>
                )}
              </div>
            </div>
            <div className="min-w-0 border-t border-border/60 pt-2">
              <div className="truncate text-[10px] leading-4 text-muted">波动分位</div>
              <div className={cn(
                'mt-1 font-mono text-[13px] font-semibold leading-none tabular-nums',
                (g.vol_pct ?? 0) > 0.8 ? 'text-warning' : 'text-foreground',
              )}>
                {g.vol_pct == null ? '--' : `${(g.vol_pct * 100).toFixed(0)}%`}
              </div>
            </div>
          </div>
          <p className="mt-3 max-w-[46ch] text-[11px] leading-[1.7] text-secondary">
            {g.reason}。
            {g.ev?.ev_bp != null && (
              <>
                {' '}该状态下历史「低位买 20 日」EV <Signed v={g.ev.ev_bp} />
                <span className="text-muted">
                  （p_neg {g.ev.p_neg}% · 胜率 {g.ev.win}% · {g.ev.months} 月 · n {g.ev.n}）
                </span>
                。
              </>
            )}
          </p>
          <p className="mt-2 text-[10px] leading-4 text-muted">
            市场门是基础信号 R3 的来源（上行·低波拦截），不是行业五态；五态在候选行上另算。
          </p>
        </div>
        <div className="min-w-0 border-t border-border/60 pt-3 lg:border-l lg:border-t-0 lg:pl-6 lg:pt-0">
          <EvLadder states={g.states} current={g.state} />
        </div>
      </div>
    </Panel>
  )
}

// ---------- 视图 1：信号 ----------
function TodayView({ d, holdings, vol, onPreview }: {
  d: EtfIntradayPayload
  holdings: Record<string, { codes: string[]; names: string[] }> | undefined
  vol?: EtfIvVol
  onPreview: (symbol: string, name?: string) => void
}) {
  const t = d.today
  const rows = t.rows
  const actionable = useMemo(
    () => rows.filter(isActionable).sort((a, b) => verdictRank(a) - verdictRank(b) || a.dd - b.dd),
    [rows],
  )
  const downgraded = useMemo(
    () => rows.filter(r => r.base_verdict && r.base_verdict !== r.verdict && r.base_verdict !== '观察'),
    [rows],
  )
  const ruleOf = useMemo(() => new Map(t.rules.map(r => [r.quad, r])), [t.rules])
  const freshDays = t.fresh_days ?? d.strategy_meta?.fresh_days ?? 30
  const res = t.resolution_counts ?? {}
  const eventCount = d.research.lifecycle?.data?.counts.event_count

  return (
    <div className="space-y-6">
      <StatStrip
        divider
        items={[
          { label: '五态确认候选', value: actionable.length, tone: 'accent', sub: `核心 ${t.counts['核心'] ?? 0} · 卫星 ${t.counts['卫星'] ?? 0}` },
          { label: '五态降级', value: res.downgraded ?? 0, tone: (res.downgraded ?? 0) > 0 ? 'warn' : undefined, sub: '基础核心/卫星 → 观察' },
          { label: '全行业 A/B/C', value: `${res.A ?? 0}/${res.B ?? 0}/${res.C ?? 0}`, sub: `新鲜 = 进入状态 ≤${freshDays} 交易日` },
          { label: '今日数据', value: t.asof ?? '--', sub: `5min 样本 ${d.data_date}` },
        ]}
      />

      <Callout tone="warn" icon={AlertTriangle}>
        <b>五态只降级、不升级。</b>行业五态的增量不在「底部形成」这类滞后标签，而在<b className="text-foreground">状态新鲜度</b>：
        候选信号落在「底部形成/下行 + 状态持续 ≤{freshDays} 交易日」时历史为正，状态陈旧后转弱。
        「状态持续」是行业指数进入当前五态后的交易日数，不是你的持仓/买入记录；本页不保存任何个人入场日。
        事件层按状态切分后样本很薄（段首事件 {eventCount ?? '—'} 个），每一格都把 n / 月度 / 行业数标出来；不足 30 个独立月的格只当方向，不当规则。
      </Callout>

      <MarketGate g={d.market_gate} />

      <SectionHeading
        no="01"
        title="五态确认候选"
        right={`${actionable.length} 个 · 核心 ${t.counts['核心'] ?? 0} · 卫星 ${t.counts['卫星'] ?? 0} · 五态降级 ${res.downgraded ?? 0}`}
        lead="一卡一行业：判定 → 五态与新鲜度 → 位置深度 → 波动/容量 → 同格证据 → 买点标的。仓位与下单不在本页。"
      />
      {actionable.length === 0 ? (
        <div className="border-t border-border pt-4 text-[12px] leading-[1.7] text-secondary">
          今天没有通过五态确认的候选 —— 这是常态。被五态降级的行业见下一节，其余未达标的行业见「全行业阶梯」。
        </div>
      ) : (
        <div className="mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {actionable.map(r => (
            <CandidateCard
              key={r.industry}
              row={r}
              rule={ruleOf.get(r.quad)}
              holdings={r.carrier ? holdings?.[r.carrier] : undefined}
              onPreview={onPreview}
            />
          ))}
        </div>
      )}

      {downgraded.length > 0 && (
        <>
          <SectionHeading
            no="02"
            title="被五态降级"
            right={`${downgraded.length} 个 · 基础核心/卫星 → 观察`}
            lead="这些行业通过了原先的位置/波动/市场门，但行业指数五态显示状态陈旧或处于顶部形成/上行。保留在页面上是为了看见「策略为什么没选它」。"
          />
          <div className="mt-3 space-y-2">
            {downgraded.map(r => (
              <div key={r.industry} className="rounded-card border border-border bg-surface/70 px-3 py-2.5">
                <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
                  <span className="text-[13px] font-semibold leading-5 text-foreground">{r.industry}</span>
                  <Badge tone={STATE_TONE[r.lifecycle?.state ?? '']} variant="dot">{stateLabelOf(r)}</Badge>
                  <Badge tone={RES_TONE[r.resolution ?? '']}>{r.resolution_label ?? r.resolution ?? '降级'}</Badge>
                  <span className="font-mono text-[10px] tabular-nums text-muted">
                    原判定 {r.base_verdict} · 位置 {r.dd.toFixed(1)}% · 状态持续 {r.lifecycle?.age_days ?? '--'} 日
                  </span>
                </div>
                <p className="mt-1.5 text-[11px] leading-[1.6] text-secondary">{r.resolution_reason ?? r.reason}</p>
                <div className="mt-1.5"><EvidenceText cand={r.state_evidence} event={r.state_event_evidence} /></div>
                <div className="mt-2 border-t border-border/60 pt-2">
                  <div className="text-[10px] leading-4 text-muted">买点标的（若日后满足五态）</div>
                  <div className="mt-1"><TargetList targets={r.targets} onPreview={onPreview} /></div>
                </div>
              </div>
            ))}
          </div>
        </>
      )}

      <SectionHeading
        no={downgraded.length > 0 ? '03' : '02'}
        title="全行业阶梯"
        right={`${rows.length} 个行业 · 按位置深度排 · 竖线 = 该象限的门槛`}
        lead="五态状态与状态持续天数直接写在行里：状态名用 Badge，后面的天数以蓝色（新鲜 ≤30 日）/琥珀（陈旧）区分；这个天数是行业指数的五态年龄，不是你的持仓/买入记录。"
      />
      <Panel className="mt-3" flush>
        <ol className="xl:columns-2 xl:gap-x-6">
          {rows.slice().sort((a, b) => a.dd - b.dd).map(r => {
            const rule = ruleOf.get(r.quad)
            const th = thresholdOf(rule)
            const hit = th != null && Math.abs(r.dd) >= th
            const margin = th == null ? null : Math.abs(r.dd) - th
            const active = isActionable(r)
            const lc = r.lifecycle
            return (
              <li
                key={r.industry}
                className="flex items-center gap-2.5 break-inside-avoid border-b border-border/50 px-3 py-[5px] transition-colors hover:bg-elevated/40"
                title={`${r.quad} · ${r.reason}`}
              >
                <span className={cn('w-12 shrink-0 truncate text-[11px]', active ? 'text-foreground' : 'text-muted')}>
                  {r.industry}
                </span>
                <span className="flex w-20 shrink-0 items-center gap-1">
                  <Badge tone={STATE_TONE[lc?.state ?? '']} variant="dot">{stateLabelOf(r)}</Badge>
                  {lc?.age_days != null && (
                    <span
                      className={cn('font-mono text-[10px] tabular-nums', lc.fresh ? 'text-accent' : 'text-warning')}
                      title={`行业指数当前五态已持续 ${lc.age_days} 个交易日，不是你的持仓/买入记录`}
                    >
                      {lc.age_days}d
                    </span>
                  )}
                </span>
                <DepthBar dd={r.dd} threshold={th} passed={hit} size="sm" className="min-w-0 flex-1" />
                <span className={cn('w-11 shrink-0 text-right font-mono text-[11px] tabular-nums', active ? 'text-foreground' : 'text-muted')}>
                  {r.dd.toFixed(1)}%
                </span>
                <span className={cn(
                  'w-[46px] shrink-0 text-right font-mono text-[10px] tabular-nums',
                  hit ? 'text-accent' : 'text-muted/70',
                )}>
                  {margin == null ? '—' : `${margin >= 0 ? '+' : '−'}${Math.abs(margin).toFixed(1)}`}
                </span>
                <span className="w-[62px] shrink-0">
                  <Badge tone={VERDICT_DOT[r.verdict] === 'neutral' ? undefined : VERDICT_DOT[r.verdict]} variant="dot">
                    {r.verdict}
                  </Badge>
                </span>
              </li>
            )
          })}
        </ol>
        <div className="border-t border-border px-3 py-2 text-[10px] leading-4 text-muted">
          竖线 = 该象限的门槛；右侧 +/− 是超出或不足门槛的点数（pp）。门槛按象限分：核心 ≤ −30%、卫星 ≤ −35%（且 &gt; −50%）、观察 ≤ −45%；趋势↓·周期大不做。
          这些是临时阈值，不是独立样本验证出来的。五态列：状态名（Badge）表示当前五态，后面的天数 <span className="text-accent">蓝</span> = 状态新鲜（≤30 交易日），<span className="text-warning">琥珀</span> = 状态陈旧；该天数是行业指数当前五态已持续的交易日数，不是你的持仓/买入记录，本页不保存个人入场日。
        </div>
      </Panel>

      {vol && <VolPanel v={vol} />}
    </div>
  )
}

// ---------- 波动定价（参考读数） ----------
function VolPanel({ v }: { v: EtfIvVol }) {
  if (!v || !v.rows?.length) return null
  return (
    <Panel title="波动定价（参考读数，非策略信号）" hint={`asof ${v.as_of} · ATM 隐含波动率 vs 20 日跟踪波动`}>
      <div className="space-y-1.5">
        <div className="flex items-center gap-2.5 px-1 pb-1 text-[10px] leading-none text-muted">
          <span className="w-[104px] shrink-0">标的</span>
          <span className="w-12 shrink-0 text-right">ATM IV</span>
          <span className="w-20 shrink-0">历史分位</span>
          <span className="w-12 shrink-0 text-right">RV20</span>
          <span className="w-12 shrink-0 text-right">IV÷RV</span>
          <span className="w-10 shrink-0" />
        </div>
        {v.rows.map(r => {
          const p = Math.max(0, Math.min(1, r.iv_pct))
          const tone = p >= 0.66 ? 'warn' : p <= 0.34 ? 'accent' : undefined
          const word = p >= 0.66 ? '高位' : p <= 0.34 ? '低位' : '中位'
          const cheap = r.ratio != null && r.ratio < 1
          return (
            <div key={r.underlying} className="flex flex-wrap items-center gap-2.5 px-1 py-[3px]">
              <span className="w-[104px] shrink-0 truncate text-[11px] text-foreground" title={r.underlying}>
                {r.name}
              </span>
              <span className="w-12 shrink-0 text-right font-mono text-[11px] tabular-nums text-foreground">
                {(r.atm_iv * 100).toFixed(1)}%
              </span>
              <span className="flex w-20 shrink-0 items-center gap-1.5" title={`${(p * 100).toFixed(0)}% · ${r.n_hist} 个历史快照`}>
                <span className="relative h-1.5 w-11 shrink-0 overflow-hidden rounded-[1px] bg-muted/25">
                  <span
                    className={cn('absolute inset-y-0 left-0',
                      p >= 0.66 ? 'bg-warning/70' : p <= 0.34 ? 'bg-accent/70' : 'bg-secondary')}
                    style={{ width: `${p * 100}%` }}
                  />
                </span>
                <span className="font-mono text-[10px] tabular-nums text-muted">{(p * 100).toFixed(0)}</span>
              </span>
              <span className="w-12 shrink-0 text-right font-mono text-[11px] tabular-nums text-secondary">
                {r.rv20 != null ? `${(r.rv20 * 100).toFixed(1)}%` : '--'}
              </span>
              <span className={cn('w-12 shrink-0 text-right font-mono text-[11px] tabular-nums',
                cheap ? 'text-accent' : 'text-secondary')}>
                {r.ratio != null ? r.ratio.toFixed(2) : '--'}
              </span>
              <span className="w-10 shrink-0">
                <Badge tone={tone} variant="dot">{word}</Badge>
              </span>
            </div>
          )
        })}
      </div>
      <div className="mt-2 border-t border-border pt-2 text-[10px] leading-[1.6] text-muted">
        {v.hist_note}　<b className="text-secondary">分位</b>答「相对自己的历史贵不贵」，
        <b className="text-secondary">IV÷RV</b>答「期权盖不盖得住眼前的真实波动」，两者会打架，不要合并读。
        这一栏是读数不是信号：三个结构（裸卖/铁鹰/买宽跨）的回测期望都在 ±0 附近。
      </div>
    </Panel>
  )
}

// ---------- 视图 2：规则与证据 ----------
function EvidenceTable({ rows, showPeriod = false }: { rows: EtfIntradayEvidence[]; showPeriod?: boolean }) {
  if (!rows?.length) return <div className="py-4 text-[11px] text-muted">研究快照没有这一格的数据。</div>
  return (
    <div className="overflow-x-auto">
      <table className="w-full">
        <thead>
          <tr className="border-b border-border text-[10px] text-muted">
            <th className="px-2 py-1.5 text-left font-medium">状态</th>
            <th className="px-2 py-1.5 text-left font-medium">状态持续</th>
            {showPeriod && <th className="px-2 py-1.5 text-left font-medium">时期</th>}
            <th className="px-2 py-1.5 text-right font-medium">n</th>
            <th className="px-2 py-1.5 text-right font-medium">行业</th>
            <th className="px-2 py-1.5 text-right font-medium">月</th>
            <th className="px-2 py-1.5 text-right font-medium">20 日均值 bp</th>
            <th className="px-2 py-1.5 text-right font-medium">中位 bp</th>
            <th className="px-2 py-1.5 text-right font-medium">胜率</th>
            <th className="px-2 py-1.5 text-right font-medium">95% CI</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={`${r.istate}-${r.fresh}-${r.period ?? ''}-${i}`} className="border-b border-border/50 text-[11px]">
              <td className="px-2 py-1.5 text-foreground">{STATE_LABEL[r.istate] ?? r.istate}</td>
              <td className="px-2 py-1.5">
                <Badge tone={r.fresh ? 'accent' : 'warn'} variant="dot">{r.fresh ? '新鲜' : '陈旧'}</Badge>
              </td>
              {showPeriod && <td className="px-2 py-1.5 text-muted">{r.period ?? '--'}</td>}
              <td className="px-2 py-1.5 text-right font-mono tabular-nums">{r.n}</td>
              <td className="px-2 py-1.5 text-right font-mono tabular-nums">{r.industries}</td>
              <td className="px-2 py-1.5 text-right font-mono tabular-nums">{r.months}</td>
              <td className="px-2 py-1.5 text-right font-mono tabular-nums"><Signed v={r.mean_bp} /></td>
              <td className="px-2 py-1.5 text-right font-mono tabular-nums"><Signed v={r.med_bp} /></td>
              <td className="px-2 py-1.5 text-right font-mono tabular-nums">{pct(r.win_pct, 0)}</td>
              <td className="px-2 py-1.5 text-right font-mono text-[10px] tabular-nums text-muted">
                [{bp(r.ci_lo)}, {bp(r.ci_hi)}]
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function RulesView({ d }: { d: EtfIntradayPayload }) {
  const research = d.research.lifecycle?.data
  const freshDays = d.today.fresh_days ?? d.strategy_meta?.fresh_days ?? 30
  const upLow = d.market_gate?.states?.find(s => s.state === '上行·低波')
  const cards = [
    {
      name: '位置', now: '距一年高点回撤 35%–50%，按趋势 × 周期象限设门槛（核心 ≤−30%、卫星 ≤−35%、观察 ≤−45%）',
      why: '位置梯度是排除高位的依据，不是独立 alpha；−50% 以下样本极少，不单独成规则（见研究报告）。',
    },
    {
      name: '波动形态', now: '20 日波动的 500 日分位 > 66%',
      why: '高波砸盘的 20 日左尾明显薄于低波阴跌；样本仍小，见行业非对称研究报告。',
    },
    {
      name: '市场门', now: '市场状态 = 上行·低波时拦截（F3）；其余状态按五档 EV 参考',
      why: upLow && upLow.ev_bp != null
        ? `上行·低波状态下历史「低位买 20 日」EV ${bp(upLow.ev_bp)}（p_neg ${upLow.p_neg ?? '--'}%）；牛市里买「跌了 35% 的行业」是历史最差组合。`
        : '牛市里买「跌了 35% 的行业」是历史最差组合（市场门读数缺失，详见研究报告）。',
    },
    {
      name: '容量', now: '行业 20 日均额 ≥5,000 万；同行业买点标的取 ETF 池成交额前 2，单只 ≥5,000 万',
      why: '流动性不足时点差会吞掉信号；同行业拆 2 只是降方差，不是选 alpha。',
    },
    {
      name: '行业五态', now: `行业代表指数因果五态（θ=25%）；状态新鲜 = 行业指数进入当前状态 ≤${freshDays} 个交易日（不是你的持仓天数）`,
      why: '五态只降级、不升级：基础候选只有落在「底部形成/下行 + 新鲜」才保留核心/卫星；其余改判观察。',
    },
    {
      name: '输出边界', now: '只输出信号分辨率与买点标的（代码/名称/现价/成交额）',
      why: '仓位与执行属于账户层，与行业 ETF 策略无关，不在本策略定义内。',
    },
  ]
  return (
    <div className="space-y-6">
      <Callout tone="accent" icon={AlertTriangle}>
        <b>{d.strategy_meta?.name ?? '行业 ETF 策略'} · 信号与买点标的。</b>
        本策略只回答信号分辨率与买点标的；仓位与执行属于账户层，不是行业 ETF 策略的一部分。
        <span className="mt-1 block text-muted">
          证据原则：五态不单独构成买点；状态值本身是滞后标签，增量来自「状态 × 新鲜度」的同格统计。
        </span>
      </Callout>

      <SectionHeading
        no="01"
        title="策略定义：六件事，不多不少"
        right="信号分辨率 × 买点标的"
        lead="每一条都只描述信号或标的；没有任何仓位、金额、股数、限价或执行时点。"
      />
      <div className="mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {cards.map(c => (
          <div key={c.name} className="flex flex-col rounded-card border border-border bg-surface/70 p-3">
            <h3 className="text-[13px] font-semibold leading-5 text-foreground">{c.name}</h3>
            <p className="mt-1.5 text-[11px] leading-[1.65] text-secondary">{c.now}</p>
            <p className="mt-auto border-t border-border/60 pt-2 text-[10px] leading-[1.6] text-muted">{c.why}</p>
          </div>
        ))}
      </div>

      <SectionHeading
        no="02"
        title="五态 × 新鲜度：生产候选口径"
        right={research ? `研究快照 ${research.meta.built_at.slice(0, 10)} · n=${research.counts.candidate_rows}` : '研究快照未落盘'}
        lead="收益 = 当时候选载体 best_symbol 复权 close，信号日次日收盘进场，持有 20 交易日，扣双边 6bp；按自然月簇 bootstrap 500 次。"
      />
      {!research ? (
        <Callout tone="warn" icon={AlertTriangle}>
          还没有行业五态研究快照：先跑 <code className="text-[11px]">backend/.venv/Scripts/python.exe analysis/_diag_etf_industry_lifecycle.py</code>。
          页面不会用写死的数字替代它。
        </Callout>
      ) : (
        <div className="mt-3 space-y-4">
          <Panel title="候选层 · 20 日" hint="state × fresh 同格">
            <EvidenceTable rows={research.candidate.fwd20 ?? []} />
          </Panel>
          <Panel title="段首事件 · 20 日" hint="同行业 60 交易日冷却">
            <EvidenceTable rows={research.events.fwd20 ?? []} />
          </Panel>
          <Panel title="指数口径交叉检查 · 20 日" hint="行业指数自身 dd/vol 信号，样本更大但定义不同">
            <EvidenceTable rows={research.index_signal.fwd20 ?? []} />
          </Panel>
        </div>
      )}

      {research && (
        <>
          <SectionHeading
            no="03"
            title="时间稳定性：溢价会衰减，也会复苏"
            right="early ≤2019 · mid 2020–2022 · late 2023–2026"
            lead="「充分证明」只说明过去；这里把每格按时期拆开。方向翻转或近期转负的格，不升级为可执行。"
          />
          <Panel className="mt-3" flush>
            <EvidenceTable rows={research.candidate_by_period ?? []} showPeriod />
            <div className="border-t border-border px-3 py-2 text-[10px] leading-[1.6] text-muted">
              {research.meta.caveats.join('；')}
            </div>
          </Panel>
        </>
      )}

      <SectionHeading
        no="04"
        title="五态新鲜度阈值敏感性"
        right={research ? `暂定 ${freshDays} 交易日` : '—'}
        lead="阈值不是状态机内置参数。20/30/45/60 日方向同号，但幅度随阈值变化；页面只承诺「显示每格样本量」，不承诺显著性。"
      />
      {research ? (
        <Panel className="mt-3" flush>
          <div className="overflow-x-auto">
            <table className="w-full">
              <thead>
                <tr className="border-b border-border text-[10px] text-muted">
                  <th className="px-2 py-1.5 text-left font-medium">阈值（交易日）</th>
                  <th className="px-2 py-1.5 text-left font-medium">全体候选 20 日均值 bp</th>
                  <th className="px-2 py-1.5 text-left font-medium">底部形成 · 新鲜/陈旧</th>
                  <th className="px-2 py-1.5 text-left font-medium">下行 · 新鲜/陈旧</th>
                </tr>
              </thead>
              <tbody>
                {research.fresh_sensitivity.map(s => {
                  const find = (rows: EtfIntradayEvidence[], fresh: boolean) => rows.find(x => x.fresh === fresh)
                  const fmt = (x?: EtfIntradayEvidence) => x ? `${bp(x.mean_bp)}bp · n=${x.n} · 胜率 ${pct(x.win_pct, 0)}` : '—'
                  const cf = find(s.candidate_fwd20, true)
                  const cs = find(s.candidate_fwd20, false)
                  const bf = find(s.candidate_bottom_forming, true)
                  const bs = find(s.candidate_bottom_forming, false)
                  const df = find(s.candidate_downtrend, true)
                  const ds = find(s.candidate_downtrend, false)
                  return (
                    <tr key={s.fresh_days} className="border-b border-border/50 text-[11px]">
                      <td className="px-2 py-1.5 font-mono tabular-nums">{s.fresh_days}</td>
                      <td className="px-2 py-1.5 text-[10px] text-secondary">新鲜 {fmt(cf)}<br />陈旧 {fmt(cs)}</td>
                      <td className="px-2 py-1.5 text-[10px] text-secondary">{fmt(bf)}<br />{fmt(bs)}</td>
                      <td className="px-2 py-1.5 text-[10px] text-secondary">{fmt(df)}<br />{fmt(ds)}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </Panel>
      ) : null}
    </div>
  )
}

// ---------- 视图 3：行业地图 ----------
function ticks(lo: number, hi: number) {
  const span = hi - lo
  const step = span > 40 ? 10 : span > 20 ? 5 : span > 8 ? 2 : 1
  const out: number[] = []
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) out.push(v)
  return out
}

function Scatter({ rows, candidates }: { rows: EtfIntradayMapRow[]; candidates: Set<string> }) {
  const W = 760, H = 360, L = 56, R = 64, T = 18, B = 46
  if (!rows.length) return <div className="py-8 text-center text-[12px] text-muted">没有行业数据</div>
  const xs = rows.map(r => r.trend_ann)
  const ys = rows.map(r => r.cyc)
  const xlo = Math.floor(Math.min(...xs) - 1), xhi = Math.ceil(Math.max(...xs) + 1)
  const ylo = Math.floor(Math.min(...ys) - 2), yhi = Math.ceil(Math.max(...ys) + 2)
  const x = (v: number) => L + ((v - xlo) / (xhi - xlo)) * (W - L - R)
  const y = (v: number) => T + (H - T - B) * (1 - (v - ylo) / (yhi - ylo))
  const color = (q: string) => q.startsWith('趋势↑')
    ? (q.endsWith('周期大') ? 'hsl(var(--cat-1))' : 'hsl(var(--cat-3))')
    : (q.endsWith('周期大') ? 'hsl(var(--cat-5))' : 'hsl(var(--cat-4))')
  const zones = [
    { q: '趋势↑·周期大', x0: x(0), x1: x(xhi), y0: y(yhi), y1: y(20) },
    { q: '趋势↓·周期大', x0: x(xlo), x1: x(0), y0: y(yhi), y1: y(20) },
    { q: '趋势↑·周期小', x0: x(0), x1: x(xhi), y0: y(20), y1: y(ylo) },
    { q: '趋势↓·周期小', x0: x(xlo), x1: x(0), y0: y(20), y1: y(ylo) },
  ]
  const halo = { stroke: 'hsl(var(--base))', strokeWidth: 3, paintOrder: 'stroke' as const }
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full" role="img" aria-label="行业趋势与周期分布">
      {zones.map(z => (
        <g key={z.q}>
          <rect
            x={Math.min(z.x0, z.x1)} y={Math.min(z.y0, z.y1)}
            width={Math.abs(z.x1 - z.x0)} height={Math.abs(z.y1 - z.y0)}
            fill={color(z.q)} opacity={0.05}
          />
          <text
            x={z.q.startsWith('趋势↑') ? z.x1 - 6 : z.x0 + 6}
            y={z.q.endsWith('周期大') ? z.y0 + 12 : z.y1 - 6}
            textAnchor={z.q.startsWith('趋势↑') ? 'end' : 'start'}
            fontSize={10}
            fill="hsl(var(--fg-muted))"
            opacity={0.75}
          >{z.q}</text>
        </g>
      ))}
      {ticks(ylo, yhi).map(v => (
        <g key={`y${v}`}>
          <line x1={L} y1={y(v)} x2={W - R} y2={y(v)} stroke="hsl(var(--border))" strokeWidth={0.6} opacity={0.5} />
          <text x={L - 6} y={y(v) + 3} textAnchor="end" fontSize={10} fill="hsl(var(--fg-muted))">{v}</text>
        </g>
      ))}
      {ticks(xlo, xhi).map(v => (
        <g key={`x${v}`}>
          <line x1={x(v)} y1={H - B} x2={x(v)} y2={H - B + 4} stroke="hsl(var(--border))" strokeWidth={0.6} />
          <text x={x(v)} y={H - B + 15} textAnchor="middle" fontSize={10} fill="hsl(var(--fg-muted))">{v}</text>
        </g>
      ))}
      <line x1={x(0)} y1={T} x2={x(0)} y2={H - B} stroke="hsl(var(--border))" strokeWidth={1.2} strokeDasharray="4 3" />
      <line x1={L} y1={y(20)} x2={W - R} y2={y(20)} stroke="hsl(var(--border))" strokeWidth={1.2} strokeDasharray="4 3" />
      {rows.map(r => {
        const hot = candidates.has(r.ind)
        return (
          <g key={r.ind}>
            <title>{`${r.ind} · ${r.quad} · 五态 ${r.state_label ?? '—'}${r.age_days != null ? `（${r.age_days}日）` : ''} · 趋势 ${r.trend_ann.toFixed(1)}% / 周期 ${r.cyc.toFixed(1)} · 距 10 年高点 ${r.dd10.toFixed(1)}%`}</title>
            {hot && <circle cx={x(r.trend_ann)} cy={y(r.cyc)} r={9} fill="hsl(var(--base))" fillOpacity={0.6} stroke="hsl(var(--accent))" strokeWidth={1} />}
            <circle cx={x(r.trend_ann)} cy={y(r.cyc)} r={hot ? 4.5 : 3.5} fill={color(r.quad)} opacity={hot ? 1 : 0.75} />
            <text
              x={x(r.trend_ann) + 7}
              y={y(r.cyc) + (hot ? -7 : 3.5)}
              fontSize={10}
              fill={hot ? 'hsl(var(--fg-primary))' : 'hsl(var(--fg-secondary))'}
              opacity={hot ? 1 : 0.8}
              {...halo}
            >{r.ind}</text>
          </g>
        )
      })}
      <text x={(L + W - R) / 2} y={H - 8} textAnchor="middle" fontSize={10} fill="hsl(var(--fg-muted))">
        10 年对数趋势年化（%）→
      </text>
      <text x={14} y={H - B - 6} fontSize={10} fill="hsl(var(--fg-muted))" transform={`rotate(-90 14 ${H - B - 6})`} textAnchor="start">
        周期波动（残差标准差）
      </text>
    </svg>
  )
}

function MapView({ d }: { d: EtfIntradayPayload }) {
  const q = d.today.quadrants ?? []
  const candidates = useMemo(
    () => new Set(d.today.rows.filter(isActionable).map(r => r.industry)),
    [d.today.rows],
  )
  const bucketOf = useMemo(() => new Map(d.today.rules.map(r => [r.quad, r.bucket])), [d.today.rules])
  return (
    <div className="space-y-6">
      <Panel title="趋势 × 周期：行业的两个基因" hint="10 年对数趋势 vs 围绕趋势的残差波动">
        <div className="px-1 pt-1">
          <Scatter rows={d.today.map} candidates={candidates} />
        </div>
        <div className="border-t border-border px-3 py-2 text-[11px] leading-[1.65] text-muted">
          虚线在 0 与 20 处切出四格。蓝圈 = 今天的五态确认候选。悬浮可看每个行业当前五态与状态持续天数。
        </div>
      </Panel>

      <SectionHeading no="01" title="四象限：跌 35% 之后 200 日" right="行业指数 · 1996–2026 · 胜率以 50% 为中线" />
      <div className="mt-3 grid gap-3 sm:grid-cols-2">
        {q.map(r => {
          const bucket = bucketOf.get(r.quad)
          return (
            <div key={r.quad} className="rounded-card border border-border bg-surface/70 p-3">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[13px] font-semibold leading-5 text-foreground">{r.quad}</span>
                <Badge tone={BUCKET_TONE[bucket ?? '']}>{bucket ?? '—'}</Badge>
              </div>
              <div className="mt-2 flex items-baseline gap-2">
                <span className="font-mono text-[18px] font-semibold leading-none tabular-nums">
                  <Signed v={r.f2_med} />
                </span>
                <span className="text-[10px] leading-4 text-muted">F2 通过后 200 日中位 · {r.n_ind} 个行业</span>
              </div>
              <div className="mt-2.5">
                <div className="flex items-baseline justify-between text-[10px] leading-4 text-muted">
                  <span>200 日胜率</span>
                  <span className="font-mono tabular-nums text-secondary">{pct(r.win)}</span>
                </div>
                <div className="relative mt-1 h-1.5 rounded-[1px] bg-muted/20">
                  <div className="h-full rounded-[1px] bg-accent/70" style={{ width: `${Math.min(100, r.win)}%` }} />
                  <span aria-hidden className="absolute -top-[2px] -bottom-[2px] left-1/2 w-px bg-foreground/40" />
                </div>
              </div>
              <div className="mt-2 flex items-baseline gap-2 text-[10px] leading-4">
                <span className="text-muted">全体中位</span>
                <span className="font-mono tabular-nums text-secondary"><Signed v={r.med} /></span>
              </div>
              <div className="mt-2 border-t border-border/60 pt-2 text-[11px] leading-[1.6] text-muted">
                {r.industries.join('、')}
              </div>
            </div>
          )
        })}
      </div>
      <div className="border-t border-border pt-2 text-[11px] leading-[1.7] text-muted">
        四个象限里只有「趋势↑ · 周期小」为正（F2 通过后 +6.7%），「趋势↑ · 周期大」是 −4.2%。
        但这个 +6.7% 是 6 个行业「先各自取中位数、再取中位数」得来的 —— 去掉银行、煤炭、军工里的任意一个就翻负（−1.1%）。
        它支撑「哪些象限能做」，<b className="text-foreground">不支撑</b>「分散了就更安全」。
        <span className="ml-1 text-muted/80">（研究快照，不随行情更新）</span>
      </div>
    </div>
  )
}

// ---------- 视图 4：数据 ----------
function DataView({ d }: { d: EtfIntradayPayload }) {
  const research = d.research.lifecycle?.data
  const eventRows = research?.events?.fwd20 ?? []
  const freshEventN = (state: string) => eventRows.find(r => r.istate === state && r.fresh)?.n
  return (
    <div className="max-w-[780px] space-y-4">
      <Panel title="数据来源">
        <div className="space-y-3 px-1 py-1 text-[12px] leading-relaxed text-muted">
          <p>
            <b className="text-foreground">产出者</b>：<code className="text-[11px]">analysis/etf_intraday.py</code>
            （行情就绪后自动运行）。页面只读 <code className="text-[11px]">/api/etf-intraday</code>，不重算任何口径。
            今日候选来自 <code className="text-[11px]">data/etf_watch/latest.json</code>，本页叠加「象限 → 门槛」与「行业指数五态 → 新鲜度」两层判定。
          </p>
          <p>
            <b className="text-foreground">五态</b>：行业代表指数（20 个）的因果五态，θ=25%；`analysis/industry_lifecycle.py`
            用 <code className="text-[11px]">market_lifecycle.Lifecycle</code> 同一台状态机。
            输入 = <code className="text-[11px]">data/backfill_20261117/index_daily_full.parquet</code> + 之后
            <code className="text-[11px]"> kline_index_enriched</code> 尾部。
          </p>
          <p>
            <b className="text-foreground">样本</b>：{d.meta.n_sym} 只行业 ETF、{d.meta.n_days} 个交易日、
            {d.meta.n_unit} 个「ETF×日」，窗口 {d.meta.start} ~ {d.meta.end}。
          </p>
          <p>
            <b className="text-foreground">两套数据日</b>：决策更新到最近应收盘交易日（{d.today.asof ?? '--'}）；
            研究样本是固定窗口 {d.data_date}，不随行情每天变。
          </p>
          {research && (
            <p>
              <b className="text-foreground">五态研究快照</b>：{research.meta.built_at.slice(0, 10)} · 生产候选
              {research.counts.candidate_rows} 行 / 段首事件 {research.counts.event_count} 个 / 指数口径信号
              {research.counts.index_signal_rows} 行；新鲜度阈值 {research.meta.fresh_days} 交易日（暂定）。
            </p>
          )}
        </div>
      </Panel>

      <Panel title="局限" hint="读结论前先看这几条">
        <ol className="list-inside list-decimal space-y-2 px-1 py-1 text-[12px] leading-relaxed text-muted">
          <li>
            <b className="text-foreground">五态分层后样本很薄。</b>生产候选 {research?.counts.candidate_rows ?? '—'} 行只有
            {research?.counts.event_count ?? '—'} 个段首事件；
            「底部形成 + 新鲜」事件仅 {freshEventN('bottom_forming') ?? '—'} 个、「顶部形成 + 新鲜」
            {freshEventN('top_forming') ?? '—'} 个。格子里 n 小的只当方向，不当规则。
          </li>
          <li>
            <b className="text-foreground">状态是滞后标签，增量在新鲜度。</b>单一状态（底部形成/下行）不构成买点；
            「状态持续 ≤{d.today.fresh_days ?? 30} 交易日」是经验阈值，20/45/60 日敏感性同号但幅度会变。
            这个天数是行业指数当前五态已持续的交易日数，不是你的持仓/买入记录。
          </li>
          <li>
            <b className="text-foreground">口径不能互借。</b>指数口径的位置/波动信号（指数自身 dd/vol）与生产候选口径
            （ETF 合成净值 dd/vol）定义不同；两边的收益数字不互相引用，只在方向一致时作交叉检查。
          </li>
          <li>
            <b className="text-foreground">研究数字是快照。</b>五态证据来自
            <code className="text-[11px]"> _diag_etf_industry_lifecycle.py</code>，不随行情更新；
            今日五态每日重算，状态持续天数会变。
          </li>
          <li>
            <b className="text-foreground">幸存者偏差。</b>ETF 池只含当前在市标的，已清盘的缺失 ⇒ 真实的「不回来」比例更高。
          </li>
          <li>
            <b className="text-foreground">策略边界。</b>本页只输出信号与买点标的（代码/名称/现价/成交额）；
            仓位、下单与执行属于账户层，不在行业 ETF 策略内。
          </li>
        </ol>
      </Panel>

      <Panel title="自动更新">
        <div className="space-y-2 px-1 py-1 font-mono text-[11px] leading-relaxed text-muted">
          <div>收盘落盘后：扫描（etf_watch）→ 策略读数（etf_intraday，重算行业五态与买点标的）。</div>
          <div>状态见「数据 → 同步历史」：ETF 扫描 / ETF 策略。</div>
        </div>
      </Panel>

      <div className="border-t border-border pt-3 text-[11px] leading-relaxed text-muted">
        <b>免责声明</b>：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。
        任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。
      </div>
    </div>
  )
}

// ---------- 页面 ----------
export function EtfIntraday() {
  const [tab, setTab] = useState<TabKey>(tabFromHash)
  const { data, isLoading, error, refetch, isFetching } = useQuery({
    queryKey: QK.etfIntraday,
    queryFn: api.etfIntraday,
    staleTime: 5 * 60_000,
    refetchInterval: 5 * 60_000,
  })

  useEffect(() => {
    const apply = () => setTab(tabFromHash())
    window.addEventListener('hashchange', apply)
    return () => window.removeEventListener('hashchange', apply)
  }, [])
  const { data: holdings } = useQuery({
    queryKey: QK.etfIntradayHoldings,
    queryFn: api.etfIntradayHoldings,
    staleTime: 30 * 60_000,
    retry: false,
  })
  const { data: vol } = useQuery({
    queryKey: QK.etfIntradayVol,
    queryFn: () => api.etfIntradayVol(),
    staleTime: 30 * 60_000,
    retry: false,
  })
  const [preview, setPreview] = useState<{ symbol: string; name?: string } | null>(null)
  const today = useMemo(() => data?.today, [data])

  return (
    <PageFrame
      title="行业 ETF 策略"
      eyebrow="STRATEGY · INDUSTRY LIFECYCLE"
      subtitle="只回答两件事：信号分辨率有多高、买点标的是哪只。仓位、下单与执行不在本策略内。"
      meta={
        data ? (
          <span className="flex items-center gap-2">
            <span>信号 {today?.asof ?? '--'}</span>
            <span className="text-border">·</span>
            <span>样本 {data.data_date}</span>
            <span className="text-border">·</span>
            <span>五态新鲜 ≤{today?.fresh_days ?? 30} 日</span>
            <span className="text-border">·</span>
            <span>产出 {data.built_at?.slice(5, 16) ?? '--'}</span>
            {data.lag_sessions > 0 && (
              <>
                <span className="text-border">·</span>
                <span className="text-warning" title="5min 面板落后日线的交易日数：只影响研究数字，不影响当天信号">
                  5min 样本落后 {data.lag_sessions} 日
                </span>
              </>
            )}
          </span>
        ) : null
      }
      actions={
        <Button variant="outline" size="sm" icon={RefreshCw} onClick={() => refetch()} disabled={isFetching}>
          {isFetching ? '读取中' : '刷新'}
        </Button>
      }
      tabs={<Tabs items={TABS.map(t => ({ key: t.key, label: t.label, note: t.note }))} value={tab} onChange={setTab} />}
      sticky
    >
      {isLoading && (
        <div className="flex items-center justify-center gap-2 py-16 text-[13px] text-muted">
          <Loader2 size={16} className="animate-spin" />
          正在读取盘后读数…
        </div>
      )}
      {error && !data && !isLoading && (
        <div className="py-16 text-center">
          <div className="mb-2 text-[13px] text-warning">还没有行业 ETF 策略读数</div>
          <div className="text-[11px] text-muted">
            行情收盘并落盘后会自动扫描并出表，稍等片刻刷新即可。
          </div>
        </div>
      )}
      {data && error && (
        <Callout tone="warn" icon={AlertTriangle}>
          刷新失败，当前显示的是上次读数（数据日 {today?.asof ?? '--'}）。稍后会按新数据自动更新。
        </Callout>
      )}
      {data && !isLoading && (
        <>
          {tab === 'today' && (
            <TodayView
              d={data}
              holdings={holdings?.items}
              vol={vol}
              onPreview={(s, n) => setPreview({ symbol: s, name: n })}
            />
          )}
          {tab === 'rules' && <RulesView d={data} />}
          {tab === 'map' && <MapView d={data} />}
          {tab === 'data' && <DataView d={data} />}
        </>
      )}

      <StockPreviewDialog
        symbol={preview?.symbol ?? null}
        name={preview?.name}
        onClose={() => setPreview(null)}
      />
    </PageFrame>
  )
}
