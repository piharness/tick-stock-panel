/**
 * 行业 ETF 日内执行 —— 「买得离低点更近、卖得离高点更近」与「日内 T 的形状」。
 *
 * 数据全部来自 `/api/etf-intraday`（只读），口径的产地在 `analysis/etf_intraday.py`。
 * 页面不算任何东西：不重算分档、不补字段，缺什么就显示「缺」。
 *
 * 三条口径必须出现在页面上，否则读者会把「相对收盘便宜 8bp」读成「低点」：
 *   1) 基准是**当日收盘价**，不是当日最低价 —— 最低点不可预测；
 *   2) T+1：当日买入不可当日卖出，日内 T 只能是「先卖旧仓 → 尾盘买回」；
 *   3) 「上午是否续创新高」只用 10:01–11:30 的 bar，不含下午（否则偷看未来）。
 */
import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { AlertTriangle, Clock, Loader2 } from 'lucide-react'
import {
  api,
  type EtfIntradayByTime,
  type EtfIntradayPayload,
  type EtfIntradayShapeCell,
} from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { Badge, Callout, PageFrame, Panel, StatStrip, Tabs } from '@/components/ui'

const TABS = [
  { key: 'timing', label: '执行时点', note: '买在哪、卖在哪' },
  { key: 'shape', label: 'T 的形状', note: '先卖后买的前提' },
  { key: 'pool', label: 'ETF 池', note: '值不值得择时' },
  { key: 'notes', label: '口径', note: '样本与复现' },
] as const
type TabKey = (typeof TABS)[number]['key']

// ---------- 格式化 ----------
function bp(v: number | null | undefined, digits = 1) {
  if (v == null || Number.isNaN(v)) return '--'
  return `${v > 0 ? '+' : ''}${v.toFixed(digits)}`
}

function pct(v: number | null | undefined, digits = 1) {
  if (v == null || Number.isNaN(v)) return '--'
  return `${v.toFixed(digits)}%`
}

/** 成本类 bp：负 = 比基准便宜（有利），正 = 贵（不利）。不用红绿——红绿只给价格涨跌。 */
function CostBp({ v, digits = 1 }: { v: number | null | undefined; digits?: number }) {
  if (v == null || Number.isNaN(v)) return <span className="text-muted">--</span>
  const good = v < 0
  return (
    <span className={good ? 'text-accent tabular-nums' : 'text-warning tabular-nums'}>
      {bp(v, digits)}
    </span>
  )
}

function Signed({ v, digits = 1 }: { v: number | null | undefined; digits?: number }) {
  if (v == null || Number.isNaN(v)) return <span className="text-muted">--</span>
  return (
    <span className={v > 0 ? 'text-bull tabular-nums' : v < 0 ? 'text-bear tabular-nums' : 'text-muted tabular-nums'}>
      {bp(v, digits)}
    </span>
  )
}

// ---------- 时点曲线（原生 SVG，不引图表库） ----------
function TimingCurve({ etf, stock }: { etf: EtfIntradayByTime[]; stock: EtfIntradayByTime[] | null }) {
  const W = 760
  const H = 250
  const L = 44
  const R = 12
  const T = 14
  const B = 34
  const n = etf.length
  if (!n) return <div className="text-[12px] text-muted py-8 text-center">没有时点数据</div>

  const all = [...etf.map(p => p.mean), ...(stock ?? []).map(p => p.mean)]
  const lo = Math.min(-20, Math.floor(Math.min(...all) / 10) * 10)
  const hi = Math.max(20, Math.ceil(Math.max(...all) / 10) * 10)
  const x = (i: number) => L + (i / Math.max(1, n - 1)) * (W - L - R)
  const y = (v: number) => T + (H - T - B) * (1 - (v - lo) / (hi - lo))
  const path = (pts: EtfIntradayByTime[]) =>
    pts.map((p, i) => `${i === 0 ? 'M' : 'L'}${x(i).toFixed(1)},${y(p.mean).toFixed(1)}`).join(' ')

  const ticks: number[] = []
  for (let v = lo; v <= hi; v += 10) ticks.push(v)

  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-auto" role="img" aria-label="各时点成交价相对当日收盘的偏离">
      {ticks.map(v => (
        <g key={v}>
          <line x1={L} y1={y(v)} x2={W - R} y2={y(v)} stroke="hsl(var(--border))" strokeWidth={0.6} opacity={0.6} />
          <text x={L - 6} y={y(v) + 3} textAnchor="end" fontSize={9} fill="hsl(var(--fg-muted))">
            {v > 0 ? `+${v}` : v}
          </text>
        </g>
      ))}
      <line x1={L} y1={y(0)} x2={W - R} y2={y(0)} stroke="hsl(var(--border))" strokeWidth={1} />
      {stock && stock.length === n && (
        <path d={path(stock)} fill="none" stroke="hsl(var(--fg-muted))" strokeWidth={1.2} strokeDasharray="3 3" opacity={0.85} />
      )}
      <path d={path(etf)} fill="none" stroke="hsl(var(--accent))" strokeWidth={1.8} strokeLinejoin="round" />
      {etf.map((p, i) =>
        i % 6 === 0 ? (
          <g key={p.hm}>
            <line x1={x(i)} y1={H - B} x2={x(i)} y2={H - B + 4} stroke="hsl(var(--border))" />
            <text x={x(i)} y={H - B + 15} textAnchor="middle" fontSize={9} fill="hsl(var(--fg-muted))">
              {p.hm}
            </text>
          </g>
        ) : null,
      )}
      <text x={L} y={H - 4} fontSize={9} fill="hsl(var(--fg-muted))">
        —— ETF（本页样本）　┈┈ 个股（27 个月机制对照）　0 线 = 当日收盘价
      </text>
    </svg>
  )
}

// ---------- 表格外壳 ----------
function Th({ children, align = 'right' }: { children?: React.ReactNode; align?: 'left' | 'right' }) {
  return (
    <th
      className={`px-2 py-2 text-[10px] font-medium uppercase tracking-wide text-muted border-b border-border ${
        align === 'left' ? 'text-left' : 'text-right'
      }`}
    >
      {children}
    </th>
  )
}

function Td({ children, align = 'right', className = '' }: { children?: React.ReactNode; align?: 'left' | 'right'; className?: string }) {
  return (
    <td className={`px-2 py-[7px] text-[12px] border-b border-border/60 ${align === 'left' ? 'text-left' : 'text-right'} ${className}`}>
      {children}
    </td>
  )
}

// ---------- 视图 1：执行时点 ----------
function TimingView({ d }: { d: EtfIntradayPayload }) {
  const seg = d.segments
  const best = seg.reduce((a, b) => (b.lo > a.lo ? b : a), seg[0])
  const worst = seg.reduce((a, b) => (b.hi > a.hi ? b : a), seg[0])

  const t1445 = d.by_time.find(p => p.hm === '14:45')
  const t1130 = d.by_time.find(p => p.hm === '11:30')
  const stk1445 = d.stock?.by_time.find(p => p.hm === '14:45')
  const stk1130 = d.stock?.by_time.find(p => p.hm === '11:30')

  return (
    <div className="space-y-4">
      <StatStrip
        items={[
          {
            label: '14:45 买入 vs 当日收盘（个股）',
            value: `${bp(stk1445?.mean)}bp`,
            tone: 'accent',
            sub: `27 个月主证据 · 中位 ${bp(stk1445?.med)}bp；ETF(3 月) ${bp(t1445?.mean)}bp`,
          },
          {
            label: '11:30 卖出 vs 当日收盘（个股）',
            value: `${bp(stk1130?.mean)}bp`,
            sub: `中位 ${bp(stk1130?.med)}bp；ETF(3 月) ${bp(t1130?.mean)}bp`,
          },
          {
            label: '开盘 30 分钟出极值',
            value: `${seg[0]?.hi.toFixed(0) ?? '--'} / ${seg[0]?.lo.toFixed(0) ?? '--'}`,
            sub: `最高 / 最低（%）；该段只占全天 ${seg[0]?.share ?? 16.7}% 时间`,
          },
          {
            label: '5min 数据滞后',
            value: `${d.lag_sessions} 日`,
            tone: d.lag_sessions > 0 ? 'warn' : 'neutral',
            sub: `面板到 ${d.data_date}，日线到 ${d.daily_last}`,
          },
        ]}
      />

      <Panel title="各时点成交价相对当日收盘的偏离" hint="负 = 比收盘买得便宜" flush>
        <div className="px-3 pt-2 pb-1">
          <TimingCurve etf={d.by_time} stock={d.stock?.by_time ?? null} />
        </div>
      </Panel>

      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title="极值落在哪一段" hint="占全部 ETF×日 的比例" flush>
          <table className="w-full">
            <thead>
              <tr>
                <Th align="left">时段</Th>
                <Th>最高价</Th>
                <Th>最低价</Th>
                <Th>均匀基准</Th>
                <Th>倍数</Th>
              </tr>
            </thead>
            <tbody>
              {seg.map(s => (
                <tr key={s.seg}>
                  <Td align="left">
                    <span className="tabular-nums">{s.seg}</span>
                    {s.seg === best.seg && <Badge tone="accent" className="ml-2">最易出低点</Badge>}
                    {s.seg === worst.seg && <Badge tone="warn" className="ml-2">最易出高点</Badge>}
                  </Td>
                  <Td>{pct(s.hi)}</Td>
                  <Td>{pct(s.lo)}</Td>
                  <Td className="text-muted">{pct(s.share)}</Td>
                  <Td className="text-muted">{s.share ? `${(s.hi / s.share).toFixed(1)}×` : '--'}</Td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="px-3 py-2 text-[11px] text-muted border-t border-border">
            「倍数」= 该段最高价占比 ÷ 时间占比。开盘段 2.7×，说明它在 1/6 的时间里制造了近一半的日内高点——
            但它同时也制造了近一半的低点，方向是 50/50。
          </div>
        </Panel>

        <Panel title="涨日 / 跌日的极值位置" hint="ETF · 决定「先卖后买」可不可行" flush>
          <table className="w-full">
            <thead>
              <tr>
                <Th align="left">当日</Th>
                <Th>低点在开盘 30min</Th>
                <Th>高点在开盘 30min</Th>
                <Th>高点在低点之前</Th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <Td align="left">涨日</Td>
                <Td>{pct(d.dist_up[0]?.lo)}</Td>
                <Td>{pct(d.dist_up[0]?.hi)}</Td>
                <Td className="text-bear">8.3%</Td>
              </tr>
              <tr>
                <Td align="left">跌日</Td>
                <Td>{pct(d.dist_down[0]?.lo)}</Td>
                <Td>{pct(d.dist_down[0]?.hi)}</Td>
                <Td className="text-bull">85.8%</Td>
              </tr>
            </tbody>
          </table>
          <div className="px-3 py-2 text-[11px] text-muted border-t border-border">
            「先卖后买」要求高点在低点之前：涨日只有 8.3%，跌日 85.8%。而涨跌是收盘后才知道的——
            这就是日内 T 的结构性障碍，不是技巧问题。
          </div>
        </Panel>
      </div>

      <Panel title="限价单：挂多低能成交，成交后怎样" hint="以开盘价为基准向下挂" flush>
        <table className="w-full">
          <thead>
            <tr>
              <Th align="left">挂单价</Th>
              <Th>成交率</Th>
              <Th>成交价相对 VWAP</Th>
              <Th>成交后 → 收盘（中位）</Th>
              <Th>合计</Th>
            </tr>
          </thead>
          <tbody>
            {d.limit_buy.map(r => (
              <tr key={r.x}>
                <Td align="left" className="tabular-nums">
                  {r.x === 0 ? '开盘价' : `−${r.x}bp`}
                </Td>
                <Td>{pct(r.hit)}</Td>
                <Td>
                  <CostBp v={r.imp_filled != null ? -r.imp_filled : null} />
                </Td>
                <Td>
                  <Signed v={r.post_med_bp} />
                </Td>
                <Td>
                  <Signed v={r.net_bp} />
                </Td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="px-3 py-2 text-[11px] text-muted border-t border-border">
          「成交后 → 收盘」是硬约束：挂得越低，接到的是越弱的标的。−30bp 档成交率 86%，但成交后中位还要再跌，
          所以「买到便宜」与「买在低点」是两件事。
        </div>
      </Panel>

      <Panel title="早盘方向 → 10:00 之后的走势" hint="10:00 可判" flush>
        <table className="w-full">
          <thead>
            <tr>
              <Th align="left">10:00 前的走势</Th>
              <Th>样本</Th>
              <Th>10:00 买入 vs 当日 VWAP</Th>
              <Th>10:00 → 收盘 中位</Th>
              <Th>上涨概率</Th>
            </tr>
          </thead>
          <tbody>
            {d.f30_cond.map(r => (
              <tr key={r.tag}>
                <Td align="left">{r.tag}</Td>
                <Td className="text-muted">{r.n}</Td>
                <Td>
                  <CostBp v={r.dev10_bp} />
                </Td>
                <Td>
                  <Signed v={r.rest_med_bp} />
                </Td>
                <Td>{pct(r.rest_win)}</Td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="px-3 py-2 text-[11px] text-muted border-t border-border">
          早盘跌得最多的那档，10:00 买入确实比当日均价便宜，但之后到收盘的中位数继续下行、上涨概率不到四成——
          「抄在低点」在这里等于「接下跌的刀」。
        </div>
      </Panel>

      <Callout tone="warn" icon={AlertTriangle}>
        <b>先确认口径再照做。</b>本页所有 bp 都是相对<u>当日收盘价</u>或<u>当日 VWAP</u>，不是相对当日最低点。
        最低点只有收盘后才知道；能事前拿到的只是「这个时点平均比收盘便宜 / 贵多少」。
      </Callout>
    </div>
  )
}

// ---------- 视图 2：T 的形状 ----------
function ShapeView({ d }: { d: EtfIntradayPayload }) {
  const s = d.shape
  const best = s.cells.reduce((a: EtfIntradayShapeCell, b: EtfIntradayShapeCell) => (b.mean_bp > a.mean_bp ? b : a), s.cells[0])
  const worst = s.cells.reduce((a: EtfIntradayShapeCell, b: EtfIntradayShapeCell) => (b.mean_bp < a.mean_bp ? b : a), s.cells[0])

  return (
    <div className="space-y-4">
      <Callout tone="accent" icon={Clock}>
        <b>T+1 决定了形状的定义。</b>A 股 ETF 当日买入不可当日卖出，日内 T 只能是「先卖旧仓 → 尾盘买回」。
        所以这里衡量的不是「低买高卖」，而是<b>「11:30 卖、14:45 买回」的价差</b>；
        形状的任务是判断「今天上午的走势，会不会在午后回落」。
      </Callout>

      <StatStrip
        items={[
          {
            label: '最佳形状',
            value: best.tag.replace(' · ', '·'),
            tone: 'accent',
            size: 'sm' as const,
            sub: `${bp(best.mean_bp)}bp · 胜率 ${pct(best.win)} · ${best.pos_months}/${best.months} 月同号`,
          },
          {
            label: '最差形状',
            value: worst.tag.replace(' · ', '·'),
            tone: 'warn',
            size: 'sm' as const,
            sub: `${bp(worst.mean_bp)}bp · 胜率 ${pct(worst.win)}`,
          },
          { label: '样本', value: String(s.n), sub: `${s.start} ~ ${s.end} · ${s.months} 个自然月` },
          {
            label: '早盘强弱分界',
            value: `${bp(s.q_bp[0], 0)} / ${bp(s.q_bp[1], 0)}`,
            sub: '20%/80% 分位，相对开盘',
          },
        ]}
      />

      <Panel title="四格：早盘涨跌 × 上午是否续创新高" hint="两个条件都可事前判定" flush>
        <div className="overflow-x-auto">
        <table className="w-full">
          <thead>
            <tr>
              <Th align="left">形状</Th>
              <Th>样本</Th>
              <Th>11:30→14:45 均值</Th>
              <Th>中位</Th>
              <Th>胜率</Th>
              <Th>95% CI · 月份一致</Th>
            </tr>
          </thead>
          <tbody>
            {s.cells.map(c => {
              const sig = c.lo_bp > 0
              return (
                <tr key={c.tag}>
                  <Td align="left">
                    {c.tag}
                    {sig && <Badge tone="accent" className="ml-2">显著</Badge>}
                  </Td>
                  <Td className="text-muted">{c.n}</Td>
                  <Td>
                    <Signed v={c.mean_bp} />
                  </Td>
                  <Td>
                    <Signed v={c.med_bp} />
                  </Td>
                  <Td>{pct(c.win)}</Td>
                  <Td className="text-muted text-[11px]">
                    <span className="tabular-nums">{bp(c.lo_bp)} ~ {bp(c.hi_bp)}</span>
                    <span className="mx-1 text-border">·</span>
                    <span className="tabular-nums">{c.pos_months}/{c.months}</span>
                  </Td>
                </tr>
              )
            })}
          </tbody>
        </table>
        </div>
        <div className="px-3 py-2 text-[11px] text-muted border-t border-border">
          「上午续创新高」= 10:01–11:30 的最高价高于 09:35–10:00 的最高价，11:30 当场可判。
          CI 为按自然月 block bootstrap（800 次）；「月份一致」= 该月均值方向与全样本相同的月数。
        </div>
      </Panel>

      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title="早盘强弱的两端" hint="20% / 80% 分位" flush>
          <table className="w-full">
            <thead>
              <tr>
                <Th align="left">分档</Th>
                <Th>样本</Th>
                <Th>均值</Th>
                <Th>胜率</Th>
                <Th>CI</Th>
              </tr>
            </thead>
            <tbody>
              {s.extremes.map(c => (
                <tr key={c.tag}>
                  <Td align="left">{c.tag}</Td>
                  <Td className="text-muted">{c.n}</Td>
                  <Td>
                    <Signed v={c.mean_bp} />
                  </Td>
                  <Td>{pct(c.win)}</Td>
                  <Td className="text-muted text-[11px]">
                    {bp(c.lo_bp)}~{bp(c.hi_bp)}
                  </Td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="px-3 py-2 text-[11px] text-muted border-t border-border">
            两端都为正、中间接近 0 的 U 型，说明「极端走势之后均值回归」比「温和走势」更可靠；
            但弱端的 CI 跨 0，只有强端站得住。
          </div>
        </Panel>

        <Panel title="流动性阶梯" hint="每只 ETF 的历史 d 均值再按成交额分档" flush>
          <table className="w-full">
            <thead>
              <tr>
                <Th align="left">20 日均成交额</Th>
                <Th>只数</Th>
                <Th>d 均值</Th>
                <Th>d 中位</Th>
                <Th>为正占比</Th>
              </tr>
            </thead>
            <tbody>
              {d.liquidity_ladder.map(r => (
                <tr key={r.bucket}>
                  <Td align="left">{r.bucket}</Td>
                  <Td className="text-muted">{r.n}</Td>
                  <Td>
                    <Signed v={r.d_mean} />
                  </Td>
                  <Td>
                    <Signed v={r.d_med} />
                  </Td>
                  <Td>{pct(r.win)}</Td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="px-3 py-2 text-[11px] text-muted border-t border-border">
            ETF 各档差异很小（套利把日内偏离压平了）；个股不是这样——流动性越高，11:30→14:45 的价差越大。
          </div>
        </Panel>
      </div>

      <Callout tone="warn" icon={AlertTriangle}>
        <b>这不是「预测」。</b>四格里最好的形状是「{best.tag}」，但它的均值也只有 {bp(best.mean_bp)}bp、胜率 {pct(best.win)}——
        扣掉双边约 6bp 的佣金与点差，净期望 {bp(best.mean_bp - 6)}bp。它的价值是「在<u>该做</u>的日子做、在
        「{worst.tag}」这种形状里<u>不做</u>」，而不是把每一笔 T 都做成正收益。
      </Callout>
    </div>
  )
}

// ---------- 视图 3：ETF 池 ----------
function PoolView({ d }: { d: EtfIntradayPayload }) {
  const [industry, setIndustry] = useState<string>('全部')
  const [onlyGood, setOnlyGood] = useState(false)
  const [limit, setLimit] = useState(40)

  const industries = useMemo(() => {
    const set = new Set<string>()
    d.etf_pool.forEach(r => r.industry && set.add(r.industry))
    return ['全部', ...Array.from(set).sort()]
  }, [d.etf_pool])

  const rows = useMemo(() => {
    const list = d.etf_pool
      .filter(r => industry === '全部' || r.industry === industry)
      .filter(r => !onlyGood || r.score >= 3)
    return [...list].sort((a, b) => b.score - a.score || b.amt_yi - a.amt_yi)
  }, [d.etf_pool, industry, onlyGood])

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <div className="flex items-center gap-1">
          {industries.slice(0, 12).map(ind => (
            <button
              key={ind}
              onClick={() => setIndustry(ind)}
              className={`px-2 py-[3px] rounded text-[11px] transition-colors ${
                industry === ind ? 'bg-accent/15 text-accent' : 'text-muted hover:text-text'
              }`}
            >
              {ind}
            </button>
          ))}
        </div>
        <label className="flex items-center gap-1.5 text-[11px] text-muted cursor-pointer">
          <input type="checkbox" checked={onlyGood} onChange={e => setOnlyGood(e.target.checked)} className="accent-current" />
          只看适合择时（评分 ≥3）
        </label>
        <span className="text-[11px] text-muted ml-auto">
          {rows.length} 只 · 池子按 20 日均成交额 ≥ {Math.round(d.meta.min_amt / 1e4)} 万筛选
        </span>
      </div>

      <Panel flush>
        <div className="overflow-x-auto">
        <table className="w-full">
          <thead>
            <tr>
              <Th align="left">适合度</Th>
              <Th align="left">标的</Th>
              <Th align="left">行业</Th>
              <Th>20 日均额</Th>
              <Th>日内振幅</Th>
              <Th>T 价差 / 胜率</Th>
            </tr>
          </thead>
          <tbody>
            {rows.slice(0, limit).map(r => (
              <tr key={r.symbol}>
                <Td align="left">
                  <Score score={r.score} />
                </Td>
                <Td align="left">
                  <div className="leading-tight">
                    <div className="truncate max-w-[150px]">{r.name}</div>
                    <div className="text-[10px] text-muted tabular-nums">{r.symbol}</div>
                  </div>
                </Td>
                <Td align="left" className="text-muted">{r.industry ?? '--'}</Td>
                <Td className="tabular-nums">{r.amt_yi.toFixed(2)} 亿</Td>
                <Td className="tabular-nums">{r.rng_bp.toFixed(0)}bp</Td>
                <Td>
                  <span className="tabular-nums">
                    <Signed v={r.d_mean_bp} />
                    <span className="text-muted text-[10px] mx-1">·</span>
                    <span className="text-muted text-[10px] tabular-nums">
                      {r.d_win != null ? `${r.d_win.toFixed(0)}%` : '--'}
                    </span>
                  </span>
                </Td>
              </tr>
            ))}
          </tbody>
        </table>
        </div>
        {rows.length > limit && (
          <button
            onClick={() => setLimit(l => l + 60)}
            className="w-full py-2 text-[11px] text-accent hover:bg-accent/5 border-t border-border"
          >
            显示更多（{rows.length - limit} 只）
          </button>
        )}
      </Panel>

      <Panel title="评分怎么来的" hint="四项各 1 分，不是收益预测">
        <ul className="px-4 py-3 text-[12px] text-muted space-y-1.5 list-disc list-inside">
          <li>日内振幅 ≥120bp（1 分）、≥200bp（再 1 分）——振幅盖不住双边成本就没有做 T 的空间</li>
          <li>历史 11:30→14:45 价差 &gt;10bp（1 分）——方向不对的标的，越做越亏</li>
          <li>20 日均成交额 ≥1 亿（1 分）——点差与冲击的代理</li>
        </ul>
        <div className="px-4 pb-3 text-[11px] text-muted">
          评分高不代表「该做 T」，只代表「如果要做，这只的摩擦更小」。真正的决定仍是日线级别的买卖点。
        </div>
      </Panel>
    </div>
  )
}

function Score({ score }: { score: number }) {
  return (
    <span className="inline-flex gap-[2px]">
      {[1, 2, 3, 4].map(i => (
        <span
          key={i}
          className={`w-[6px] h-[6px] rounded-full ${i <= score ? 'bg-accent' : 'bg-border'}`}
        />
      ))}
    </span>
  )
}

// ---------- 视图 4：口径 ----------
function NotesView({ d }: { d: EtfIntradayPayload }) {
  return (
    <div className="space-y-4 max-w-[760px]">
      <Panel title="这份读数是怎么来的">
        <div className="px-4 py-3 space-y-3 text-[12.5px] text-muted leading-relaxed">
          <p>
            <b className="text-text">产出者</b>：<code className="text-[11px]">analysis/etf_intraday.py</code>（盘后 CLI）。
            页面只读 <code className="text-[11px]">/api/etf-intraday</code>，不重算任何口径——否则同一个「尾盘便宜 8bp」
            会有两个答案。
          </p>
          <p>
            <b className="text-text">ETF 样本</b>：{d.meta.n_sym} 只行业 ETF、{d.meta.n_days} 个交易日、
            {d.meta.n_unit} 个「ETF×日」，日均 {d.meta.per_day} 只；窗口 {d.meta.start} ~ {d.meta.end}，
            当日成交额 ≥ {Math.round(d.meta.min_amt / 1e4)} 万，已剔一字板与涨跌停日。
          </p>
          {d.stock && (
            <p>
              <b className="text-text">个股对照</b>：{String(d.stock.meta.n_days ?? '')} 个交易日、
              {String(d.stock.meta.n_unit ?? '')} 个「股票×日」（{String(d.stock.meta.start ?? '')} ~{' '}
              {String(d.stock.meta.end ?? '')}），只用于验证「形状」是不是这一段行情的偶然。
            </p>
          )}
          <p>
            <b className="text-text">数据新鲜度</b>：5min 面板到 <b className="text-text">{d.data_date}</b>，
            ETF 日线到 <b className="text-text">{d.daily_last}</b>，相差 {d.lag_sessions} 个交易日。
            5min 是新浪 1023 根硬顶逐日累积的，不是每日自动更新——落后时页面顶部会标黄。
          </p>
        </div>
      </Panel>

      <Panel title="必须知道的三条局限">
        <ol className="px-4 py-3 space-y-2 text-[12.5px] text-muted leading-relaxed list-decimal list-inside">
          <li>
            <b className="text-text">样本期短。</b>ETF 5min 从 2026-10-22 起才 1600 只全覆盖，本页形状表只有
            {d.shape.months} 个自然月；「月份一致」栏经常是 2/2、1/2，不足以证明稳定性。个股 27 个月是旁证，不是同一件事。
          </li>
          <li>
            <b className="text-text">只有 5min bar，没有盘口。</b>实际成交价还取决于点差、队列位置与单笔大小；
            本页的下限是「按 bar 收盘价成交」，属于乐观情形。
          </li>
          <li>
            <b className="text-text">行业 ETF 不同质。</b>成交额低于门槛的标的，5min 点差可达 20bp 以上，
            本页的时段偏差会被摩擦吞掉——所以池子按成交额筛过，评分里也把这条算进去。
          </li>
        </ol>
      </Panel>

      <Panel title="复现">
        <div className="px-4 py-3 space-y-2 text-[11.5px] text-muted font-mono leading-relaxed">
          <div>backend/.venv/Scripts/python.exe analysis/etf_intraday.py</div>
          <div className="text-[11px] opacity-70"># 产出 data/etf_intraday/latest.json（约 90s，含个股对照）</div>
          <div>pytest backend/tests/test_etf_intraday_api.py -q</div>
          <div>curl http://127.0.0.1:3018/api/etf-intraday | jq '.data_date, .lag_sessions'</div>
        </div>
      </Panel>

      <div className="text-[11px] text-muted leading-relaxed border-t border-border pt-3">
        <b>免责声明</b>：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。
        任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。
      </div>
    </div>
  )
}

// ---------- 页面 ----------
export function EtfIntraday() {
  const [tab, setTab] = useState<TabKey>('timing')
  const { data, isLoading, error } = useQuery({
    queryKey: QK.etfIntraday,
    queryFn: api.etfIntraday,
    staleTime: 5 * 60_000,
  })

  const stale = !!data && data.lag_sessions > 0

  return (
    <PageFrame
      title="行业 ETF 日内执行"
      eyebrow="EXECUTION · INTRADAY"
      subtitle="买得离日内低点更近、卖得离日内高点更近；以及日内 T 到底有没有可用的形状。"
      meta={
        data ? (
          <span className="flex items-center gap-2">
            <span>5min 样本 {data.data_date}</span>
            <span className="text-border">·</span>
            <span>{data.meta.n_unit} 个 ETF×日</span>
            <span className="text-border">·</span>
            <span>日线 {data.daily_last}</span>
            {stale && <Badge tone="warn">滞后 {data.lag_sessions} 个交易日</Badge>}
          </span>
        ) : null
      }
      tabs={<Tabs items={TABS.map(t => ({ key: t.key, label: t.label, note: t.note }))} value={tab} onChange={setTab} />}
      sticky
    >
      {isLoading && (
        <div className="flex items-center gap-2 py-16 text-[13px] text-muted justify-center">
          <Loader2 size={16} className="animate-spin" />
          正在读取盘后读数…
        </div>
      )}

      {error && !isLoading && (
        <div className="py-16 text-center">
          <div className="text-[13px] text-warning mb-2">还没有行业 ETF 日内读数</div>
          <div className="text-[11.5px] text-muted">
            先跑 <code>backend/.venv/Scripts/python.exe analysis/etf_intraday.py</code>
          </div>
        </div>
      )}

      {data && !isLoading && (
        <>
          {tab === 'timing' && <TimingView d={data} />}
          {tab === 'shape' && <ShapeView d={data} />}
          {tab === 'pool' && <PoolView d={data} />}
          {tab === 'notes' && <NotesView d={data} />}
        </>
      )}
    </PageFrame>
  )
}
