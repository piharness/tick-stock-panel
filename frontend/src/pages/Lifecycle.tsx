/**
 * 生命周期 — 牛熊轮回的位置、寿命与之后。
 *
 * 这一页只回答三个问题：
 *   1) 现在走到生命周期的第几个月、从哪来、到哪去（位置）
 *   2) 历史上同样位置之后怎么走（不是预测，是分布）
 *   3) 哪些东西在变、哪些东西不变（结构）
 *
 * 口径全部来自后端 app/services/market_lifecycle.py 的对象图：
 *   Pivot → Leg → Cycle → Stage / Lifespan / Outlook / Position
 * 前端不做任何跨行聚合（均值、中位、负例数都在域内算完），只负责把同一批
 * 轮次用 `cycle_no` 并排摆开：台账行、曲线、顶部之后、可比历史、阶段成员
 * 指向的是同一个 Cycle。
 */
import { Fragment, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import * as echarts from 'echarts'
import { Compass, Loader2, RefreshCw, Waves } from 'lucide-react'
import {
  api, type LifecycleAfterTop, type LifecycleAnalog, type LifecycleBreadth,
  type LifecycleCurrent, type LifecycleCycleRow, type LifecyclePayload,
  type LifecycleRail, type LifecycleScenario, type LifecycleScenarios,
  type LifecycleSignal, type LifecycleSignals, type LifecycleStockSegment,
  type LifecycleState, type LifecycleStateStats,
} from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { useChartTheme } from '@/lib/theme'
import { PageFrame, Panel, SectionHeading, StatStrip, Badge, Callout, Label, Prose, Button, Segmented, SubHeading, Tabs } from '@/components/ui'
import { cn } from '@/lib/cn'
import { STATE_TONE, STATE_CN } from '@/lib/etfLifecycleState'
import { EtfCarriersView, EtfTakeProfitEvidence, GridDipView, GridRulesView, TakeProfitCallout } from './lifecycle/etfViews'
import { ChipEvidence, ChipReadout } from './lifecycle/chipViews'
import { ThreeClocks } from './lifecycle/clockViews'

const pct = (v: number | null | undefined, d = 1) =>
  v == null || Number.isNaN(v) ? '—' : `${(v * 100).toFixed(d)}%`
const signed = (v: number | null | undefined, d = 1) =>
  v == null || Number.isNaN(v) ? '—' : `${v >= 0 ? '+' : ''}${(v * 100).toFixed(d)}%`
const pp = (v: number | null | undefined) =>
  v == null || Number.isNaN(v) ? '—' : `${(v * 100).toFixed(1)}pp`
const tone = (v: number | null | undefined) =>
  v == null ? 'text-muted' : v > 0 ? 'text-bull' : v < 0 ? 'text-bear' : 'text-foreground'

function hsl(el: HTMLElement, name: string, fallback = '#888') {
  const v = getComputedStyle(el).getPropertyValue(name).trim()
  return v ? `hsl(${v})` : fallback
}

const SERIES_VARS = ['--cat-1', '--cat-2', '--cat-3', '--cat-4', '--cat-5', '--cat-6']

/** 全页唯一外键的视觉形式：轮次号。点它就把图谱和台账切到同一轮。 */
function CycleNo({ no, active, onSelect }: { no: number | null; active?: boolean; onSelect?: (n: number) => void }) {
  if (no == null) return <span className="text-muted">—</span>
  const text = `#${no}`
  if (!onSelect) return <span className="font-mono tabular-nums text-muted">{text}</span>
  return (
    <button
      type="button"
      onClick={e => { e.stopPropagation(); onSelect(no) }}
      aria-pressed={active}
      className={cn(
        'rounded-chip px-1 font-mono text-[10px] tabular-nums transition-colors',
        active ? 'bg-accent/15 text-accent' : 'text-muted hover:bg-elevated hover:text-foreground',
      )}
    >
      {text}
    </button>
  )
}

function LifecycleRailChart({
  rails, scenarios, currentLowPx, height = 340, selected, onSelect,
}: {
  rails: LifecycleRail[]
  scenarios: LifecycleScenarios | null
  currentLowPx: number | null
  height?: number
  selected: number | null
  onSelect: (no: number) => void
}) {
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
    const ordered = [...rails.filter(r => !r.current), ...rails.filter(r => r.current)]
    const active = (r: LifecycleRail) => selected == null || r.cycle_no === selected
    const allY = ordered.flatMap(r => [...r.up_y, ...r.dn_y])
    const yMin = allY.length ? Math.max(0.5, Math.floor(Math.min(...allY) * 20 - 1) / 20) : 0.8
    const yMax = allY.length ? Math.max(1.2, Math.ceil(Math.max(...allY) * 1.06 * 10) / 10) : 2

    const markLineData: Array<Record<string, unknown>> = [
      // 顶的竖线只有线、不写字——x 轴刻度上已经有「顶」，再标一次会叠字；
      // 不显式关掉 label，ECharts 会画一个默认的「1」浮在线上。
      { xAxis: 1, lineStyle: { color: ct.border, type: 'dashed', width: 1 }, label: { show: false } },
    ]
    if (scenarios?.next_down && currentLowPx) {
      markLineData.push({
        yAxis: scenarios.next_down.kill_px / currentLowPx,
        lineStyle: { color: hsl(el, '--danger', '#DC2626'), type: 'dashed', width: 1, opacity: 0.7 },
        label: {
          show: true, position: 'insideEndBottom',
          formatter: `证伪 ${scenarios.next_down.kill_px.toFixed(0)}`,
          color: hsl(el, '--danger', '#DC2626'), fontSize: 10,
        },
      })
    }

    inst.current.setOption({
      animation: false,
      grid: { left: 48, right: 24, top: 20, bottom: 34 },
      tooltip: {
        trigger: 'item',
        backgroundColor: ct.tooltipBg,
        borderColor: ct.tooltipBorder,
        textStyle: { color: ct.tooltipText, fontSize: 11 },
        formatter: (params: unknown) => {
          const p = params as { seriesName: string; value: [number, number]; marker?: string }
          return `${p.marker ?? ''}${p.seriesName}<br/>　距低 ${(p.value[1] * 100 - 100).toFixed(0)}%`
        },
      },
      xAxis: {
        type: 'value', min: 0, max: 2,
        axisLabel: {
          color: ct.text, fontSize: 10,
          formatter: (v: number) => (v === 0 ? '起' : v === 1 ? '顶' : v === 2 ? '尽' : ''),
        },
        axisLine: { lineStyle: { color: ct.border } },
        splitLine: { show: false },
        name: '上行段 → 出清段（段内进度，不是月份）', nameLocation: 'middle', nameGap: 26,
        nameTextStyle: { color: ct.text, fontSize: 10 },
      },
      yAxis: {
        type: 'log', min: yMin, max: yMax,
        axisLabel: { color: ct.text, fontSize: 10, formatter: (v: number) => `${v}×` },
        splitLine: { lineStyle: { color: ct.grid } },
        axisLine: { show: false },
        name: '距周期低点（倍）', nameLocation: 'end', nameGap: 8,
        nameTextStyle: { color: ct.text, fontSize: 10 },
      },
      series: [
        ...ordered.map((r, i) => ({
          type: 'line' as const,
          name: `#${r.cycle_no} ${r.label} · ${r.regime === 'quick' ? '快牛' : r.regime === 'slow' ? '慢牛' : '反弹'} · 上${r.up_months}月 下${r.current ? '未完' : r.dn_months != null ? `${r.dn_months}月` : '—'}${r.current ? '（当前）' : ''}`,
          data: [
            ...r.up_x.map((x, j) => [x, r.up_y[j]] as [number, number]),
            ...r.dn_x.map((x, j) => [x, r.dn_y[j]] as [number, number]),
          ],
          showSymbol: false,
          smooth: false,
          markLine: r.current ? { symbol: 'none', data: markLineData } : undefined,
          // 选中某一轮时，被淡化的轮次 hover 也不弹 tooltip——否则轴型 tooltip
          // 会把它再列出来，看起来像「隐藏没生效」。
          tooltip: { show: active(r) },
          lineStyle: {
            width: (r.current || r.cycle_no === selected) ? 2.6 : 1.4,
            color: r.current ? fg : colors[i % colors.length],
            opacity: active(r) ? 1 : 0.1,
          },
          itemStyle: { color: r.current ? fg : colors[i % colors.length], opacity: active(r) ? 1 : 0.1 },
          emphasis: { focus: 'series' as const },
        })),
        {
          type: 'scatter' as const,
          name: '现在',
          silent: true,
          data: ordered.filter(r => r.current).map(r => [r.dn_x[r.dn_x.length - 1], r.dn_y[r.dn_y.length - 1]]),
          symbolSize: 9,
          itemStyle: { color: fg, borderColor: ct.tooltipBg, borderWidth: 1.5 },
          label: { show: true, position: 'right', formatter: '现在', color: ct.text, fontSize: 10 },
        },
      ],
    }, true)
    inst.current.off('click')
    inst.current.on('click', (params: unknown) => {
      const idx = (params as { seriesIndex?: number }).seriesIndex
      const r = idx == null ? null : ordered[idx]
      if (r) onSelect(r.cycle_no)
    })
  }, [rails, scenarios, currentLowPx, ct, selected, onSelect])

  return <div ref={ref} style={{ height }} className="w-full" />
}

function CycleTable({
  rows, asOf, selected, onSelect,
}: { rows: LifecycleCycleRow[]; asOf: string; selected: number | null; onSelect: (n: number) => void }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[1080px] border-collapse text-[11px]">
        <thead>
          <tr className="text-[10px] tracking-[0.06em] text-muted">
            {['#', '低点', '高点', '下一低点', '上行(月)', '上行', '下行', '下行(月)', '速度%/月', '段内回撤', '放量', '缩量', '类型'].map(h => (
              <th key={h} className={cn('whitespace-nowrap px-2 py-2 font-medium', ['#', '低点', '高点', '下一低点'].includes(h) ? 'text-left' : 'text-right')}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map(r => (
            <tr
              key={r.no}
              onClick={() => onSelect(r.no)}
              aria-selected={selected === r.no}
              className={cn(
                'cursor-pointer border-t border-border/60 transition-colors hover:bg-elevated/50',
                !r.complete && 'bg-elevated/40',
                selected === r.no && 'bg-accent/[0.07]',
              )}
            >
              <td className={cn('px-2 py-1.5 font-mono', selected === r.no ? 'font-medium text-accent' : 'text-muted')}>
                {String(r.no).padStart(2, '0')}
              </td>
              <td className="px-2 py-1.5 font-mono tabular-nums">{r.low}<span className="ml-2 text-muted">{r.low_px.toFixed(0)}</span></td>
              <td className="px-2 py-1.5 indent-2 font-mono tabular-nums">{r.high}</td>
              <td className="px-2 py-1.5 indent-4 font-mono tabular-nums text-muted">{r.next_low}</td>
              <td className="px-2 py-1.5 text-right font-mono tabular-nums">{r.up_months.toFixed(0)}</td>
              <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', tone(r.up_ret))}>{signed(r.up_ret, 0)}</td>
              <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', tone(r.dn_ret))}>{signed(r.dn_ret, 0)}</td>
              <td className="px-2 py-1.5 text-right font-mono tabular-nums">{r.dn_months == null ? '—' : r.dn_months.toFixed(0)}</td>
              <td className="px-2 py-1.5 text-right font-mono tabular-nums text-muted">
                {r.up_speed.toFixed(1)} / {r.dn_speed == null ? '—' : r.dn_speed.toFixed(1)}
              </td>
              <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', tone(r.up_max_dd))}>{signed(r.up_max_dd, 0)}</td>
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
            <td className="px-2 py-1.5 font-mono text-muted" colSpan={13}>
              <span className="text-[10px]">
                数据至 {asOf}；类型按上行速度 ≥6%/月 判快牛，否则慢牛；上行 &lt;50% 记反弹，不参与寿命统计。
                点任意行把图谱切到同一轮（轮次号 {rows.length} 条是全页外键）
              </span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  )
}

function AfterTopTable({
  rows, stats, selected, onSelect,
}: {
  rows: LifecycleAfterTop[]
  stats: LifecyclePayload['after_top_stats']
  selected: number | null
  onSelect: (n: number) => void
}) {
  return (
    <table className="w-full border-collapse text-[11px]">
      <thead>
        <tr className="text-[10px] tracking-[0.06em] text-muted">
          {['轮次', '顶部', 'T+1月', 'T+3月', 'T+6月', 'T+12月', '到下一底', '底部月数'].map(h => (
            <th key={h} className={cn('px-2 py-2 font-medium', h === '轮次' || h === '顶部' ? 'text-left' : 'text-right')}>{h}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map(r => (
          <tr
            key={r.top}
            onClick={() => onSelect(r.cycle_no)}
            className={cn(
              'cursor-pointer border-t border-border/60 transition-colors hover:bg-elevated/50',
              r.current && 'bg-elevated/50',
              selected === r.cycle_no && 'bg-accent/[0.07]',
            )}
          >
            <td className="px-2 py-1.5"><CycleNo no={r.cycle_no} active={selected === r.cycle_no} onSelect={onSelect} /></td>
            <td className="px-2 py-1.5 font-mono tabular-nums">
              {r.top}{r.current && <Badge className="ml-1.5" tone="accent" variant="soft">当前</Badge>}
            </td>
            {(['t1', 't3', 't6', 't12'] as const).map(k => (
              <td key={k} className={cn('px-2 py-1.5 text-right font-mono tabular-nums', tone(r[k]))}>{signed(r[k])}</td>
            ))}
            <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', tone(r.to_bottom))}>{signed(r.to_bottom, 0)}</td>
            <td className="px-2 py-1.5 text-right font-mono tabular-nums text-muted">{r.bottom_months == null ? '—' : r.bottom_months.toFixed(0)}</td>
          </tr>
        ))}
        <tr className="border-t border-border/60 bg-elevated/30">
          <td className="px-2 py-1.5 text-[10px] text-muted" colSpan={2}>历史均值（不含当前）· n={stats.n}</td>
          {(['t1', 't3', 't6', 't12'] as const).map(k => (
            <td key={k} className={cn('px-2 py-1.5 text-right font-mono tabular-nums', tone(stats.avg[k]))}>{signed(stats.avg[k])}</td>
          ))}
          <td colSpan={2} className="px-2 py-1.5 text-right text-[10px] text-muted">
            T+6M {stats.neg6}/{stats.n6} 次为负
          </td>
        </tr>
      </tbody>
    </table>
  )
}

function BreadthPanel({ b, indexName, indexDd }: { b: LifecycleBreadth; indexName: string; indexDd: number | null }) {
  const gap = indexDd != null ? b.median_dd - indexDd : null
  return (
    <Panel
      title="同一时刻的个股宽度"
      hint={`${b.as_of} · 每只股票自己的 ${b.window_days} 日高点 · 剔除窗口内不足 ${b.min_rows} 行的新股`}
      className="mb-3"
    >
      <StatStrip
        cols={4}
        divider
        items={[
          { label: '中位股距一年高点', value: signed(b.median_dd), tone: 'bear', sub: `n=${b.n} 只` },
          { label: '已跌超 25%', value: pct(b.share_below_25, 0), tone: 'bear', sub: '按各自高点评，不是指数' },
          { label: '仍在 −10% 内', value: pct(b.share_above_10, 0), tone: 'muted', sub: `${pct(b.share_mid, 0)} 在 −10%~−25%` },
          { label: '与本页指数的差', value: gap == null ? '—' : pp(gap), tone: 'warn', sub: `${indexName} ${signed(indexDd)}` },
        ]}
      />
      <div className="mt-2 text-[10px] leading-5 text-muted">
        指数是市值加权，少数大票能把它拉成另一个样子——本页指数 {signed(indexDd)}，中位股 {signed(b.median_dd)}。
        分板块中位：{Object.entries(b.boards).map(([k, v]) => `${k} ${signed(v.median_dd)}`).join(' · ')}。
        这是每天算一次的截面统计（不连乘），所以没有「等权指数 21 年 42 倍」的偏置。
      </div>
    </Panel>
  )
}

function StateStatsPanel({
  stats, labels, current,
}: {
  stats: LifecycleStateStats
  labels: Record<LifecycleState, string>
  current: LifecycleCurrent
}) {
  const order: LifecycleState[] = ['uptrend', 'top_forming', 'downtrend', 'bottom_forming', 'range']
  const rows = order.filter(st => (stats.dwell[st]?.n ?? 0) > 0)
  const cur = stats.current
  // 段形状只在形成态有；上行/下行段后端不给，这里也不补一个空壳。
  const seg = stats.segment
  return (
    <Panel
      title="这个状态在历史上多久、之后怎么走"
      hint="同一次因果重放 · 停留单位=交易日 · 末段右删失，不计入中位"
      className="mb-3"
    >
      <div className="overflow-x-auto">
        <table className="w-full text-[11px]">
          <thead>
            <tr className="border-b border-border/60 text-[10px] text-muted">
              <th className="py-1.5 pr-3 text-left font-normal">状态</th>
              <th className="py-1.5 pr-3 text-right font-normal">段数</th>
              <th className="py-1.5 pr-3 text-right font-normal">停留中位</th>
              <th className="py-1.5 pr-3 text-right font-normal">p90</th>
              <th className="py-1.5 pr-3 text-right font-normal">之后 20 日</th>
              <th className="py-1.5 text-right font-normal">之后 60 日</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(st => {
              const dw = stats.dwell[st]
              const on = current.state === st
              const f20 = stats.fwd[st]?.h20?.median ?? null
              const f60 = stats.fwd[st]?.h60?.median ?? null
              return (
                <tr key={st} className={cn('border-b border-border/40', on && 'bg-accent/5')}>
                  <td className="py-1.5 pr-3">
                    <span className={on ? 'text-foreground' : 'text-muted'}>{labels[st]}</span>
                    {on && <span className="ml-1.5 text-[10px] text-accent">当前</span>}
                  </td>
                  <td className="py-1.5 pr-3 text-right font-mono tabular-nums text-muted">{dw.n}</td>
                  <td className="py-1.5 pr-3 text-right font-mono tabular-nums">{dw.median_days ?? '—'}</td>
                  <td className="py-1.5 pr-3 text-right font-mono tabular-nums text-muted">{dw.p90_days ?? '—'}</td>
                  <td className={cn('py-1.5 pr-3 text-right font-mono tabular-nums', tone(f20))}>{signed(f20)}</td>
                  <td className={cn('py-1.5 text-right font-mono tabular-nums', tone(f60))}>{signed(f60)}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>

      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-muted">
        <span>转移（按段，不按天）：</span>
        {stats.transitions.map(t => (
          <span key={`${t.from}-${t.to}`} className="inline-flex items-baseline gap-1">
            <span>{labels[t.from]}→{labels[t.to]}</span>
            <span className="font-mono tabular-nums text-foreground">{t.n}</span>
          </span>
        ))}
      </div>

      <div className="mt-1.5 text-[10px] leading-5 text-muted">
        当前「{current.state_label}」已 {cur.age_days} 个交易日
        {cur.median_days != null && `（历史中位 ${cur.median_days} 天、p90 ${cur.p90_days ?? '—'} 天）`}
        {cur.age_pct != null && `，长于 ${pct(cur.age_pct, 0)} 的同类事件`}
        。基线（全样本）：20 日 {signed(stats.baseline.h20.median)}、60 日 {signed(stats.baseline.h60.median)}。
        前瞻是描述，不是可交易证据——重叠样本的有效 n 远小于天数。
      </div>

      {seg && (
        <div className="mt-3 border-t border-border/60 pt-3">
          <SubHeading right={<span>形状，不是判据</span>}>
            当前这一段 · {labels[seg.state]} · 自 {seg.start} 起 {seg.days} 个交易日
          </SubHeading>
          <StatStrip
            className="mt-2"
            cols={4}
            divider
            items={[
              {
                label: '段内最大反弹',
                value: signed(seg.hi),
                tone: seg.hi >= 0 ? 'bull' : 'bear',
                sub: `${seg.hi_at} ${seg.hi_px.toFixed(0)}`,
              },
              {
                label: '段内最深回撤',
                value: signed(seg.lo),
                tone: 'bear',
                sub: `${seg.lo_at} ${seg.lo_px.toFixed(0)}`,
              },
              {
                label: '现价距段首',
                value: signed(seg.now),
                tone: seg.now < 0 ? 'bear' : 'bull',
                sub: `段首 ${seg.base_px.toFixed(0)} · ${seg.now < 0 ? '起点已跌穿' : '起点仍守住'}`,
              },
              {
                label: '同态同期回上行',
                value: seg.test && seg.test.n > 0 ? `${seg.test.up} / ${seg.test.n}` : '—',
                tone: 'muted',
                sub: seg.test && seg.test.n > 0
                  ? `转下行 ${seg.test.down} 段 · 当时反弹中位 ${signed(seg.test.median_ext)}`
                  : '没有走到同样天数的已完成段',
              },
            ]}
          />
          {seg.test && seg.test.n > 0 && (
            <div className="mt-2 text-[10px] leading-5 text-muted">
              同态里也走到第 {seg.test.at_days} 天的 {seg.test.n} 段，最终 {seg.test.up} 段回上行、
              {seg.test.down} 段转下行。
              <span className="text-warning">
                {' '}反弹弱不等于还要跌、反弹强也不等于见底——形状只说明「现在有多弱」，不说明「接下来去哪」。
              </span>
            </div>
          )}
        </div>
      )}
    </Panel>
  )
}

function AnalogList({
  rows, selected, onSelect,
}: { rows: LifecycleAnalog[]; selected: number | null; onSelect: (n: number) => void }) {
  if (!rows.length) return <div className="text-[11px] text-muted">当前不在可比的出清段。</div>
  return (
    <>
      <ul className="divide-y divide-border/60">
        {rows.map((a, i) => (
          <li
            key={a.top}
            onClick={() => onSelect(a.cycle_no)}
            className={cn(
              'cursor-pointer py-2 transition-colors first:pt-0 last:pb-0 hover:bg-elevated/40',
              selected === a.cycle_no && 'bg-accent/[0.07]',
            )}
          >
            <div className="flex items-baseline justify-between gap-3">
              <div className="min-w-0">
                <div className="flex items-baseline gap-2">
                  <span className="font-mono text-[11px] tabular-nums text-muted">{String(i + 1).padStart(2, '0')}</span>
                  <CycleNo no={a.cycle_no} active={selected === a.cycle_no} onSelect={onSelect} />
                  <span className="text-[11px]">顶部 {a.top}</span>
                </div>
                <div className="mt-0.5 text-[10px] text-muted">
                  上行 {a.up_months.toFixed(0)} 月 / {signed(a.up_ret, 0)} · 之后 {a.dn_months.toFixed(0)} 月
                </div>
                <div className="mt-0.5 font-mono text-[10px] tabular-nums text-muted">
                  差 {a.score.toFixed(2)} = 月 {a.score_parts.months.toFixed(2)} + 幅 {a.score_parts.ret.toFixed(2)} + 回撤 {a.score_parts.drawdown.toFixed(2)}
                </div>
              </div>
              <div className={cn('shrink-0 font-mono text-[13px] font-medium tabular-nums', tone(a.dn_ret))}>
                {signed(a.dn_ret, 0)}
              </div>
            </div>
          </li>
        ))}
      </ul>
      <Callout className="mt-2" tone="neutral">
        最像的是 #{rows[0].cycle_no}（{rows[0].top}）：上行 {rows[0].up_months.toFixed(0)} 个月、{signed(rows[0].up_ret, 0)}，
        之后 {rows[0].dn_months.toFixed(0)} 个月 {signed(rows[0].dn_ret, 0)}。
        这不是预测，是把同位置的样本摆出来——n 只有 {rows.length}。
        这是价格 / 时间匹配，不是制度 / 政策 regime 匹配：样本多来自「无类平准基金、无央行再贷款」的旧 regime；
        同位置在不同制度下分布可能不同。
      </Callout>
    </>
  )
}

function ScenarioCard({
  s, topPx, total, selected, onSelect,
}: {
  s: LifecycleScenario
  topPx: number
  total: number
  selected: number | null
  onSelect: (n: number) => void
}) {
  const live = s.status === 'live'
  const dead = s.status === 'dead'
  // 停点区间：本档最浅与最深的历史出清价。证伪价就是最深那个。
  const stopPx = topPx * (1 - s.ceiling)
  const shallowPx = topPx * (1 - s.lo)
  const range = Math.abs(shallowPx - stopPx) < 1
    ? `${stopPx.toFixed(0)}`
    : `${stopPx.toFixed(0)}–${shallowPx.toFixed(0)}`
  return (
    <div className={cn('rounded-card border p-3', live ? 'border-accent/50 bg-accent/[0.04]' : 'border-border/60', dead && 'opacity-55')}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[13px] font-medium">{s.label}</span>
            <Badge tone={live ? 'accent' : 'neutral'} variant="soft">
              {live ? '在场' : dead ? '已淘汰' : '待验证'}
            </Badge>
          </div>
          <div className="mt-0.5 text-[10px] text-muted">
            {s.n}/{total} 轮的历史停点 · 中位 {s.median_months ?? '—'} 月
            {s.months_min != null && s.months_max != null && s.months_max - s.months_min > 0.1
              ? `（${s.months_min}–${s.months_max}）` : ''}
          </div>
        </div>
        <div className="shrink-0 text-right">
          <div className="font-mono text-[18px] font-medium tabular-nums">{s.share == null ? '—' : pct(s.share, 0)}</div>
          <div className="text-[10px] text-muted">在场占比</div>
        </div>
      </div>

      <div className="mt-2 grid grid-cols-2 gap-2">
        <div>
          <Label>历史停点</Label>
          <div className="mt-0.5 font-mono text-[13px] tabular-nums">{range}</div>
        </div>
        <div>
          <Label>中位时间窗</Label>
          <div className={cn('mt-0.5 font-mono text-[13px] tabular-nums', s.deadline_passed && 'text-warning')}>
            {s.deadline ? s.deadline.slice(0, 7) : '—'}
            {s.deadline_passed && <span className="ml-1 text-[10px]">已过</span>}
          </div>
        </div>
      </div>

      <div className="mt-2 border-t border-border/60 pt-1.5 text-[10px] leading-4">
        <span className="text-muted">证伪：收盘 &lt; </span>
        <span className="font-mono tabular-nums text-foreground">{s.kill_px.toFixed(0)}</span>
        <span className="ml-1 font-mono tabular-nums text-bear">{signed(s.distance)}</span>
        <span className="ml-1 text-muted">→ 本档结束，样本流向下一档</span>
      </div>
      <div className="mt-1.5 flex flex-wrap gap-1">
        {s.members.map(n => <CycleNo key={n} no={n} active={selected === n} onSelect={onSelect} />)}
      </div>
    </div>
  )
}

const STOCK_STATES: LifecycleState[] = ['uptrend', 'top_forming', 'downtrend', 'bottom_forming', 'range']
const stateBg = (s: string) => `bg-cat${STATE_TONE[s] ?? 6}`
/** 谱的分段沿用五态的 cat 色；同一状态内用透明度分深浅——深 = 接近触发。 */
const LADDER_BG: Record<string, string> = {
  uptrend: 'bg-cat1',
  bf_ready: 'bg-cat2',
  bf_early: 'bg-cat2/55',
  dt_ready: 'bg-cat3',
  dt_far: 'bg-cat3/55',
  top_forming: 'bg-cat4',
  range: 'bg-cat6',
}
const VERDICT_TONE: Record<string, 'accent' | 'warn' | 'danger'> = {
  成立: 'accent', 失败: 'danger', 待验证: 'warn',
}

/** 事件流：转入底部形成（柱）vs 转入下行（柱）。两个方向同框，假启动一眼可见。 */
function EventFlowChart({ series, height = 150 }: { series: NonNullable<LifecyclePayload['stock_state']>['event_series']; height?: number }) {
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
    if (!el || !inst.current || !series) return
    const bf = hsl(el, '--cat-2')
    const dn = hsl(el, '--cat-3')
    inst.current.setOption({
      animation: false,
      backgroundColor: 'transparent',
      grid: { left: 36, right: 10, top: 18, bottom: 22 },
      tooltip: { trigger: 'axis' },
      legend: { show: false },
      xAxis: {
        type: 'category', data: series.map(x => x.date),
        axisLabel: { color: ct.text, fontSize: 10 }, axisTick: { show: false },
        axisLine: { lineStyle: { color: ct.border } },
      },
      yAxis: { type: 'value', axisLabel: { color: ct.text, fontSize: 10 }, splitLine: { lineStyle: { color: ct.border } } },
      series: [
        { name: '转入底部形成', type: 'bar', data: series.map(x => x.to_bottom_forming), color: bf, barGap: 0 },
        { name: '转入下行', type: 'bar', data: series.map(x => x.to_downtrend), color: dn },
      ],
    })
  }, [series, ct])

  return <div ref={ref} style={{ height }} />
}

/** 个股五态堆叠面积图 —— 证据页用。判定页只放一条横条，别把首屏变成图表页。 */
function StockStateChart({ series, height = 240 }: { series: NonNullable<LifecyclePayload['stock_state']>['series']; height?: number }) {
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
    const colors = STOCK_STATES.map(s => hsl(el, `--cat-${STATE_TONE[s] ?? 6}`))
    inst.current.setOption({
      animation: false,
      backgroundColor: 'transparent',
      grid: { left: 40, right: 10, top: 6, bottom: 22 },
      tooltip: { trigger: 'axis', valueFormatter: (v: number) => `${v?.toFixed(1)}%` },
      legend: { show: false },
      xAxis: {
        type: 'category', data: series.map(x => x.date),
        axisLabel: { color: ct.text, fontSize: 10 }, axisTick: { show: false },
        axisLine: { lineStyle: { color: ct.border } },
      },
      yAxis: {
        type: 'value', max: 100,
        axisLabel: { formatter: '{value}%', color: ct.text, fontSize: 10 },
        splitLine: { lineStyle: { color: ct.border } },
      },
      series: STOCK_STATES.map(s => ({
        name: STATE_CN[s], type: 'line', stack: 'state',
        areaStyle: { opacity: 0.9 }, lineStyle: { width: 0 }, symbol: 'none',
        emphasis: { focus: 'series' },
        data: series.map(x => (x[s] ?? 0) * 100),
        color: colors[STOCK_STATES.indexOf(s)],
      })),
    })
  }, [series, ct])

  return <div ref={ref} style={{ height }} />
}

const SIG_TONE: Record<LifecycleSignal['state'], 'danger' | 'warn' | 'neutral'> = {
  hit: 'danger',
  near: 'warn',
  watch: 'neutral',
  unknown: 'neutral',
}
const SIG_TEXT: Record<LifecycleSignal['state'], string> = {
  hit: '已触发',
  near: '接近',
  watch: '未触发',
  unknown: '缺数据',
}

/** 信号值的量纲按 id 走：点位、倍数、万亿、百分比各一条，不硬套一个格式。 */
function sigValue(s: LifecycleSignal): string {
  if (s.value == null) return '—'
  if (s.id === 'tmt') return s.value.toFixed(2)
  if (s.id === 'amount') return `${s.value.toFixed(2)} 万亿`
  if (s.id === 'etf') return `${s.value >= 0 ? '+' : ''}${(s.value * 100).toFixed(0)}%`
  return s.value.toFixed(0)
}

function sigTarget(s: LifecycleSignal): string {
  if (s.target == null) return '—'
  if (s.id === 'tmt') return s.target.toFixed(2)
  if (s.id === 'amount') return `${s.target.toFixed(2)} 万亿`
  if (s.id === 'etf') return '< 0'
  return s.target.toFixed(0)
}

function sigGap(s: LifecycleSignal): string {
  if (s.id === 'etf') return s.value != null && s.value > 0 ? `还需 −${(s.value * 100).toFixed(0)}pp` : '—'
  if (s.gap == null) return '—'
  return `${s.gap > 0 ? '+' : ''}${(s.gap * 100).toFixed(1)}%`
}

/**
 * 判定面 —— 这一页的结论、假设、路径与跟踪条件。
 *
 * 顺序＝提问顺序：现在什么状态 → 有哪几条出路、各占多少 → 最可能怎么走 → 什么条件下改判断。
 * 历史分布、台账、跑道、精度全部挪到「证据」：它们是**支撑**，不是结论；
 * 首屏铺满表格，读者要先自己算一遍才知道该看什么。
 */
const VIEW_BY_HASH: Record<string, 'verdict' | 'carriers' | 'evidence' | 'execution'> = {
  verdict: 'verdict',
  carriers: 'carriers', bottom: 'carriers', all: 'carriers',
  evidence: 'evidence', proof: 'evidence',
  execution: 'execution', grid: 'execution', rules: 'execution',
}
/** 融合后的旧链接兼容：/etf-lifecycle 的 5 个旧 hash 全部映射到新 tab（重定向保留原 hash）。 */
function viewFromHash(): 'verdict' | 'carriers' | 'evidence' | 'execution' {
  const h = window.location.hash.replace(/^#/, '')
  return VIEW_BY_HASH[h] ?? 'verdict'
}

function VerdictPanel({ d, sig, tpSlot, etfCount }: {
  d: LifecyclePayload; sig?: LifecycleSignals; tpSlot?: React.ReactNode; etfCount?: number
}) {
  const cur = d.current
  const seg = d.state_stats?.segment
  const scen = d.scenarios
  const pos = d.position
  const br = d.breadth
  const isTop = cur.state === 'top_forming'
  const isBottom = cur.state === 'bottom_forming'

  const reclaim = seg?.base_px != null ? seg.base_px * 1.08 : null
  const staleLeft = cur.stale_after_days != null && cur.age_days != null
    ? Math.max(0, cur.stale_after_days - cur.age_days)
    : null

  // 三条出路不是新造的：就是状态机的三个出口（回退线 / 确认线 / 过期），
  // 顺序按「历史上哪条更常走」排。概率是人工加权，不是模型输出——所以标日期。
  const exits = isTop
    ? [
        {
          k: 'B', name: '空间换时间', p: '50–55%', lead: true,
          cond: `跌破 ${cur.toward_px?.toFixed(0) ?? '—'} 转下行`,
          why: [
            seg?.test ? `同态同期 ${seg.test.n} 段里 ${seg.test.down} 段转下行` : null,
            pos ? `同类位置 20 日胜率 ${pct(pos.fwd20.win, 0)}、60 日 ${pct(pos.fwd60.win, 0)}` : null,
            scen?.rows?.[0] ? `${pct(scen.rows[0].share, 0)} 的情景止于 ${scen.rows[0].kill_px.toFixed(0)}` : null,
          ].filter(Boolean) as string[],
        },
        {
          k: 'A', name: '时间换空间', p: '30–35%', lead: false,
          cond: staleLeft != null ? `磨到 ${cur.stale_after_days?.toFixed(0)} 天（还有 ${staleLeft} 天）` : '磨到结构过期',
          why: [
            br ? `个股中位已 ${signed(br.median_dd)}、${pct(br.share_below_25, 0)} 跌超 25%` : null,
            sig?.items.find(x => x.id === 'amount')?.value != null
              ? `全市场 20 日均量 ${sigValue(sig.items.find(x => x.id === 'amount')!)}，离地量线 ${sigGap(sig.items.find(x => x.id === 'amount')!)}`
              : null,
            d.peer?.current ? `对照 ${d.peer.name} 已「${d.peer.current.state_label}」` : null,
          ].filter(Boolean) as string[],
        },
        {
          k: 'C', name: '反抽成立', p: '10–15%', lead: false,
          cond: reclaim != null ? `站上 ${reclaim.toFixed(0)}（段首 +8%）` : `收复 ${cur.back_px?.toFixed(0) ?? '—'}`,
          why: [
            seg?.test ? `同态同期只有 ${seg.test.up}/${seg.test.n} 回上行` : null,
            `这一段的最高反弹 ${signed(seg?.hi ?? null)}（${seg?.hi_at ?? '—'}）`,
          ].filter(Boolean) as string[],
        },
      ]
    : [
        {
          k: '①', name: isBottom ? '底被确认' : '回到上行', p: '', lead: false,
          cond: `${isBottom ? '站上' : '收复'} ${cur.toward_px?.toFixed(0) ?? cur.back_px?.toFixed(0) ?? '—'}`,
          why: [`距现价 ${pct(Math.abs(cur.toward_distance ?? 0))}`],
        },
        {
          k: '②', name: isBottom ? '跌破前低' : '转入下行', p: '', lead: false,
          cond: `跌破 ${cur.back_px?.toFixed(0) ?? '—'}`,
          why: [`状态机退回上一态，前瞻样本整套换掉`],
        },
        {
          k: '③', name: '结构过期', p: '', lead: false,
          cond: staleLeft != null ? `再磨 ${staleLeft} 天到 p90` : '超过同态 p90',
          why: [`过期后标签改「区间」，没有方向就没有第几个月`],
        },
      ]

  const steps = [
    {
      n: '①', when: '现在 – 1 个月',
      what: `在 ${cur.run_low?.toFixed(0) ?? '—'}–${seg?.base_px?.toFixed(0) ?? '—'} 之间反复；收盘破 ${cur.run_low?.toFixed(0) ?? '—'} 才加速`,
    },
    {
      n: '②', when: '1 – 3 个月',
      what: `下探 ${cur.toward_px?.toFixed(0) ?? '—'} 附近（确认线）。指数补跌 8–12%，个股因中位已跌 29% 只再跌 10–15%`,
    },
    {
      n: '③', when: '之后',
      what: '缩量横盘 3–6 个月；TMT 相对换手降到 1.3 以下、成交额 1.2 万亿以下，才算筹码换了手',
    },
  ]

  return (
    <Panel className="mb-3">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h2 className="text-[22px] font-medium leading-none text-foreground">{cur.state_label}</h2>
        <span className="font-mono text-[13px] tabular-nums text-muted">
          第 {cur.age_days ?? '—'} 个交易日 · 距顶 {cur.since_top_months?.toFixed(1) ?? '—'} 个月 · 回撤 {signed(cur.drawdown)}
        </span>
        {cur.stale && <Badge tone="warn" variant="soft">结构过期</Badge>}
      </div>
      <p className="mt-2 max-w-[76ch] text-[13px] leading-6 text-foreground">
        {isTop
          ? `从 ${cur.run_high?.toFixed(0)}（${cur.ref_date}）回落 ${pct(cur.drawdown)}，离确认线 ${cur.toward_px?.toFixed(0)} 还有 ${pct(Math.abs(cur.toward_distance ?? 0))}——顶未确认。这一段最高只反弹 ${signed(seg?.hi ?? null)}（${seg?.hi_at ?? '—'}），起点 ${seg?.base_px?.toFixed(0) ?? '—'} 已跌穿 ${pct(seg?.now ?? null)}。`
          : isBottom
            ? `从 ${cur.run_low?.toFixed(0)}（${cur.ref_date}）反弹 ${pct(cur.bounce)}，离确认线 ${cur.toward_px?.toFixed(0)} 还有 ${pct(Math.abs(cur.toward_distance ?? 0))}——底未确认，跌破 ${cur.back_px?.toFixed(0)} 即退回下行。`
            : cur.state === 'downtrend'
              ? `顶已确认：${cur.run_high?.toFixed(0)} 之后跌了 ${pct(cur.drawdown)}，低点 ${cur.run_low?.toFixed(0)}；反弹过 ${cur.toward_px?.toFixed(0)} 才进底部形成。`
              : `自 ${cur.low} 起 ${cur.month_in_cycle.toFixed(1)} 个月，距起点 ${pct(cur.gain_from_low)}；回撤 ${pct(cur.drawdown)} 未到形成带。`}
      </p>
      <ThreeClocks d={d} />
      {/* 执行含义（D6）：这个状态在止盈上意味着什么——结论的一部分，不是操作页 */}
      {tpSlot}
      <div className="mt-4">
        <SubHeading right={isTop ? <span>人工加权 · 2026-12-13 · 非模型输出</span> : <span>状态机的三个出口</span>}>
          {isTop ? '三条出路' : '三个出口'}
        </SubHeading>
        <div className="mt-2 grid gap-2 sm:grid-cols-3">
          {exits.map(x => (
            <div
              key={x.k}
              className={cn(
                'rounded-card border p-3',
                x.lead ? 'border-accent/60 bg-accent/[0.04]' : 'border-border/70',
              )}
            >
              <div className="flex items-baseline justify-between gap-2">
                <span className="text-[11px] font-medium text-muted">{x.k}</span>
                {x.p && <span className="font-mono text-[14px] font-semibold tabular-nums text-foreground">{x.p}</span>}
              </div>
              <div className="mt-1 text-[13px] font-medium text-foreground">{x.name}</div>
              <div className="mt-1 font-mono text-[11px] tabular-nums text-muted">{x.cond}</div>
              <ul className="mt-2 space-y-0.5">
                {x.why.map((w, i) => (
                  <li key={i} className="text-[10px] leading-4 text-muted">· {w}</li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      </div>

      {d.stock_state && d.stock_state.n > 0 && (
        <div className="mt-4">
          <SubHeading right={<span>{d.stock_state.n.toLocaleString()} 只 · 各自跑五态机再聚合 · 截至 {d.stock_state.as_of}</span>}>
            个股状态分布
          </SubHeading>
          <div className="mt-2 flex h-5 w-full overflow-hidden rounded-btn" role="img"
               aria-label="全市场个股五态占比条">
            {STOCK_STATES.map(s => {
              const v = d.stock_state!.shares[s] ?? 0
              return v > 0.004 ? <div key={s} className={stateBg(s)} style={{ width: `${v * 100}%` }} /> : null
            })}
          </div>
          <div className="mt-1.5 grid grid-cols-2 gap-x-4 gap-y-0.5 text-[10px] text-muted sm:grid-cols-5">
            {STOCK_STATES.map(s => (
              <span key={s} className="inline-flex items-center gap-1">
                <span aria-hidden className={cn('h-2 w-2 shrink-0 rounded-[2px]', stateBg(s))} />
                {STATE_CN[s]}
                <span className="font-mono tabular-nums text-foreground">{pct(d.stock_state!.shares[s], 0)}</span>
              </span>
            ))}
          </div>
          <p className="mt-2 max-w-[76ch] text-[11px] leading-5 text-muted">
            {(() => {
              const ser = d.stock_state!.series
              const cur = d.stock_state!.shares
              const peakDn = Math.max(...ser.map(x => x.downtrend ?? 0))
              const peakAt = ser.find(x => x.downtrend === peakDn)?.date
              const monthAgo = ser.length >= 22 ? ser[ser.length - 22].bottom_forming : null
              const curBf = cur.bottom_forming ?? 0
              return `一半以上的股票（${pct(curBf, 0)}）已进入底部形成——各自见底后反弹 ≥${Math.round((d.band_up ?? 0.1) * 100)}% 触发。` +
                (peakAt != null ? `本页窗口内最多 ${pct(peakDn, 0)} 的股票同时在跌（${peakAt}）；` : '') +
                (monthAgo != null ? `一个月前这个数字是 ${pct(monthAgo, 0)}。` : '') +
                `这条分布是校准：指数状态是它权重层的投影，多数个股走到哪一步要另看。` +
                `个股、ETF、指数是三个宇宙——同一个「底部形成」在三者里的分母不同（本页 ≈${d.stock_state!.n.toLocaleString()} 只个股、` +
                (etfCount != null
                  ? `ETF 载体层 ${etfCount} 只在 ETF 生命周期页`
                  : 'ETF 载体层见 ETF 生命周期页') +
                `），占比不可互比。`
            })()}
          </p>
        </div>
      )}
      {d.stock_state?.ladder && d.stock_state.ladder.some(x => (x.n ?? 0) > 0) && (
        <div className="mt-3 border-t border-border/60 pt-3">
          <SubHeading right={<span>距下一次状态转换还差几个百分点 · {d.stock_state.prog_asof ?? d.stock_state.as_of}</span>}>
            出清进度谱
          </SubHeading>
          <div className="mt-2 flex h-5 w-full overflow-hidden rounded-btn" role="img" aria-label="出清进度谱横条">
            {d.stock_state.ladder.map(seg => ((seg.share ?? 0) > 0.004 ? (
              <div key={seg.key} className={LADDER_BG[seg.key] ?? 'bg-cat6'} style={{ width: `${(seg.share ?? 0) * 100}%` }} />
            ) : null))}
          </div>
          <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-0.5 text-[10px] text-muted">
            {d.stock_state.ladder.map(seg => (
              <span key={seg.key} className="inline-flex items-center gap-1">
                <span aria-hidden className={cn('h-2 w-2 shrink-0 rounded-[2px]', LADDER_BG[seg.key] ?? 'bg-cat6')} />
                {seg.label}
                <span className="font-mono tabular-nums text-foreground">{pct(seg.share, 0)}</span>
                <span className="font-mono tabular-nums">{seg.n.toLocaleString()} 只</span>
              </span>
            ))}
          </div>
          {d.stock_state.event && (
            <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] leading-5">
              <span className="font-medium text-foreground">底部确认信号</span>
              <span className="font-mono tabular-nums text-muted">{d.stock_state.event.date}</span>
              <span className="text-muted">单日转入底部形成</span>
              <span className="font-mono tabular-nums text-foreground">{d.stock_state.event.peak} 只</span>
              <span className="text-muted">此后 10 日转入下行最多</span>
              <span className="font-mono tabular-nums text-foreground">{d.stock_state.event.after10_max_dn ?? '—'} 只</span>
              <span className="font-mono tabular-nums text-muted">
                （持续窗口 {d.stock_state.event.window_days ?? '—'}/10）
              </span>
              <Badge tone={VERDICT_TONE[d.stock_state.event.verdict] ?? 'warn'} variant="soft">{d.stock_state.event.verdict}</Badge>
              <span className="text-[10px] text-muted">
                规则 = 放量 ≥200 只且其后 10 日转入下行 &lt;100（成立）/ ≥300（失败）。全历史 15 波验证：
                成立组 20 日后中位 +7.9%（基线 +0.9%）、失败组 3/3 全负；11/05、11/11 两次假启动都被过滤。
                有效期 ~20 个交易日，60 日衰减到基线——不是趋势判据。
              </span>
            </div>
          )}
        </div>
      )}
      {isTop && (
        <div className="mt-4">
          <SubHeading right={<span>推演，不是统计</span>}>最可能的路径</SubHeading>
          <div className="mt-2 grid gap-2 sm:grid-cols-3">
            {steps.map(s => (
              <div key={s.n} className="rounded-card bg-elevated/40 p-3">
                <div className="flex items-baseline gap-1.5">
                  <span className="font-mono text-[11px] text-muted">{s.n}</span>
                  <span className="text-[11px] font-medium text-foreground">{s.when}</span>
                </div>
                <p className="mt-1 text-[11px] leading-5 text-muted">{s.what}</p>
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="mt-4">
        <SubHeading
          right={sig ? <span>已触发 {sig.hit} / {sig.items.length}{sig.unknown > 0 ? ` · 缺 ${sig.unknown}` : ''}</span> : <span>读取中</span>}
        >
          什么条件下改判断
        </SubHeading>
        <div className="mt-2 overflow-x-auto">
        <table className="w-full min-w-[540px] text-[11px]">
          <thead>
            <tr className="border-b border-border/70 text-left text-[10px] tracking-[0.06em] text-muted">
              <th className="py-1.5 pr-2 font-medium">信号</th>
              <th className="py-1.5 pr-2 font-medium">触发线</th>
              <th className="py-1.5 pr-2 text-right font-medium">现在</th>
              <th className="py-1.5 pr-2 text-right font-medium">还差</th>
              <th className="py-1.5 text-right font-medium">状态</th>
            </tr>
          </thead>
          <tbody>
            {(sig?.items ?? []).length === 0 && (
              <tr>
                <td colSpan={5} className="py-4 text-center text-muted">读取信号…</td>
              </tr>
            )}
            {(sig?.items ?? []).map(s => (
              <tr key={s.id} className="border-b border-border/40 align-top">
                <td className="py-2 pr-2">
                  <div className="font-medium text-foreground">{s.label}</div>
                  <div className="mt-0.5 text-[10px] leading-4 text-muted">{s.note}</div>
                </td>
                <td className="py-2 pr-2">
                <div className="font-mono tabular-nums text-muted">{sigTarget(s)}</div>
                <div className="mt-0.5 text-[10px] leading-4 text-muted">{s.rule}</div>
              </td>
                <td className="py-2 pr-2 text-right font-mono tabular-nums text-foreground">{sigValue(s)}</td>
                <td className="py-2 pr-2 text-right font-mono tabular-nums text-muted">{sigGap(s)}</td>
                <td className="py-2 text-right">
                  <Badge tone={SIG_TONE[s.state]} variant="soft">{SIG_TEXT[s.state]}</Badge>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        </div>
        <div className="mt-2 text-label leading-5 text-muted">
          五条全部未触发 = 判断还没到被推翻的时候，不是「判断成立」。触发线是可写进代码的收盘价/比例；
          每条的数据来源见证据页。概率与路径是人工加权，随数据日失效——不是模型输出，也不构成交易建议。
          政策 / 外部条件不在五条里：汇金 / 央行 / 两融 / IPO 转向，或美债 / 汇率 / 地缘冲击，即使五条未触发也要重估。
        </div>
      </div>
    </Panel>
  )
}




/**
 * 个股明细视图 —— 谱的下钻：分段 × 行业 × 个股。
 *
 * 顺序＝提问顺序：先选段（每段是一个操作语境：低吸观察池 / 即将确认 / 风险区），
 * 再看段内行业（中位数 + 批次跨度），点开才是个股。**只摆事实**：「落后批次补涨」
 * 只有 4 个批次样本的弱支持，「早批走坏→落后跟随」没验证过——低吸与避风险的
 * 判断是读者的，页面不输出买卖判定。
 */
function StocksView() {
  const q = useQuery({
    queryKey: [...QK.lifecycle, 'stocks'],
    queryFn: () => api.lifecycleStocks(),
    staleTime: 5 * 60 * 1000,
  })
  // 默认落在「下行·距转入≤3pp」：低吸观察池——落后批次里接近触底的那一段。
  const [seg, setSeg] = useState('dt_ready')
  const [open, setOpen] = useState<string | null>(null)
  // 逐股轨迹懒加载：点个股行才请求（18.3 万条事件文件不整读进前端）。
  const [trailSym, setTrailSym] = useState<string | null>(null)
  const tq = useQuery({
    queryKey: [...QK.lifecycle, 'trail', trailSym],
    queryFn: () => api.lifecycleStockTrail(trailSym!),
    enabled: !!trailSym,
    staleTime: 5 * 60 * 1000,
  })

  if (q.isLoading) {
    return (
      <Panel className="mb-3">
        <div className="grid place-items-center py-16 text-muted">
          <Loader2 className="mb-2 h-5 w-5 animate-spin" />
          <div className="text-[11px]">读取个股明细…</div>
        </div>
      </Panel>
    )
  }
  if (q.isError) {
    return <Callout tone="danger" title="读取失败">{String((q.error as Error)?.message ?? q.error)}</Callout>
  }
  const d = q.data
  if (!d || d.available === false || d.segments.length === 0) {
    return <Callout tone="warn" title="个股明细缺失">{d?.reason ?? '还没有产出（reconciler 18:30 兜底）'}</Callout>
  }

  const cur: LifecycleStockSegment | undefined = d.segments.find(x => x.key === seg) ?? d.segments[0]
  const g2 = (v: number | null) => (v == null ? '—' : `${v.toFixed(2)}pp`)

  return (
    <Panel className="mb-3">
      <SubHeading right={<span>只摆事实 · 低吸/避风险的判断是你的 · 数据 {d.as_of}</span>}>
        出清进度 · 个股下钻
      </SubHeading>
      <div className="mt-2">
        <Segmented
          size="sm"
          value={seg}
          onChange={setSeg}
          items={d.segments.map(x => ({ key: x.key, label: x.label, count: `${x.n}` }))}
        />
      </div>
      {d.hypotheses && (d.hypotheses.h1 || (d.hypotheses.h2_rows ?? []).length > 0) && (
        <div className="mt-3 border-t border-border/60 pt-3">
          <SubHeading right={<span>未证实的潜在 alpha · 样本随每波事件累积 · 证伪条件先写好</span>}>
            活动假设
          </SubHeading>
          <div className="mt-2 space-y-2">
            {d.hypotheses.h1 && (
              <div className="rounded-card bg-elevated/40 p-3 text-[11px] leading-5">
                <div className="font-medium text-foreground">H1 落后批次补涨</div>
                <div className="mt-0.5 text-muted">
                  成立事件（{d.hypotheses.h1.anchor}）后 20 日内转入的批次（{d.hypotheses.h1.late_n} 只），
                  40 日收益跑赢波内先发批（{d.hypotheses.h1.early_n} 只）。
                </div>
                <div className="mt-1 font-mono tabular-nums">
                  先发批自转入 {signed(d.hypotheses.h1.early_chg)} · 落后批 {signed(d.hypotheses.h1.late_chg)} ·
                  落后领先 <span className="text-foreground">{d.hypotheses.h1.edge_late_pp == null ? '—' : `${d.hypotheses.h1.edge_late_pp >= 0 ? '+' : ''}${d.hypotheses.h1.edge_late_pp}pp`}</span>
                  {d.hypotheses.h1.stale && <Badge tone="warn" variant="soft">锚点过期</Badge>}
                </div>
                <div className="mt-1 text-[10px] text-muted">证伪条件：{d.hypotheses.h1_refute_rule}</div>
              </div>
            )}
            {(d.hypotheses.h2_rows ?? []).length > 0 && (
              <div className="rounded-card bg-elevated/40 p-3 text-[11px] leading-5">
                <div className="font-medium text-foreground">H2 早批走坏传导</div>
                <div className="mt-0.5 text-muted">
                  先发批次（波首 ±3 日转入）的 20 日翻回率：全历史 15 波校准——≤15% 全部成立侧
                  （0–10%）、≥57% 全部失败侧（57–91%）、中间带不可用。它比持续性规则多认出
                  924 行情那种「V 型反转但下行态短暂」的底。
                </div>
                {d.hypotheses.h2_rows.map(r => (
                  <div key={r.wave} className="mt-1 font-mono tabular-nums">
                    {r.wave}（{r.verdict}）：早批 {r.early_n} 只 · 20 日翻回率 {(r.revert_rate * 100).toFixed(0)}%
                    <span className={cn(
                      'ml-1',
                      r.kind === 'high_revert' ? 'text-danger' : r.kind === 'low_revert' ? 'text-accent' : 'text-warning',
                    )}>
                      {r.kind === 'high_revert' ? '高翻回（失败侧）' : r.kind === 'low_revert' ? '低翻回（成立侧）' : '中间带（不可用）'}
                    </span>
                  </div>
                ))}
                <div className="mt-1 text-[10px] text-muted">
                  证伪条件：{d.hypotheses.h2_refute_rule}。已知弱点：按 H2 减仓的时点难拿捏——
                  11 月那波按它减仓躲过了 11/13-20 的崩塌，也错过了 11/27 的反弹。
                </div>
              </div>
            )}
          </div>
        </div>
      )}
      {cur && (
        <>
          <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted">
            <span>共 <span className="font-mono tabular-nums text-foreground">{cur.n.toLocaleString()}</span> 只 ·
              {cur.industries.length} 个行业</span>
            {cur.med_gap != null && <span>中位距触发 <span className="font-mono tabular-nums text-foreground">{g2(cur.med_gap)}</span></span>}
            {cur.med_chg_since != null && <span>中位自转入 <span className="font-mono tabular-nums text-foreground">{signed(cur.med_chg_since)}</span></span>}
          </div>
          <div className="mt-2 overflow-x-auto">
            <table className="w-full min-w-[640px] text-[11px]">
              <thead>
                <tr className="border-b border-border/70 text-left text-[10px] tracking-[0.06em] text-muted">
                  <th className="py-1.5 pr-2 font-medium">行业 / 个股</th>
                  <th className="py-1.5 pr-2 text-right font-medium">只数</th>
                  <th className="py-1.5 pr-2 text-right font-medium">距触发</th>
                  <th className="py-1.5 pr-2 text-right font-medium">当日</th>
                  <th className="py-1.5 pr-2 text-right font-medium">自转入</th>
                  <th className="py-1.5 pr-2 text-right font-medium">转入后高/低</th>
                  <th className="py-1.5 text-right font-medium">转入日</th>
                </tr>
              </thead>
              <tbody>
                {cur.industries.map(g => (
                  <Fragment key={g.ind}>
                    <tr
                      onClick={() => setOpen(open === g.ind ? null : g.ind)}
                      aria-expanded={open === g.ind}
                      className="cursor-pointer border-b border-border/40 hover:bg-elevated"
                    >
                      <td className="py-2 pr-2 font-medium text-foreground">
                        <span aria-hidden className="mr-1 inline-block text-muted">{open === g.ind ? '▾' : '▸'}</span>
                        {g.ind}
                      </td>
                      <td className="py-2 pr-2 text-right font-mono tabular-nums text-muted">{g.n}</td>
                      <td className="py-2 pr-2 text-right font-mono tabular-nums text-foreground">{g2(g.med_gap)}</td>
                      <td className="py-2 pr-2 text-right font-mono tabular-nums">{signed(g.med_chg1d)}</td>
                      <td className="py-2 pr-2 text-right font-mono tabular-nums">{signed(g.med_chg_since)}</td>
                      <td className="py-2 pr-2" />
                      <td className="py-2 text-right font-mono tabular-nums text-muted">
                        {g.since_min.slice(5)} ~ {g.since_max.slice(5)}
                      </td>
                    </tr>
                    {open === g.ind && g.stocks.map(r => (
                      <Fragment key={r.symbol}>
                      <tr
                        onClick={() => setTrailSym(trailSym === r.symbol ? null : r.symbol)}
                        className="cursor-pointer border-b border-border/20 bg-elevated/30 hover:bg-elevated"
                      >
                        <td className="py-1.5 pl-4 pr-2">
                          <span className="font-mono tabular-nums text-muted">{r.symbol}</span>
                          <span className="ml-1.5 text-foreground">{r.name || '—'}</span>
                        </td>
                        <td className="py-1.5 pr-2" />
                        <td className="py-1.5 pr-2 text-right font-mono tabular-nums text-foreground">{g2(r.gap_pp)}</td>
                        <td className="py-1.5 pr-2 text-right font-mono tabular-nums">{signed(r.chg_1d)}</td>
                        <td className="py-1.5 pr-2 text-right font-mono tabular-nums">{signed(r.chg_since)}</td>
                        <td className="py-1.5 pr-2 text-right font-mono tabular-nums text-muted">
                          {signed(r.chg_high)} / {signed(r.chg_low)}
                        </td>
                        <td className="py-1.5 text-right font-mono tabular-nums text-muted">{r.since.slice(5)}</td>
                      </tr>
                      {trailSym === r.symbol && (
                        <tr>
                          <td colSpan={7} className="bg-elevated/60 px-4 py-2">
                            {tq.isFetching ? (
                              <span className="text-[10px] text-muted">读取轨迹…</span>
                            ) : tq.data?.available === false ? (
                              <span className="text-[10px] text-muted">{tq.data.reason}</span>
                            ) : tq.data ? (
                              <div className="flex flex-wrap gap-x-3 gap-y-0.5">
                                {tq.data.events.map(e2 => (
                                  <span key={e2.date} className="font-mono text-[10px] tabular-nums text-muted">
                                    {e2.date.slice(2)}{' '}
                                    <span className="text-foreground">
                                      {(STATE_CN[e2.from] ?? e2.from).slice(0, 2)}→{(STATE_CN[e2.to] ?? e2.to).slice(0, 2)}
                                    </span>
                                  </span>
                                ))}
                              </div>
                            ) : null}
                          </td>
                        </tr>
                      )}
                      </Fragment>
                    ))}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
          <div className="mt-2 text-[10px] leading-5 text-muted">
            距触发 = 距下一次状态转换还差几个百分点（pp）。个股按距触发升序——最接近转换的在前。
            「自转入/转入后高/低」相对转入日收盘：早批与晚批的差异主要在这里，不在批次标签本身。
            chg 列的红绿属于收益，距触发是口径距离不上色。
          </div>
        </>
      )}
    </Panel>
  )
}

export function Lifecycle() {
  const qc = useQueryClient()
  // 阈值不是灵敏度，是「多大跌幅算一轮熊」。改它整页结论都会换。
  const [thr, setThr] = useState('25')
  // 默认落在上证：它是「市场整体」的参照，也是唯一还在顶部形成的宽基——
  // 中证500 已进底部形成，首屏会变成另一套出口。切过去仍是一键。
  // （25% 阈值对上证偏松、对中证500 更贴切，这是阈值选择问题，不该由默认值代劳。）
  const [sym, setSym] = useState('000001.SH')
  const thrVal = Number(thr) / 100
  // 对照指数必须与主指数不同：后端 peer 默认也是 000905.SH，两处默认值一撞，
  // 「广度」那块就变成自己和自己比（顶部相差 0.0 个月、回撤差 0.0pp），
  // 而正文还写着「分化是常态」——那是拿空话冒充证据。
  const peerSym = sym === '000001.SH' ? '000905.SH' : '000001.SH'
  const q = useQuery({
    queryKey: [...QK.lifecycle, sym, peerSym, thrVal],
    queryFn: () => api.lifecycle({ symbol: sym, peer: peerSym, threshold: thrVal }),
    staleTime: 5 * 60 * 1000,
  })
  // 默认落在「判定」：先给结论与条件，截面/证据/执行是另外三面。
  // hash 驱动（旧 /etf-lifecycle 的 5 个 hash 由 viewFromHash 映射），书签可深链。
  // 放在独立查询之前：qs/chipQ 按 view 懒加载，不能等声明完才用。
  const [view, setView] = useState<'verdict' | 'carriers' | 'evidence' | 'execution'>(viewFromHash)
  useEffect(() => {
    const onHash = () => setView(viewFromHash())
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])
  // 信号走独立端点：要读成交额/行业换手/ETF 份额，四条链各有各的延迟，
  // 合进主 payload 会让 board 的 25 个组合重复算同一份全市场数据。
  // 仅判定 tab 用；carriers/evidence/execution 不拉，避免隐藏等待。
  const qs = useQuery({
    queryKey: [...QK.lifecycle, 'signals', sym, thrVal],
    queryFn: () => api.lifecycleSignals({ symbol: sym, threshold: thrVal }),
    staleTime: 5 * 60 * 1000,
    enabled: view === 'verdict',
  })
  // 筹码层同样走独立端点：它要扫 2005 起全市场日线，不挂在主 payload 上。
  // 判定页看读数，证据页看校准，两处共用这一份查询；其它 tab 不拉。
  const chipQ = useQuery({
    queryKey: [...QK.lifecycle, 'chips', sym, thrVal],
    queryFn: () => api.lifecycleChips({ symbol: sym, threshold: thrVal }),
    staleTime: 5 * 60 * 1000,
    retry: false,
    enabled: view === 'verdict' || view === 'evidence',
  })
  const d = q.data as LifecyclePayload | undefined
  const [sel, setSel] = useState<number | null>(null)
  /** 个股广度默认折叠：内容按需挂载，避免隐藏区域仍请求 lifecycleStocks（冗余等待）。 */
  const [breadthOpen, setBreadthOpen] = useState(false)

  // 上证@25% 的唯一前端来源（D5）：board 链的专取——判定 tab 的止盈结论（D6）与
  // 截面 tab 的上证 IndexCell 都读它；ETF 快照的 market.sse 不再渲染。
  const sseQ = useQuery({
    queryKey: [...QK.lifecycle, 'sse25'],
    queryFn: () => api.lifecycle({ symbol: '000001.SH', threshold: 0.25, quiet: true }),
    staleTime: 60_000,
    retry: false,
  })
  // ETF 载体截面 / 止盈证据共用一份快照（盘后产出物，页面只读）。
  const etfQ = useQuery({
    queryKey: QK.etfLifecycle,
    queryFn: api.etfLifecycle,
    staleTime: 60_000,
    retry: false,
  })
  // 网格读数只有执行 tab 用（5min 统计较重，按需拉）。
  const gridQ = useQuery({
    queryKey: ['etf-grid-dip'],
    queryFn: api.etfGridDip,
    staleTime: 60_000,
    enabled: view === 'execution',
    retry: false,
  })

  const cur = d?.current
  const peer = d?.peer
  const afterTop = d?.after_top ?? []
  const pick = (n: number) => setSel(prev => (prev === n ? null : n))

  // 顺序不能反：失败时 `d` 是 undefined，先判 `!d` 会让错误页永远走不到，
  // 页面就停在「读取轮回…」上转圈——看起来像慢，实际是坏了。
  if (q.isError) {
    return (
      <PageFrame title="生命周期" eyebrow="生命周期 · 牛熊轮回 · 位置决定含义" width="full">
        <Callout tone="danger" title="读取失败">
          {String((q.error as Error)?.message ?? q.error)}
        </Callout>
      </PageFrame>
    )
  }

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

  if (!d.available) {
    const isRange = d.state?.state === 'range'
    return (
      <PageFrame title="生命周期" eyebrow="生命周期 · 牛熊轮回 · 位置决定含义" width="full">
        <Callout tone={isRange ? 'neutral' : 'warn'} title={isRange ? '区间：没有确认的方向' : '长历史数据缺失'}>
          {isRange
            ? `收盘价没有从任一极值反向走出 ${Math.round((d.threshold ?? 0.25) * 100)}%，五态机判定为「区间」。
               这不是数据缺失：区间本身就是一个状态，没有方向就没有「第几个月」。`
            : (d.reason ?? '缺少指数长历史日线。')}
          {!isRange && (
            <div className="mt-1 font-mono text-[10px] text-muted">
              需要 data/index_history/{d.symbol}.parquet（新浪日线，1996 起）
            </div>
          )}
        </Callout>
      </PageFrame>
    )
  }

  const ph = d.phase
  const span = d.lifespan
  const sl = d.speed_linkage
  // 「位置之后」这张切片要和全样本基线并排看：60% 胜率在 n=5 上不是证据，
  // 但只有把基线写出来，读者才知道差的是 5pp 还是 35pp。
  const posSlice = d.position
  const baseWin = d.state_stats?.baseline.h20.win ?? null
  const posEdge = posSlice && baseWin != null ? posSlice.fwd20.win - baseWin : null
  const progressPct = cur?.progress != null ? `${(cur.progress * 100).toFixed(0)}%` : '—'
  // 同类样本：当前轮是慢牛，出清段的参照系只能是历史的慢牛，不能掺进
  // 1996-12 那种 15 天 −31% 的政策急跌（它会把「中位时长」压到 7.6 个月）。
  const grp = cur && cur.regime !== 'rebound' ? ph.regimes[cur.regime] : null
  const ref = grp ? grp.down : ph.down
  const depthVsMedian = cur?.drawdown != null && ref.ret_median
    ? cur.drawdown / ref.ret_median
    : null
  const timeVsMedian = cur?.since_top_months != null && ref.months_median
    ? cur.since_top_months / ref.months_median
    : null
  const regimeLabel = cur?.regime === 'quick' ? '快牛' : cur?.regime === 'slow' ? '慢牛' : '反弹'
  // 五态机：形成中不是已转换，文字必须跟着状态走，不能再用「顶部后回落」一句到底。
  // since_months 是**状态年龄**（进入这个状态的那天起），不是距顶多久——两者能差三个月。
  const bearRef = `同类历史（${regimeLabel} · n=${grp?.n ?? ph.n}）的出清段 ${ref.months_min}–${ref.months_max} 个月、中位 ${signed(ref.ret_median, 0)}（最深 ${signed(ref.ret_worst, 0)}）；当前走了中位跌幅的 ${pct(depthVsMedian, 0)}、中位时长的 ${pct(timeVsMedian, 0)}。`
  const stateText = !cur ? '' : cur.stale
    ? `这段「${cur.stale_from}」已持续 ${cur.age_days} 个交易日（历史同类 p90 是 ${cur.stale_after_days?.toFixed(0)} 天，${pct(cur.age_pct, 0)} 的同类更短）——结构过期，按区间读：没有方向，就没有「第几个月」。价格还在 ${cur.run_high?.toFixed(0)} 之下、${cur.run_low?.toFixed(0)} 之上，等一边被收盘价打穿。`
    : cur.state === 'uptrend'
      ? `自 ${cur.low} 起 ${cur.month_in_cycle.toFixed(1)} 个月，距起点 ${pct(cur.gain_from_low)}；本轮高点 ${cur.run_high?.toFixed(0)}，回撤 ${pct(cur.drawdown)} 还没到 ${pct(d.band_dn, 0)} 的形成带，趋势未破。`
      : cur.state === 'top_forming'
        ? `从 ${cur.run_high?.toFixed(0)}（${cur.ref_date}）回落 ${pct(cur.drawdown)}，顶部形成已 ${cur.since_months?.toFixed(1)} 个月（距顶 ${cur.since_top_months?.toFixed(1)} 个月）；未到 ${Math.round(d.theta_dn * 100)}% 的确认线 ${cur.toward_px?.toFixed(0)}（再跌 ${pct(Math.abs(cur.toward_distance ?? 0))}）——顶未确认；收复 ${cur.back_px?.toFixed(0)} 则假设作废。${bearRef}`
        : cur.state === 'downtrend'
          ? `顶已确认：${cur.run_high?.toFixed(0)} 之后跌了 ${pct(cur.drawdown)}，下行已 ${cur.since_months?.toFixed(1)} 个月；低点 ${cur.run_low?.toFixed(0)}（距现价 ${pct(cur.bounce)}）。反弹 ${pct(d.band_up, 0)} 以内仍算下行，过 ${cur.toward_px?.toFixed(0)} 才进底部形成。${bearRef}`
          : cur.state === 'bottom_forming'
            ? `从 ${cur.run_low?.toFixed(0)}（${cur.ref_date}）反弹 ${pct(cur.bounce)}，底部形成已 ${cur.since_months?.toFixed(1)} 个月；未到 ${Math.round(d.theta_up * 100)}% 的确认线 ${cur.toward_px?.toFixed(0)}（再涨 ${pct(Math.abs(cur.toward_distance ?? 0))}）——底未确认；跌破 ${cur.back_px?.toFixed(0)} 即回到下行。`
            : '没有确认的方向。'
  const ordered = [...d.rails.filter(c => !c.current), ...d.rails.filter(c => c.current)]
  // 早期轮次（色板只画最近 6 轮）没有曲线：选中它们时图谱不该整体变暗，
  // 只在台账里高亮。图表聚焦只在「这一轮确实有曲线」时生效。
  const chartSel = sel != null && d.rails.some(c => c.cycle_no === sel) ? sel : null

  return (
    <PageFrame
      width={view === 'verdict' || view === 'evidence' ? 'full' : 'wide'}
      title="生命周期"
      eyebrow="生命周期 · 牛熊轮回 × 载体截面 · 位置决定含义"
      subtitle="结论在前，证据在后。概率是历史条件分布 + 人工加权，路径是推演——两者都标了日期与来源。"
      meta={(
        <>
          <span className="font-mono tabular-nums">数据 {d.data_start} → {d.as_of}</span>
          <span aria-hidden className="text-border">·</span>
          <span className="font-mono tabular-nums">{d.name}</span>
          <span aria-hidden className="text-border">·</span>
          <span className="font-mono tabular-nums">{d.cycles.length} 轮已确认</span>
          <span aria-hidden className="text-border">·</span>
          <span className="font-mono tabular-nums">阈值 {Math.round(d.threshold * 100)}%</span>
        </>
      )}
      tabs={(
        <Tabs
          idPrefix="lc"
          value={view}
          onChange={k => { setView(k as typeof view); window.location.hash = k }}
          items={[
            { key: 'verdict', label: '判定', note: '结论 · 三条出路 · 信号' },
            { key: 'carriers', label: '截面', note: 'ETF 载体 · 个股广度' },
            { key: 'evidence', label: '证据', note: '分布 · 台账 · 精度 · 执行证据' },
            { key: 'execution', label: '执行', note: '日内网格 · 规则手册' },
          ]}
        />
      )}
      actions={(
        <div className="flex items-center gap-2">
          {view === 'evidence' && (
          <>
          <Segmented
            size="sm"
            value={sym}
            onChange={setSym}
            items={[
              { key: '000001.SH', label: '上证' },
              { key: '000300.SH', label: '沪深300' },
              { key: '000905.SH', label: '中证500' },
              { key: '000852.SH', label: '中证1000' },
              { key: '399006.SZ', label: '创业板' },
            ]}
          />
          <Segmented
            size="sm"
            value={thr}
            onChange={setThr}
            items={['20', '22.5', '25', '27.5', '30'].map(k => ({ key: k, label: `${k}%` }))}
          />
          </>
          )}
          <Button icon={RefreshCw} variant="outline" onClick={() => {
            void qc.invalidateQueries({ queryKey: QK.lifecycle })
            void qc.invalidateQueries({ queryKey: QK.etfLifecycle })
            void qc.invalidateQueries({ queryKey: ['etf-grid-dip'] })
          }}>
            <span className={cn(q.isFetching && 'animate-pulse')}>刷新</span>
          </Button>
        </div>
      )}
    >
      {view === 'verdict' && (
        <>
          <VerdictPanel
            d={d}
            sig={qs.data}
            etfCount={etfQ.data?.items.length}
            tpSlot={etfQ.data && sseQ.data?.state ? (
              // board 不可读时不出结论：「上证当前是「—」」是假话——判不了就不写
              <TakeProfitCallout
                sseState={sseQ.data.state.state}
                sseLabel={sseQ.data.state.state_label}
                rule={etfQ.data.takeprofit.rule}
              />
            ) : undefined}
          />
          <ChipReadout c={chipQ.data} loading={chipQ.isLoading} error={chipQ.error} />
        </>
      )}
      {view === 'carriers' && (
        <div className="space-y-6">
          <EtfCarriersView
            etf={etfQ.data}
            etfLoading={etfQ.isLoading}
            etfError={etfQ.error}
            sseBoard={sseQ.data}
          />
          {/* 个股广度是第二层证据，不再和 ETF 载体抢首屏；默认不挂载，展开时才拉 lifecycleStocks。 */}
          <SectionHeading
            id="breadth"
            title="个股广度"
            hint="第二层证据 · 展开时加载"
            collapsible
            defaultOpen={false}
            onToggle={setBreadthOpen}
          >
            {breadthOpen && <StocksView />}
          </SectionHeading>
        </div>
      )}
      {view === 'evidence' && (
        <>
      {cur && (
        <Panel className="mb-3">
          <StatStrip
            cols={5}
            divider
            items={[
              {
                label: `当前 · 第 ${cur.cycle_no} 轮`,
                value: `${cur.month_in_cycle.toFixed(0)} 个月`,
                sub: `距顶 ${cur.since_top_months?.toFixed(1) ?? '—'} 月 · 距底 ${cur.month_in_cycle.toFixed(0)} 月`,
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
                label: '历史中位寿命', value: span.median == null ? '—' : `${span.median.toFixed(0)} 个月`,
                sub: `n=${span.n} 轮的 TOTAL 中位（上+下）`,
              },
              {
                label: '寿命进度', value: progressPct,
                tone: (cur.progress ?? 0) >= 1 ? 'warn' : 'neutral',
                sub: span.min != null ? `历史区间 ${span.min}–${span.max} 个月` : '相对历史中位',
              },
            ]}
          />
          <Callout
            tone={cur.stale ? 'neutral' : cur.state === 'top_forming' || cur.state === 'downtrend' ? 'warn' : 'accent'}
            className="mt-3"
            title={(
              <span className="inline-flex items-center gap-1.5">
                {cur.state_label}
                {cur.stale && (
                  <Badge tone="warn" variant="soft">
                    结构过期 · 原为{cur.stale_from}
                  </Badge>
                )}
                {d.precision.provisional && (
                  <Badge tone="warn" variant="soft">
                    {d.precision.provisional.kind === 'high' ? '顶未确认' : '底未确认'}
                  </Badge>
                )}
              </span>
            )}
          >
            {stateText}
          </Callout>
          {(cur.progress ?? 0) > 2 && (
            <Callout tone="warn" className="mt-2" title="这个阈值把两轮并成了一轮">
              本轮已 {cur.month_in_cycle.toFixed(0)} 个月，是中位寿命的 {(cur.progress ?? 0).toFixed(1)} 倍；
              因为上行段内那次 {pct(cur.up_max_dd)} 的回撤（{cur.up_max_dd_at}）低于当前
              {Math.round(d.threshold * 100)}% 的确认线，它被当成牛市中的回调，而不是一轮熊。
              历史上没有一轮牛市走过这么久——这个起点不是「更严格」，是「少了一次熊」。
            </Callout>
          )}
        </Panel>
      )}

      {d.breadth && cur && (
        <BreadthPanel b={d.breadth} indexName={d.name} indexDd={cur.drawdown} />
      )}

      {d.stock_state && d.stock_state.series.length > 20 && (
        <Panel
          title="个股状态分布的时间线"
          hint={`${d.stock_state.n.toLocaleString()} 只 · 每只各自跑五态机再按日聚合 · 与上面的截面宽度互补`}
          className="mb-3"
        >
          <StockStateChart series={d.stock_state.series} />
          <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-[10px] text-muted">
            {STOCK_STATES.map(s2 => (
              <span key={s2} className="inline-flex items-center gap-1">
                <span aria-hidden className={cn('h-2 w-2 shrink-0 rounded-[2px]', stateBg(s2))} />
                {STATE_CN[s2]}
              </span>
            ))}
          </div>
          {d.stock_state.event_series && d.stock_state.event_series.length > 20 && (
            <>
              <div className="mt-3 border-t border-border/60 pt-3">
                <SubHeading right={<span>≥200 只 = 一次事件 · 10 日内转入下行归零才成立</span>}>
                  底部确认信号的事件流
                </SubHeading>
                <div className="mt-2">
                  <EventFlowChart series={d.stock_state.event_series} />
                </div>
                <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-[10px] text-muted">
                  <span className="inline-flex items-center gap-1">
                    <span aria-hidden className="h-2 w-2 shrink-0 rounded-[2px] bg-cat2" />转入底部形成
                  </span>
                  <span className="inline-flex items-center gap-1">
                    <span aria-hidden className="h-2 w-2 shrink-0 rounded-[2px] bg-cat3" />转入下行（假启动 = 它在事件后 10 日内重新放大）
                  </span>
                  {(d.stock_state.events ?? []).map(e => (
                    <span key={e.date} className="inline-flex items-center gap-1">
                      <span className="font-mono tabular-nums">{e.date.slice(5)}</span>
                      <span className="font-mono tabular-nums text-foreground">{e.peak}只</span>
                      <Badge tone={VERDICT_TONE[e.verdict] ?? 'warn'} variant="soft">{e.verdict}</Badge>
                    </span>
                  ))}
                </div>
              </div>
            </>
          )}
          <div className="mt-2 text-[10px] leading-5 text-muted">
            堆叠面积 = 当日处于各态的股票占比。底部形成的陡峭抬升 = 一批股票在同几天内集体见底反弹，
            它比指数见底早或晚多少，就是指数滞后个股的距离。历史序列由
            analysis/build_stock_state_history.py 每日盘后重建（约 15s，不在请求路径里）。
          </div>
        </Panel>
      )}

      {d.state_stats && cur && (
        <StateStatsPanel stats={d.state_stats} labels={d.state_labels} current={cur} />
      )}

      {!d.scenarios && (
        <Callout tone="neutral" className="mb-3" title="出路板不适用">
          当前没有一个可供分档的顶（{cur?.state_label ?? '阶段未定'}）。「顶后回撤到哪一档」这个问题还没成立；
          等这一轮走出高点、或换一个指数再看。
        </Callout>
      )}
      {d.scenarios && (
        <Panel
          title="出路与证伪"
          hint="每条假设只由一件事判死：收盘价是否穿过它的停点。占比按还在场的轮次重算，不是概率"
          className="mb-3"
        >
          <div className="mb-2 text-[11px] leading-5 text-muted">
            {d.scenarios.total} 轮全面牛见顶后，最终跌幅都超过 −
            {(Math.min(...d.scenarios.rows.map(r => r.lo)) * 100).toFixed(0)}%；
            现在回撤 <span className="font-mono tabular-nums text-foreground">{pct(d.scenarios.now_dd)}</span>，
            站在 <span className="text-foreground">
              {d.scenarios.rows.find(r => r.status === 'live')?.label ?? '—'}
            </span> 这一档里。
          </div>
          <div className="grid gap-3 lg:grid-cols-3">
            {d.scenarios.rows.map(r => (
              <ScenarioCard
                key={r.label}
                s={r}
                topPx={d.scenarios!.top_px}
                total={d.scenarios!.total}
                selected={sel}
                onSelect={pick}
              />
            ))}
          </div>
          <div className="mt-3 flex flex-wrap items-center justify-between gap-x-4 gap-y-1 rounded-card border border-border/60 px-3 py-2">
            <span className="text-[11px]">
              反向上破 <span className="font-mono tabular-nums">{d.scenarios.next_up.px.toFixed(0)}</span>
              <span className="ml-1 font-mono tabular-nums text-bull">{signed(d.scenarios.next_up.distance)}</span>
              <span className="ml-1 text-muted">→ 熊未成立（{d.scenarios.total} 轮里 {d.scenarios.next_up.precedent} 轮见顶后没跌过 20%）</span>
            </span>
            {d.scenarios.next_down && (
              <span className="text-[10px] text-muted">
                最近的证伪点：向下 <span className="font-mono tabular-nums">{d.scenarios.next_down.kill_px.toFixed(0)}</span>
                （<span className="font-mono tabular-nums">{signed(d.scenarios.next_down.distance)}</span>）·
                只需要每日收盘，不需要新数据源
              </span>
            )}
          </div>
          <div className="mt-1.5 text-label leading-5 text-muted">
            这 {d.scenarios.rows.length} 条路只由「收盘价 + 日期」判死。本地没有份额、资金流、估值，所以不把政策或资金当假设——
            没有数据支撑的条件，写上去只会变成事后解释。时间到期只说明「价格没走到」，不等于模型失效；
            若政策托底把底部拖后，先按「政策延迟」读，等政策工具与价格一起证伪。
          </div>
        </Panel>
      )}

      <Panel
        title="同一条跑道：所有轮回压到上行→出清"
        icon={Waves}
        hint="横轴是段内进度不是月份——不同轮次时长不同，只有把每段压到 0→1，顶才对齐、出清才可比 · 点图例或曲线选中同一轮"
        className="mb-3"
      >
        <div className="mb-2 flex flex-wrap gap-1.5">
          {ordered.map((c, i) => {
            const on = sel == null || sel === c.cycle_no
            return (
              <button
                key={c.cycle_no}
                type="button"
                onClick={() => pick(c.cycle_no)}
                aria-pressed={sel === c.cycle_no}
                title={`#${c.cycle_no} ${c.label}`}
                className={cn(
                  'inline-flex items-center gap-1.5 rounded-chip border px-1.5 py-0.5 text-[10px] transition-colors',
                  sel === c.cycle_no
                    ? 'border-accent/40 bg-accent/10 text-foreground'
                    : 'border-transparent text-muted hover:bg-elevated',
                  !on && 'opacity-40',
                )}
              >
                <span
                  className="inline-block h-[2px] w-4"
                  style={{ background: c.current ? 'hsl(var(--fg-primary))' : `hsl(var(${SERIES_VARS[i % SERIES_VARS.length]}))` }}
                />
                <span className="font-mono tabular-nums">#{c.cycle_no}</span>
                <span>{c.label}</span>
                <span className="text-muted">
                  {c.up_months.toFixed(0)}{c.dn_months != null ? `+${c.dn_months.toFixed(0)}` : ''}月
                </span>
                {c.current && <span className="text-accent">当前</span>}
              </button>
            )
          })}
        </div>
        {(d.rails_omitted?.length ?? 0) > 0 && (
          <div className="mb-2 text-[10px] text-muted">
            未画 {d.rails_omitted.map(n => `#${n}`).join('、')}（色板只有 6 色；统计仍含这些轮，见台账）
          </div>
        )}
        <LifecycleRailChart
          rails={d.rails}
          scenarios={d.scenarios}
          currentLowPx={cur?.low_px ?? null}
          selected={chartSel}
          onSelect={pick}
        />
        {cur && cur.up_max_dd != null && (
          <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-muted">
            <span>
              当前轮起点 <span className="font-mono tabular-nums text-foreground">{cur.low}</span>
              <span className="ml-2 font-mono tabular-nums">{cur.low_px.toFixed(0)}</span>
            </span>
            <span aria-hidden className="text-border">·</span>
            <span>
              上行段内最深回踩 <span className="font-mono tabular-nums text-bear">{signed(cur.up_max_dd)}</span>
              （<span className="font-mono tabular-nums">{cur.up_max_dd_at}</span>
              <span className="ml-2 font-mono tabular-nums">{cur.up_max_dd_px?.toFixed(0)}</span>）
            </span>
            <span aria-hidden className="text-border">·</span>
            <span>
              回踩低点距起点
              <span className={cn('ml-1 font-mono tabular-nums',
                (cur.up_retest_gap ?? 1) >= 0 && (cur.up_retest_gap ?? 1) < 0.02 ? 'text-warning' : 'text-foreground')}>
                {signed(cur.up_retest_gap, 2)}
              </span>
            </span>
            {(cur.up_retest_gap ?? 1) >= 0 && (cur.up_retest_gap ?? 1) < 0.02 && (() => {
              const shift = ((Date.parse(cur.up_max_dd_at ?? '') - Date.parse(cur.low)) / 86400000) / 30.4375
              return (
                <span className="text-warning">
                  双底：起点若后移到 {cur.up_max_dd_at?.slice(0, 7)}，
                  {cur.up_months != null
                    ? `上行段 ${cur.up_months.toFixed(0)} 个月 → ${(cur.up_months - shift).toFixed(0)} 个月`
                    : `本轮少 ${shift.toFixed(0)} 个月`}
                </span>
              )
            })()}
          </div>
        )}
      </Panel>

      <Panel
        title="轮次台账"
        hint="L→H→L 为一轮；「反弹」不参与寿命统计 · 段内回撤 = 上行段自己的最大回撤"
        flush
        className="mb-3"
      >
        <CycleTable rows={d.cycles} asOf={d.as_of} selected={sel} onSelect={pick} />
      </Panel>

      <ChipEvidence c={chipQ.data} />

      <Panel
        title="位置精度"
        hint="精度不是把月换成天：起点给区间、极值给确认状态、阈值给余量"
        className="mb-3"
      >
        <StatStrip
          cols={4}
          divider
          items={[
            {
              label: '起点区间',
              value: d.precision.zone
                ? (d.precision.zone.start === d.precision.zone.end
                  ? `${d.precision.zone.months_from_low.toFixed(0)} 月`
                  : `${d.precision.zone.months_from_zone_end.toFixed(0)}–${d.precision.zone.months_from_low.toFixed(0)} 月`)
                : '—',
              sub: d.precision.zone
                ? `${d.precision.zone.start}${d.precision.zone.start === d.precision.zone.end ? '' : ` ~ ${d.precision.zone.end}`} · ${d.precision.zone.days} 个交易日贴住低点`
                : '无',
            },
            {
              label: '低点确认',
              value: d.precision.low_confirm?.date ?? '—',
              sub: d.precision.low_confirm
                ? `低点后 ${d.precision.low_confirm.lag_months.toFixed(1)} 月 · 需收盘 ≥ ${d.precision.low_confirm.need.toFixed(0)}`
                : '低点尚未被确认',
            },
            {
              label: d.precision.provisional?.kind === 'low' ? '当前低点' : '当前高点',
              value: d.precision.provisional ? '未确认' : '已确认',
              tone: d.precision.provisional ? 'warn' : 'neutral',
              sub: d.precision.provisional
                ? `${d.precision.provisional.date} ${d.precision.provisional.px.toFixed(0)} · 需收盘 ${d.precision.provisional.kind === 'high' ? '≤' : '≥'} ${d.precision.provisional.confirm_px.toFixed(0)}（${d.precision.provisional.kind === 'high' ? '再跌' : '再涨'} ${Math.abs(d.precision.provisional.distance * 100).toFixed(1)}%）`
                : '末尾极值已越过反转阈值',
            },
            {
              label: '阈值投票',
              value: `${d.precision.agree}/${d.precision.total}`,
              tone: d.precision.agree === d.precision.total ? 'neutral' : 'warn',
              sub: d.precision.max_threshold != null
                ? `θ ≥ ${(d.precision.max_threshold * 100).toFixed(1)}% 会否认本轮熊，余量 ${((d.precision.max_threshold - d.threshold) * 100).toFixed(1)}pp`
                : '无上一轮可比',
            },
          ]}
        />
        <div className="mt-2 text-[10px] text-muted">
          低点确认滞后 {d.precision.low_confirm?.lag_months.toFixed(1) ?? '—'} 个月 ⇒「底部形成」在当时是不可知的；
          当前极值未确认 ⇒「{cur?.state_label ?? '当前阶段'}」仍是一个假设，不是既成事实。
        </div>
      </Panel>


      <div className="mb-3 grid gap-3 lg:grid-cols-2">
        <Panel title="顶部之后" hint={`采样单位：轮 · n=${d.after_top_stats.n}（不含当前）`} flush>
          <AfterTopTable rows={afterTop} stats={d.after_top_stats} selected={sel} onSelect={pick} />
        </Panel>

        <Panel title="可比历史" hint="按上行月数 0.5 / 上行幅度 0.3 / 当前回撤 0.2 排序 · 分数可分解" >
          <AnalogList rows={d.analogs} selected={sel} onSelect={pick} />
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
                label: `历史切片（${d.position.unit === 'day' ? '段' : '轮'}）`, value: `${d.position.n} 段`,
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
            不是「所有顶部之后」。{d.position.raw_hits} 个原始命中去重成 {d.position.n} 段——
            这是一张切片，不是概率承诺。
          </Callout>
        </Panel>
      )}

      <Panel title="阶段分布与广度" icon={Compass} hint={`n=${ph.n} 是完整全面牛轮数；每格下面列出的就是贡献这些数字的轮次`} className="mb-3">
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
          <div>
            <Label>上行段</Label>
            <div className="mt-1 font-mono text-[18px] font-medium tabular-nums">{ph.up.months_median ?? '—'} 月</div>
            <div className="mt-0.5 text-[10px] text-muted">区间 {ph.up.months_min ?? '—'}–{ph.up.months_max ?? '—'} 月 · 中位涨幅 {signed(ph.up.ret_median, 0)}</div>
            <div className="mt-1 flex flex-wrap gap-1">
              {ph.up.members.map(n => <CycleNo key={n} no={n} active={sel === n} onSelect={pick} />)}
            </div>
          </div>
          <div>
            <Label>出清段</Label>
            <div className="mt-1 font-mono text-[18px] font-medium tabular-nums">{ph.down.months_median ?? '—'} 月</div>
            <div className="mt-0.5 text-[10px] text-muted">区间 {ph.down.months_min ?? '—'}–{ph.down.months_max ?? '—'} 月 · 中位 {signed(ph.down.ret_median, 0)}</div>
            <div className="mt-1 flex flex-wrap gap-1">
              {ph.down.members.map(n => <CycleNo key={n} no={n} active={sel === n} onSelect={pick} />)}
            </div>
          </div>
          <div>
            <Label>量能 · 缩量比</Label>
            <div className={cn('mt-1 font-mono text-[18px] font-medium tabular-nums',
              (cur?.vol_vs_up ?? 0) > 1 ? 'text-warning' : 'text-foreground')}>
              {cur?.vol_vs_up == null ? '—' : `${cur.vol_vs_up.toFixed(2)}×`}
            </div>
            <div className="mt-0.5 text-[10px] text-muted">
              下行段均量 / 上行段均量 · 历史中位 {ph.vol_contract_median == null ? '—' : `${ph.vol_contract_median.toFixed(2)}×`}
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
            <div className="mt-1 text-[10px] text-muted">
              当前轮起点
              {Object.entries(d.thresholds).map(([k, v]) => (
                <span key={k} className="ml-1 font-mono tabular-nums">
                  {k}% {v.current_low?.slice(0, 7) ?? '—'}
                  <span className="text-muted/70">（{v.current_months?.toFixed(0) ?? '—'}月）</span>
                </span>
              ))}
            </div>
          </div>
          <div>
            <Label>广度 · {peer?.name ?? '对照指数'}</Label>
            {peer?.current ? (
              <>
                <div className="mt-1 flex items-baseline gap-2">
                  <span className="font-mono text-[18px] font-medium tabular-nums">{peer.current.state_label}</span>
                  <Badge
                    tone={peer.current.state === 'bottom_forming' || peer.current.state === 'uptrend' ? 'ok' : 'warn'}
                    variant="soft"
                  >
                    {peer.current.state === 'bottom_forming' || peer.current.state === 'uptrend' ? '已出清' : '回落中'}
                  </Badge>
                </div>
                <div className="mt-0.5 text-[10px] text-muted">
                  {peer.current.state === 'bottom_forming' || peer.current.state === 'uptrend'
                    ? `自 ${peer.current.run_low ?? peer.current.low} 起 ${signed(peer.current.bounce)} / ${peer.current.month_in_cycle.toFixed(1)} 月`
                    : `距顶 ${signed(peer.current.drawdown)} / ${peer.current.since_top_months?.toFixed(1)} 月`}
                </div>
                <div className="mt-1 space-y-0.5 text-[10px] text-muted">
                  <div>顶比 {d.name} {peer.divergence.top_gap_months == null ? '—' : `${peer.divergence.top_gap_months > 0 ? '晚' : '早'} ${Math.abs(peer.divergence.top_gap_months).toFixed(1)} 月`}</div>
                  <div>
                    回撤{peer.divergence.dd_gap == null ? '—'
                      : peer.divergence.dd_gap >= 0
                        ? `比 ${d.name} 深 ${pp(peer.divergence.dd_gap)}`
                        : `比 ${d.name} 浅 ${pp(-peer.divergence.dd_gap)}`}
                  </div>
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

        <div className="mt-3 border-t border-border/60 pt-3">
          <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1 text-[11px]">
            <Label>速度配对</Label>
            <span className="font-mono tabular-nums text-muted">n={sl.n}</span>
            <span className="text-muted">Spearman <span className="font-mono tabular-nums text-foreground">{sl.spearman ?? '—'}</span></span>
            <span className="text-muted">Pearson <span className="font-mono tabular-nums text-foreground">{sl.pearson ?? '—'}</span></span>
            {sl.fastest && (
              <span className="text-muted">
                上行最快 <CycleNo no={sl.fastest.cycle_no} active={sel === sl.fastest.cycle_no} onSelect={pick} />
                <span className="font-mono tabular-nums"> +{sl.fastest.up_speed.toFixed(1)}%/月</span> → 之后
                <span className="font-mono tabular-nums text-bear"> {sl.fastest.dn_speed.toFixed(1)}%/月</span>
              </span>
            )}
            {sl.mildest && (
              <span className="text-muted">
                跌得最缓 <CycleNo no={sl.mildest.cycle_no} active={sel === sl.mildest.cycle_no} onSelect={pick} />
                <span className="font-mono tabular-nums"> 之后 {sl.mildest.dn_speed.toFixed(1)}%/月</span>
              </span>
            )}
          </div>
        </div>
      </Panel>

      {/* 执行证据（D6 的证据面）：ETF 快照链的预注册实测，归证据层；操作在「执行」tab */}
      <EtfTakeProfitEvidence data={etfQ.data} loading={etfQ.isLoading} />

      <SectionHeading title="不褪色的几条" right="四条不变量，每条挂一个数字；不挂数字的格言这里不写" />
      <div className="grid gap-4 lg:grid-cols-2">
        <Prose>
          <h3>位置决定含义</h3>
          <p>
            同一根阴线，在周期第 3 个月是洗盘，第 34 个月是转势。形态本身不携带信息，
            <strong>它所在的位置携带信息</strong>。
            {posSlice && posEdge != null ? (
              <>
                「当前位置之后」那 {posSlice.n} 段切片是这个说法的判据——20 日后中位{' '}
                {signed(posSlice.fwd20.median)}、上涨 {pct(posSlice.fwd20.win, 0)}；全样本基线{' '}
                {signed(d.state_stats?.baseline.h20.median)}、{pct(baseWin, 0)}。
                {posSlice.n >= 8 && Math.abs(posEdge) >= 0.1
                  ? ` 差 ${pp(Math.abs(posEdge))}，但仍只是一张切片（60 日去重后 n=${posSlice.n}），
                     不构成可交易证据。`
                  : ` n 只有 ${posSlice.n}，这点差在样本上说不清——它支持「位置值得看」，
                     不支持「位置已经给出收益」。`}
              </>
            ) : ' 当前没有可比的切片。'}
          </p>
          <h3>寿命是分布，不是常数</h3>
          <p>
            {ph.n} 轮全面牛的上行段从 {ph.up.months_min} 到 {ph.up.months_max} 个月（中位 {ph.up.months_median}）。
            其中 {ph.up.long_count} 轮在 23~33 个月，{ph.up.short_count} 轮短于 12 个月。
            说「牛市寿命稳定」只对了一半——稳定的是那 {ph.up.long_count} 轮，不是全部。
            连总时长也是分布：{span.min}–{span.max} 个月，中位 {span.median}。
          </p>
        </Prose>
        <Prose>
          <h3>涨速与跌速同向，强度是一个点说了算</h3>
          <p>
            {sl.n} 轮的「上行速度 vs 下行速度」Spearman 是 {sl.spearman}、Pearson 是 {sl.pearson}——方向一致。
            {sl.leave_one_out && (
              <> 但 n={sl.n}：删掉一个点，Pearson 就在 {sl.leave_one_out.min} ~ {sl.leave_one_out.max} 之间；
                去掉 #{sl.leave_one_out.pivot.cycle_no} 更是直接变成 {sl.leave_one_out.pivot.pearson}。</>
            )}
            两端也对得上：上行最快的 #{sl.fastest?.cycle_no}（+{sl.fastest?.up_speed}%/ 月）之后跌 {sl.fastest?.dn_speed}%/ 月，
            而跌得最缓的 #{sl.mildest?.cycle_no}（上行只有 +{sl.mildest?.up_speed}%/ 月）之后只有 {sl.mildest?.dn_speed}%/ 月。
            <strong>能说的是「快牛通常跌得急」，不能说「斜率已经写好」——后者要稳定性，这里没有。</strong>
          </p>
          <h3>分化是常态，但轮次不可比</h3>
          <p>
            {d.name} 回撤 {pct(cur?.drawdown)} 时，{peer?.name ?? '对照指数'} 已
            {peer?.current && (peer.current.state === 'bottom_forming' || peer.current.state === 'uptrend')
              ? `出清并从 ${peer.current.run_low ?? peer.current.low} 反弹 ${pct(peer.current.bounce)}`
              : `回撤 ${pct(peer?.current?.drawdown)}`}。
            两者顶部相差 {peer?.divergence.top_gap_months == null ? '—' : `${Math.abs(peer.divergence.top_gap_months).toFixed(1)} 个月`}，
            回撤相差 {pp(Math.abs(peer?.divergence.dd_gap ?? 0))}。但周期起点不同，
            「第 {cur?.cycle_no} 轮」和「第 {peer?.current?.cycle_no} 轮」不是同一件事——
            轮次只能在同一个指数内部比较，所以这里只比月数与回撤，不对齐轮次号。
          </p>
        </Prose>
      </div>
      <div className="mt-3 text-[10px] leading-5 text-muted">
        以上是支撑，不是结论。想追问某个数字怎么算出来的（口径、样本、去重规则），
        <Link to="/ai-qa" className="text-accent underline-offset-2 hover:underline">去 AI 问答</Link>
        —— 带上指数与数据日，它读的是同一份 payload。
      </div>
        </>
      )}
      {view === 'execution' && (
        <div className="space-y-6">
          <GridDipView data={gridQ.data} loading={gridQ.isLoading} />
          <div id="rules">
            <SectionHeading title="规则手册" lead="四档软网格，照着下单；出现失效判据里的任一情况，停止使用。" />
          </div>
          <GridRulesView data={gridQ.data} loading={gridQ.isLoading} />
        </div>
      )}
      <div className="mt-4 flex flex-wrap items-center gap-2 text-[10px] text-muted">
        <span>口径：收盘价 ZigZag({Math.round(d.threshold * 100)}%)（不是盘中高低点，所以「顶/底」与最高/最低价有别）· 全面牛 = 上行 ≥50% 且 ≥4 个月 · 所有均值为 {ph.n} 个数，不做统计推断 · 时间按 21 个交易日 ≈ 1 月折算 · 价格轮回只看价格、时间与同轮量能比：跨 30 年成交量口径不可比。筹码层另取 2005 起全市场成交额/换手/券商（只比滚动分位，不跨年代比绝对值），在判定页「筹码博弈」与证据页「筹码校准」节；板块拥挤度（成交占比 / 相对换手）在市场环境页；ETF 载体分布与止盈实测在本页「截面」与「证据 · 执行证据」节——它们由 ETF 快照链产出，不与指数轮回混算</span>
      </div>
    </PageFrame>
  )
}
