/**
 * 行业 ETF 决策台 —— 只剩「今天开几格 → 挂什么价 → 什么时候走」。
 *
 * 2026-12-04 精简：删掉已证伪的研究视图（时点偏离曲线、T 四格形状、个股机制验证、
 * 行业 d 分布、半仓网格、高抛阶梯）与「已被推翻的假设」清单。页面不再展示研究过程，
 * 只保留决策所需的规则、条件与账户读数；分层规则、预算、执行计划由
 * `analysis/etf_intraday.py` / `analysis/etf_strategy.py` 产出，页面不重算。
 *
 * 三条口径留在页面上：
 *   1) 位置门槛按「趋势 × 周期」象限分，不是全行业一条线；
 *   2) 仓位由六格预算给，档位只表达期望持有期；
 *   3) 不做日内 T：开仓在早盘，按限价挂单，持有到第 20 个交易日。
 */
import { Fragment, useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { AlertTriangle, Clock, Loader2 } from 'lucide-react'
import {
  api,
  type EtfIntentRow,
  type EtfIntradayMapRow,
  type EtfIntradayPayload,
  type EtfMarketGate,
} from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { Badge, Callout, PageFrame, Panel, StatStrip, Tabs } from '@/components/ui'
import { StockPreviewDialog } from '@/components/StockPreviewDialog'

const TABS = [
  { key: 'today', label: '今天', note: '能开几格' },
  { key: 'rules', label: '规则', note: '条件与执行' },
  { key: 'map', label: '行业地图', note: '趋势 × 周期' },
  { key: 'data', label: '数据', note: '来源与局限' },
] as const
type TabKey = (typeof TABS)[number]['key']

// 深链 → 视图。旧 /handbook、/library 书签与已删除的 strategy/timing/shape
// 都落到「规则」；口径页改名「数据」。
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
  const tone = v < 0 ? 'text-accent' : v > 0 ? 'text-warning' : 'text-muted'
  return <span className={`${tone} tabular-nums`}>{bp(v, digits)}</span>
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
  // 右侧留 64px：标签画在点的右上方，18px 会被容器裁掉。
  const W = 760, H = 340, L = 52, R = 64, T = 18, B = 46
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
      {[0, 10, 20, 30, 40].map(v => v >= xlo && v <= xhi ? (
        <g key={`x${v}`}>
          <line x1={x(v)} y1={H - B} x2={x(v)} y2={H - B + 4} stroke="hsl(var(--border))" strokeWidth={0.6} />
          <text x={x(v)} y={H - B + 15} textAnchor="middle" fontSize={9} fill="hsl(var(--fg-muted))">{v}</text>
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

// ---------- 市场状态门 ----------
function MarketGate({ g }: { g: EtfMarketGate | null | undefined }) {
  if (!g || !g.state) return null
  const tone = g.verdict === '空仓' ? 'danger' : g.verdict === '降仓观察' ? 'warn' : 'accent'
  return (
    <Panel title="市场状态门" hint={`asof ${g.asof ?? '--'} · F3 五档`} flush>
      <div className="px-3 py-2.5 flex flex-wrap items-center gap-x-5 gap-y-1 text-[12px]">
        <div className="flex items-center gap-2">
          <span className="text-muted">今日市场</span>
          <b className="text-text">{g.state}</b>
          <Badge tone={tone}>{g.verdict}</Badge>
        </div>
        <span className="text-muted tabular-nums">沪深300 {g.hs300 ?? '--'}</span>
        <span className="text-muted tabular-nums">MA60 {g.ma60 ?? '--'}</span>
        <span className="text-muted tabular-nums">
          波动分位 {g.vol_pct == null ? '--' : `${(g.vol_pct * 100).toFixed(0)}%`}
        </span>
        {g.f3_active && <span className="text-warning">F3 拦截中</span>}
      </div>
      <div className="px-3 pb-1.5 text-[11px] text-muted">
        {g.reason}。
        {g.ev?.ev_bp != null && (
          <>
            {' '}该状态下历史「低位买 20 日」EV <Signed v={g.ev.ev_bp} />
            （p_neg {g.ev.p_neg}% · 胜率 {g.ev.win}% · {g.ev.months} 月）。
          </>
        )}
      </div>
      <div className="overflow-x-auto">
        <table className="w-full">
          <thead>
            <tr>
              <Th align="left">市场状态</Th>
              <Th>低位买 EV</Th>
              <Th>p_neg</Th>
              <Th>胜率</Th>
              <Th align="left">事件层红旗</Th>
            </tr>
          </thead>
          <tbody>
            {g.states.map(s => (
              <tr key={s.state}>
                <Td align="left">
                  {s.state === g.state
                    ? <b className="text-text">{s.state}</b>
                    : <span className="text-muted">{s.state}</span>}
                </Td>
                <Td><Signed v={s.ev_bp} /></Td>
                <Td className="tabular-nums">{s.p_neg == null ? '--' : `${s.p_neg}%`}</Td>
                <Td className="tabular-nums">{s.win == null ? '--' : `${s.win}%`}</Td>
                <Td align="left" className="text-[11px]">
                  {s.event ? <span className="text-warning">{s.event}</span> : <span className="text-muted">—</span>}
                </Td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Panel>
  )
}

// ---------- 视图 1：今天 ----------
function TodayView({ d, holdings, onPreview }: {
  d: EtfIntradayPayload
  holdings: Record<string, { codes: string[]; names: string[] }> | undefined
  onPreview: (symbol: string, name?: string) => void
}) {
  const t = d.today
  const plan = d.strategy
  const [open, setOpen] = useState<string | null>(null)
  const actionable = t.rows.filter(r => r.verdict === '核心' || r.verdict === '卫星')
  // 执行状态读**账户事实**（JB0 的 leg1 持仓），不是模拟盘：模拟盘默认账户是空的。
  const heldInd = useMemo(() => {
    const m = new Map<string, { held: number | null; remaining: number | null; value: number; cost: number }>()
    for (const p of plan?.positions ?? []) {
      m.set(p.industry, { held: p.held, remaining: p.remaining, value: p.value, cost: p.cost })
    }
    return m
  }, [plan])
  const orderByInd = useMemo(() => new Map((plan?.orders ?? []).map(o => [o.industry, o])), [plan])
  const bud = plan?.budget

  return (
    <div className="space-y-4">
      <StatStrip
        items={[
          { label: '核心（200 日）', value: String(t.counts['核心'] ?? 0), tone: 'accent', sub: '期望持有期，账户不执行' },
          { label: '卫星（20 日）', value: String(t.counts['卫星'] ?? 0), sub: '到期就走' },
          {
            label: '今天能开',
            value: bud ? (bud.frozen ? '冻结' : `${plan?.counts?.planned ?? 0} / ${bud.free_slots} 格`) : '--',
            tone: bud?.frozen ? 'warn' : 'accent',
            sub: bud
              ? (bud.frozen ?? `一格 ${(bud.slot_amount / 1e4).toFixed(1)} 万 · 已用 ${bud.used_slots} 格`)
              : '账户读数缺失',
          },
          { label: '禁入 / 容量不够', value: `${t.counts['禁入'] ?? 0} / ${t.counts['容量不够'] ?? 0}`, tone: 'warn', sub: '趋势向下或装不下钱' },
        ]}
      />

      <Callout tone="accent" icon={Clock}>
        <b>今天（{t.asof ?? '--'}）有 {actionable.length} 个候选。</b>
        {bud?.frozen
          ? <b className="text-warning">账户冻结：{bud.frozen}。</b>
          : <>账户还能开 {bud?.free_slots ?? '--'} 格。</>}
        位置门槛按象限分：核心 dd ≤ −30%、卫星 −50% &lt; dd ≤ −35%、观察 dd ≤ −45%。
        <b>档位只决定期望持有期，不决定仓位</b>：一格 = 权益 / 6，超出格位的候选进「跳过」。
      </Callout>

      <MarketGate g={d.market_gate} />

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
                <Th>期望持有</Th>
                <Th>格位</Th>
                <Th align="left">下单</Th>
                <Th>状态</Th>
                <Th align="left">载体</Th>
              </tr>
            </thead>
            <tbody>
              {actionable.length === 0 && (
                <tr><td className="px-2 py-3 text-[12px] text-muted text-left" colSpan={10}>今天没有符合条件的行业 —— 这是常态，不是异常。</td></tr>
              )}
              {actionable.map(r => {
                const h = r.carrier ? holdings?.[r.carrier] : undefined
                const isOpen = open === r.carrier
                const ord = orderByInd.get(r.industry)
                const pos = heldInd.get(r.industry)
                return (
                  <Fragment key={r.industry}>
                    <tr>
                      <Td align="left"><Badge tone={BUCKET_TONE[r.verdict]}>{r.verdict}</Badge></Td>
                      <Td align="left">{r.industry}</Td>
                      <Td className="tabular-nums">{pct(r.dd)}</Td>
                      <Td className="tabular-nums">{r.vol_pct == null ? '--' : `${r.vol_pct}%`}</Td>
                      <Td className="tabular-nums text-muted">{bp(r.trend)}% / {r.cyc.toFixed(0)}</Td>
                      <Td className="text-muted">{r.hold}</Td>
                      <Td className="tabular-nums">{ord ? '1 / 6' : '—'}</Td>
                      <Td align="left">
                        {ord ? (
                          <div className="text-[11px] leading-4">
                            {ord.legs.map(l => (
                              <div key={l.symbol} className="whitespace-nowrap">
                                <span className="text-accent tabular-nums">限价 {l.limit.toFixed(3)}</span>
                                <span className="mx-1 text-border">·</span>
                                <span className="tabular-nums">{l.shares} 股</span>
                              </div>
                            ))}
                          </div>
                        ) : (
                          <span className="text-[11px] text-muted">
                            {pos ? '已持有，不追加' : (plan?.skipped.find(s => s.industry === r.industry)?.why ?? '—')}
                          </span>
                        )}
                      </Td>
                      <Td>
                        {pos ? (
                          <span className="text-[11px] tabular-nums text-accent">
                            {pos.held ?? '--'}/{plan?.rules?.hold_days ?? 20} 日
                          </span>
                        ) : ord ? (
                          <span className="text-[11px] text-muted">待下单</span>
                        ) : (
                          <span className="text-[11px] text-muted">未执行</span>
                        )}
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
                        <td colSpan={10} className="px-2 py-2 bg-elevated/40 border-b border-border/60">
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
                                    className="text-[11px] hover:text-accent text-left"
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

      <Panel title="位置门槛：按象限分三条线" hint="档位只决定期望持有期" flush>
        <table className="w-full">
          <thead>
            <tr>
              <Th align="left">象限</Th>
              <Th align="left">档</Th>
              <Th>位置门槛</Th>
              <Th>期望持有</Th>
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
                <Td align="left" className="text-[11px] text-muted">{r.note}</Td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="px-3 py-2 text-[11px] text-warning border-t border-border">
          −30% 与 −45% 是从「F2 通过后 200 日中位」反推的<strong>临时阈值</strong>，不是独立样本验证出来的。
          核心档的 +6.7% 是 6 个行业的中位数，不是每个都能到。
        </div>
        <div className="px-3 py-2 text-[11px] text-muted border-t border-border">
          仓位不看档位：一格 = 权益 / 6，最多 6 格，剩余资金买 511010。账户只执行 20 日腿，
          核心档的 200 日只是期望持有期。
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

// ---------- 视图 2：规则 ----------
function money(v: number | null | undefined) {
  if (v == null || Number.isNaN(v)) return '--'
  return `${(v / 1e4).toFixed(1)} 万`
}

function RulesView({ d }: { d: EtfIntradayPayload }) {
  const plan = d.strategy
  const res = d.research.strategy?.data
  const bud = plan?.budget
  const carrier = res?.carrier
  const exit = res?.exit
  const t = res?.t_spread
  const holdDays = plan?.rules?.hold_days ?? 20

  const RULES: { rule: string; now: string; why: string; level: '已采纳' | '已验证' | '待验证' | '禁止' }[] = [
    {
      rule: '入场',
      now: '候选段首日收盘确认 → 次日开盘挂限价 = 信号收盘 × 1.03；未成交就放弃',
      why: '34 事件 / 14 月：开盘中位 +49bp，收盘 +1.5bp（t=2.47，in-sample）',
      level: '已采纳',
    },
    {
      rule: '仓位',
      now: '权益 / 6 一格，最多 6 格，剩余买 511010 国债',
      why: 'JB0 回放 年化 7.78% / MDD −7.72%；档位仓位在 6 个候选时合计 240%，装不下',
      level: '已采纳',
    },
    {
      rule: '载体',
      now: '同行业拆 2 只等权（20 日均额前 2，均需 ≥5,000 万；只有一只达标就不拆）',
      why: carrier
        ? `行业内 20 日收益 sd 中位 ${carrier.sd_med_bp.toFixed(0)}bp、极差 ${carrier.range_med_bp.toFixed(0)}bp；载体 IC 都在 ±0.04 内 ⇒ 降方差，不选 alpha`
        : '行业内载体离散大、无可观测变量可预测 ⇒ 拆 2 只降方差',
      level: '已验证',
    },
    {
      rule: '出场',
      now: '第 20 个交易日收盘卖出；不设价格止损、不摊平、不加杠杆',
      why: exit
        ? `20 日 EV ${exit.holding.find(x => x.days === 20)?.ev_bp ?? '--'}bp、p10 ${exit.holding.find(x => x.days === 20)?.p10_bp ?? '--'}bp；−3% 止损触发 47%、EV 砍到 +755bp；−8% 止损触发 18%、EV 不变`
        : '价格止损在跳空面前无效；风险由 p10 定仓',
      level: '已验证',
    },
    {
      rule: '日内 T',
      now: '不做；开仓只在 09:30–10:00，10:00 之后不追价',
      why: t
        ? `d 与当日收益 corr ${t.corr_day_ret}：上涨日 ${bp(t.up.mean_bp)}bp、下跌日 +${t.down.mean_bp}bp；毛 ${t.d_mean_bp}bp < 双边成本 ${t.round_trip_cost_bp}bp`
        : '与当日方向强负相关，胜率是样本期方向的产物',
      level: '禁止',
    },
    {
      rule: '格位分配',
      now: '格位不够时：位置深的先上，同深度按波动分位',
      why: '14 个排序变量里 13 个月度 CI 含 0；唯一排除 0 的关注度变量过不了多重检验 ⇒ 只当分配规则，不当 alpha',
      level: '待验证',
    },
  ]

  const LEVEL_TONE: Record<string, 'accent' | 'warn' | 'danger' | undefined> = {
    已采纳: 'accent', 已验证: undefined, 待验证: 'warn', 禁止: 'danger',
  }

  if (!plan && !res) {
    return (
      <div className="py-12 text-center text-[12px] text-muted">
        还没有策略读数：重跑 <code className="text-[11px]">analysis/etf_intraday.py</code> 生成预算块，
        <code className="text-[11px] ml-1">analysis/etf_strategy_research.py</code> 生成证据快照。
      </div>
    )
  }

  return (
    <div className="space-y-4">
      <Callout tone="accent" icon={Clock}>
        <b>只有一个策略：JB0。六格等权、固定 20 个交易日、剩余资金买国债。</b>
        它和账户（<code className="text-[11px]">data/etf_watch/account.json</code>）跑同一套规则；
        页面的「档位」只表达期望持有期，仓位由「还剩几格」决定。
      </Callout>

      {plan?.error && (
        <Callout tone="warn" icon={AlertTriangle}>
          预算计划生成失败：{plan.error}。候选表仍然可读，但今天没有可执行的格位建议。
        </Callout>
      )}

      {bud && (
        <StatStrip
          items={[
            { label: '账户权益', value: money(bud.equity), sub: `账户读数 ${plan?.identity?.account_asof ?? '--'}` },
            { label: '一格', value: money(bud.slot_amount), tone: 'accent', sub: `权益 / ${bud.slots}` },
            {
              label: '已用 / 剩余格',
              value: `${bud.used_slots} / ${bud.free_slots}`,
              tone: bud.frozen && bud.free_slots === 0 ? 'warn' : undefined,
              sub: bud.frozen ?? `腿 1 市值 ${money(bud.leg1_value)}`,
            },
            {
              label: '国债（剩余资金）',
              value: money(plan?.defensive?.value ?? 0),
              sub: plan?.defensive?.weight != null ? `占权益 ${(plan.defensive.weight * 100).toFixed(1)}%` : '收盘后按差额调仓',
            },
          ]}
        />
      )}

      <Panel title="六条规则与证据等级" hint="已采纳 = 账户在执行；禁止 = 不要加回来" flush>
        <div className="overflow-x-auto">
          <table className="w-full">
            <thead>
              <tr>
                <Th align="left">规则</Th>
                <Th align="left">现在的写法</Th>
                <Th align="left">依据</Th>
                <Th align="left">等级</Th>
              </tr>
            </thead>
            <tbody>
              {RULES.map(r => (
                <tr key={r.rule}>
                  <Td align="left" className="whitespace-nowrap font-medium">{r.rule}</Td>
                  <Td align="left" className="text-[11px]">{r.now}</Td>
                  <Td align="left" className="max-w-[420px] text-[11px] text-muted">{r.why}</Td>
                  <Td align="left"><Badge tone={LEVEL_TONE[r.level]}>{r.level}</Badge></Td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>

      <Panel title="执行卡" hint="开仓用早盘，不做日内 T" flush>
        <table className="w-full">
          <thead>
            <tr><Th align="left">时间</Th><Th align="left">动作</Th><Th align="left">判据</Th></tr>
          </thead>
          <tbody>
            {[
              ['前一晚', '按「今天」页的下单行设条件单：限价 = 信号收盘 ×1.03', '未成交则第二天放弃，不追'],
              ['09:30–10:00', '成交窗口（占全天成交约 30%）', '流动性约为均匀时段的 3 倍，冲击最小'],
              ['10:00 之后', '不再限价追；若已错过，等下一次事件', '价格偏移的时点优势不稳定'],
              ['持有期内', '不操作：不补仓、不摊平、不设价格止损', '−8% 止损触发率 18%，EV 不变'],
              [`第 ${holdDays} 个交易日`, '收盘卖出', '到期无条件了结，不因候选失效提前'],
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

      <Panel title="挂单：低吸阶梯" hint="maker · 以开盘价向下挂" flush>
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
          挂得越低，接到的是越弱的标的：−30bp 档成交率 86%，但成交后中位还要再跌。
          挂单的优势在成本，不在选时；高抛侧没有对应优势，不设卖单。
        </div>
      </Panel>
    </div>
  )
}

// ---------- 视图 3：行业地图 ----------
function MapView({ d }: { d: EtfIntradayPayload }) {
  const q = d.today.quadrants ?? []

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
          低波行业的高波是流动性冲击、会修复；高波行业的高波是产业周期，不会在 20 日内修复。
        </div>
      </Panel>
    </div>
  )
}

// ---------- 视图 4：数据 ----------
function DataView({ d }: { d: EtfIntradayPayload }) {
  return (
    <div className="space-y-4 max-w-[780px]">
      <Panel title="数据来源">
        <div className="px-4 py-3 space-y-3 text-[12px] text-muted leading-relaxed">
          <p>
            <b className="text-text">产出者</b>：<code className="text-[11px]">analysis/etf_intraday.py</code>
            （行情就绪后自动运行）。页面只读 <code className="text-[11px]">/api/etf-intraday</code>，不重算任何口径。
            今日候选来自 <code className="text-[11px]">data/etf_watch/latest.json</code>，本页只加「象限 → 门槛」判定。
          </p>
          <p>
            <b className="text-text">样本</b>：{d.meta.n_sym} 只行业 ETF、{d.meta.n_days} 个交易日、
            {d.meta.n_unit} 个「ETF×日」，窗口 {d.meta.start} ~ {d.meta.end}。
          </p>
          <p>
            <b className="text-text">两套数据日</b>：决策更新到最近应收盘交易日（{d.today.asof ?? '--'}）；
            研究样本是固定窗口 {d.data_date}，不随行情每天变。{d.daily_last} 之后若 5min 未覆盖，
            只影响研究数字，不影响当天候选。
          </p>
        </div>
      </Panel>

      <Panel title="局限" hint="读结论前先看这四条">
        <ol className="px-4 py-3 space-y-2 text-[12px] text-muted leading-relaxed list-decimal list-inside">
          <li>
            <b className="text-text">5min 样本短。</b>2026-08 之前每只每天只有 10–19 根 bar；
            真正 48 根 bar 的交易日只有 32 个（2026-09-21 ~ 11-20），只覆盖一个市场状态。
          </li>
          <li>
            <b className="text-text">策略证据只有 17 个事件 / 10 个自然月。</b>月度 bootstrap 只有 10 个簇，
            持有期与止损只能读方向，不能读显著性。
          </li>
          <li>
            <b className="text-text">研究数字是快照。</b>四象限、载体、持有期来自
            <code className="text-[11px]"> _diag_*.py</code>，不随行情更新；要更新得重跑对应脚本。
          </li>
          <li>
            <b className="text-text">幸存者偏差。</b>ETF 池只含当前在市标的，已清盘的缺失 ⇒ 真实的「不回来」比例更高。
          </li>
        </ol>
      </Panel>

      <Panel title="自动更新">
        <div className="px-4 py-3 space-y-2 text-[11px] text-muted font-mono leading-relaxed">
          <div>收盘落盘后：扫描（etf_watch）→ 决策台出表（etf_intraday）→ 推进意向表。</div>
          <div>状态见「数据 → 同步历史」：ETF 扫描 / ETF 决策台。</div>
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
  const [preview, setPreview] = useState<{ symbol: string; name?: string } | null>(null)
  const today = useMemo(() => data?.today, [data])

  return (
    <PageFrame
      title="行业 ETF 决策台"
      eyebrow="EXECUTION · INTRADAY"
      subtitle="今天能开几格、挂什么价、什么时候走 —— 规则是 JB0 六格，档位只表达期望持有期。"
      meta={
        data ? (
          <span className="flex items-center gap-2">
            <span>决策 {today?.asof ?? '--'}</span>
            <span className="text-border">·</span>
            <span>样本 {data.data_date}</span>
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
          <div className="text-[11px] text-muted">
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
            <TodayView d={data} holdings={holdings?.items} onPreview={(s, n) => setPreview({ symbol: s, name: n })} />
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
