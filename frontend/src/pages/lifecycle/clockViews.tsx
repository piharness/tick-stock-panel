/**
 * 生命周期页 · 三个价格时钟。
 *
 * 只回答一个问题：同一时刻，指数 / 对照指数 / 个股中位是不是在同一个状态。
 * 只读主 payload 已有字段，不新增数据源，不把政策或资金当假设。
 * 指数是市值加权的投影——指数与个股不同步时，先说清「哪个时钟在响」。
 */
import { CatBadge, StatStrip, SubHeading } from '@/components/ui'
import { fmtPct, fmtPctPoint } from '@/lib/format'
import { STATE_CN, STATE_TONE } from '@/lib/etfLifecycleState'
import type { LifecycleState } from '@/lib/api'

const CLOCK_STATES: LifecycleState[] = ['uptrend', 'top_forming', 'downtrend', 'bottom_forming', 'range']

type ClockCurrent = {
  state: LifecycleState
  state_label: string
  drawdown: number | null
  since_top_months: number | null
  cycle_no: number
}

export interface ClockInput {
  name: string
  as_of: string
  current: ClockCurrent
  peer?: { name: string; current: ClockCurrent | null } | null
  breadth?: {
    n: number
    median_dd: number
    share_below_25: number
    share_above_10: number
    as_of: string
  } | null
  stock_state?: {
    n: number
    shares: Record<LifecycleState, number | null>
    as_of: string
  } | null
}

export interface ClockRow {
  name: string
  state: LifecycleState
  stateLabel: string
  drawdown: number | null
  sinceTopMonths: number | null
  cycleNo: number
}

export interface StockClock {
  n: number
  medianDd: number
  shareBelow25: number
  shareAbove10: number
  dominantState: LifecycleState | null
  dominantLabel: string | null
  dominantShare: number | null
  asOf: string
}

export interface ClockSnapshot {
  index: ClockRow
  peer: ClockRow | null
  stocks: StockClock | null
  /** 指数 / 对照 / 个股中位是否至少有一个不在同一状态。 */
  divergence: boolean
}

export function clockSnapshot(d: ClockInput): ClockSnapshot {
  const row = (name: string, c: ClockCurrent): ClockRow => ({
    name,
    state: c.state,
    stateLabel: c.state_label,
    drawdown: c.drawdown,
    sinceTopMonths: c.since_top_months,
    cycleNo: c.cycle_no,
  })
  const index = row(d.name, d.current)
  const peer = d.peer?.current ? row(d.peer.name, d.peer.current) : null

  let stocks: StockClock | null = null
  if (d.stock_state && d.breadth) {
    const shares = d.stock_state.shares
    let dominant: LifecycleState | null = null
    let dominantShare: number | null = null
    for (const state of CLOCK_STATES) {
      const v = shares[state]
      if (v != null && (dominantShare == null || v > dominantShare)) {
        dominant = state
        dominantShare = v
      }
    }
    stocks = {
      n: d.breadth.n,
      medianDd: d.breadth.median_dd,
      shareBelow25: d.breadth.share_below_25,
      shareAbove10: d.breadth.share_above_10,
      dominantState: dominant,
      dominantLabel: dominant ? (STATE_CN[dominant] ?? null) : null,
      dominantShare,
      asOf: d.breadth.as_of,
    }
  }

  const stockDiverge = !!(stocks?.dominantState && stocks.dominantState !== index.state)
  const peerDiverge = !!(peer && peer.state !== index.state)
  return { index, peer, stocks, divergence: stockDiverge || peerDiverge }
}

const stateBadge = (state: LifecycleState | null, label: string | null) => {
  if (!state || !label) return null
  return <CatBadge tone={STATE_TONE[state] ?? 6} variant="soft">{label}</CatBadge>
}

const drawdownTone = (v: number | null): 'muted' | 'bear' | 'neutral' =>
  v == null ? 'muted' : v < 0 ? 'bear' : 'neutral'

/**
 * 判定页里的紧凑读数带。放在主状态描述之后、三条出路之前：
 * 先让读者看到「指数不是市场」，再看指数自己的三条出路。
 */
export function ThreeClocks({ d }: { d: ClockInput }) {
  const s = clockSnapshot(d)
  const index = s.index
  const peer = s.peer
  const stocks = s.stocks

  const parts: string[] = []
  if (peer && peer.state !== index.state) {
    parts.push(`${peer.name} 已「${peer.stateLabel}」，${index.name} 仍「${index.stateLabel}」`)
  }
  if (stocks?.dominantState && stocks.dominantState !== index.state && stocks.dominantLabel) {
    const share = stocks.dominantShare == null ? null : fmtPctPoint(stocks.dominantShare * 100, 0)
    parts.push(`个股中位占比最高的是「${stocks.dominantLabel}」${share ? `（${share}）` : ''}`)
  }

  const hasPeer = !!peer
  const hasStocks = !!stocks?.dominantState
  const summary = parts.length > 0
    ? `${hasPeer && hasStocks ? '三个时钟没有对齐' : '价格时钟没有对齐'}：${parts.join('；')}。指数是权重层的投影，别用单一指数替全市场做判断。`
    : hasPeer && hasStocks
      ? `三个价格时钟同向：${index.name}「${index.stateLabel}」、${peer.name}「${peer.stateLabel}」、个股中位「${stocks?.dominantLabel ?? '—'}」。指数仍是权重层的投影——同向不等于同一回事。`
      : `当前可比的价格时钟同向${hasPeer ? `（${peer.name}「${peer.stateLabel}」）` : ''}；${hasStocks ? '' : '个股广度缺失，'}指数仍是权重层的投影。`

  const dataDates = [
    `指数 ${d.as_of}`,
    d.breadth ? `广度 ${d.breadth.as_of}` : null,
    d.stock_state ? `个股状态 ${d.stock_state.as_of}` : null,
  ].filter(Boolean).join(' · ')

  return (
    <div className="mt-3" role="group" aria-label="三个价格时钟">
      <SubHeading right={<span>同一时刻 · 价格 / 状态</span>}>三个价格时钟：指数不是市场</SubHeading>
      <StatStrip
        cols={3}
        divider
        className="mt-2"
        items={[
          {
            label: (
              <span className="inline-flex items-center gap-1.5">
                {index.name}
                {stateBadge(index.state, index.stateLabel)}
              </span>
            ),
            value: fmtPct(index.drawdown, 1),
            tone: drawdownTone(index.drawdown),
            sub: `距顶 ${index.sinceTopMonths == null ? '—' : index.sinceTopMonths.toFixed(1)} 个月 · 第 ${index.cycleNo} 轮`,
            size: 'sm',
          },
          peer ? {
            label: (
              <span className="inline-flex items-center gap-1.5">
                {peer.name}
                {stateBadge(peer.state, peer.stateLabel)}
              </span>
            ),
            value: fmtPct(peer.drawdown, 1),
            tone: drawdownTone(peer.drawdown),
            sub: `距顶 ${peer.sinceTopMonths == null ? '—' : peer.sinceTopMonths.toFixed(1)} 个月 · 第 ${peer.cycleNo} 轮`,
            size: 'sm',
          } : {
            label: d.peer?.name ?? '对照指数',
            value: '—',
            tone: 'muted',
            sub: '对照指数状态缺失',
            size: 'sm',
          },
          stocks ? {
            label: (
              <span className="inline-flex items-center gap-1.5">
                个股中位
                {stateBadge(
                  stocks.dominantState,
                  stocks.dominantLabel && stocks.dominantShare != null
                    ? `${stocks.dominantLabel} ${fmtPctPoint(stocks.dominantShare * 100, 0)}`
                    : stocks.dominantLabel,
                )}
              </span>
            ),
            value: fmtPct(stocks.medianDd, 1),
            tone: drawdownTone(stocks.medianDd),
            sub: `跌超 25% ${fmtPctPoint(stocks.shareBelow25 * 100, 0)} · 仍在 −10% 内 ${fmtPctPoint(stocks.shareAbove10 * 100, 0)} · n=${stocks.n}`,
            size: 'sm',
          } : {
            label: '个股中位',
            value: '—',
            tone: 'muted',
            sub: '个股状态 / 广度缺失',
            size: 'sm',
          },
        ]}
      />
      <p className="mt-2 max-w-[76ch] text-meta leading-5 text-muted">{summary}</p>
      <p className="mt-1 text-label leading-5 text-muted">
        数据日：{dataDates}。这里只比较价格 / 状态；政策底、融资底、市场底是另一组时钟，不在本页模型内。
      </p>
    </div>
  )
}
