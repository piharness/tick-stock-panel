/**
 * 生命周期 — 牛熊轮回的位置、寿命与之后。
 *
 * 这一页只回答三个问题，其余全部删掉：
 *   1) 现在走到生命周期的第几个月、从哪来、到哪去（位置）
 *   2) 历史上同样位置之后怎么走（不是预测，是分布）
 *   3) 哪些东西在变、哪些东西不变（哲学）
 *
 * 口径全部来自后端 app/services/market_lifecycle.py：ZigZag(25%) 切轮回，
 * 「全面牛」= 上行 >=50% 且 >=4 个月。前端不做任何判定，只负责把
 * 「位置 / 分布 / 不变量」三件事排开。
 */
import { useEffect, useMemo, useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import * as echarts from 'echarts'
import { Compass, Loader2, RefreshCw, Waves } from 'lucide-react'
import {
  api, type LifecycleCycleRow, type LifecycleCurve, type LifecyclePayload,
} from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { useChartTheme } from '@/lib/theme'
import { PageFrame, Panel, SectionHeading, StatStrip, Badge, Callout, Label, Prose, Button } from '@/components/ui'
import { cn } from '@/lib/cn'

const pct = (v: number | null | undefined, d = 1) =>
  v == null || Number.isNaN(v) ? '—' : `${(v * 100).toFixed(d)}%`
const signed = (v: number | null | undefined, d = 1) =>
  v == null || Number.isNaN(v) ? '—' : `${v >= 0 ? '+' : ''}${(v * 100).toFixed(d)}%`
const tone = (v: number | null | undefined) =>
  v == null ? 'text-muted' : v > 0 ? 'text-bull' : v < 0 ? 'text-bear' : 'text-foreground'

function hsl(el: HTMLElement, name: string, fallback = '#888') {
  const v = getComputedStyle(el).getPropertyValue(name).trim()
  return v ? `hsl(${v})` : fallback
}

const SERIES_VARS = ['--cat-1', '--cat-2', '--cat-3', '--cat-4', '--cat-5', '--cat-6']

function LifecycleChart({ curves, height = 320 }: { curves: LifecycleCurve[]; height?: number }) {
  const ref = useRef<HTMLDivElement>(null)
  const inst = useRef<echarts.ECharts | null>(null)
  const ct = useChartTheme()

  useEffect(() => {
    if (!ref.current) return
    const c = echarts.init(ref.current)
    inst.current = c
    const ro = new ResizeObserver(() => c.resize())
    ro.observe(ref.current)
    return () => { ro.disconnect(); c.dispose(); inst.current = null }
  }, [])

  useEffect(() => {
    const el = ref.current
    if (!el || !inst.current) return
    const colors = SERIES_VARS.map(v => hsl(el, v))
    const fg = hsl(el, '--fg-primary', '#18181B')
    const ordered = [...curves.filter(c => !c.current), ...curves.filter(c => c.current)]
    inst.current.setOption({
      animation: false,
      grid: { left: 44, right: 20, top: 16, bottom: 30 },
      tooltip: {
        trigger: 'axis',
        backgroundColor: ct.tooltipBg,
        borderColor: ct.tooltipBorder,
        textStyle: { color: ct.tooltipText, fontSize: 11 },
        axisPointer: { type: 'line', lineStyle: { color: ct.crosshair } },
      },
      xAxis: {
        type: 'value', min: 0, max: 64,
        axisLabel: { color: ct.text, fontSize: 10 },
        axisLine: { lineStyle: { color: ct.border } },
        splitLine: { show: false },
        name: '距周期低点（月）', nameLocation: 'middle', nameGap: 24,
        nameTextStyle: { color: ct.text, fontSize: 10 },
      },
      yAxis: {
        type: 'log', min: 0.8, max: 7,
        axisLabel: { color: ct.text, fontSize: 10, formatter: (v: number) => `${v}×` },
        splitLine: { lineStyle: { color: ct.grid } },
        axisLine: { show: false },
      },
      series: ordered.map((c, i) => ({
        type: 'line' as const,
        name: c.current ? `${c.label}（当前）` : c.label,
        data: c.t.map((t, j) => [t, c.m[j]]),
        showSymbol: false,
        smooth: false,
        lineStyle: { width: c.current ? 2.6 : 1.4, color: c.current ? fg : colors[i % colors.length] },
        itemStyle: { color: c.current ? fg : colors[i % colors.length] },
        emphasis: { focus: 'series' as const },
      })),
    }, true)
  }, [curves, ct])

  return <div ref={ref} style={{ height }} className="w-full" />
}

function CycleTable({ rows, asOf }: { rows: LifecycleCycleRow[]; asOf: string }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[980px] border-collapse text-[11px]">
        <thead>
          <tr className="text-[10px] tracking-[0.06em] text-muted">
            {['#', '低点', '高点', '下一低点', '上行(月)', '上行', '下行', '下行(月)', '速度%/月', '放量', '缩量', '类型'].map(h => (
              <th key={h} className={cn('whitespace-nowrap px-2 py-2 font-medium', h === '#' ? 'text-left' : 'text-right')}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map(r => (
            <tr key={r.no} className={cn('border-t border-border/60', !r.complete && 'bg-elevated/40')}>
              <td className="px-2 py-1.5 font-mono text-muted">{String(r.no).padStart(2, '0')}</td>
              <td className="px-2 py-1.5 font-mono tabular-nums">{r.low}<span className="ml-1 text-muted">{r.low_px.toFixed(0)}</span></td>
              <td className="px-2 py-1.5 indent-2 font-mono tabular-nums">{r.high}</td>
              <td className="px-2 py-1.5 indent-4 font-mono tabular-nums text-muted">{r.next_low}</td>
              <td className="px-2 py-1.5 text-right font-mono tabular-nums">{r.up_months.toFixed(0)}</td>
              <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', tone(r.up_ret))}>{signed(r.up_ret, 0)}</td>
              <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', tone(r.dn_ret))}>{signed(r.dn_ret, 0)}</td>
              <td className="px-2 py-1.5 text-right font-mono tabular-nums">{r.dn_months == null ? '—' : r.dn_months.toFixed(0)}</td>
              <td className="px-2 py-1.5 text-right font-mono tabular-nums text-muted">
                {r.up_speed.toFixed(1)} / {r.dn_speed == null ? '—' : r.dn_speed.toFixed(1)}
              </td>
              <td className="px-2 py-1.5 text-right font-mono tabular-nums">{r.vol_expand == null ? '—' : `${r.vol_expand.toFixed(2)}×`}</td>
              <td className="px-2 py-1.5 text-right font-mono tabular-nums">{r.vol_contract == null ? '—' : `${r.vol_contract.toFixed(2)}×`}</td>
              <td className="px-2 py-1.5 text-right">
                {r.regime === 'quick' ? <Badge tone="warn" variant="soft">快牛</Badge>
                  : r.regime === 'slow' ? <Badge tone="neutral" variant="soft">慢牛</Badge>
                    : <Badge tone="neutral" variant="soft">反弹</Badge>}
              </td>
            </tr>
          ))}
          <tr className="border-t border-border/60">
            <td className="px-2 py-1.5 font-mono text-muted" colSpan={12}>
              <span className="text-[10px]">数据至 {asOf}；类型按上行速度 ≥6%/月 判快牛，否则慢牛；上行 &lt;50% 记反弹，不参与寿命统计</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  )
}

export function Lifecycle() {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: QK.lifecycle, queryFn: () => api.lifecycle(), staleTime: 5 * 60 * 1000 })
  const d = q.data as LifecyclePayload | undefined

  const cur = d?.current
  const peer = d?.peer
  const afterTop = d?.after_top ?? []

  const afterRows = useMemo(() => {
    const hist = afterTop.filter(r => !r.current)
    const avg = (k: 't1' | 't3' | 't6' | 't12') => {
      const xs = hist.map(r => r[k]).filter((v): v is number => v != null)
      return xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null
    }
    return { avg1: avg('t1'), avg3: avg('t3'), avg6: avg('t6'), avg12: avg('t12'), hist, neg6: hist.filter(r => (r.t6 ?? 0) < 0).length }
  }, [afterTop])

  if (q.isLoading || !d) {
    return (
      <PageFrame title="生命周期" eyebrow="生命周期 · 牛熊轮回 · 位置决定含义" width="full">
        <div className="grid place-items-center py-20 text-muted">
          <Loader2 className="mb-2 h-5 w-5 animate-spin" />
          <div className="text-[11px]">读取轮回…</div>
        </div>
      </PageFrame>
    )
  }

  if (q.isError) {
    return (
      <PageFrame title="生命周期" eyebrow="生命周期 · 牛熊轮回 · 位置决定含义" width="full">
        <Callout tone="danger" title="读取失败">
          {String((q.error as Error)?.message ?? q.error)}
        </Callout>
      </PageFrame>
    )
  }

  if (!d.available) {
    return (
      <PageFrame title="生命周期" eyebrow="生命周期 · 牛熊轮回 · 位置决定含义" width="full">
        <Callout tone="warn" title="长历史数据缺失">
          {d.reason ?? '缺少指数长历史日线。'}
          <div className="mt-1 font-mono text-[10px] text-muted">
            需要 data/index_history/{d.symbol}.parquet（新浪日线，1996 起）
          </div>
        </Callout>
      </PageFrame>
    )
  }

  const ph = d.phase
  const progressPct = cur?.progress != null ? `${(cur.progress * 100).toFixed(0)}%` : '—'
  const contracts = d.cycles.filter(c => c.full_bull && c.vol_contract != null).map(c => c.vol_contract as number).sort((a, b) => a - b)
  const medianContract = contracts.length ? contracts[Math.floor(contracts.length / 2)] : null

  return (
    <PageFrame
      width="full"
      title="生命周期"
      eyebrow="生命周期 · 牛熊轮回 · 位置决定含义"
      subtitle="同一根 K 线，在周期第 3 个月和第 34 个月是两个信号。这里只回答：现在走到哪一段，历史上同段之后怎么走。"
      meta={(
        <>
          <span className="font-mono tabular-nums">数据 {d.as_of}</span>
          <span aria-hidden className="text-border">·</span>
          <span className="font-mono tabular-nums">{d.name}</span>
          <span aria-hidden className="text-border">·</span>
          <span className="font-mono tabular-nums">{d.cycles.length} 轮已确认</span>
          <span aria-hidden className="text-border">·</span>
          <span className="font-mono tabular-nums">阈值 {Math.round(d.threshold * 100)}%</span>
        </>
      )}
      actions={(
        <Button icon={RefreshCw} variant="outline" onClick={() => { void qc.invalidateQueries({ queryKey: QK.lifecycle }) }}>
          <span className={cn(q.isFetching && 'animate-pulse')}>刷新</span>
        </Button>
      )}
    >
      {cur && (
        <Panel className="mb-3">
          <StatStrip
            cols={5}
            divider
            items={[
              {
                label: `当前 · 第 ${cur.cycle_no} 轮`,
                value: `${cur.month_in_cycle.toFixed(0)} 个月`,
                sub: cur.phase === 'decline'
                  ? `距顶 ${cur.since_top_months?.toFixed(1)} 月 · 距底 ${cur.month_in_cycle.toFixed(0)} 月`
                  : `自 ${cur.low} 起`,
              },
              {
                label: '距本轮低点', value: signed(cur.gain_from_low),
                tone: cur.gain_from_low >= 0 ? 'bull' : 'bear',
                sub: `${cur.low} 起 · 最高 ${signed(cur.max_gain)}`,
              },
              {
                label: '距本轮高点', value: cur.drawdown == null ? '—' : signed(cur.drawdown),
                tone: cur.drawdown == null ? 'muted' : cur.drawdown < 0 ? 'bear' : 'bull',
                sub: cur.high ? `${cur.high} ${cur.high_px?.toFixed(0)}` : '尚无高点',
              },
              {
                label: '历史中位寿命', value: cur.median_cycle_months == null ? '—' : `${cur.median_cycle_months.toFixed(0)} 个月`,
                sub: `全面牛 ${ph.n} 轮的总时长中位`,
              },
              {
                label: '寿命进度', value: progressPct,
                tone: (cur.progress ?? 0) >= 1 ? 'warn' : 'neutral',
                sub: cur.cycle_months_range
                  ? `历史区间 ${cur.cycle_months_range[0]}–${cur.cycle_months_range[1]} 个月`
                  : '相对历史中位',
              },
            ]}
          />
          <Callout tone={cur.phase === 'decline' ? 'warn' : 'accent'} className="mt-3" title={cur.phase_label}>
            {cur.phase === 'decline'
              ? `已从 ${cur.high} 的 ${cur.high_px?.toFixed(0)} 回落 ${pct(cur.drawdown)}，用 ${cur.since_top_months?.toFixed(1)} 个月。按历史慢熊剧本（−27%~−31%、11~29 个月），幅度过半、时间三分之一。`
              : `刚从 ${cur.low} 的 ${cur.low_px.toFixed(0)} 起涨 ${pct(cur.gain_from_low)}，仅 ${cur.month_in_cycle.toFixed(1)} 个月。底部确认不等于底部安全，历史见底后 3 个月仍有回踩。`}
          </Callout>
        </Panel>
      )}

      <Panel title="生命周期图谱" icon={Waves} hint="横轴距低点月数 · 纵轴价格倍数（对数）· 每条到各自熊底为止" className="mb-3">
        <div className="mb-2 flex flex-wrap gap-3 text-[10px] text-muted">
          {[...d.curves.filter(c => !c.current), ...d.curves.filter(c => c.current)].map((c, i) => (
            <span key={c.label} className="inline-flex items-center gap-1.5">
              <span className="inline-block h-[2px] w-4" style={{ background: c.current ? 'hsl(var(--fg-primary))' : `hsl(var(${SERIES_VARS[i % SERIES_VARS.length]}))` }} />
              {c.label}{c.current ? '（当前）' : ''}
            </span>
          ))}
        </div>
        <LifecycleChart curves={d.curves} />
      </Panel>

      <Panel title="轮次台账" hint="L→H→L 为一轮；「反弹」不参与寿命统计" flush className="mb-3">
        <CycleTable rows={d.cycles} asOf={d.as_of} />
      </Panel>

      <div className="mb-3 grid gap-3 lg:grid-cols-2">
        <Panel title="顶部之后" hint="从顶部收盘算 · 当前最右" flush>
          <table className="w-full border-collapse text-[11px]">
            <thead>
              <tr className="text-[10px] tracking-[0.06em] text-muted">
                {['顶部', 'T+1月', 'T+3月', 'T+6月', 'T+12月', '到下一底', '底部月数'].map(h => (
                  <th key={h} className={cn('px-2 py-2 font-medium', h === '顶部' ? 'text-left' : 'text-right')}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {afterTop.map(r => (
                <tr key={r.top} className={cn('border-t border-border/60', r.current && 'bg-elevated/50')}>
                  <td className="px-2 py-1.5 font-mono tabular-nums">{r.top}</td>
                  {(['t1', 't3', 't6', 't12'] as const).map(k => (
                    <td key={k} className={cn('px-2 py-1.5 text-right font-mono tabular-nums', tone(r[k]))}>{signed(r[k])}</td>
                  ))}
                  <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', tone(r.to_bottom))}>{signed(r.to_bottom, 0)}</td>
                  <td className="px-2 py-1.5 text-right font-mono tabular-nums text-muted">{r.bottom_months == null ? '—' : r.bottom_months.toFixed(0)}</td>
                </tr>
              ))}
              <tr className="border-t border-border/60 bg-elevated/30">
                <td className="px-2 py-1.5 text-[10px] text-muted">历史均值（不含当前）</td>
                <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', tone(afterRows.avg1))}>{signed(afterRows.avg1)}</td>
                <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', tone(afterRows.avg3))}>{signed(afterRows.avg3)}</td>
                <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', tone(afterRows.avg6))}>{signed(afterRows.avg6)}</td>
                <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', tone(afterRows.avg12))}>{signed(afterRows.avg12)}</td>
                <td colSpan={2} className="px-2 py-1.5 text-right text-[10px] text-muted">
                  T+6M {afterRows.neg6}/{afterRows.hist.length} 次为负
                </td>
              </tr>
            </tbody>
          </table>
        </Panel>

        <Panel title="可比历史" hint="按上行月数 0.5 / 上行幅度 0.3 / 当前回撤 0.2 排序">
          <ul className="divide-y divide-border/60">
            {d.analogs.map((a, i) => (
              <li key={a.top} className="flex items-baseline justify-between gap-3 py-2 first:pt-0 last:pb-0">
                <div className="min-w-0">
                  <div className="flex items-baseline gap-2">
                    <span className="font-mono text-[11px] tabular-nums">{String(i + 1).padStart(2, '0')}</span>
                    <span className="text-[11px]">顶部 {a.top}</span>
                  </div>
                  <div className="mt-0.5 text-[10px] text-muted">
                    上行 {a.up_months.toFixed(0)} 月 / {signed(a.up_ret, 0)} · 之后 {a.dn_months.toFixed(0)} 月
                  </div>
                </div>
                <div className={cn('shrink-0 font-mono text-[13px] font-medium tabular-nums', tone(a.dn_ret))}>
                  {signed(a.dn_ret, 0)}
                </div>
              </li>
            ))}
          </ul>
          <Callout className="mt-2" tone="neutral">
            最像的是 {d.analogs[0]?.top}：上行 {d.analogs[0]?.up_months.toFixed(0)} 个月、{signed(d.analogs[0]?.up_ret, 0)}，
            之后 {d.analogs[0]?.dn_months.toFixed(0)} 个月 {signed(d.analogs[0]?.dn_ret, 0)}。
            这不是预测，是把同位置的样本摆出来——n 只有 {d.analogs.length}。
          </Callout>
        </Panel>
      </div>

      {d.position && (
        <Panel
          title="当前位置之后"
          hint={`历史切片：回撤 ${pct(d.position.window.drawdown[0], 0)} ~ ${pct(d.position.window.drawdown[1], 0)}、距顶 ${d.position.window.since_top_months[0].toFixed(0)}~${d.position.window.since_top_months[1].toFixed(0)} 个月`}
          className="mb-3"
        >
          <StatStrip
            cols={3}
            divider
            items={[
              {
                label: '历史切片', value: `${d.position.n} 段`,
                sub: `原始命中 ${d.position.raw_hits} 个交易日，按 60 日去重`,
              },
              {
                label: '之后 20 日（中位）', value: signed(d.position.fwd20.median),
                tone: d.position.fwd20.median < 0 ? 'bear' : 'bull',
                sub: `上涨占比 ${pct(d.position.fwd20.win, 0)}`,
              },
              {
                label: '之后 60 日（中位）', value: signed(d.position.fwd60.median),
                tone: d.position.fwd60.median < 0 ? 'bear' : 'bull',
                sub: `上涨占比 ${pct(d.position.fwd60.win, 0)}`,
              },
            ]}
          />
          <Callout className="mt-2" tone="warn">
            只有 {d.position.n} 段，且集中在 {d.position.samples[0]?.slice(0, 4)}–{d.position.samples[d.position.samples.length - 1]?.slice(0, 4)}；
            2015 年那种 7 个月跌 49% 的急熊根本不经过这个窗口（跌太快），所以它描述的是「慢熊中继」，
            不是「所有顶部之后」。这是一张切片，不是概率承诺。
          </Callout>
        </Panel>
      )}

      <Panel title="阶段分布与广度" icon={Compass} hint="n 是完整全面牛轮数，不是交易日" className="mb-3">
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
          <div>
            <Label>上行段</Label>
            <div className="mt-1 font-mono text-[18px] font-medium tabular-nums">{ph.up.months_median ?? '—'} 月</div>
            <div className="mt-0.5 text-[10px] text-muted">区间 {ph.up.months_min ?? '—'}–{ph.up.months_max ?? '—'} 月 · 中位涨幅 {signed(ph.up.ret_median, 0)}</div>
          </div>
          <div>
            <Label>出清段</Label>
            <div className="mt-1 font-mono text-[18px] font-medium tabular-nums text-bear">{ph.down.months_median ?? '—'} 月</div>
            <div className="mt-0.5 text-[10px] text-muted">区间 {ph.down.months_min ?? '—'}–{ph.down.months_max ?? '—'} 月 · 中位 {signed(ph.down.ret_median, 0)}</div>
          </div>
          <div>
            <Label>量能 · 缩量比</Label>
            <div className={cn('mt-1 font-mono text-[18px] font-medium tabular-nums',
              (cur?.vol_vs_up ?? 0) > 1 ? 'text-warning' : 'text-foreground')}>
              {cur?.vol_vs_up == null ? '—' : `${cur.vol_vs_up.toFixed(2)}×`}
            </div>
            <div className="mt-0.5 text-[10px] text-muted">
              下行段均量 / 上行段均量 · 历史中位 {medianContract == null ? '—' : `${medianContract.toFixed(2)}×`}
            </div>
            <div className="mt-0.5 text-[10px] text-muted">
              {cur?.vol_vs_base == null ? '近 20 日量能：—' : `近 20 日量能是起涨前的 ${cur.vol_vs_base.toFixed(2)}×`}
            </div>
          </div>
          <div>
            <Label>阈值稳健</Label>
            <div className="mt-1 space-y-0.5 font-mono text-[11px] tabular-nums">
              {Object.entries(d.thresholds).map(([k, v]) => (
                <div key={k} className="flex justify-between gap-2">
                  <span className="text-muted">{k}%</span>
                  <span>{v.cycles} 轮 / 牛 {v.bulls} 轮 / 中位 {v.bull_months_median ?? '—'} 月</span>
                </div>
              ))}
            </div>
          </div>
          <div>
            <Label>广度 · {peer?.name ?? '对照指数'}</Label>
            {peer?.current ? (
              <>
                <div className="mt-1 flex items-baseline gap-2">
                  <span className="font-mono text-[18px] font-medium tabular-nums">{peer.current.phase_label}</span>
                  <Badge tone={peer.current.phase === 'rally' ? 'ok' : 'warn'} variant="soft">{peer.current.phase === 'rally' ? '新周期' : '回落中'}</Badge>
                </div>
                <div className="mt-0.5 text-[10px] text-muted">
                  {peer.current.phase === 'rally'
                    ? `自 ${peer.current.low} ${peer.current.low_px.toFixed(0)} 起 ${signed(peer.current.gain_from_low)} / ${peer.current.month_in_cycle.toFixed(1)} 月`
                    : `距顶 ${signed(peer.current.drawdown)} / ${peer.current.since_top_months?.toFixed(1)} 月`}
                </div>
              </>
            ) : <div className="mt-1 text-[11px] text-muted">无数据</div>}
            {peer?.last_cycle && (
              <div className="mt-1 text-[10px] text-muted">
                上一轮：{peer.last_cycle.up_months.toFixed(0)} 月 {signed(peer.last_cycle.up_ret, 0)} → {peer.last_cycle.dn_months?.toFixed(0)} 月 {signed(peer.last_cycle.dn_ret, 0)}
              </div>
            )}
          </div>
        </div>
      </Panel>

      <SectionHeading title="不褪色的几条" right="四条不变量，每条挂一个数字；不挂数字的格言这里不写" />
      <div className="grid gap-4 lg:grid-cols-2">
        <Prose>
          <h3>位置决定含义</h3>
          <p>
            同一根阴线，在周期第 3 个月是洗盘，第 34 个月是转势。形态本身不携带信息，
            <strong>它所在的位置携带信息</strong>。上面「当前位置之后」那 12 段切片就是这个说法的判据——
            同类位置之后，20 个交易日里只有 {d.position ? pct(d.position.fwd20.win, 0) : '—'} 上涨。
          </p>
          <h3>寿命是分布，不是常数</h3>
          <p>
            七轮全面牛的上行段从 {ph.up.months_min} 到 {ph.up.months_max} 个月（中位 {ph.up.months_median}）。
            其中 {ph.up.long_count} 轮在 23~33 个月，{ph.up.short_count} 轮短于 12 个月。
            说「牛市寿命稳定」只对了一半——稳定的是那 {ph.up.long_count} 轮，不是全部。
          </p>
        </Prose>
        <Prose>
          <h3>涨速与跌速同向，但只是弱相关</h3>
          <p>
            七轮的「上行速度 vs 下行速度」Spearman 是 −0.61、Pearson 只有 −0.27：方向对，解释力弱，
            而且有明确反例——+11.5%/ 月的 2009 反弹之后只跌 −2.9%/ 月，+4.5%/ 月的 2001 之后却跌 −5.4%/ 月。
            <strong>能说的是「快牛通常跌得急」，不能说「斜率已经写好」。</strong>
          </p>
          <h3>分化是常态，但轮次不可比</h3>
          <p>
            {d.name} 回撤 {pct(cur?.drawdown)} 时，{peer?.name} 已从 −{Math.abs((peer?.last_cycle?.dn_ret ?? 0) * 100).toFixed(0)}% 的位置反弹
            {peer?.current?.phase === 'rally' ? ` ${pct(peer.current.gain_from_low)}` : ''}。
            但两者的周期起点差几个月（上证 {cur?.low}、{peer?.name} {peer?.current?.low ?? '—'}），
            「第 {cur?.cycle_no} 轮」和「第 {peer?.current?.cycle_no} 轮」不是同一件事——轮次只能在同一个指数内部比较。
          </p>
        </Prose>
      </div>
      <div className="mt-4 flex items-center gap-2 text-[10px] text-muted">
        <span>口径：收盘价 ZigZag({Math.round(d.threshold * 100)}%)（不是盘中高低点，所以「顶/底」与最高/最低价有别）· 全面牛 = 上行 ≥50% 且 ≥4 个月 · 所有均值为 {ph.n} 个数，不做统计推断 · 时间按 21 个交易日 ≈ 1 月折算 · 本页只看价格与时间：成交量跨 30 年口径不可比，量能维度不在这里（见市场环境 / ETF 决策台）</span>
      </div>
    </PageFrame>
  )
}
