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

import {
  TIER_META,
  TIER_ORDER,
  allSignalRows,
  baselineCycleRows,
  baselineStateRows,
  filterListing,
  filterSignals,
  fmtExc,
  fmtNum,
  groupByTier,
  overview,
  reasonLabel,
  stateCn,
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
  const t = bl.t == null ? '—' : bl.t.toFixed(1)
  const st = bl.state_mean_pct == null ? '' : `；态 ${fmtExc(bl.state_mean_pct)}`
  return (
    <span className="font-mono text-[10px] tabular-nums text-muted">
      {fmtExc(bl.mean_pct)} / t{t}
      <span className="text-muted/80">（n{bl.n}/{bl.days}日，轮 {bl.pos_cycles}/{bl.n_cycles}{st}）</span>
    </span>
  )
}

function RecentCell({ r }: { r: EtfSignal['recent'] }) {
  return (
    <span className="font-mono text-[10px] tabular-nums">
      <span className={toneOf(r.mean_pct)}>{fmtExc(r.mean_pct)}</span>
      <span className="text-muted"> / {fmtExc(r.median_pct)} / t{fmtNum(r.t, 2)}</span>
      <span className="text-muted/80">（{r.n}/{r.days}日/{r.themes_n}主题）</span>
    </span>
  )
}

function DetailPanel({ row, snapshot }: { row: EtfSignal; snapshot: EtfSignalsSnapshot }) {
  const bl = row.baseline
  const cyc = bl ? baselineCycleRows(bl) : []
  const sts = bl ? baselineStateRows(bl) : []
  return (
    <Panel className="mt-2 p-3">
      <div className="grid gap-4 md:grid-cols-3">
        <div>
          <div className="text-[11px] font-medium text-foreground">近 3 月（窗口内主题事件）</div>
          <ul className="mt-1 space-y-1 font-mono text-[10px] tabular-nums text-secondary">
            <li>均超额 {fmtExc(row.recent.mean_pct)} · 中位 {fmtExc(row.recent.median_pct)} · t {fmtNum(row.recent.t)}</li>
            <li>n={row.recent.n} · 独立事件日 {row.recent.days} · 覆盖主题 {row.recent.themes_n}</li>
            <li>前半段 {fmtExc(row.recent.h1_pct)}（{row.recent.h1_days}日）· 后半段 {fmtExc(row.recent.h2_pct)}（{row.recent.h2_days}日）</li>
            <li>已成熟至 {row.matured_through}（t 收盘信号 → t+1 开盘 → t+{row.horizon} 收盘）</li>
          </ul>
        </div>
        <div>
          <div className="text-[11px] font-medium text-foreground">历史基线（{row.category === 'broad' ? '宽基' : '行业主题'}，2013 起）</div>
          {bl ? (
            <ul className="mt-1 space-y-1 font-mono text-[10px] tabular-nums text-secondary">
              <li>全样本 {fmtExc(bl.mean_pct)} · 中位 {fmtExc(bl.median_pct)} · t {fmtNum(bl.t)}</li>
              <li>n={bl.n} · 事件日 {bl.days} · 覆盖主题 {bl.themes_n} · 轮次正 {bl.pos_cycles}/{bl.n_cycles}</li>
              <li>当前态（{stateCn(snapshot.lifecycle.state)}）{fmtExc(bl.state_mean_pct)} · t {fmtNum(bl.state_t)} · {bl.state_days ?? '—'} 日</li>
            </ul>
          ) : (
            <div className="mt-1 text-[10px] text-muted">该格在基线中没有记录（缺失即候选观察，不给买点）。</div>
          )}
        </div>
        <div>
          <div className="text-[11px] font-medium text-foreground">执行载体（同主题 20 日均额最大）</div>
          <ul className="mt-1 space-y-1 font-mono text-[10px] tabular-nums text-secondary">
            <li>{row.exec.name} {row.exec.symbol}</li>
            <li>收盘 {row.exec.close?.toFixed(3)} · 最新额 {row.exec.amount_yi?.toFixed(2)} 亿 · 20日均额 {fmtNum(row.exec.amt20_yi)} 亿</li>
            <li>主题池成员 {row.exec.theme_members_pool} 只 · 上市 {row.exec.bars} 根</li>
            <li>信号在主题合成 K 线上判定；载体自身不必出现该形态</li>
          </ul>
        </div>
      </div>
      {bl && (cyc.length > 0 || sts.length > 0) && (
        <div className="mt-3 grid gap-4 border-t border-border/70 pt-3 md:grid-cols-2">
          {cyc.length > 0 && (
            <div>
              <div className="text-[11px] font-medium text-foreground">基线轮次（日均值口径）</div>
              <table className="mt-1 w-full font-mono text-[10px] tabular-nums">
                <thead><tr className="text-left text-muted"><th className="pr-2 font-medium">轮次</th><th className="pr-2 font-medium">均超额</th><th className="pr-2 font-medium">事件日</th><th className="font-medium">事件</th></tr></thead>
                <tbody>
                  {cyc.map(r => (
                    <tr key={r.cycle}>
                      <td className="pr-2">#{r.cycle}</td>
                      <td className={`pr-2 ${toneOf(r.mean)}`}>{fmtExc(r.mean)}</td>
                      <td className="pr-2 text-muted">{r.days}</td>
                      <td className="text-muted">{r.n}</td>
                    </tr>
                  ))}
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
                      <td className="pr-2 text-muted">{fmtNum(r.t, 1)}</td>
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
  rows, selected, onSelect,
}: { rows: EtfSignal[]; selected: string | null; onSelect: (key: string | null) => void }) {
  if (rows.length === 0) {
    return <div className="px-4 py-6 text-[11px] text-muted">无。</div>
  }
  const keyOf = (r: EtfSignal) => `${r.pattern}-${r.horizon}-${r.theme}`
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[900px] text-left text-[11px]">
        <thead>
          <tr className="border-b border-border text-muted">
            <th className="px-2 py-1.5 font-medium">主题 → 执行 ETF</th>
            <th className="px-2 py-1.5 font-medium">形态 / H</th>
            <th className="px-2 py-1.5 text-right font-medium">近3月 均超额/中位/t</th>
            <th className="px-2 py-1.5 text-right font-medium">前半 / 后半 (日)</th>
            <th className="px-2 py-1.5 font-medium">历史基线</th>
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
                className={`cursor-pointer border-b border-border/60 hover:bg-elevated/60 ${on ? 'bg-elevated/80' : ''}`}
                onClick={() => onSelect(on ? null : key)}
              >
                <td className="px-2 py-1.5">
                  <span className="text-foreground">{r.theme}</span>
                  <span className="text-muted"> → {r.exec.name} </span>
                  <span className="font-mono text-[10px] tabular-nums text-muted">{r.exec.symbol}</span>
                </td>
                <td className="px-2 py-1.5">{r.pattern_cn} <span className="font-mono text-[10px] text-muted">H{r.horizon}</span></td>
                <td className="px-2 py-1.5 text-right"><RecentCell r={r.recent} /></td>
                <td className="px-2 py-1.5 text-right font-mono text-[10px] tabular-nums text-muted">
                  {fmtExc(r.recent.h1_pct)}({r.recent.h1_days}) / {fmtExc(r.recent.h2_pct)}({r.recent.h2_days})
                </td>
                <td className="px-2 py-1.5"><BlCell bl={r.baseline} /></td>
                <td className="px-2 py-1.5 text-[10px] text-muted">{r.reasons.map(reasonLabel).join('·')}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

export function EtfSignals() {
  const q = useQuery({
    queryKey: QK.etfSignals,
    queryFn: () => api.etfSignals(),
  })
  const [tab, setTab] = useState<'tiers' | 'universe' | 'rules'>('tiers')
  const [category, setCategory] = useState<'all' | 'broad' | 'sector'>('all')
  const [query, setQuery] = useState('')
  const [selected, setSelected] = useState<string | null>(null)

  const snap = q.data
  const rows = useMemo(() => (snap ? allSignalRows(snap) : []), [snap])
  const filtered = useMemo(() => filterSignals(rows, { category, query }), [rows, category, query])
  const grouped = useMemo(() => groupByTier(filtered), [filtered])
  const stats = useMemo(() => (snap ? overview(snap) : null), [snap])
  const listing = useMemo(
    () => (snap ? filterListing(snap.listing, { category, query }) : []),
    [snap, category, query],
  )

  useEffect(() => { setSelected(null) }, [category])

  const keyOf = (r: EtfSignal) => `${r.pattern}-${r.horizon}-${r.theme}`
  const selectedRow = useMemo(
    () => filtered.find(r => keyOf(r) === selected) ?? null,
    [filtered, selected],
  )

  const headerMeta = snap && (
    <div className="flex items-center gap-2 font-mono text-[10px] tabular-nums text-muted">
      <span>数据 {snap.as_of}</span>
      <span aria-hidden className="text-border">·</span>
      <span>窗口 {snap.window.start} → {snap.window.end}</span>
      <span aria-hidden className="text-border">·</span>
      <span>基线 {snap.baseline.cutoff ?? '—'} 截止{snap.baseline.aligned ? '' : '（⚠ 重叠/缺失）'}</span>
      <span aria-hidden className="text-border">·</span>
      <span>耗时 {fmtNum(snap.meta.elapsed_s, 1)}s</span>
    </div>
  )

  return (
    <PageFrame
      title="ETF 信号"
      eyebrow="ETF 信号 · 主题合成 K 线 × 小样本超额 × 历史基线"
      subtitle="池（point-in-time 当日 >1 亿）内股票型 ETF 按主题合成 K 线跑 151 个 3 根组合；近 3 月双门槛 × 2013 年起历史基线，分四层：可执行信号 / 候选观察 / 回避候选 / 观察。执行载体是同主题 20 日均额最大者。"
      meta={headerMeta}
      actions={snap ? <RefreshButton /> : undefined}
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
          ]}
        />
      )}
    >
      {q.isLoading && <div className="px-4 py-10 text-[11px] text-muted">计算快照中…（首次约 2 秒）</div>}
      {q.isError && (
        <Callout tone="danger" title="ETF 信号不可用">
          {(q.error as Error)?.message ?? '未知错误'}
        </Callout>
      )}
      {snap && stats && (
        <div className="space-y-4 px-4 py-4">
          <StatStrip
            divider
            items={[
              { label: '可执行信号', value: stats.counts.executable, sub: '近3月双门槛 × 历史确认', tone: stats.counts.executable ? 'accent' : 'neutral' },
              { label: '候选观察', value: stats.counts.candidate, sub: '历史证据不足/缺失 · 前向跟踪', tone: stats.counts.candidate ? 'warn' : 'neutral' },
              { label: '回避候选', value: stats.counts.avoid, sub: '历史显著负 / 近期强负', tone: stats.counts.avoid ? 'danger' : 'neutral' },
              { label: '观察', value: stats.counts.watch, sub: '后半段未确认' },
              { label: '池', value: `${stats.universe} / ${stats.themes}`, sub: `只 / 主题 · 上证 #${snap.lifecycle.cycle ?? '—'} ${stateCn(snap.lifecycle.state)}` },
            ]}
            cols={5}
          />

          {tab === 'tiers' && (
            <>
              <Callout tone="neutral" title="分层规则（后端 etf_signal_snapshot.classify 统一计算，页面不重算）">
                <span>可执行信号 = 近 3 月双门槛（n∈[3,30]、事件日≥2、mean&gt;0、前后半段均有事件且后半段&gt;0）且历史基线确认（全样本 t≥2.0/中位&gt;0/n≥200/日≥50/轮次正≥60%，或当前态 t≥2.0/状态日≥60）；</span>
                <span>候选观察 = 双门槛但历史证据不足/缺失——未被充分证明的小样本按 alpha 来源保留跟踪，不构成买点；</span>
                <span>回避候选 = 近 3 月为负且历史显著负（t≤−2）或近期强负；观察 = 后半段未确认。基线 2013 起、截止窗口前一日；1208 受测格多重检验，t≥2.0 为启发式加严。</span>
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
                <SearchField value={query} onChange={setQuery} placeholder="搜主题 / ETF / 形态…" width="w-52" />
                <span className="text-[10px] text-muted">{filtered.length} 行</span>
              </div>
              {TIER_ORDER.map(tier => {
                const rowsTier = grouped[tier]
                const meta = TIER_META[tier]
                return (
                  <Panel key={tier} className="mt-2">
                    <SectionHeading
                      no={String(TIER_ORDER.indexOf(tier) + 1).padStart(2, '0')}
                      title={meta.label}
                      lead={meta.hint}
                      right={<Badge tone={meta.tone} variant="dot">{rowsTier.length}</Badge>}
                    />
                    <SignalTable rows={rowsTier} selected={selected} onSelect={setSelected} />
                  </Panel>
                )
              })}
              {selectedRow && <DetailPanel row={selectedRow} snapshot={snap} />}
            </>
          )}

          {tab === 'universe' && (
            <Panel>
              <SectionHeading
                no="01"
                title="全部成交额 > 1 亿股票型 ETF"
                lead="★ = 该主题执行载体（20 日均额最大者，缺失日按 0 计）；「不在复权表」的新 ETF 用原始 OHLC 判形态。"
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
                      <th className="px-2 py-1.5 text-right font-medium">20日均额(亿)</th>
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
                            x.insufficient_history && '历史不足21日',
                            !x.in_adj && '不在复权表',
                            x.bars < 20 && `仅${x.bars}根`,
                          ].filter(Boolean).join('；')}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Panel>
          )}

          {tab === 'rules' && (
            <div className="space-y-3">
              <Panel className="p-3">
                <div className="text-[11px] font-medium text-foreground">口径</div>
                <ul className="mt-1 space-y-1 text-[11px] text-secondary">
                  {Object.entries(snap.rules).map(([k, v]) => (
                    <li key={k}><span className="text-muted">{k}</span>：{String(v)}</li>
                  ))}
                </ul>
              </Panel>
              <Panel className="p-3">
                <div className="text-[11px] font-medium text-foreground">门槛常量（后端下发，页面不另设）</div>
                <ul className="mt-1 space-y-1 font-mono text-[10px] tabular-nums text-secondary">
                  {Object.entries(snap.gates).map(([k, v]) => (
                    <li key={k}><span className="text-muted">{k}</span> = {Array.isArray(v) ? v.join(', ') : String(v)}</li>
                  ))}
                </ul>
              </Panel>
              <Panel className="p-3">
                <div className="text-[11px] font-medium text-foreground">数据与维护</div>
                <ul className="mt-1 space-y-1 text-[11px] text-secondary">
                  <li>历史基线：2013-01 起，截止窗口前一日（当前 {snap.baseline.cutoff ?? '—'}）；完整轮次 {(snap.baseline.complete_cycles ?? []).join('/')}；受测格 {snap.baseline.tested_cells}。</li>
                  <li>重建基线：<code className="font-mono text-[10px]">backend/.venv/Scripts/python.exe analysis/_etf_k3_baseline.py</code></li>
                  <li>重建快照：页面右上「重建快照」（POST /api/etf-signals/refresh）或 <code className="font-mono text-[10px]">python -m app.services.etf_signal_snapshot</code></li>
                  <li>数据质量：复权表覆盖 {snap.data_quality.adj_covered} 只 · 池内不在复权表 {snap.data_quality.non_adj_in_pool} 只 · {'历史<21日 ' + snap.data_quality.insufficient_history_in_pool + ' 只'}</li>
                  <li>快照耗时 {fmtNum(snap.meta.elapsed_s, 2)}s{snap.meta.built_at ? ` · 构建于 ${snap.meta.built_at}` : ''}</li>
                </ul>
              </Panel>
            </div>
          )}
        </div>
      )}
    </PageFrame>
  )
}
