/**
 * 行业 ETF 决策台 —— 「今天买不买 → 怎么买 → 拿着 → 行业地图」一条线走完。
 *
 * 2026-12-03 重构：吸收 /handbook（机会雷达）的每日扫描与 /library（策略图书馆）的
 * 核心结论，两者从侧栏移除、旧链接重定向到本页锚点。页面只读 `/api/etf-intraday`，
 * 分层规则、恢复统计、半仓网格全部由 `analysis/etf_intraday.py` 产出，页面不重算。
 *
 * 三条口径必须留在页面上：
 *   1) 位置门槛按「趋势 × 周期」象限分，不是全行业一条线（这是对原 F1 的修正）；
 *   2) T+1：日内 T 只能是「先卖旧仓 → 尾盘买回」；
 *   3) 「研究快照」不是每日数据：恢复统计与半仓网格来自 _diag_*.py，不随行情更新。
 */
import { Fragment, useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { AlertTriangle, Clock, Loader2 } from 'lucide-react'
import {
  api,
  type EtfIntentRow,
  type EtfIntradayIndD,
  type EtfIntradayMapRow,
  type EtfIntradayPayload,
  type EtfIntradayShapeCell,
  type PaperOverview,
} from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { Badge, Callout, PageFrame, Panel, StatStrip, Tabs } from '@/components/ui'
import { StockPreviewDialog } from '@/components/StockPreviewDialog'
import { TimingDeviationChart } from '@/components/TimingDeviationChart'

const TABS = [
  { key: 'today', label: '今天', note: '有哪些候选' },
  { key: 'timing', label: '怎么买', note: '时点与仓位' },
  { key: 'shape', label: '拿着', note: '做 T 的形状' },
  { key: 'map', label: '行业地图', note: '趋势 × 周期' },
  { key: 'notes', label: '口径', note: '样本与证伪' },
] as const
type TabKey = (typeof TABS)[number]['key']

// 深链（旧 /handbook、/library 书签会带 hash 重定向过来）→ 视图。
const TAB_HASHES: Record<string, TabKey> = Object.fromEntries(
  TABS.map(t => [t.key, t.key]),
) as Record<string, TabKey>

function tabFromHash(): TabKey {
  const h = window.location.hash.replace(/^#/, '')
  return TAB_HASHES[h] ?? (h ? 'notes' : 'today')
}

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
  return (
    <span className={v < 0 ? 'text-accent tabular-nums' : 'text-warning tabular-nums'}>{bp(v, digits)}</span>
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

const BUCKET_TONE: Record<string, 'accent' | 'warn' | 'danger' | undefined> = {
  核心: 'accent', 卫星: undefined, 观察: 'warn', 禁入: 'danger',
}

// ---------- 表格外壳 ----------
function Th({ children, align = 'right' }: { children?: React.ReactNode; align?: 'left' | 'right' }) {
  return (
    <th className={`px-2 py-2 text-[10px] font-medium uppercase tracking-wide text-muted border-b border-border ${align === 'left' ? 'text-left' : 'text-right'}`}>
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

// ---------- 趋势 × 周期散点 ----------
function Scatter({ rows }: { rows: EtfIntradayMapRow[] }) {
  const W = 760, H = 340, L = 52, R = 18, T = 18, B = 46
  if (!rows.length) return <div className="text-[12px] text-muted py-8 text-center">没有行业数据</div>
  const xs = rows.map(r => r.trend_ann)
  const ys = rows.map(r => r.cyc)
  const xlo = Math.floor(Math.min(...xs) - 1), xhi = Math.ceil(Math.max(...xs) + 1)
  const ylo = Math.floor(Math.min(...ys) - 2), yhi = Math.ceil(Math.max(...ys) + 2)
  const x = (v: number) => L + ((v - xlo) / (xhi - xlo)) * (W - L - R)
  const y = (v: number) => T + (H - T - B) * (1 - (v - ylo) / (yhi - ylo))
  const color = (q: string) => q.startsWith('趋势↑')
    ? (q.endsWith('周期大') ? 'hsl(var(--cat-1))' : 'hsl(var(--cat-3))')
    : (q.endsWith('周期大') ? 'hsl(var(--cat-5))' : 'hsl(var(--cat-4))')
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-auto" role="img" aria-label="行业趋势与周期分布">
      {[0, 10, 20, 30].map(v => v >= ylo && v <= yhi ? (
        <g key={`y${v}`}>
          <line x1={L} y1={y(v)} x2={W - R} y2={y(v)} stroke="hsl(var(--border))" strokeWidth={0.6} opacity={0.55} />
          <text x={L - 6} y={y(v) + 3} textAnchor="end" fontSize={9} fill="hsl(var(--fg-muted))">{v}</text>
        </g>
      ) : null)}
      <line x1={x(0)} y1={T} x2={x(0)} y2={H - B} stroke="hsl(var(--border))" strokeWidth={1.2} strokeDasharray="4 3" />
      <line x1={L} y1={y(20)} x2={W - R} y2={y(20)} stroke="hsl(var(--border))" strokeWidth={1.2} strokeDasharray="4 3" />
      <text x={x(0) + 4} y={T + 10} fontSize={9} fill="hsl(var(--fg-muted))">趋势 = 0</text>
      <text x={W - R - 4} y={y(20) - 5} fontSize={9} fill="hsl(var(--fg-muted))" textAnchor="end">周期 = 20</text>
      {rows.map(r => (
        <g key={r.ind}>
          <circle cx={x(r.trend_ann)} cy={y(r.cyc)} r={5} fill={color(r.quad)} opacity={0.85} />
          <text x={x(r.trend_ann) + 8} y={y(r.cyc) + 3.5} fontSize={9.5} fill="hsl(var(--fg-secondary))">{r.ind}</text>
        </g>
      ))}
      <text x={(L + W - R) / 2} y={H - 8} textAnchor="middle" fontSize={9.5} fill="hsl(var(--fg-muted))">
        10 年对数趋势年化（%）→
      </text>
      <text x={12} y={T + 40} fontSize={9.5} fill="hsl(var(--fg-muted))" transform={`rotate(-90 12 ${T + 40})`}>
        周期波动（残差标准差）
      </text>
    </svg>
  )
}

// ---------- 意向表：主张 vs 事实 ----------
const INTENT_TONE: Record<string, 'accent' | 'warn' | 'danger' | undefined> = {
  open: 'accent', filled: 'accent', closed: undefined,
  invalidated: 'warn', expired: 'warn',
}
const INTENT_LABEL: Record<string, string> = {
  open: '未入场', filled: '已成交', closed: '已结案',
  invalidated: '已失效', expired: '已过期',
}

function IntentPanel({ rows, orphans }: {
  rows: EtfIntentRow[]
  orphans: { symbol: string; accounts: string[]; note: string }[]
}) {
  const active = rows.filter(r => r.state === 'open' || r.state === 'filled')
  return (
    <Panel title="策略主张（意向）" hint={`${rows.length} 条主张 · ${active.length} 条进行中`} flush>
      {rows.length === 0 ? (
        <div className="px-3 py-3 text-[12px] text-muted">
          还没有任何意向 —— 有「核心 / 卫星」候选且被扫描确认后才会建立。这是常态。
        </div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full">
            <thead>
              <tr>
                <Th align="left">行业</Th>
                <Th align="left">状态</Th>
                <Th>档</Th>
                <Th>已挂</Th>
                <Th>确认</Th>
                <Th>计划</Th>
                <Th>成交日</Th>
                <Th>浮盈</Th>
              </tr>
            </thead>
            <tbody>
              {rows.map(r => {
                const gap = r.seen_days - r.scan_count
                return (
                  <tr key={r.id}>
                    <Td align="left">{r.industry}</Td>
                    <Td align="left">
                      <Badge tone={INTENT_TONE[r.state]}>{INTENT_LABEL[r.state] ?? r.state}</Badge>
                      {r.paper_still_held && <Badge tone="warn" className="ml-1">超期未平</Badge>}
                    </Td>
                    <Td className="text-muted">{r.tier}</Td>
                    <Td className="tabular-nums">{r.seen_days} 日</Td>
                    <Td className="tabular-nums">
                      {r.scan_count}
                      {gap > 0 && <span className="ml-1 text-warning">(漏 {gap})</span>}
                    </Td>
                    <Td className="tabular-nums text-muted">{r.hold_days ? `${r.hold_days} 日` : '--'}</Td>
                    <Td className="tabular-nums text-muted">{r.fill_date ?? '--'}</Td>
                    <Td>{r.ret_pct == null ? <span className="text-muted">--</span> : <Signed v={r.ret_pct} />}</Td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
      {orphans.length > 0 && (
        <div className="px-3 py-2 text-[11px] text-warning border-t border-border">
          模拟盘有 ETF 持仓、但决策台没有对应意向：{orphans.map(o => o.symbol).join('、')}
          （人工下单或 auto_rules 建仓，未计入主张）。
        </div>
      )}
    </Panel>
  )
}

// ---------- 视图 1：今天 ----------
function TodayView({ d, holdings, paper, onPreview }: {
  d: EtfIntradayPayload
  holdings: Record<string, { codes: string[]; names: string[] }> | undefined
  paper: PaperOverview | undefined
  onPreview: (symbol: string, name?: string) => void
}) {
  const t = d.today
  const [open, setOpen] = useState<string | null>(null)
  const actionable = t.rows.filter(r => r.verdict === '核心' || r.verdict === '卫星')
  const held = useMemo(() => {
    const m = new Map<string, { pnl_pct: number; qty: number; avg_cost: number }>()
    for (const h of paper?.holdings ?? []) m.set(h.symbol, { pnl_pct: h.pnl_pct, qty: h.qty, avg_cost: h.avg_cost })
    return m
  }, [paper])
  const nHeld = held.size

  return (
    <div className="space-y-4">
      <StatStrip
        items={[
          { label: '核心仓（200 日）', value: String(t.counts['核心'] ?? 0), tone: 'accent', sub: '低波行业的高波时刻' },
          { label: '卫星仓（20 日）', value: String(t.counts['卫星'] ?? 0), sub: '产业周期，到期就走' },
          { label: '观察（位置不够）', value: String(t.counts['位置不够'] ?? 0), tone: 'muted', sub: '差一点点，不动手' },
          { label: '禁入 / 容量不够', value: `${t.counts['禁入'] ?? 0} / ${t.counts['容量不够'] ?? 0}`, tone: 'warn', sub: '趋势向下或装不下钱' },
        ]}
      />

      <Callout tone="accent" icon={Clock}>
        <b>今天（{t.asof ?? '--'}）有 {actionable.length} 个可下注。</b>
        位置门槛按象限分：核心仓 dd ≤ −30%、卫星仓 −50% &lt; dd ≤ −35%、观察仓 dd ≤ −45%。
        这不是原有的「一刀切 −35%~−50%」，而是按「跌的原因」定的——低波行业跌 35% 已经是冲击，高波行业跌 35% 只是周期中段。
        <span className="block mt-1 text-muted">
          执行状态读自模拟盘：当前 <b className="text-text">{nHeld}</b> 笔持仓
          {nHeld === 0 && '——今天还没入场，下表全部是「未执行」'}。
        </span>
      </Callout>

      <IntentPanel rows={d.intents.rows} orphans={d.intents.orphans} />

      <Panel title="可下注" hint="按档位 → 位置排序" flush>
        <div className="overflow-x-auto">
          <table className="w-full">
            <thead>
              <tr>
                <Th align="left">档</Th>
                <Th align="left">行业</Th>
                <Th>dd52</Th>
                <Th>vol 分位</Th>
                <Th>趋势 / 周期</Th>
                <Th>计划</Th>
                <Th>仓位</Th>
                <Th>状态</Th>
                <Th align="left">载体</Th>
              </tr>
            </thead>
            <tbody>
              {actionable.length === 0 && (
                <tr><td className="px-2 py-3 text-[12px] text-muted text-left" colSpan={9}>今天没有符合条件的行业——这是常态，不是异常。</td></tr>
              )}
              {actionable.map(r => {
                const h = r.carrier ? holdings?.[r.carrier] : undefined
                const isOpen = open === r.carrier
                return (
                  <Fragment key={r.industry}>
                    <tr>
                      <Td align="left"><Badge tone={BUCKET_TONE[r.verdict]}>{r.verdict}</Badge></Td>
                      <Td align="left">{r.industry}</Td>
                      <Td className="tabular-nums">{pct(r.dd)}</Td>
                      <Td className="tabular-nums">{r.vol_pct == null ? '--' : `${r.vol_pct}%`}</Td>
                      <Td className="tabular-nums text-muted">{bp(r.trend)}% / {r.cyc.toFixed(0)}</Td>
                      <Td className="text-muted">{r.hold}</Td>
                      <Td className="tabular-nums">{(r.pos * 100).toFixed(0)}%</Td>
                      <Td>
                        {(() => {
                          const h = r.carrier ? held.get(r.carrier) : undefined
                          if (!h) return <span className="text-[11px] text-muted">未执行</span>
                          const pctv = Math.abs(h.pnl_pct) < 1 ? h.pnl_pct * 100 : h.pnl_pct
                          return (
                            <span className={`text-[11px] tabular-nums ${pctv >= 0 ? 'text-bull' : 'text-bear'}`}>
                              {pctv > 0 ? '+' : ''}{pctv.toFixed(1)}%
                            </span>
                          )
                        })()}
                      </Td>
                      <Td align="left">
                        {r.carrier ? (
                          <div className="flex items-center gap-2">
                            <button
                              onClick={() => onPreview(r.carrier!, r.carrier_name ?? undefined)}
                              className="text-[12px] text-accent hover:underline text-left"
                              title="打开详情"
                            >
                              {r.carrier_name}
                            </button>
                            <button
                              onClick={() => onPreview(r.carrier!, r.carrier_name ?? undefined)}
                              className="text-[10px] text-muted tabular-nums hover:text-accent"
                            >
                              {r.carrier}
                            </button>
                            <button
                              onClick={() => setOpen(isOpen ? null : r.carrier!)}
                              className={`text-[10px] px-1 py-[1px] rounded border border-border ${isOpen ? 'text-accent border-accent/40' : 'text-muted hover:text-text'}`}
                              title="前十大重仓股"
                            >
                              持仓 {isOpen ? '▴' : '▾'}
                            </button>
                          </div>
                        ) : <span className="text-muted">--</span>}
                      </Td>
                    </tr>
                    {isOpen && (
                      <tr>
                        <td colSpan={9} className="px-2 py-2 bg-elevated/40 border-b border-border/60">
                          {h && h.codes.length > 0 ? (
                            <div>
                              <div className="text-[10px] text-muted mb-1.5">
                                前十大重仓（按占比降序 · 天天基金 · 无权重数值，点击代码打开详情）
                              </div>
                              <div className="flex flex-wrap gap-x-4 gap-y-1.5">
                                {h.codes.map((c, i) => (
                                  <button
                                    key={c}
                                    onClick={() => onPreview(c, h.names[i])}
                                    className="text-[11.5px] hover:text-accent text-left"
                                  >
                                    {h.names[i]}
                                    <span className="text-[10px] text-muted ml-1 tabular-nums">{c}</span>
                                  </button>
                                ))}
                              </div>
                            </div>
                          ) : (
                            <div className="text-[11px] text-muted">
                              没有持仓数据（新基金建仓期，或前十大重仓尚未抓取）。
                            </div>
                          )}
                        </td>
                      </tr>
                    )}
                  </Fragment>
                )
              })}
            </tbody>
          </table>
        </div>
      </Panel>

      <Panel title="为什么门槛是这样" hint="四条规则，按象限分" flush>
        <table className="w-full">
          <thead>
            <tr>
              <Th align="left">象限</Th>
              <Th align="left">档</Th>
              <Th>位置门槛</Th>
              <Th>持有</Th>
              <Th>仓位</Th>
              <Th align="left">依据</Th>
            </tr>
          </thead>
          <tbody>
            {t.rules.map(r => (
              <tr key={r.quad}>
                <Td align="left">{r.quad}</Td>
                <Td align="left"><Badge tone={BUCKET_TONE[r.bucket]}>{r.bucket}</Badge></Td>
                <Td className="tabular-nums">
                  {r.dd_hi == null || r.dd_lo == null ? '不做' : r.dd_lo === -1 ? `≤ ${(r.dd_hi * 100).toFixed(0)}%` : `${(r.dd_lo * 100).toFixed(0)} ~ ${(r.dd_hi * 100).toFixed(0)}%`}
                </Td>
                <Td className="text-muted">{r.hold}</Td>
                <Td className="tabular-nums">{(r.pos * 100).toFixed(0)}%</Td>
                <Td align="left" className="text-[11px] text-muted">{r.note}</Td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="px-3 py-2 text-[11px] text-warning border-t border-border">
          −30% 与 −45% 是从「F2 通过后 200 日中位」反推的<strong>临时阈值</strong>，不是独立样本验证出来的。
          核心仓的 +6.7% 是 6 个行业的中位数，不是每个都能到。等 2027 年有新的下跌周期再校准。
        </div>
      </Panel>

      <Panel title="扫描矩阵" hint="20 个行业，按判定排序" flush>
        <div className="overflow-x-auto">
          <table className="w-full">
            <thead>
              <tr>
                <Th align="left">行业</Th>
                <Th>dd52</Th>
                <Th>vol 分位</Th>
                <Th align="left">象限</Th>
                <Th align="left">判定</Th>
                <Th align="left">原因</Th>
              </tr>
            </thead>
            <tbody>
              {t.rows.map(r => (
                <tr key={r.industry}>
                  <Td align="left">{r.industry}</Td>
                  <Td className="tabular-nums">{pct(r.dd)}</Td>
                  <Td className="tabular-nums">{r.vol_pct == null ? '--' : `${r.vol_pct}%`}</Td>
                  <Td align="left" className="text-[11px] text-muted">{r.quad}</Td>
                  <Td align="left"><Badge tone={BUCKET_TONE[r.verdict]}>{r.verdict}</Badge></Td>
                  <Td align="left" className="text-[11px] text-muted max-w-[280px] truncate">{r.reason}</Td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>
    </div>
  )
}

function median(xs: number[]): number | null {
  if (!xs.length) return null
  const s = [...xs].sort((a, b) => a - b)
  const m = Math.floor(s.length / 2)
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2
}

// ---------- 视图 2：怎么买 ----------
function TimingView({ d }: { d: EtfIntradayPayload }) {
  const byInd = d.by_industry
  const pooledBuy = byInd.pooled_buy
  const pooledSell = byInd.pooled_sell
  const hg = d.research.halfgrid

  // 可下注 ETF = 核心/卫星候选（每行业一只载体）
  const bettable = useMemo(
    () => d.today.rows.filter(r => r.verdict === '核心' || r.verdict === '卫星'),
    [d.today.rows],
  )
  const [sel, setSel] = useState<string>(bettable[0]?.carrier ?? '')
  const selRow = bettable.find(r => r.carrier === sel)
  const indTiming = selRow ? byInd.industries.find(i => i.industry === selRow.industry) : null
  const poolRow = selRow?.carrier ? d.etf_pool.find(p => p.symbol === selRow.carrier) : null

  // 振幅参考输入：昨收自动带出、今开由用户开盘后填
  const [prevClose, setPrevClose] = useState<string>('')
  const [openPrice, setOpenPrice] = useState<string>('')
  useEffect(() => {
    setPrevClose(poolRow?.close != null ? String(poolRow.close) : '')
    setOpenPrice('')
  }, [sel, poolRow?.close])

  // 载体不在池时，用该行业 ETF 的振幅中位回退
  const indAmp = useMemo(() => {
    const rows = selRow ? d.etf_pool.filter(p => p.industry === selRow.industry) : []
    const up = poolRow?.up_bp ?? median(rows.map(p => p.up_bp))
    const down = poolRow?.down_bp ?? median(rows.map(p => p.down_bp))
    return { up, down }
  }, [selRow, poolRow, d.etf_pool])

  const amp = useMemo(() => {
    const pc = parseFloat(prevClose)
    const op = parseFloat(openPrice)
    if (!(pc > 0) || !(op > 0) || indAmp.up == null || indAmp.down == null) return null
    return { high: op + pc * (indAmp.up / 1e4), low: op - pc * (indAmp.down / 1e4), up: indAmp.up, down: indAmp.down }
  }, [prevClose, openPrice, indAmp])

  // 选中行业的买/卖点是否显著（bootstrap 95% CI 不含 0 且 ≥3bp）；不显著回落整体参考点
  const useInd = !!(indTiming && (indTiming.buy.significant || indTiming.sell.significant))
  const curBuy = useInd ? indTiming!.buy : pooledBuy
  const curSell = useInd ? indTiming!.sell : pooledSell
  const gapPct = useMemo(() => {
    const pc = parseFloat(prevClose)
    const op = parseFloat(openPrice)
    if (!(pc > 0) || !(op > 0)) return null
    return (op / pc - 1) * 100
  }, [prevClose, openPrice])

  return (
    <div className="space-y-4">
      <StatStrip
        items={[
          {
            label: '最佳买点（整体）',
            value: `${pooledBuy.hm}`,
            tone: 'accent',
            sub: `相对收盘 ${bp(pooledBuy.bp)}bp · 全样本 48 时点最便宜`,
          },
          {
            label: '最佳卖点（整体）',
            value: `${pooledSell.hm}`,
            sub: `相对收盘 ${bp(pooledSell.bp)}bp · 全样本 48 时点最贵`,
          },
          {
            label: '选中 ETF 振幅',
            value: poolRow ? `${poolRow.rng_bp}bp` : '--',
            sub: `${selRow?.industry ?? '—'} · 45 日中位（高−低）/收盘`,
          },
          {
            label: '5min 样本止于',
            value: `${d.data_date}`,
            sub: `研究样本 · 固定窗口，不随行情每天变`,
          },
        ]}
      />

      {/* 可下注 ETF 切换 */}
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="text-[11px] text-muted">可下注 ETF：</span>
        {bettable.map(r => {
          const active = r.carrier === sel
          return (
            <button
              key={r.carrier}
              onClick={() => setSel(r.carrier!)}
              className={`inline-flex items-center gap-1.5 rounded-chip border px-2.5 py-1 text-[12px] tabular-nums transition-colors ${
                active
                  ? 'border-accent/40 bg-accent/10 text-accent'
                  : 'border-border text-muted hover:text-text hover:border-border/80'
              }`}
              title={r.industry}
            >
              {r.carrier_name ?? r.industry}
              <span className="text-[10px] opacity-70">{r.industry}</span>
            </button>
          )
        })}
      </div>

      {/* 交互曲线：整体 + 选中行业覆盖，标注最佳买/卖点 */}
      <Panel title="各时点成交价相对当日收盘的偏离" hint="0 线 = 当日收盘 · 蓝=整体 · 橙虚线=选中行业" flush>
        <div className="px-3 pt-2 pb-1">
          <TimingDeviationChart pooled={d.by_time} industry={indTiming ?? null} buy={curBuy} sell={curSell} />
        </div>
        <div className="px-3 py-2 text-[11px] text-muted border-t border-border space-y-1">
          <div>
            整体：<b className="text-text tabular-nums">买 {pooledBuy.hm}（{bp(pooledBuy.bp)}bp）</b> ·
            <b className="text-text tabular-nums"> 卖 {pooledSell.hm}（{bp(pooledSell.bp)}bp）</b>。
            负 = 比收盘买得便宜，正 = 比收盘卖得贵。
          </div>
          {selRow && indTiming ? (
            <div className={useInd ? 'text-accent' : ''}>
              {useInd ? (
                <>「{indTiming.industry}」的时点与整体显著不同（95% CI 不含 0）：买 {indTiming.buy.hm}、卖 {indTiming.sell.hm}。</>
              ) : (
                <>「{indTiming.industry}」与整体日内形状无显著差异（样本 {indTiming.n_unit} 个 ETF×日，CI 含 0）→ 沿用整体参考点。</>
              )}
            </div>
          ) : null}
        </div>
      </Panel>

      {/* 振幅参考 */}
      <Panel title="振幅参考" hint="昨收定标 · 今开定锚" flush>
        <div className="px-3 py-3 space-y-3">
          <div className="flex flex-wrap items-end gap-x-6 gap-y-3">
            <label className="flex flex-col gap-1 text-[11px] text-muted">
              昨日收盘价（昨收）
              <input
                type="number"
                step="0.001"
                min="0"
                value={prevClose}
                onChange={e => setPrevClose(e.target.value)}
                placeholder="如 0.807"
                className="mt-1 w-40 rounded-btn border border-border bg-elevated px-2 py-1.5 font-mono text-[13px] tabular-nums text-text focus:border-accent focus:outline-none"
              />
            </label>
            <label className="flex flex-col gap-1 text-[11px] text-muted">
              今日开盘价（今开，开盘后填）
              <input
                type="number"
                step="0.001"
                min="0"
                value={openPrice}
                onChange={e => setOpenPrice(e.target.value)}
                placeholder="如 0.815"
                className="mt-1 w-40 rounded-btn border border-border bg-elevated px-2 py-1.5 font-mono text-[13px] tabular-nums text-text focus:border-accent focus:outline-none"
              />
            </label>
            {gapPct != null && (
              <div className="text-[11px] text-muted pb-1.5">
                今开较昨收 <span className={`font-mono tabular-nums ${gapPct >= 0 ? 'text-bull' : 'text-bear'}`}>{gapPct > 0 ? '+' : ''}{gapPct.toFixed(2)}%</span>
              </div>
            )}
          </div>

          {amp ? (
            <div className="rounded-card border border-border bg-elevated/40 px-3 py-3">
              <div className="mb-2 text-[11px] text-muted">
                按「{selRow?.industry ?? '—'}」历史振幅（上 {amp.up.toFixed(0)}bp / 下 {amp.down.toFixed(0)}bp，昨收为标）：
              </div>
              <div className="flex items-center justify-between gap-4">
                <div className="text-center">
                  <div className="text-[10px] uppercase tracking-wide text-muted">参考最低</div>
                  <div className="font-mono text-[18px] font-semibold tabular-nums text-accent">{amp.low.toFixed(3)}</div>
                </div>
                <div className="flex-1 border-t border-border" />
                <div className="text-center">
                  <div className="text-[10px] uppercase tracking-wide text-muted">今开锚</div>
                  <div className="font-mono text-[14px] tabular-nums text-text">{parseFloat(openPrice).toFixed(3)}</div>
                </div>
                <div className="flex-1 border-t border-border" />
                <div className="text-center">
                  <div className="text-[10px] uppercase tracking-wide text-muted">参考最高</div>
                  <div className="font-mono text-[18px] font-semibold tabular-nums text-warning">{amp.high.toFixed(3)}</div>
                </div>
              </div>
              <div className="mt-2 text-[11px] text-muted">
                参考带 = 今开 − 昨收×下振幅 ~ 今开 + 昨收×上振幅。这是历史振幅的<b>区间参考</b>，不是点预测；
                单日振幅可能显著超出（样本期内也有极端日）。
              </div>
            </div>
          ) : (
            <div className="text-[11px] text-muted">
              填入今开后，按该 ETF 的历史振幅给出今日可参考的最高/最低价。
            </div>
          )}
        </div>
      </Panel>

      <Panel title="限价单：挂多低能成交，成交后怎样" hint="以开盘价为基准向下挂" flush>
        <div className="overflow-x-auto">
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
                  <Td align="left" className="tabular-nums">{r.x === 0 ? '开盘价' : `−${r.x}bp`}</Td>
                  <Td>{pct(r.hit)}</Td>
                  <Td><CostBp v={r.imp_filled != null ? -r.imp_filled : null} /></Td>
                  <Td><Signed v={r.post_med_bp} /></Td>
                  <Td><Signed v={r.net_bp} /></Td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="px-3 py-2 text-[11px] text-muted border-t border-border">
          挂得越低，接到的是越弱的标的。−30bp 档成交率 86%，但成交后中位还要再跌 —— 「买到便宜」与「买在低点」是两件事。
        </div>
      </Panel>

      {hg && (
        <Panel title="半仓 + 网格 vs 一次性满仓" hint="研究快照 · 20 日持有" flush>
          <table className="w-full">
            <thead>
              <tr>
                <Th align="left">方案</Th>
                <Th>20 日中位</Th>
                <Th>胜率</Th>
                <Th>最大浮亏（中位）</Th>
                <Th>p10</Th>
              </tr>
            </thead>
            <tbody>
              {([
                ['A 满仓', hg.A_full],
                ['B 半仓不动', hg.B_half_cash],
                ['C 半仓 + 5% 网格', hg.C_half_grid],
              ] as const).map(([label, s]) => s ? (
                <tr key={label}>
                  <Td align="left">{label}</Td>
                  <Td><Signed v={s.med_pct} digits={2} />%</Td>
                  <Td>{pct(s.win)}</Td>
                  <Td><Signed v={s.mae_med} digits={2} />%</Td>
                  <Td><Signed v={s.p10} digits={2} />%</Td>
                </tr>
              ) : null)}
            </tbody>
          </table>
          <div className="px-3 py-2 text-[11px] text-muted border-t border-border">
            网格触发 {(hg.meta?.grid_hit ?? 0).toFixed(0)}%、卖飞 {(hg.meta?.fly_pct ?? 0).toFixed(0)}%。
            上涨少赚 {((hg.split_20日上涨?.A_mean ?? 0) - (hg.split_20日上涨?.C_mean ?? 0)).toFixed(2)}pp、下跌少亏{' '}
            {Math.abs((hg.split_20日下跌?.A_mean ?? 0) - (hg.split_20日下跌?.C_mean ?? 0)).toFixed(2)}pp ——
            <b> 交换比接近 1:1，不是免费午餐</b>。
          </div>
        </Panel>
      )}

      <Callout tone="warn" icon={AlertTriangle}>
        <b>仓位不是「买多少」，是「按什么顺序买」。</b>核心仓 60% 分两次进场（T+1 开盘一半、T+2 开盘一半），
        卫星仓 30% 一次进；剩下 10% 留给「同一行业二次探底」。不要用网格接卫星仓——卫星仓的产业周期不会在 20 日内修复，越补越重。
      </Callout>
    </div>
  )
}

// ---------- 视图 3：拿着 ----------
function ShapeView({ d }: { d: EtfIntradayPayload }) {
  const s = d.shape
  const best = s.cells.reduce((a: EtfIntradayShapeCell, b: EtfIntradayShapeCell) => (b.mean_bp > a.mean_bp ? b : a), s.cells[0])
  const worst = s.cells.reduce((a: EtfIntradayShapeCell, b: EtfIntradayShapeCell) => (b.mean_bp < a.mean_bp ? b : a), s.cells[0])
  const indD: EtfIntradayIndD[] = d.research.intraday_industry?.data ?? []
  const good = [...indD].sort((a, b) => b.d_bp - a.d_bp).slice(0, 8)
  const bad = [...indD].sort((a, b) => a.d_bp - b.d_bp).slice(0, 5)

  return (
    <div className="space-y-4">
      <Callout tone="accent" icon={Clock}>
        <b>T+1 决定了形状的定义。</b>当日买入不可当日卖出，日内 T 只能是「先卖旧仓 → 尾盘买回」。
        所以衡量的不是「低买高卖」，而是<b>「11:30 卖、14:45 买回」的价差</b>。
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
          { label: '早盘强弱分界', value: `${bp(s.q_bp[0], 0)} / ${bp(s.q_bp[1], 0)}`, sub: '20%/80% 分位，相对开盘' },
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
              {s.cells.map(c => (
                <tr key={c.tag}>
                  <Td align="left">
                    {c.tag}
                    {c.lo_bp > 0 && <Badge tone="accent" className="ml-2">显著</Badge>}
                  </Td>
                  <Td className="text-muted">{c.n}</Td>
                  <Td><Signed v={c.mean_bp} /></Td>
                  <Td><Signed v={c.med_bp} /></Td>
                  <Td>{pct(c.win)}</Td>
                  <Td className="text-muted text-[11px]">
                    <span className="tabular-nums">{bp(c.lo_bp)} ~ {bp(c.hi_bp)}</span>
                    <span className="mx-1 text-border">·</span>
                    <span className="tabular-nums">{c.pos_months}/{c.months}</span>
                  </Td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="px-3 py-2 text-[11px] text-muted border-t border-border">
          「上午续创新高」= 10:01–11:30 的最高价高于 09:35–10:00 的最高价，11:30 当场可判。
          不要用全天最高点判定 —— 那是偷看下午。
        </div>
      </Panel>

      <Panel title="哪些行业能做 T" hint="研究快照 · 全样本 d = 11:30/14:45 − 1" flush>
        <div className="overflow-x-auto">
          <table className="w-full">
            <thead>
              <tr>
                <Th align="left">能做的</Th>
                <Th>样本</Th>
                <Th>振幅</Th>
                <Th>d 均值</Th>
                <Th>胜率</Th>
                <Th align="left">不要做的</Th>
                <Th>d 均值</Th>
                <Th>胜率</Th>
              </tr>
            </thead>
            <tbody>
              {Array.from({ length: Math.max(good.length, bad.length) }).map((_, i) => {
                const g = good[i]
                const b = bad[i]
                return (
                  <tr key={i}>
                    <Td align="left">{g?.ind ?? ''}</Td>
                    <Td className="text-muted">{g?.n ?? ''}</Td>
                    <Td className="tabular-nums">{g ? `${g.rng.toFixed(0)}bp` : ''}</Td>
                    <Td>{g ? <Signed v={g.d_bp} /> : ''}</Td>
                    <Td>{g ? pct(g.d_win) : ''}</Td>
                    <Td align="left" className="text-muted">{b?.ind ?? ''}</Td>
                    <Td>{b ? <Signed v={b.d_bp} /> : ''}</Td>
                    <Td>{b ? pct(b.d_win) : ''}</Td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
        <div className="px-3 py-2 text-[11px] text-muted border-t border-border">
          「振幅大」不等于「能做 T」：银行振幅 192bp、d 是 −20.8bp，因为它日内单边，卖了买不回来。
        </div>
      </Panel>

      <Panel title="操作卡" hint="只在卫星仓行业做，核心仓不做" flush>
        <table className="w-full">
          <thead>
            <tr><Th align="left">时间</Th><Th align="left">动作</Th><Th align="left">判据</Th></tr>
          </thead>
          <tbody>
            {[
              ['09:30–10:00', '不操作', '记录开盘缺口，不追'],
              ['10:00', '算 f30 = 现价/开盘 − 1', '只记录，不下单'],
              ['10:00–11:30', '观察是否续创新高', '10:01 后最高价 > 09:35–10:00 最高价'],
              ['11:25–11:30', 'f30 > 0 且续创新高 → 限价卖 1/3（挂 +0.1%）', '两个条件缺一不做'],
              ['14:40–14:50', '限价买回：卖出价 × 0.997 或 VWAP − 20bp', '先到先成交'],
              ['14:55', '未成交 → 市价买回', '收盘集合竞价前必须回补'],
              ['13:30 前涨破卖出价 +1%', '市价买回，认卖飞', '不加仓、不摊平'],
            ].map(([a, b, c]) => (
              <tr key={a}>
                <Td align="left" className="tabular-nums whitespace-nowrap">{a}</Td>
                <Td align="left">{b}</Td>
                <Td align="left" className="text-muted text-[11px]">{c}</Td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>
    </div>
  )
}

// ---------- 视图 4：行业地图 ----------
function MapView({ d }: { d: EtfIntradayPayload }) {
  const q = d.today.quadrants ?? []
  const rec = d.research.recovery
  const tail = rec?.tail

  return (
    <div className="space-y-4">
      <Panel title="趋势 × 周期：行业的两个基因" hint="10 年对数趋势 vs 围绕趋势的残差波动" flush>
        <div className="px-3 pt-2 pb-1">
          <Scatter rows={d.today.map} />
        </div>
        <div className="px-3 py-2 text-[11px] text-muted border-t border-border">
          虚线在 0 与 20 处切出四格。右上：高波成长（电子/计算机/通信）；左上：低波稳态（银行/煤炭/化工）；
          左下：趋势向下的低波（地产/交运）。
        </div>
      </Panel>

      <Panel title="四象限：跌 35% 之后 200 日" hint="行业指数，1996-2026" flush>
        <table className="w-full">
          <thead>
            <tr>
              <Th align="left">象限</Th>
              <Th>行业数</Th>
              <Th>200 日胜率</Th>
              <Th>中位</Th>
              <Th>F2 通过后中位</Th>
              <Th align="left">行业</Th>
            </tr>
          </thead>
          <tbody>
            {q.map(r => (
              <tr key={r.quad}>
                <Td align="left">{r.quad}</Td>
                <Td className="tabular-nums">{r.n_ind}</Td>
                <Td>{pct(r.win)}</Td>
                <Td><Signed v={r.med} /></Td>
                <Td><Signed v={r.f2_med} /></Td>
                <Td align="left" className="text-[11px] text-muted">{r.industries.join('、')}</Td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="px-3 py-2 text-[11px] text-muted border-t border-border">
          最好的是「趋势↑ · 周期小」（F2 通过后 +6.7%），不是「趋势↑ · 周期大」（−4.2%）。
          机制：低波行业的高波 = 流动性冲击，会修复；高波行业的高波 = 产业周期，不会在周期内修复。
        </div>
      </Panel>

      {rec && (
        <div className="grid gap-4 lg:grid-cols-2">
          <Panel title="恢复能力：按深度 / 按 F2" hint="ETF 级 · 条件于 20 日失败" flush>
            <table className="w-full">
              <thead>
                <tr><Th align="left">分组</Th><Th>样本</Th><Th>失败率</Th><Th>200 日中位</Th><Th>胜率</Th></tr>
              </thead>
              <tbody>
                {(rec.by_f2 ?? []).map(r => (
                  <tr key={r.tag}>
                    <Td align="left">{r.tag}</Td>
                    <Td className="text-muted">{r.n}</Td>
                    <Td>{pct(r.fail_pct)}</Td>
                    <Td><Signed v={r.r200_med} /></Td>
                    <Td>{pct(r.r200_win)}</Td>
                  </tr>
                ))}
                {(rec.by_depth ?? []).map(r => (
                  <tr key={r.tag}>
                    <Td align="left">{r.tag}</Td>
                    <Td className="text-muted">{r.n}</Td>
                    <Td>{pct(r.fail_pct)}</Td>
                    <Td><Signed v={r.r200_med} /></Td>
                    <Td>{pct(r.r200_win)}</Td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="px-3 py-2 text-[11px] text-muted border-t border-border">
              「条件于 20 日失败」是关键：无条件平均会把「2015 崩了但 2019 回来」和「2021 崩了再没回来」抹平。
            </div>
          </Panel>

          <Panel title="ETF 的尾部" hint="73.7 万个 ETF×日，成交额达标、剔跳变" flush>
            <table className="w-full">
              <tbody>
                {tail && [
                  ['单日跌超 8%', pct(tail.share_lt_8, 3)],
                  ['单日跌超 9.5%', pct(tail.share_lt_9_5, 3)],
                  ['单日涨超 8%', pct(tail.share_gt_8, 3)],
                  ['日内（开→低）跌超 8%', pct(tail.share_intra_lt_8, 3)],
                  ['单日最低', `${tail.daily_pct.min?.toFixed(2)}%`],
                  ['单日最高', `+${tail.daily_pct.max?.toFixed(2)}%`],
                  ['最长连跌（中位 / p95 / max）', `${rec.max_down_streak?.med} / ${rec.max_down_streak?.p95} / ${rec.max_down_streak?.max} 天`],
                ].map(([k, v]) => (
                  <tr key={k}>
                    <Td align="left">{k}</Td>
                    <Td className="tabular-nums">{v}</Td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="px-3 py-2 text-[11px] text-muted border-t border-border">
              所以「9% 止损」几乎不触发（概率 0.2%）。真正该设的是<b>时间止损</b>：连跌 ≥9 天（p95）或 20 日未达标即退。
            </div>
          </Panel>
        </div>
      )}
    </div>
  )
}

// ---------- 视图 5：口径 ----------
function NotesView({ d }: { d: EtfIntradayPayload }) {
  return (
    <div className="space-y-4 max-w-[780px]">
      <Panel title="这份读数是怎么来的">
        <div className="px-4 py-3 space-y-3 text-[12.5px] text-muted leading-relaxed">
          <p>
            <b className="text-text">产出者</b>：<code className="text-[11px]">analysis/etf_intraday.py</code>
            （行情就绪后自动运行）。页面只读 <code className="text-[11px]">/api/etf-intraday</code>，不重算任何口径。
            今日候选的位置/形态/容量来自 <code className="text-[11px]">data/etf_watch/latest.json</code>（上游唯一产地），
            本页只加「象限 → 门槛」这一层判定。
          </p>
          <p>
            <b className="text-text">ETF 样本</b>：{d.meta.n_sym} 只行业 ETF、{d.meta.n_days} 个交易日、
            {d.meta.n_unit} 个「ETF×日」，日均 {d.meta.per_day} 只；窗口 {d.meta.start} ~ {d.meta.end}。
          </p>
          <p>
            <b className="text-text">两套数据日</b>：<b className="text-text">决策</b>更新到最近应收盘交易日，
            <b className="text-text">研究样本</b>（形状 / 时点 / 个股对照）是固定窗口 {d.data_date}，不随行情每天变；
            {d.daily_last} 之后若日线推进而 5min 未覆盖，只影响研究表，不影响当天候选。
          </p>
        </div>
      </Panel>

      <Panel title="已被推翻的假设" hint="这些结论曾经写过，后来被数据否掉">
        <ol className="px-4 py-3 space-y-2 text-[12.5px] text-muted leading-relaxed list-decimal list-inside">
          <li>
            <b className="text-text">「ETF 不会退市 ⇒ 可以长期持有」</b>：条件于 20 日失败，
            200 日胜率只有 37.8%，中位 −208bp，最大浮亏中位 −21.4%。不是归零，是一半概率不赚钱 + 深套。
          </li>
          <li>
            <b className="text-text">「趋势向上 + 高波动最好」</b>：实际最好的是「趋势↑ · 周期小」（+6.7%），
            「趋势↑ · 周期大」只有 −4.2%。高波行业的下跌是产业周期，不会在 20 日内修复。
          </li>
          <li>
            <b className="text-text">「半仓 + 网格是免费的凸性」</b>：上涨少赚 2.23pp、下跌少亏 2.30pp，
            交换比 1:1。它不是 alpha，是把右偏分布压成中间集中。
          </li>
          <li>
            <b className="text-text">「F1 一刀切 −35%~−50%」</b>：同一个位置，军工是机会、传媒是陷阱。
            现在按象限分三条线（−30 / −35~−50 / −45）。
          </li>
          <li>
            <b className="text-text">「振幅大就能做 T」</b>：银行振幅 192bp、d = −20.8bp，日内单边；
            能做 T 的是高波成长与商品（电子 +51.9bp、通信 +41.3bp）。
          </li>
        </ol>
      </Panel>

      <Panel title="必须知道的三条局限">
        <ol className="px-4 py-3 space-y-2 text-[12.5px] text-muted leading-relaxed list-decimal list-inside">
          <li>
            <b className="text-text">样本期短。</b>ETF 5min 从 2026-10-22 起才全覆盖，形状表只有 {d.shape.months} 个自然月；
            行业级事件只有 3–14 次/行业。很多时候只能说方向，不能说幅度。
          </li>
          <li>
            <b className="text-text">研究快照不是每日数据。</b>恢复统计、半仓网格、行业 d 值来自 <code>_diag_*.py</code>，
            不随行情更新；页面标了「研究快照」。要更新得重跑对应脚本。
          </li>
          <li>
            <b className="text-text">幸存者偏差。</b>ETF 池只含当前在市标的，已清盘的缺失 ⇒ 真实的「不回来」比例比统计更高。
          </li>
        </ol>
      </Panel>

      <Panel title="自动更新">
        <div className="px-4 py-3 space-y-2 text-[11.5px] text-muted font-mono leading-relaxed">
          <div>行情收盘并落盘后，自动依次执行：扫描（etf_watch）→ 决策台出表（etf_intraday）→ 推进意向表。</div>
          <div>个股研究快照（27 个月对照）与 5min 研究窗口是固定样本，只在重跑研究脚本时更新，不随每日行情刷新。</div>
          <div>状态可见于「数据 → 同步历史」：ETF 扫描 / ETF 决策台 两条任务。</div>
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
  const [tab, setTab] = useState<TabKey>(tabFromHash)
  const { data, isLoading, error } = useQuery({
    queryKey: QK.etfIntraday,
    queryFn: api.etfIntraday,
    staleTime: 5 * 60_000,
    // 打开本页时每 5 分钟静默刷新一次：盘后自动产出会覆盖文件，页面无需手动刷新。
    // 低负载（每次只读一个 100KB 出头、带 ETag 缓存的 JSON）。
    refetchInterval: 5 * 60_000,
  })

  // 深链：旧 /handbook、/library 书签带 hash 重定向进来，跟着 hash 切视图、支持回退。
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
  const { data: paper } = useQuery({
    queryKey: QK.paperOverview('default'),
    queryFn: () => api.paperOverview('default'),
    staleTime: 60_000,
    retry: false,
  })
  const [preview, setPreview] = useState<{ symbol: string; name?: string } | null>(null)
  const today = useMemo(() => data?.today, [data])

  return (
    <PageFrame
      title="行业 ETF 决策台"
      eyebrow="EXECUTION · INTRADAY"
      subtitle="今天买不买、怎么买、拿着怎么做 T —— 按「趋势 × 周期」分层，而不是按跌了多少。"
      meta={
        data ? (
          <span className="flex items-center gap-2">
            <span>决策 {today?.asof ?? '--'}</span>
            <span className="text-border">·</span>
            <span>研究样本 {data.data_date}</span>
            <span className="text-border">·</span>
            <span>{data.meta.n_unit} 个 ETF×日</span>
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
      {error && !data && !isLoading && (
        <div className="py-16 text-center">
          <div className="text-[13px] text-warning mb-2">还没有行业 ETF 读数</div>
          <div className="text-[11.5px] text-muted">
            行情收盘并落盘后会自动扫描并出表，稍等片刻刷新即可，无需手动执行脚本。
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
            <TodayView d={data} holdings={holdings?.items} paper={paper} onPreview={(s, n) => setPreview({ symbol: s, name: n })} />
          )}
          {tab === 'timing' && <TimingView d={data} />}
          {tab === 'shape' && <ShapeView d={data} />}
          {tab === 'map' && <MapView d={data} />}
          {tab === 'notes' && <NotesView d={data} />}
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
