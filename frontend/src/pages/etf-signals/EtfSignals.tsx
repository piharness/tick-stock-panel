import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, type EtfSignal, type EtfSignalsSnapshot } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { Badge, Callout } from '@/components/ui/primitives'
import { Panel, SectionHeading } from '@/components/ui/Panel'
import { PageFrame } from '@/components/ui/PageFrame'
import { SearchField, Segmented } from '@/components/ui/Controls'
import { StatStrip } from '@/components/ui/Stats'
import { Tabs } from '@/components/ui/Tabs'

import { ForwardLedgerView } from './ForwardLedger'
import { ShortTradeView } from './ShortTradeView'
import {
  GATE_LABEL,
  RULE_LABEL,
  TIER_META,
  TIER_ORDER,
  allSignalRows,
  baselineCycleRows,
  baselineStateRows,
  filterListing,
  filterSignals,
  fmtExc,
  fmtNum,
  fmtShare,
  formatGateValue,
  formatRuleValue,
  gateArr,
  gateNum,
  groupByTier,
  overview,
  reasonLabel,
  stateCn,
  tierHint,
  toneOf,
} from './model'

function RefreshButton({ onDone }: { onDone?: () => void }) {
  const qc = useQueryClient()
  const mut = useMutation({
    mutationFn: () => api.refreshEtfSignals(),
    onSuccess: snap => { void qc.setQueryData(QK.etfSignals, snap) },
  })
  return (
    <button
      type="button"
      className="inline-flex h-6 items-center gap-1 rounded-btn border border-border px-2 text-[11px] text-secondary hover:bg-elevated hover:text-foreground disabled:opacity-50"
      disabled={mut.isPending}
      onClick={() => mut.mutate(undefined, { onSuccess: () => onDone?.() })}
    >
      {mut.isPending ? '重建中…' : '重建快照'}
    </button>
  )
}

function BlCell({ bl }: { bl: EtfSignal['baseline'] }) {
  if (!bl) return <span className="text-muted">基线缺</span>
  const t = bl.t == null ? '—' : fmtNum(bl.t, 3)
  const st = bl.state_mean_pct == null ? '' : `；态 ${fmtExc(bl.state_mean_pct)}`
  return (
    <span className="block font-mono text-[10px] tabular-nums text-muted">
      <span className="block">
        {fmtExc(bl.mean_pct)} / t{t}
        <span className="text-muted/80">（n{bl.n}/{bl.days}日，轮 {bl.pos_cycles}/{bl.n_cycles}{st}）</span>
      </span>
      <span className="block">
        净 <span className={toneOf(bl.net_mean_pct)}>{fmtExc(bl.net_mean_pct)}</span>
        <span className="text-muted/70"> · p10 </span>
        <span className={toneOf(bl.p10_pct)}>{fmtExc(bl.p10_pct)}</span>
      </span>
    </span>
  )
}

function RecentCell({ r }: { r: EtfSignal['recent'] }) {
  return (
    <span className="block font-mono text-[10px] tabular-nums">
      <span className="block">
        <span className={toneOf(r.mean_pct)}>{fmtExc(r.mean_pct)}</span>
        <span className="text-muted"> / {fmtExc(r.median_pct)} / t{fmtNum(r.t, 2)}</span>
        <span className="text-muted/80">（{r.n}/{r.days}日/{r.themes_n}主题）</span>
      </span>
      <span className="block">
        <span className="text-muted/70">净 </span>
        <span className={toneOf(r.net_mean_pct)}>{fmtExc(r.net_mean_pct)}</span>
        <span className="text-muted/70"> · p10 </span>
        <span className={toneOf(r.p10_pct)}>{fmtExc(r.p10_pct)}</span>
      </span>
    </span>
  )
}

function ObserveCell({ o }: { o: EtfSignal['observe'] }) {
  if (!o) return <span className="text-muted">—</span>
  const b = o.breadth
  const s = o.share
  return (
    <span className="block font-mono text-[10px] tabular-nums text-muted">
      <span className="block" title="成分中收盘 > MA20 的比例 / 近 5 日正收益比例">
        广度 {fmtShare(b.above_ma20_pct)}↑ / {fmtShare(b.pos5_pct)}+
        <span className="text-muted/70"> (n{b.members})</span>
      </span>
      <span className="block" title="主题成员份额合计的 20 日变化；份额数据日期见括号">
        份额 {fmtExc(s.theme_chg_20_pct)}
        <span className="text-muted/70"> ({s.as_of ? s.as_of.slice(5) : '—'})</span>
      </span>
    </span>
  )
}

function DetailPanel({ row, snapshot }: { row: EtfSignal; snapshot: EtfSignalsSnapshot }) {
  const bl = row.baseline
  const obs = row.observe
  const cyc = bl ? baselineCycleRows(bl) : []
  const sts = bl ? baselineStateRows(bl) : []
  const startYear = snapshot.baseline.start ? String(snapshot.baseline.start).slice(0, 4) : '—'
  const completeSet = new Set(snapshot.baseline.complete_cycles ?? [])
  const minAmtYi = Math.round(gateNum(snapshot, 'min_amount', 1e8) / 1e8)
  const amt20 = gateNum(snapshot, 'amt20_days', 20)
  const windowDays = snapshot.window.trading_days
  return (
    <Panel className="mt-2 p-3">
      <div className="grid gap-4 md:grid-cols-3">
        <div>
          <div className="text-[11px] font-medium text-foreground">近 {windowDays} 个交易日（窗口内主题事件）</div>
          <ul className="mt-1 space-y-1 font-mono text-[10px] tabular-nums text-secondary">
            <li>均超额 {fmtExc(row.recent.mean_pct)} · 中位 {fmtExc(row.recent.median_pct)} · t {fmtNum(row.recent.t)}</li>
            <li>净均超额 <span className={toneOf(row.recent.net_mean_pct)}>{fmtExc(row.recent.net_mean_pct)}</span> · p10 <span className={toneOf(row.recent.p10_pct)}>{fmtExc(row.recent.p10_pct)}</span>（事件级毛超额 10% 分位）</li>
            <li>n={row.recent.n} · 独立事件日 {row.recent.days} · 覆盖主题 {row.recent.themes_n}</li>
            <li>前半段 {fmtExc(row.recent.h1_pct)}（{row.recent.h1_days}日）· 后半段 {fmtExc(row.recent.h2_pct)}（{row.recent.h2_days}日）</li>
            <li>已成熟至 {row.matured_through}（t 收盘信号 → t+1 开盘 → t+{row.horizon} 收盘）</li>
          </ul>
        </div>
        <div>
          <div className="text-[11px] font-medium text-foreground">历史基线（{row.category === 'broad' ? '宽基' : '行业主题'}，{startYear} 起）</div>
          {bl ? (
            <ul className="mt-1 space-y-1 font-mono text-[10px] tabular-nums text-secondary">
              <li>全样本 {fmtExc(bl.mean_pct)} · 中位 {fmtExc(bl.median_pct)} · t {fmtNum(bl.t, 3)}</li>
              <li>净均 <span className={toneOf(bl.net_mean_pct)}>{fmtExc(bl.net_mean_pct)}</span> · p10 <span className={toneOf(bl.p10_pct)}>{fmtExc(bl.p10_pct)}</span> · 净p10 {fmtExc(bl.net_p10_pct)}</li>
              <li>n={bl.n} · 事件日 {bl.days} · 覆盖主题 {bl.themes_n} · 轮次正 {bl.pos_cycles}/{bl.n_cycles}</li>
              <li>当前态（{stateCn(snapshot.lifecycle.state)}）{fmtExc(bl.state_mean_pct)} · t {fmtNum(bl.state_t, 3)} · {bl.state_days ?? '—'} 日</li>
            </ul>
          ) : (
            <div className="mt-1 text-[10px] text-muted">该格在基线中没有记录（缺失即候选观察，不给买点）。</div>
          )}
        </div>
        <div>
          <div className="text-[11px] font-medium text-foreground">执行载体（同主题最新日 &gt; {minAmtYi} 亿成员中 {amt20} 日均额最大）</div>
          <ul className="mt-1 space-y-1 font-mono text-[10px] tabular-nums text-secondary">
            <li>{row.exec.name} {row.exec.symbol}</li>
            <li>收盘 {row.exec.close?.toFixed(3)} · 最新额 {row.exec.amount_yi?.toFixed(2)} 亿 · {amt20}日均额 {fmtNum(row.exec.amt20_yi)} 亿</li>
            <li>最新日 &gt; {minAmtYi} 亿成员 {row.exec.theme_members_pool} 只 · 窗口内有效K线 {row.exec.bars} 根</li>
            <li>信号在主题合成 K 线上判定；载体自身不必出现该形态</li>
          </ul>
        </div>
      </div>
      {obs && (
        <div className="mt-3 grid gap-3 border-t border-border/70 pt-3 text-[10px] text-secondary md:grid-cols-2">
          <div>
            <div className="text-[11px] font-medium text-foreground">主题广度（观察，不参与分层）</div>
            <div className="mt-1 font-mono tabular-nums">
              成员 {obs.breadth.members}/{obs.breadth.total_members} · 站上MA20 {fmtShare(obs.breadth.above_ma20_pct)}
              {' '}· 5日正 {fmtShare(obs.breadth.pos5_pct)} · top1额占比 {fmtShare(obs.breadth.top1_amount_share_pct, 1)}
            </div>
            <div className="mt-1 text-muted">仅 as_of 当日；单成员主题的 100%/0% 不是广度证据。</div>
          </div>
          <div>
            <div className="text-[11px] font-medium text-foreground">份额20日（观察，不参与分层）</div>
            <div className="mt-1 font-mono tabular-nums">
              主题 <span className={toneOf(obs.share.theme_chg_20_pct)}>{fmtExc(obs.share.theme_chg_20_pct)}</span>
              {' '}· 载体 <span className={toneOf(obs.share.carrier_chg_20_pct)}>{fmtExc(obs.share.carrier_chg_20_pct)}</span>
              {' '}· 成员覆盖 {obs.share.theme_members_covered}/{obs.share.theme_members_total}
            </div>
            <div className="mt-1 text-muted">
              数据截至 {obs.share.as_of ?? '—'}（滞后 {obs.share.stale_days ?? '—'} 个交易日；份额为外部日频数据，仅近期可用）。
            </div>
          </div>
        </div>
      )}
      {bl && (cyc.length > 0 || sts.length > 0) && (
        <div className="mt-3 grid gap-4 border-t border-border/70 pt-3 md:grid-cols-2">
          {cyc.length > 0 && (
            <div>
              <div className="text-[11px] font-medium text-foreground">基线轮次（日均值口径）</div>
              <table className="mt-1 w-full font-mono text-[10px] tabular-nums">
                <thead><tr className="text-left text-muted"><th className="pr-2 font-medium">轮次</th><th className="pr-2 font-medium">均超额</th><th className="pr-2 font-medium">事件日</th><th className="font-medium">事件</th></tr></thead>
                <tbody>
                  {cyc.map(r => {
                    const isCurrent = snapshot.lifecycle.cycle != null && Number(r.cycle) === snapshot.lifecycle.cycle
                    const complete = completeSet.has(Number(r.cycle))
                    return (
                      <tr key={r.cycle}>
                        <td className="pr-2">
                          #{r.cycle}
                          {isCurrent && <span className="ml-1 text-muted/80">（进行中）</span>}
                          {!isCurrent && !complete && <span className="ml-1 text-muted/80">（不完整）</span>}
                        </td>
                        <td className={`pr-2 ${toneOf(r.mean)}`}>{fmtExc(r.mean)}</td>
                        <td className="pr-2 text-muted">{r.days}</td>
                        <td className="text-muted">{r.n}</td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
          {sts.length > 0 && (
            <div>
              <div className="text-[11px] font-medium text-foreground">基线状态条件</div>
              <table className="mt-1 w-full font-mono text-[10px] tabular-nums">
                <thead><tr className="text-left text-muted"><th className="pr-2 font-medium">状态</th><th className="pr-2 font-medium">均超额</th><th className="pr-2 font-medium">t</th><th className="pr-2 font-medium">事件日</th><th className="font-medium">事件</th></tr></thead>
                <tbody>
                  {sts.map(r => (
                    <tr key={r.state}>
                      <td className="pr-2">{stateCn(r.state)}</td>
                      <td className={`pr-2 ${toneOf(r.mean)}`}>{fmtExc(r.mean)}</td>
                      <td className="pr-2 text-muted">{fmtNum(r.t, 3)}</td>
                      <td className="pr-2 text-muted">{r.days}</td>
                      <td className="text-muted">{r.n}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
      <div className="mt-3 border-t border-border/70 pt-2 text-[10px] text-muted">
        原因：{row.reasons.map(reasonLabel).join(' · ') || '—'}
      </div>
    </Panel>
  )
}

function SignalTable({
  rows, selected, onSelect, windowDays,
}: {
  rows: EtfSignal[]
  selected: string | null
  onSelect: (key: string | null) => void
  windowDays: number
}) {
  if (rows.length === 0) {
    return <div className="px-4 py-6 text-[11px] text-muted">无。</div>
  }
  const keyOf = (r: EtfSignal) => `${r.pattern}-${r.horizon}-${r.theme}`
  const toggle = (key: string, on: boolean) => onSelect(on ? null : key)
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[820px] text-left text-[11px]">
        <thead>
          <tr className="border-b border-border text-muted">
            <th className="px-2 py-1.5 font-medium">主题 → 执行 ETF</th>
            <th className="px-2 py-1.5 font-medium">形态 / H</th>
            <th className="px-2 py-1.5 text-right font-medium">近{windowDays}日 均/中位/t · 净/p10</th>
            <th className="px-2 py-1.5 text-right font-medium">前半 / 后半 (日)</th>
            <th className="px-2 py-1.5 font-medium">历史基线 · 净/p10</th>
            <th className="px-2 py-1.5 font-medium" title="成分广度仅 as_of 当日；份额为外部日频数据，仅近期可用">观察（广度/份额）</th>
            <th className="px-2 py-1.5 font-medium">原因</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(r => {
            const key = keyOf(r)
            const on = key === selected
            return (
              <tr
                key={key}
                tabIndex={0}
                aria-expanded={on}
                className={`cursor-pointer border-b border-border/60 hover:bg-elevated/60 focus-visible:outline focus-visible:outline-1 focus-visible:outline-accent ${on ? 'bg-elevated/80' : ''}`}
                onClick={() => toggle(key, on)}
                onKeyDown={e => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault()
                    toggle(key, on)
                  }
                }}
              >
                <td className="px-2 py-1.5">
                  <span className="text-foreground">{r.theme}</span>
                  <span className="text-muted"> → {r.exec.name} </span>
                  <span className="font-mono text-[10px] tabular-nums text-muted">{r.exec.symbol}</span>
                </td>
                <td className="px-2 py-1.5">
                  {r.pattern_cn} <span className="font-mono text-[10px] text-muted">H{r.horizon}</span>
                  <div className="mt-0.5 font-mono text-[10px] tabular-nums text-muted" title={`成熟至 ${r.matured_through}`}>
                    至 {r.matured_through.slice(5)}
                  </div>
                </td>
                <td className="px-2 py-1.5 text-right"><RecentCell r={r.recent} /></td>
                <td className="px-2 py-1.5 text-right font-mono text-[10px] tabular-nums text-muted">
                  {fmtExc(r.recent.h1_pct)}({r.recent.h1_days}) / {fmtExc(r.recent.h2_pct)}({r.recent.h2_days})
                </td>
                <td className="px-2 py-1.5"><BlCell bl={r.baseline} /></td>
                <td className="px-2 py-1.5"><ObserveCell o={r.observe} /></td>
                <td className="whitespace-normal break-words px-2 py-1.5 text-[10px] text-muted">{r.reasons.map(reasonLabel).join('·')}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

export function EtfSignals() {
  const [tab, setTab] = useState<'tiers' | 'universe' | 'rules' | 'forward' | 'short'>('tiers')
  const shortTab = tab === 'short'
  const q = useQuery({
    queryKey: QK.etfSignals,
    queryFn: () => api.etfSignals(),
    enabled: !shortTab,
  })
  const [category, setCategory] = useState<'all' | 'broad' | 'sector'>('all')
  const [query, setQuery] = useState('')
  const [selected, setSelected] = useState<string | null>(null)

  const snap = q.data
  const rows = useMemo(() => (snap ? allSignalRows(snap) : []), [snap])
  const filtered = useMemo(() => filterSignals(rows, { category, query }), [rows, category, query])
  const grouped = useMemo(() => groupByTier(filtered), [filtered])
  const stats = useMemo(() => (snap ? overview(snap, filtered) : null), [snap, filtered])
  const listing = useMemo(
    () => (snap ? filterListing(snap.listing, { category, query }) : []),
    [snap, category, query],
  )

  useEffect(() => { setSelected(null) }, [category])
  useEffect(() => {
    if (!selected) return
    const el = document.getElementById('etf-signal-detail')
    el?.scrollIntoView?.({ block: 'nearest' })
  }, [selected])

  const keyOf = (r: EtfSignal) => `${r.pattern}-${r.horizon}-${r.theme}`
  const selectedRow = useMemo(
    () => filtered.find(r => keyOf(r) === selected) ?? null,
    [filtered, selected],
  )

  const windowDays = snap?.window.trading_days ?? 0
  const baselineStatus = snap
    ? (snap.baseline.status ?? (snap.baseline.aligned ? 'aligned' : 'overlap'))
    : 'aligned'
  const baselineWarn = baselineStatus === 'overlap'
    ? '（⚠ 与窗口重叠）'
    : baselineStatus === 'gap'
      ? '（⚠ 与窗口有缺口）'
      : baselineStatus === 'missing'
        ? '（⚠ 基线缺失）'
        : ''
  const baselineStatusLabel = baselineStatus === 'aligned'
    ? '已对齐（窗口前一日）'
    : baselineStatus === 'overlap'
      ? '与窗口重叠'
      : baselineStatus === 'gap'
        ? '与窗口之间有缺口'
        : '缺失'
  const cost = snap?.baseline.cost_rt
  const costLabel = cost == null ? '—' : `${(cost * 10000).toFixed(0)}bp（${(cost * 100).toFixed(2)}pp）`
  const minAmtYi = snap ? Math.round(gateNum(snap, 'min_amount', 1e8) / 1e8) : 1
  const amt20 = snap ? gateNum(snap, 'amt20_days', 20) : 20
  const patternCount = snap ? gateNum(snap, 'pattern_count', 0) : 0
  const minHistoryDays = snap ? gateNum(snap, 'min_history_days', 21) : 21
  const nonAdjPct = Math.round((snap ? gateNum(snap, 'non_adj_extreme_threshold', 0.25) : 0.25) * 100)
  const startYear = snap?.baseline.start ? String(snap.baseline.start).slice(0, 4) : '—'
  const subtitle = snap
    ? `${patternCount} 个 3 根组合 × 近 ${windowDays} 日双门槛 × ${startYear} 年起基线；执行载体：同主题最新日 >${minAmtYi} 亿成员中 ${amt20} 日均额最大者。`
    : '主题合成 K 线 × 小样本超额 × 历史基线'
  const pageSubtitle = shortTab
    ? 'T 日盘后计算，同主题只取 20 日均额最大，T+1 开盘买入；+5% / -5% / 20 个交易日；前向候选，不构成投资建议。'
    : subtitle
  const smallN = snap ? gateArr(snap, 'small_n', [3, 30]) : [3, 30]
  const minDays = snap ? gateNum(snap, 'min_days', 2) : 2
  const tMin = snap ? gateNum(snap, 'bl_t_min', 2).toFixed(1) : '2.0'
  const stateTMin = snap ? gateNum(snap, 'bl_state_t_min', 2).toFixed(1) : '2.0'
  const stateDaysMin = snap ? gateNum(snap, 'bl_state_days_min', 60) : 60
  const blNMin = snap ? gateNum(snap, 'bl_n_min', 200) : 200
  const blDaysMin = snap ? gateNum(snap, 'bl_days_min', 50) : 50
  const cyclePct = snap ? Math.round(gateNum(snap, 'cycle_pos_ratio', 0.6) * 100) : 60
  const recentNeg = snap ? gateArr(snap, 'recent_strong_neg', [8, 3, -1.5]) : [8, 3, -1.5]
  const histNegT = snap ? gateNum(snap, 'hist_neg_t', -2) : -2
  const testedCells = snap?.baseline.tested_cells ?? 0

  const headerMeta = shortTab ? (
    <div className="flex items-center gap-2 font-mono text-meta tabular-nums text-muted">
      <span>前向候选 · T 日盘后 → T+1 开盘</span>
    </div>
  ) : snap && (
    <div className="flex items-center gap-2 font-mono text-[10px] tabular-nums text-muted">
      <span>数据 {snap.as_of}</span>
      <span aria-hidden className="text-border">·</span>
      <span>数据窗口 {snap.window.start} → {snap.window.end}</span>
      <span aria-hidden className="text-border">·</span>
      <span>基线 {snap.baseline.cutoff ?? '—'} 截止{baselineWarn}</span>
      <span aria-hidden className="text-border">·</span>
      <span>耗时 {fmtNum(snap.meta.elapsed_s, 1)}s</span>
    </div>
  )

  return (
    <PageFrame
      title="ETF 信号"
      eyebrow={shortTab ? 'ETF 信号 · 短交易 · 前向候选' : 'ETF 信号 · 主题合成 K 线 × 小样本超额 × 历史基线'}
      subtitle={pageSubtitle}
      meta={headerMeta}
      actions={!shortTab && snap ? <RefreshButton /> : undefined}
      sticky
      tabs={(
        <Tabs
          ariaLabel="ETF 信号视图"
          value={tab}
          onChange={setTab}
          items={[
            { key: 'tiers', label: '信号分层' },
            { key: 'universe', label: `全名单 ${snap ? snap.universe_count : ''}`.trim() },
            { key: 'rules', label: '口径与门槛' },
            { key: 'forward', label: '前向账本' },
            { key: 'short', label: '短交易' },
          ]}
        />
      )}
    >
      {shortTab && <ShortTradeView />}
      {!shortTab && q.isLoading && <div className="px-4 py-10 text-meta text-muted">计算快照中…</div>}
      {!shortTab && q.isError && (
        <Callout tone="danger" title="ETF 信号不可用">
          {(q.error as Error)?.message ?? '未知错误'}
        </Callout>
      )}
      {!shortTab && snap && stats && (
        <div className="space-y-4 px-4 py-4">
          <StatStrip
            divider
            items={[
              { label: '可执行信号', value: stats.counts.executable, sub: `近${windowDays}日双门槛 × 历史确认`, tone: stats.counts.executable ? 'accent' : 'neutral' },
              { label: '候选观察', value: stats.counts.candidate, sub: '历史证据不足/缺失 · 前向跟踪', tone: stats.counts.candidate ? 'warn' : 'neutral' },
              { label: '回避候选', value: stats.counts.avoid, sub: '历史显著负 / 近期强负', tone: stats.counts.avoid ? 'danger' : 'neutral' },
              { label: '观察', value: stats.counts.watch, sub: '后半段未确认或半段无事件' },
              { label: '池', value: `${stats.universe} / ${stats.themes}`, sub: `只 / 主题 · 上证 #${snap.lifecycle.cycle ?? '—'} ${stateCn(snap.lifecycle.state)}` },
            ]}
            cols={5}
          />

          {tab === 'tiers' && (
            <>
              <Callout tone="neutral" title="分层规则（后端 classify 统一计算；阈值取自快照 gates/rules）">
                <span>可执行信号 = 近 {windowDays} 个交易日双门槛（n∈[{smallN[0]},{smallN[1]}]、事件日≥{minDays}、mean&gt;0、前后半段均有事件且后半段&gt;0）且历史基线确认（全样本 t≥{tMin}/中位&gt;0/n≥{blNMin}/事件日≥{blDaysMin}/完整轮次正≥{cyclePct}%，或当前态 t≥{stateTMin}/状态日≥{stateDaysMin}；完整轮次不含进行中轮）；</span>
                <span>候选观察 = 双门槛但历史证据不足/缺失——未被充分证明的小样本保留跟踪，不构成买点；</span>
                <span>回避候选 = 近 {windowDays} 个交易日为负（后半段≤0）且历史显著负（t≤{histNegT}）确认，或近期强负（n≥{recentNeg[0]}、事件日≥{recentNeg[1]}、t≤{recentNeg[2]}）；观察 = 后半段未确认或某一半段无事件。基线 {startYear} 起、应截止窗口前一日；{testedCells} 受测格多重检验，t≥{tMin} 为启发式加严。</span>
              </Callout>
              <div className="flex flex-wrap items-center gap-2">
                <Segmented
                  size="sm"
                  value={category}
                  onChange={setCategory}
                  items={[
                    { key: 'all', label: '全部' },
                    { key: 'broad', label: '宽基' },
                    { key: 'sector', label: '行业主题' },
                  ]}
                />
                <SearchField value={query} onChange={setQuery} placeholder="搜主题 / ETF / 形态 / 原因…" width="w-52" />
                <span className="text-[10px] text-muted">{filtered.length} 行</span>
              </div>
              <div className="text-[10px] text-muted">
                同一形态×H 命中多个主题时，多行共享同一组近端/基线统计，仅执行载体不同。
              </div>
              {TIER_ORDER.map(tier => {
                const rowsTier = grouped[tier]
                const meta = TIER_META[tier]
                return (
                  <div key={tier}>
                    <Panel className="mt-2">
                      <SectionHeading
                        no={String(TIER_ORDER.indexOf(tier) + 1).padStart(2, '0')}
                        title={meta.label}
                        lead={tierHint(tier, snap)}
                        right={<Badge tone={meta.tone} variant="dot">{rowsTier.length}</Badge>}
                      />
                      <SignalTable rows={rowsTier} selected={selected} onSelect={setSelected} windowDays={windowDays} />
                    </Panel>
                    {selectedRow?.tier === tier && (
                      <div id="etf-signal-detail" className="scroll-mt-24">
                        <DetailPanel row={selectedRow} snapshot={snap} />
                      </div>
                    )}
                  </div>
                )
              })}
            </>
          )}

          {tab === 'universe' && (
            <Panel>
              <SectionHeading
                no="01"
                title={`全部成交额 > ${minAmtYi} 亿股票型 ETF`}
                lead={`★ = 该主题最新日 > ${minAmtYi} 亿成员中 ${amt20} 日均额最大者（缺失日按 0 计）；「不在拆分复权表」的新 ETF 用原始 OHLC 判形态。`}
                right={`${listing.length} 只`}
              />
              <div className="flex flex-wrap items-center gap-2 px-4 pb-2">
                <Segmented
                  size="sm"
                  value={category}
                  onChange={setCategory}
                  items={[
                    { key: 'all', label: '全部' },
                    { key: 'broad', label: '宽基' },
                    { key: 'sector', label: '行业主题' },
                  ]}
                />
                <SearchField value={query} onChange={setQuery} placeholder="搜代码 / 名称 / 主题…" width="w-52" />
              </div>
              <div className="max-h-[70vh] overflow-auto px-4 pb-4">
                <table className="w-full min-w-[760px] text-left text-[11px]">
                  <thead className="sticky top-0 bg-base">
                    <tr className="border-b border-border text-muted">
                      <th className="px-2 py-1.5 font-medium">代码</th>
                      <th className="px-2 py-1.5 font-medium">名称</th>
                      <th className="px-2 py-1.5 font-medium">主题</th>
                      <th className="px-2 py-1.5 font-medium">类型</th>
                      <th className="px-2 py-1.5 text-right font-medium">收盘</th>
                      <th className="px-2 py-1.5 text-right font-medium">涨跌</th>
                      <th className="px-2 py-1.5 text-right font-medium">当日额(亿)</th>
                      <th className="px-2 py-1.5 text-right font-medium">{amt20}日均额(亿)</th>
                      <th className="px-2 py-1.5 font-medium">说明</th>
                    </tr>
                  </thead>
                  <tbody>
                    {listing.map(x => (
                      <tr key={x.symbol} className="border-b border-border/60">
                        <td className="px-2 py-1 font-mono text-[10px] tabular-nums">{x.symbol}</td>
                        <td className="px-2 py-1">{x.name}{x.is_exec && <span className="ml-0.5 text-accent">★</span>}</td>
                        <td className="px-2 py-1 text-muted">{x.theme}</td>
                        <td className="px-2 py-1 text-muted">{x.category === 'broad' ? '宽基' : '行业'}</td>
                        <td className="px-2 py-1 text-right font-mono text-[10px] tabular-nums">{x.close?.toFixed(3)}</td>
                        <td className={`px-2 py-1 text-right font-mono text-[10px] tabular-nums ${toneOf(x.change_pct)}`}>{fmtExc(x.change_pct)}</td>
                        <td className="px-2 py-1 text-right font-mono text-[10px] tabular-nums">{x.amount_yi?.toFixed(2)}</td>
                        <td className="px-2 py-1 text-right font-mono text-[10px] tabular-nums">{fmtNum(x.amt20_yi)}</td>
                        <td className="px-2 py-1 text-[10px] text-muted">
                          {[
                            x.insufficient_history && `历史不足${minHistoryDays}日`,
                            !x.in_adj && '不在拆分复权表',
                            x.bars < minHistoryDays - 1 && `仅${x.bars}根`,
                          ].filter(Boolean).join('；')}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Panel>
          )}

          {tab === 'forward' && <ForwardLedgerView ledger={snap.forward_ledger} />}

          {tab === 'rules' && (
            <div className="space-y-3">
              <Panel className="p-3">
                <div className="text-[11px] font-medium text-foreground">口径</div>
                <ul className="mt-1 space-y-1 text-[11px] text-secondary">
                  {Object.entries(snap.rules).map(([k, v]) => (
                    <li key={k}><span className="text-muted">{RULE_LABEL[k] ?? k}</span>：{formatRuleValue(v)}</li>
                  ))}
                </ul>
              </Panel>
              <Panel className="p-3">
                <div className="text-[11px] font-medium text-foreground">门槛常量（后端下发，页面不另设）</div>
                <ul className="mt-1 space-y-1 font-mono text-[10px] tabular-nums text-secondary">
                  {Object.entries(snap.gates).map(([k, v]) => (
                    <li key={k}><span className="text-muted">{GATE_LABEL[k] ?? k}</span> = {formatGateValue(k, v)}</li>
                  ))}
                </ul>
              </Panel>
              <Panel className="p-3">
                <div className="text-[11px] font-medium text-foreground">数据与维护</div>
                <ul className="mt-1 space-y-1 text-[11px] text-secondary">
                  <li>历史基线：{snap.baseline.start ?? '—'} 起；对齐状态：{baselineStatusLabel}（当前 cutoff {snap.baseline.cutoff ?? '—'}）；完整轮次 {(snap.baseline.complete_cycles ?? []).join('/') || '—'}（不含进行中轮）；受测格 {snap.baseline.tested_cells ?? '—'}{snap.baseline.generated_at ? `；生成于 ${snap.baseline.generated_at}` : ''}。</li>
                  <li>收益口径：{snap.baseline.note ?? '—'}</li>
                  <li>p10：事件级毛超额第 10 百分位（不是日均值分位）；净额 = 毛额 − 往返成本，用于左尾观察。</li>
                  <li>成本：往返 {costLabel}；页面均超额为毛超额，未扣交易成本，请自行扣除。</li>
                  <li>观察层：主题广度（成分站上 MA20 / 5 日正收益 / top1 成交额占比）与份额 20 日仅展示，不参与分层；份额数据截至日期见行/详情。</li>
                  <li>前向账本：只把信号日当天登记的记录计入正式汇总；迟到单列；不回填历史，账本随页面/刷新/CLI 构建快照时登记。</li>
                  <li>基线成交额代理：{snap.baseline.liquidity_proxy ?? '—'}</li>
                  <li>数据质量：拆分复权表覆盖 {snap.data_quality.adj_covered} 只 · 池内不在拆分复权表 {snap.data_quality.non_adj_in_pool} 只 · 历史&lt;{minHistoryDays}日 {snap.data_quality.insufficient_history_in_pool} 只 · 非复权成员 &gt;{nonAdjPct}% 跳变 {snap.data_quality.non_adj_extreme_ret ?? 0} 次</li>
                  <li>重建基线：<code className="font-mono text-[10px]">backend/.venv/Scripts/python.exe analysis/_etf_k3_baseline.py</code></li>
                  <li>重建快照：页面右上「重建快照」（POST /api/etf-signals/refresh）或 <code className="font-mono text-[10px]">python -m app.services.etf_signal_snapshot</code>；重建快照只重算近端窗口，不重建基线/复权层。</li>
                  <li>快照耗时 {fmtNum(snap.meta.elapsed_s, 2)}s{snap.meta.built_at ? ` · 构建于 ${snap.meta.built_at}` : ''}</li>
                  <li>研究观察工具，不构成投资建议。</li>
                </ul>
              </Panel>
            </div>
          )}
        </div>
      )}
    </PageFrame>
  )
}
