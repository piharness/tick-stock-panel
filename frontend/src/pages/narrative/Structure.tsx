/**
 * 卷零 · 状态：现在在什么位置，该配多少仓。
 *
 * 这一节只回答两个问题：
 *   1) 今天的广度落在哪一档？—— 决定仓位上限；
 *   2) 5 日在往哪走？—— 决定这是急涨、反弹还是阴跌。
 *
 * 它**不判断牛市**。2024-09-24 与 2026-11-27 的 60 日期望几乎相同（+8.1% vs +8.3%），
 * 区别只在路径；而路径不影响期望。所以「这次是真是假」不是这一节要回答的问题。
 *
 * 已有证据的三条边界：
 *   - 中间段 20–50% 占 34.6% 时间，期望 0.0%–1.1%，是两端的 1/5；
 *   - 剔除 3 日重叠后，三日确认对 20 日的区分 p=0.10，8 特征 LOO AUC 0.49；
 *   - 日频按广度调仓年换手 16.8×，双边 20bp 后 CAGR 0.82% → 只用于事件日定仓。
 */
import type { NarrativeStructure } from '@/lib/api'
import type { EChartsOption } from 'echarts'
import { cn } from '@/lib/cn'
import {
  Section, DataTable, Note, Tag, StatGrid, Empty, Chart, ChartCard, useAxis,
} from '../structural-edge/ui'
import {
  STATE_BACKTEST, STATE_CASES, STATE_KILL, STATE_META, STATE_ZONES,
  effectiveCap, type StateZone,
} from './data'

function sgn(v: number | null | undefined, nd = 1) {
  if (v == null || !Number.isFinite(v)) return '—'
  return `${v >= 0 ? '+' : ''}${v.toFixed(nd)}`
}

function zoneOf(v: number): StateZone | undefined {
  return STATE_ZONES.find(z => v >= z.lo * 100 && v < z.hi * 100)
}

/** 一档一行：柱=等权（不可交易），数字=沪深300（可交易）。 */
function ZoneRow({ z, cur }: { z: StateZone; cur: boolean }) {
  const pct = Math.min(Math.abs(z.ew) / 4.2, 1) * 100
  const neg = z.ew < 0
  return (
    <div
      data-zone={z.zone}
      className={cn(
        'grid grid-cols-[62px_1fr_54px_54px_46px] items-center gap-x-3 border-l-2 py-[5px] pl-2.5 pr-1 text-[12px] transition-colors',
        cur ? 'border-foreground bg-foreground/[0.045]' : 'border-transparent',
      )}
      title={`${z.zone}% · ${z.n} 天（${z.share}%）· 等权 20 日 ${sgn(z.ew, 2)}%、命中 ${z.hit}% · 沪深300 ${sgn(z.hs, 2)}% · 20 日最大回撤中位 ${sgn(z.mdd)}%（p05 ${sgn(z.p05)}%）`}
    >
      <span className={cn('font-mono tabular-nums', cur ? 'text-foreground' : 'text-muted')}>
        {z.zone}%
      </span>
      <span className="relative block h-[9px] w-full overflow-hidden rounded-[2px] bg-foreground/[0.055]">
        <span
          className={cn('absolute inset-y-0 left-0 rounded-[2px]', neg ? 'bg-bear/70' : 'bg-bull/70')}
          style={{ width: `${Math.max(pct, 0.6)}%` }}
        />
      </span>
      <span className={cn('text-right font-mono tabular-nums', neg ? 'text-bear' : 'text-foreground')}>
        {sgn(z.ew, 2)}
      </span>
      <span className="text-right font-mono tabular-nums text-sky-700">{sgn(z.hs, 2)}</span>
      <span className="text-right font-mono tabular-nums text-muted">{z.hit}%</span>
    </div>
  )
}

/** 落点轨迹：横轴 -10..+10 日，纵轴 0..100% 广度。 */
function Spark({ pts, tone }: { pts: Array<[number, number]>; tone: 'ok' | 'warn' | 'danger' | 'muted' }) {
  const W = 260, H = 74, P = 6
  const x = (k: number) => P + ((k + 10) / 20) * (W - P * 2)
  const y = (v: number) => P + (1 - v / 100) * (H - P * 2)
  const d = pts.map(([k, v], i) => `${i === 0 ? 'M' : 'L'}${x(k).toFixed(1)},${y(v).toFixed(1)}`).join(' ')
  const last = pts[pts.length - 1]
  const col = tone === 'ok' ? '#2f6fb3' : tone === 'warn' ? '#c8342f' : '#6b6b73'
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="h-[74px] w-full" role="presentation">
      <line x1={P} y1={y(50)} x2={W - P} y2={y(50)} stroke="currentColor" strokeWidth="1" className="text-border" />
      <line x1={x(0)} y1={P} x2={x(0)} y2={H - P} stroke="#d9720a" strokeWidth="1" strokeDasharray="3 3" />
      <path d={d} fill="none" stroke={col} strokeWidth="2" strokeLinejoin="round" />
      <circle cx={x(last[0])} cy={y(last[1])} r="2.8" fill={col} />
      <text x={x(-10) + 1} y={H - 1} fontSize="9" fill="currentColor" className="text-muted">T−10</text>
      <text x={x(0) - 10} y={H - 1} fontSize="9" fill="#d9720a">冲击</text>
      {pts.some(p => p[0] >= 10) && (
        <text x={W - P - 16} y={H - 1} fontSize="9" fill="currentColor" className="text-muted">T+10</text>
      )}
    </svg>
  )
}

export function Structure({
  block, loading,
}: {
  block?: NarrativeStructure
  loading: boolean
}) {
  const b = block
  const m = b?.metrics
  const v = m?.above20_pct ?? 0
  const d5 = m?.d5_pp ?? m?.d_above_pp ?? 0
  const d20 = m?.r60_pct ?? 0
  const level = v < 20 ? '低位' : v < 35 ? '中位' : v < 70 ? '高位' : '极高位'
  const trend = d5 > 5 ? '急涨' : d5 > 1 ? '反弹' : d5 < -3 ? '回落' : '横盘'
  const [pLo, pHi] = effectiveCap(v, d5, b?.position_cap_pct)
  const action = v < 15 ? (d5 > 5 ? '试仓' : '回避') : v < 35 ? '等确认' : v < 50 ? '回避' : '持有'
  const cur = zoneOf(v)
  const hasShock = b && b.state && b.state !== 'none'

  // 九档状态图：柱 = 全A等权（红正绿负），线 = 沪深300。数据是冻结的九档，这里只做可视化。
  const axis = useAxis()
  const zoneOption: EChartsOption = {
    grid: { left: 6, right: 6, top: 30, bottom: 6, containLabel: true },
    tooltip: { trigger: 'axis', valueFormatter: (v) => `${v}%` },
    legend: {
      data: ['全A等权', '沪深300'],
      top: 0,
      textStyle: { color: axis.axisText, fontSize: 11 },
      itemWidth: 14,
      itemHeight: 8,
    },
    xAxis: {
      type: 'category',
      data: STATE_ZONES.map(z => `${z.zone}%`),
      axisLabel: { color: axis.axisText, fontSize: 10 },
      axisLine: { lineStyle: { color: axis.axisLine } },
      axisTick: { show: false },
    },
    yAxis: {
      type: 'value',
      axisLabel: { color: axis.axisText, fontSize: 10, formatter: '{value}%' },
      splitLine: { lineStyle: { color: axis.axisLine } },
    },
    series: [
      {
        name: '全A等权',
        type: 'bar',
        data: STATE_ZONES.map(z => ({
          value: +z.ew.toFixed(2),
          itemStyle: { color: z.ew >= 0 ? axis.barUp : axis.barDown, opacity: 0.9 },
        })),
        barMaxWidth: 20,
      },
      {
        name: '沪深300',
        type: 'line',
        data: STATE_ZONES.map(z => +z.hs.toFixed(2)),
        symbol: 'circle',
        symbolSize: 5,
        lineStyle: { color: axis.barFocus, width: 2 },
        itemStyle: { color: axis.barFocus },
      },
    ],
  }

  const headline =
    !b?.ok ? '结构块不可用'
      : hasShock
        ? `${level}${trend}：${pLo === pHi ? `${pLo}%` : `${pLo}–${pHi}%`} 仓位，等广度走出这一档。`
        : `${level}${trend}：没有新冲击，按当前位置配 ${pLo === pHi ? `${pLo}%` : `${pLo}–${pHi}%`}。`

  const body =
    !b?.ok ? (b?.error ?? '接口未返回')
      : hasShock
        ? `冲击在 ${b.shock_date?.slice(5) ?? '—'}（距今天 ${b.days_since ?? 0} 个交易日）。${
          b.state === 'confirmed' ? '三日确认已过，但净窗口 p=0.10，它只把止损上移，不构成加仓依据。'
            : b.state === 'failed' ? '三日未跟上：按规则退出，不等下一根阳线。'
              : b.state === 'exited' ? `已退出（${b.exit_reason ?? '规则触发'}），等下一次冲击。`
                : `还没到第 3 天收盘（约 ${b.confirm?.date_approx?.slice(5) ?? '—'}）。先按上限持有，别提前加；止损 ${b.confirm?.stop_below?.toFixed(1) ?? '—'}。`
        }`
        : '当前没有满足条件的冲击。状态表每天都有效，不需要等事件。'

  return (
    <Section
      id="structure"
      no="零"
      title="现在在什么位置，该配多少"
      first
      asOf={b?.as_of ?? undefined}
      source={`${STATE_META.sample} · 条件=当日 MA20 上方占比 · 标签=未来 20 日（零重叠）· 沪深300 开盘价口径`}
      lead={
        <>
          2024-09-24 和 2026-11-27 的六十日期望几乎一样（<span className="font-mono tabular-nums text-foreground">+8.1%</span> vs{' '}
          <span className="font-mono tabular-nums text-foreground">+8.3%</span>），区别只在路径。
          所以这一节不问「这次是真是假」，只问<span className="text-foreground">广度在哪一档</span>——
          中间段是两端的五分之一，高位不因涨多了减仓。
        </>
      }
    >
      {loading ? (
        <Empty text="正在读取状态…" />
      ) : !b?.ok ? (
        <Empty text={`结构块不可用：${b?.error ?? '接口未返回'}`} />
      ) : (
        <>
          <div className="mt-6 flex flex-wrap items-end justify-between gap-x-10 gap-y-5 border-b border-border pb-6">
            <div className="min-w-0 max-w-[52em]">
              <Tag tone={action === '持有' ? 'ok' : action === '试仓' ? 'warn' : 'muted'}>{action}</Tag>
              <p className="mt-2.5 text-[22px] font-medium leading-[1.4] tracking-[-0.01em] text-foreground">
                {headline}
              </p>
              <p className="mt-2 max-w-[46em] text-[13px] leading-[1.75] text-secondary">{body}</p>
            </div>
            <div className="shrink-0 border-l border-border pl-4 lg:pl-6">
              <div className="text-[11px] tracking-[0.12em] text-muted">建议仓位</div>
              <div className="mt-1 font-mono text-[44px] font-medium leading-none tabular-nums text-foreground">
                {pLo === pHi ? `${pLo}%` : `${pLo}–${pHi}%`}
              </div>
              <p className="mt-2 max-w-[17em] text-[11px] leading-[1.7] text-muted">
                上限，不是目标。升级：连续 3 日 ≥35% 才加；降级：跌破 15% 清。
              </p>
            </div>
          </div>

          <StatGrid
            cols={4}
            items={[
              { k: '广度', v: `${v.toFixed(1)}%`, d: `MA20 上方 · 区间 ${cur?.zone ?? '—'}%` },
              { k: '5 日变化', v: `${sgn(d5)}pp`, d: trend === '急涨' ? '短期强，但位置仍低' : trend === '回落' ? '还在往下，别接' : '方向不明' },
              { k: '同档 20 日（沪深300）', v: `${sgn(cur?.hs, 2)}%`, d: cur ? `命中 ${cur.hit}% · ${cur.n} 天` : '—' },
              { k: '沪深300 近 60 日', v: `${sgn(d20)}%`, d: '指数自身的趋势，不作主判据' },
            ]}
          />

          <div className="mt-9">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <div className="text-[12px] font-medium text-foreground">九档：当日广度 → 未来 20 日</div>
              <div className="font-mono text-[10px] tabular-nums text-muted">
                柱=全A等权（不可交易） · 蓝字=沪深300 · 末列=命中
              </div>
            </div>
            <div className="mt-3 border-t border-border pt-2">
              {STATE_ZONES.map(z => (
                <ZoneRow key={z.zone} z={z} cur={z.zone === cur?.zone} />
              ))}
            </div>
            <div className="mt-2.5 flex flex-wrap gap-x-6 gap-y-1 text-[11px] text-muted">
              <span>低位 &lt;20%：{STATE_META.lowShare}% 时间</span>
              <span>中间 20–50%：{STATE_META.midShare}% 时间，期望 0.0–1.1%</span>
              <span>高位 ≥50%：{STATE_META.highShare}% 时间</span>
            </div>
            <div className="mt-5">
              <ChartCard
                title="九档：当日广度 → 未来 20 日"
                hint="柱=全A等权（红正绿负）· 蓝线=沪深300"
              >
                <Chart option={zoneOption} height={230} />
              </ChartCard>
            </div>
          </div>

          <div className="mt-9 grid gap-x-10 gap-y-7 lg:grid-cols-2">
            {STATE_CASES.map(c => (
              <div key={c.key} className="border-t border-border pt-4">
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <div className="text-[13px] font-medium text-foreground">
                    {c.date} · {c.label}
                  </div>
                  <Tag tone={c.tone}>落点 {c.level}%</Tag>
                </div>
                <div className="mt-2">
                  <Spark pts={c.path} tone={c.tone} />
                </div>
                <div className="mt-1.5 grid grid-cols-3 gap-x-3 font-mono text-[11px] tabular-nums text-muted">
                  <span>5 日 <span className="text-foreground">{sgn(c.d5)}pp</span></span>
                  <span>20 日 <span className="text-foreground">{sgn(c.r20)}%</span></span>
                  <span>60 日 <span className="text-foreground">{sgn(c.r60)}%</span></span>
                </div>
                <div className="mt-2 text-[12px] leading-[1.7] text-secondary">{c.note}</div>
                <div className="mt-1 font-mono text-[10px] tabular-nums text-muted">
                  同格 n={c.n} · 60 日命中 {c.hit}%
                </div>
              </div>
            ))}
          </div>

          <div className="mt-9">
            <div className="text-[12px] font-medium text-foreground">但它不能每天用</div>
            <DataTable
              cols={[
                { head: '规则', w: '34%', render: r => <span className="text-[12px] text-foreground">{r.name}</span> },
                { head: 'CAGR', align: 'right', render: r => <span className={cn('font-mono text-[12px] tabular-nums', r.tone === 'warn' ? 'text-warning' : '')}>{r.cagr.toFixed(2)}%</span> },
                { head: '最大回撤', align: 'right', render: r => <span className="font-mono text-[12px] tabular-nums">{r.dd.toFixed(1)}%</span> },
                { head: 'Sharpe', align: 'right', render: r => <span className="font-mono text-[12px] tabular-nums">{r.sharpe.toFixed(2)}</span> },
                { head: '均仓', align: 'right', render: r => <span className="font-mono text-[11px] tabular-nums text-muted">{r.avgPos}%</span> },
                { head: '2014 后', align: 'right', render: r => <span className="font-mono text-[11px] tabular-nums text-muted">{r.y14.toFixed(2)}% <span className="text-[10px]">/ bh {r.y14bh.toFixed(2)}%</span></span> },
                { head: '说明', render: r => <span className="text-[11px] leading-[1.6] text-muted">{r.note}</span> },
              ]}
              rows={STATE_BACKTEST}
              rowKey={r => r.name}
              minWidth={880}
              dense
              reason="日频、次日生效、未计成本。开关式年换手 16.8×，双边 20bp 后 CAGR 0.82%、30bp 为负；2014 后跑输买入持有，所以它只能用于事件日定仓，不能每天照着调。"
            />
          </div>

          <Note tone="warn" label="三条会改变结论的东西">
            <p>
              <span className="text-foreground">一、两个分档口径符号相反。</span>
              「冲击 ∩ 前日广度 &lt;15%」n=15，60 日 −4.20%；「冲击 ∩ 当日 15–35%」n=11，60 日 +4.29%。
              t 都小于 1，所以当前这类事件只给 25–35%，不给 70%。
            </p>
            <p className="mt-1.5">
              <span className="text-foreground">二、三日确认不是加仓理由。</span>
              确认条件与「20 日为正」共享 3 天；剔掉后沪深300 差 +1.9pp、p=0.10，
              8 个特征联合 LOO AUC 0.49。它只用来上移止损。
            </p>
            <p className="mt-1.5">
              <span className="text-foreground">三、高位不减仓。</span>
              广度 ≥70% 的 20 日 +3.62%、命中 67%（n=1545），60 日 +8.09%。
              「涨多了要回调」在数据上不成立——跌破 35% 才是减仓信号。
            </p>
          </Note>

          <div className="mt-9">
            <div className="text-[12px] font-medium text-foreground">杀死条件：四条，写在这里就不用再争</div>
            <DataTable
              cols={[
                { head: '#', w: '44px', render: r => <span className="font-mono text-[11px] text-muted">{r.id}</span> },
                { head: '待检验的说法', w: '28%', render: r => <span className="text-[12px] text-foreground">{r.claim}</span> },
                { head: '看到什么就认它死', render: r => <span className="text-[12px] leading-[1.7] text-secondary">{r.kill}</span> },
              ]}
              rows={[...STATE_KILL]}
              rowKey={r => r.id}
              minWidth={720}
            />
          </div>

          <div className="mt-5 text-[11px] leading-[1.8] text-muted">
            状态表不随当日持仓变化，只随广度更新。口径与样本见 docs/structural-reversal.md；
            「真假」不是收益概念——两个落点的 60 日期望差 0.18pp，在噪声内。
          </div>
        </>
      )}
    </Section>
  )
}
