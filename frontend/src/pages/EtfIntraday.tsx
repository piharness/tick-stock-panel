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
  type EtfMarketGate,
} from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { Badge, Callout, PageFrame, Panel, StatStrip, Tabs } from '@/components/ui'
import { StockPreviewDialog } from '@/components/StockPreviewDialog'
import { TimingDeviationChart } from '@/components/TimingDeviationChart'

const TABS = [
  { key: 'today', label: '今天', note: '能开几格' },
  { key: 'strategy', label: '策略', note: '规则与证据' },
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
function MarketGate({ g }: { g: EtfMarketGate | null | undefined }) {
  if (!g || !g.state) return null
  const tone = g.verdict === '空仓' ? 'danger' : g.verdict === '降仓观察' ? 'warn' : 'accent'
  return (
    <Panel title="市场状态门" hint={`asof ${g.asof ?? '--'} · F3 分辨率升级（不改规则）`} flush>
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
      {g.forward && (
        <div className="px-3 py-2 border-t border-border text-[11px] text-muted">
          <b className="text-text">前向预注册 · {g.forward.version}</b>
          <span className="ml-2 tabular-nums" title={`协议哈希 ${g.forward.protocol_sha256}`}>
            目标 {g.forward.target.progress} · 对照 {g.forward.control.progress}
          </span>
          {g.forward.status === 'ERROR' ? (
            <span className="ml-2 text-warning">
              协议校验失败：{g.forward.error ?? '原因未知'}。实验已停，V1 继续记录。
            </span>
          ) : g.forward.status === 'COLLECTING' ? (
            <span className="ml-2">两组最早 12 个完整月簇前不读收益；缺失月阻塞、不跳过。</span>
          ) : (
            <span className="ml-2 inline-flex items-center gap-2">
              <Badge tone={g.forward.decision === 'PROMOTE' ? 'danger' : g.forward.decision === 'REJECT' ? 'accent' : 'warn'}>
                {g.forward.decision}
              </Badge>
              {g.forward.why}
              {g.forward.analysis && (
                <span className="tabular-nums">
                  目标 {g.forward.analysis.target_ret20_bp}bp / 差 {g.forward.analysis.difference_bp}bp
                </span>
              )}
            </span>
          )}
        </div>
      )}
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

function TodayView({ d, holdings, onPreview }: {
  d: EtfIntradayPayload
  holdings: Record<string, { codes: string[]; names: string[] }> | undefined
  onPreview: (symbol: string, name?: string) => void
}) {
  const t = d.today
  const plan = d.strategy
  const [open, setOpen] = useState<string | null>(null)
  const actionable = t.rows.filter(r => r.verdict === '核心' || r.verdict === '卫星')
  // 执行状态读**账户事实**（JB0 的 leg1 持仓），不是模拟盘：模拟盘默认账户是空的，
  // 用它会让每一行都显示「未执行」，而账户其实早就买了。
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
          { label: '核心（期望 200 日）', value: String(t.counts['核心'] ?? 0), tone: 'accent', sub: '低波行业的高波时刻' },
          { label: '卫星（20 日）', value: String(t.counts['卫星'] ?? 0), sub: '产业周期，到期就走' },
          {
            label: '今天能开',
            value: bud ? `${plan?.counts?.planned ?? 0} / ${bud.free_slots} 格` : '--',
            tone: 'accent',
            sub: bud ? `一格 ${(bud.slot_amount / 1e4).toFixed(1)} 万 · 已用 ${bud.used_slots} 格` : '账户读数缺失',
          },
          { label: '禁入 / 容量不够', value: `${t.counts['禁入'] ?? 0} / ${t.counts['容量不够'] ?? 0}`, tone: 'warn', sub: '趋势向下或装不下钱' },
        ]}
      />

      <Callout tone="accent" icon={Clock}>
        <b>今天（{t.asof ?? '--'}）有 {actionable.length} 个候选，账户还能开 {bud?.free_slots ?? '--'} 格。</b>
        位置门槛按象限分：核心 dd ≤ −30%、卫星 −50% &lt; dd ≤ −35%、观察 dd ≤ −45%——按「跌的原因」定，
        不是一刀切。但<b>档位只决定期望持有期，不决定仓位</b>：仓位由六格预算给，一格 = 权益 / 6。
        <span className="block mt-1 text-muted">
          旧版给每个候选 60% / 30%：2 个核心 + 4 个卫星合计 240%，账户装不下。现在超出的候选进「跳过」，
          原因写在「策略」页。
        </span>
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
                <tr><td className="px-2 py-3 text-[12px] text-muted text-left" colSpan={10}>今天没有符合条件的行业——这是常态，不是异常。</td></tr>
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
              <Th>期望持有</Th>
              <Th>名义仓位</Th>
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
        <div className="px-3 py-2 text-[11px] text-muted border-t border-border">
          <b className="text-text">名义仓位不是下单仓位。</b>表里的 60% / 30% 是研究分层对「该拿多重」的表达；
          真正下多少由六格预算决定（一格 = 权益 / 6），见「策略」页。账户只执行 20 日腿，
          核心档的 200 日只是<span className="text-text">期望持有期</span>，目前没有账户在执行它。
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
      <Callout tone="warn" icon={AlertTriangle}>
        <b>这一页的时点是「研究读数」，不是下单指令。</b>
        日均曲线的最优点会随样本窗口漂移（前后半段最便宜的时刻不是同一个），
        而「11:30 卖、14:45 买回」的价差与当日涨跌相关 −0.75 —— 已经证伪。
        <span className="block mt-1 text-muted">
          能照做的只有两件：<b className="text-text">开仓在早盘 30 分钟内</b>（成交额占全天约 30%，冲击最小）、
          <b className="text-text">按限价阶梯挂单</b>（成交率与成交后表现见下表）。曲线用来看形状，不用来挑时点。
        </span>
      </Callout>

      <StatStrip
        items={[
          {
            label: '日均最便宜时点',
            value: `${pooledBuy.hm}`,
            tone: 'accent',
            sub: `相对收盘 ${bp(pooledBuy.bp)}bp · 48 时点均值的最小值（样本内）`,
          },
          {
            label: '日均最贵时点',
            value: `${pooledSell.hm}`,
            sub: `相对收盘 ${bp(pooledSell.bp)}bp · 与最便宜只隔 35 分钟，说明是噪声`,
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
  const indD: EtfIntradayIndD[] = d.research.intraday_industry?.data ?? []
  const good = [...indD].sort((a, b) => b.d_bp - a.d_bp).slice(0, 8)
  const bad = [...indD].sort((a, b) => a.d_bp - b.d_bp).slice(0, 5)
  const tss = d.research.t_shape_stock?.data

  return (
    <div className="space-y-4">
      <Callout tone="accent" icon={Clock}>
        <b>T+1 决定了形状的定义。</b>当日买入不可当日卖出，日内 T 只能是「先卖旧仓 → 尾盘买回」。
        所以衡量的不是「低买高卖」，而是<b>「11:30 卖、14:45 买回」的价差</b>。
        <span className="block mt-1 text-warning">
          但这条已经在「策略」页被证伪：价差与当日涨跌的相关性是 −0.75，涨日 −74bp、跌日 +80bp，
          毛 8bp 低于双边成本 12bp。<b>下面的表只作研究读留存，不是操作建议。</b>
        </span>
      </Callout>

      <StatStrip
        items={[
          {
            label: '四格读数',
            value: '已证伪',
            tone: 'warn',
            size: 'sm' as const,
            sub: '个股 27 个月复算：四格全正，筛选力消失',
          },
          {
            label: '最高格',
            value: best.tag.replace(' · ', '·'),
            tone: 'accent',
            size: 'sm' as const,
            sub: `${bp(best.mean_bp)}bp · 胜率 ${pct(best.win)} · 短样本 ${best.months} 月`,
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

      {tss && (
        <Panel title="机制验证：把「四格」拿到个股 27 个月复算" hint="analysis/_diag_t_shape_stock.py · 研究快照" tone="warn" flush>
          <div className="px-3 py-2 text-[11px] text-warning border-b border-border">
            上面四格里「上午续创新高 → 做 T 有利（+40~51bp）」是 3 个月短样本的分化。
            换到个股 5min（{tss.full.months} 个月、{tss.full.n} 个 unit）复算同一四格，
            <b>四个格子全部为正（+25~32bp），差异只剩 5~7bp，筛选力消失</b>——
            ETF 那格「早盘涨·上午未创新高 −23bp」与个股同期 +52.8bp 方向相反。
            结论：尾盘回落是市场共性，筛选条件是噪声；做 T 没有可用的筛选条件。
          </div>
          <div className="overflow-x-auto">
            <table className="w-full">
              <thead>
                <tr>
                  <Th align="left">形状</Th>
                  <Th>个股全样本</Th>
                  <Th>个股 ETF 同期</Th>
                </tr>
              </thead>
              <tbody>
                {tss.full.cells.map((c, i) => {
                  const sub = tss.etf_period_sub.cells[i]
                  return (
                    <tr key={c.tag}>
                      <Td align="left">{c.tag}</Td>
                      <Td className="tabular-nums">
                        <Signed v={c.mean_bp} /> <span className="text-muted text-[11px]">({pct(c.win)})</span>
                      </Td>
                      <Td className="tabular-nums">
                        {sub ? <><Signed v={sub.mean_bp} /> <span className="text-muted text-[11px]">({pct(sub.win)})</span></> : '--'}
                      </Td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
          <div className="px-3 py-2 text-[11px] text-muted border-t border-border">
            个股 d=11:30/14:45−1 的月均值在 {tss.full.by_month.length} 个月里于
            {Math.min(...tss.full.by_month.map(m => m.d_bp)).toFixed(0)}bp ~ {Math.max(...tss.full.by_month.map(m => m.d_bp)).toFixed(0)}bp
            间波动，强度随市场状态走，不是可交易的稳定结构。
          </div>
        </Panel>
      )}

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

      <Panel title="执行卡" hint="开仓用早盘，不做日内 T" flush>
        <table className="w-full">
          <thead>
            <tr><Th align="left">时间</Th><Th align="left">动作</Th><Th align="left">判据</Th></tr>
          </thead>
          <tbody>
            {[
              ['前一晚', '按「今天」页的下单行设条件单：限价 = 信号收盘 ×1.03', '未成交则第二天放弃，不追'],
              ['09:30–10:00', '成交窗口（占全天成交约 30%）', '流动性 3 倍于均匀时段，冲击最小'],
              ['10:00 之后', '不再限价追；若已错过，等下一次事件', '价格偏移的时点优势不稳定（策略页 E 组）'],
              ['持有期内', '不操作：不补仓、不摊平、不设价格止损', '−8% 止损触发率 18%，EV 基本不变'],
              ['第 20 个交易日', '收盘卖出（或按六格到期）', '到期无条件了结，不因候选失效提前'],
            ].map(([a, b, c]) => (
              <tr key={a}>
                <Td align="left" className="tabular-nums whitespace-nowrap">{a}</Td>
                <Td align="left">{b}</Td>
                <Td align="left" className="text-muted text-[11px]">{c}</Td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="px-3 py-2 text-[11px] text-muted border-t border-border">
          原来的「11:30 限价卖 1/3 → 14:45 买回」已撤销：那套动作的收益全部来自「当天跌了」，
          涨日要倒亏 74bp。见「策略」页 D 组。
        </div>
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

// ---------- 视图：策略（规则与证据） ----------
function money(v: number | null | undefined) {
  if (v == null || Number.isNaN(v)) return '--'
  return `${(v / 1e4).toFixed(1)} 万`
}

function StrategyView({ d }: { d: EtfIntradayPayload }) {
  const plan = d.strategy
  const res = d.research.strategy?.data
  const bud = plan?.budget
  const sorter = res?.sorter
  const carrier = res?.carrier
  const exit = res?.exit
  const t = res?.t_spread
  const exec = res?.execution

  const RULES: { rule: string; now: string; why: string; level: '已采纳' | '已验证' | '待验证' | '已证伪' }[] = [
    {
      rule: '入场',
      now: '候选段首日收盘确认 → 次日开盘挂限价 = 信号收盘 ×1.03，未成交则放弃',
      why: '34 事件 / 14 月：开盘中位 +49bp，收盘 +1.5bp（t=2.47，in-sample）',
      level: '已采纳',
    },
    {
      rule: '仓位',
      now: '权益 / 6 一格，最多 6 格，剩余买 511010 国债',
      why: 'JB0 回放 年化 7.78% / MDD −7.72%（ratio 1.008，门槛 0.93）；旧「核心 60%+卫星 30%」在 6 个候选时合计 240%，装不下',
      level: '已采纳',
    },
    {
      rule: '载体',
      now: '同行业拆 2 只等权（成交额最大的两只）',
      why: `行业内 20 日收益 sd 中位 ${carrier?.sd_med_bp ?? '160'}bp、极差 ${carrier?.range_med_bp ?? '429'}bp；规模/振幅/偏离的载体 IC 都在 ±0.04 内 ⇒ 方差问题，不是 alpha 问题`,
      level: '已验证',
    },
    {
      rule: '出场',
      now: '第 20 个交易日收盘卖出；不设价格止损',
      why: exit
        ? `20 日 EV ${exit.holding.find(h => h.days === 20)?.ev_bp ?? '--'}bp、p10 ${exit.holding.find(h => h.days === 20)?.p10_bp ?? '--'}bp；−3% 止损触发 47%，EV 砍到 +755bp 且 p10 更差（−419bp）；−8% 止损触发 18%、EV 不变`
        : '价格止损在跳空面前无效；风险由 p10 定仓',
      level: '已验证',
    },
    {
      rule: '日内 T',
      now: '不做（原「11:30 卖、14:45 买回」撤销）',
      why: t
        ? `d 与当日收益 corr ${t.corr_day_ret}；上涨日 ${t.up.mean_bp}bp / 下跌日 +${t.down.mean_bp}bp；毛 ${t.d_mean_bp}bp < 双边成本 ${t.round_trip_cost_bp}bp`
        : '与当日方向强负相关，胜率是样本期方向的产物',
      level: '已证伪',
    },
    {
      rule: '格位分配',
      now: '格位不够时：位置深的先上，同深度按波动分位',
      why: '14 个排序变量里 13 个的月度 CI 含 0；唯一排除 0 的是「关注度 amt20/amt250」（IC −0.075），14 次检验下 Bonferroni 后不显著 ⇒ 只当分配规则，不当 alpha',
      level: '待验证',
    },
  ]

  const LEVEL_TONE: Record<string, 'accent' | 'warn' | 'danger' | undefined> = {
    已采纳: 'accent', 已验证: undefined, 待验证: 'warn', 已证伪: 'danger',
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
        <b>这一页只有一个策略：JB0。</b>六格等权、固定 20 个交易日、剩余资金买国债。
        它和账户（<code className="text-[11px]">data/etf_watch/account.json</code>）跑的是同一套规则，
        页面上的「档位」只表达期望持有期，<b>不再决定仓位</b>。
        <span className="block mt-1 text-muted">
          旧版给每个候选一个计划仓位（核心 60% / 卫星 30%）：同一天 2 个核心 + 4 个卫星 = 240%，
          账户装不下，读者只能自己发现。现在仓位由「还剩几格」决定。
        </span>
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
              sub: `腿 1 市值 ${money(bud.leg1_value)}`,
            },
            {
              label: '国债（剩余资金）',
              value: money(plan?.defensive?.value ?? 0),
              sub: plan?.defensive?.weight != null ? `占权益 ${(plan.defensive.weight * 100).toFixed(1)}%` : '收盘后按差额调仓',
            },
          ]}
        />
      )}

      {plan && (
        <Panel
          title="今天怎么下"
          hint={plan.counts ? `${plan.counts.actionable} 个候选 · 计划 ${plan.counts.planned} 笔 · 跳过 ${plan.counts.skipped}` : undefined}
          flush
        >
          <div className="overflow-x-auto">
            <table className="w-full">
              <thead>
                <tr>
                  <Th align="left">行业</Th>
                  <Th align="left">档</Th>
                  <Th>dd</Th>
                  <Th>vol 分位</Th>
                  <Th align="left">载体（拆 2 只）</Th>
                  <Th>限价</Th>
                  <Th>股数</Th>
                  <Th>金额</Th>
                </tr>
              </thead>
              <tbody>
                {plan.orders.length === 0 && (
                  <tr>
                    <td colSpan={8} className="px-2 py-3 text-left text-[12px] text-muted">
                      今天没有可下的单 —— 要么没有候选，要么格位已满。这是常态，不是异常。
                    </td>
                  </tr>
                )}
                {plan.orders.map(o => (
                  <Fragment key={o.industry}>
                    {o.legs.map((l, i) => (
                      <tr key={l.symbol}>
                        {i === 0 && (
                          <>
                            <Td align="left" className="align-top">{o.industry}</Td>
                            <Td align="left" className="align-top"><Badge tone={BUCKET_TONE[o.tier]}>{o.tier}</Badge></Td>
                            <Td className="align-top tabular-nums">{pct(o.dd)}</Td>
                            <Td className="align-top tabular-nums">{o.vol_pct == null ? '--' : `${o.vol_pct}%`}</Td>
                          </>
                        )}
                        {i > 0 && <><Td align="left">{''}</Td><Td align="left">{''}</Td><Td>{''}</Td><Td>{''}</Td></>}
                        <Td align="left" className="text-[11.5px]">
                          <span className="text-text">{l.name}</span>
                          <span className="ml-1 font-mono text-[10px] text-muted">{l.symbol}</span>
                        </Td>
                        <Td className="tabular-nums">{l.limit.toFixed(3)}</Td>
                        <Td className="tabular-nums">{l.shares}</Td>
                        <Td className="tabular-nums">{money(l.amount)}</Td>
                      </tr>
                    ))}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
          <div className="space-y-1 border-t border-border px-3 py-2 text-[11px] text-muted">
            <div>
              进场：<b className="text-text">次日开盘挂限价</b>（= 信号收盘 ×1.03），未成交就放弃 —— 不追已经修复出区间的事件。
              成交在<b className="text-text">早盘</b>：09:35 单根 5min 占全天成交 6.4%（均匀应为 2.1%）。
            </div>
            <div>
              出场：进场后第 {plan.rules?.hold_days ?? 20} 个交易日收盘卖出。<b className="text-text">不设价格止损</b>、不摊平、不加杠杆。
            </div>
            {plan.skipped.length > 0 && (
              <div className="pt-1">
                <span className="text-text">跳过：</span>
                {plan.skipped.map(s => `${s.industry}（${s.why}）`).join('；')}
              </div>
            )}
          </div>
        </Panel>
      )}

      <Panel title="六条规则，各自的证据等级" hint="已采纳 = 已在账户执行；已证伪 = 不要加回来" flush>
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
                  <Td align="left" className="text-[11.5px]">{r.now}</Td>
                  <Td align="left" className="max-w-[420px] text-[11px] text-muted">{r.why}</Td>
                  <Td align="left"><Badge tone={LEVEL_TONE[r.level]}>{r.level}</Badge></Td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>

      {sorter && (
        <Panel
          title="A · 候选池里能不能排序"
          hint={`${sorter.pool.rule} · ${sorter.pool.months} 个自然月 · 因变量 = 相对全行业 20 日收益`}
          flush
        >
          <div className="overflow-x-auto">
            <table className="w-full">
              <thead>
                <tr>
                  <Th align="left">排序变量</Th>
                  <Th>rank IC</Th>
                  <Th>95% CI</Th>
                  <Th>前半 / 后半</Th>
                  <Th>月命中</Th>
                  <Th>结论</Th>
                </tr>
              </thead>
              <tbody>
                {sorter.rows.map(r => {
                  const pass = r.lo > 0 || r.hi < 0
                  const stable = r.half_a != null && r.half_b != null && Math.sign(r.half_a) === Math.sign(r.half_b)
                  return (
                    <tr key={r.score}>
                      <Td align="left">
                        <span className="font-mono text-[11px]">{r.score}</span>
                        <span className="ml-1.5 text-[11px] text-muted">{r.label}</span>
                      </Td>
                      <Td className="tabular-nums">{bp(r.ic, 3)}</Td>
                      <Td className="text-[11px] tabular-nums text-muted">{bp(r.lo, 3)} ~ {bp(r.hi, 3)}</Td>
                      <Td className="text-[11px] tabular-nums text-muted">
                        {r.half_a == null ? '--' : `${bp(r.half_a, 3)} / ${bp(r.half_b, 3)}`}
                      </Td>
                      <Td className="tabular-nums">{r.month_hit}%</Td>
                      <Td>
                        {pass ? (
                          <Badge tone={stable ? 'accent' : 'warn'}>{stable ? '待验证' : '单次命中'}</Badge>
                        ) : (
                          <span className="text-[11px] text-muted">无</span>
                        )}
                      </Td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
          <div className="space-y-1 border-t border-border px-3 py-2 text-[11px] text-muted">
            <div>
              <b className="text-text">14 个变量、每个都做一次 95% CI</b>，纯运气也有约 25% 概率至少一个「显著」。
              所以单条命中的判据不是「CI 不含 0」，而是<b className="text-text">前后半段同号 + 逐月命中率</b>。
            </div>
            <div>
              负控（同日内打乱分数）：
              {sorter.negative_control.map(n => `${n.score} ${bp(n.ic, 3)}`).join('、')} —— 都应回到 0 附近。
            </div>
            <div>
              结论：<b className="text-text">只有 act（关注度）前后半段同号，但它过不了多重检验</b>。
              候选池内没有可用作 alpha 的横截面信号 —— 排序只用于「格位不够时谁先上」。
            </div>
          </div>
        </Panel>
      )}

      {carrier && (
        <Panel title="B · 载体：离散很大，但挑不出来" hint={`${carrier.n_pairs} 个行业-日（同行业 ≥3 只）`} flush>
          <div className="grid gap-x-6 gap-y-3 px-3 py-3 sm:grid-cols-3">
            <div>
              <div className="text-[10px] uppercase tracking-wide text-muted">行业内 20 日收益 sd</div>
              <div className="font-mono text-[16px] tabular-nums text-text">
                {carrier.sd_med_bp.toFixed(0)}bp
                <span className="ml-1 text-[11px] text-muted">p90 {carrier.sd_p90_bp.toFixed(0)}bp</span>
              </div>
            </div>
            <div>
              <div className="text-[10px] uppercase tracking-wide text-muted">行业内最大 − 最小</div>
              <div className="font-mono text-[16px] tabular-nums text-text">
                {carrier.range_med_bp.toFixed(0)}bp
                <span className="ml-1 text-[11px] text-muted">p90 {carrier.range_p90_bp.toFixed(0)}bp</span>
              </div>
            </div>
            <div>
              <div className="text-[10px] uppercase tracking-wide text-muted">买最大只 vs 行业均值</div>
              <div className="font-mono text-[16px] tabular-nums text-text">
                <Signed v={carrier.largest_vs_mean.mean_bp} />
                <span className="ml-1 text-[11px] text-muted">胜率 {pct(carrier.largest_vs_mean.win)}</span>
              </div>
            </div>
          </div>
          <table className="w-full border-t border-border">
            <thead>
              <tr>
                <Th align="left">可观测变量</Th>
                <Th>载体 IC</Th>
                <Th>样本日</Th>
                <Th align="left">读法</Th>
              </tr>
            </thead>
            <tbody>
              {carrier.carrier_ic.map(c => (
                <tr key={c.score}>
                  <Td align="left">{c.label} <span className="ml-1 font-mono text-[10px] text-muted">{c.score}</span></Td>
                  <Td className="tabular-nums">{bp(c.ic, 3)}</Td>
                  <Td className="tabular-nums text-muted">{c.n_days}</Td>
                  <Td align="left" className="text-[11px] text-muted">
                    {Math.abs(c.ic) < 0.05 ? '没有区分力' : '待验证'}
                  </Td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="border-t border-border px-3 py-2 text-[11px] text-muted">
            选错载体的代价（sd 中位 {carrier.sd_med_bp.toFixed(0)}bp）远大于交易成本（6bp/边），
            但没有任何可观测变量能预测哪只更好。所以规则是<b className="text-text">拆 2 只等权</b>：
            把 160bp 的载体噪声降到约 113bp，代价是每笔多 1.5bp 佣金。
          </div>
        </Panel>
      )}

      {exit && (
        <div className="grid gap-4 lg:grid-cols-2">
          <Panel title="C · 持有期" hint={`${exit.events} 个事件 / ${exit.clusters} 个自然月`} flush>
            <table className="w-full">
              <thead>
                <tr><Th>持有</Th><Th>EV</Th><Th>p10</Th><Th>EV/|p10|</Th><Th>胜率</Th></tr>
              </thead>
              <tbody>
                {exit.holding.map(h => (
                  <tr key={h.days} className={h.days === 20 ? 'bg-accent/5' : undefined}>
                    <Td className="tabular-nums">{h.days} 日</Td>
                    <Td><Signed v={h.ev_bp} /></Td>
                    <Td><Signed v={h.p10_bp} /></Td>
                    <Td className="tabular-nums">{h.ev_over_p10 ?? '--'}</Td>
                    <Td>{pct(h.win)}</Td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="border-t border-border px-3 py-2 text-[11px] text-muted">
              风险调整口径（EV/|p10|）在 5–40 日之间是平的（2.9–3.5），没有明显拐点；60 日的 EV 更高，
              但左尾从 −362bp 恶化到 −600bp —— 那是加杠杆，不是改善。
              <b className="text-text">账户按 20 日（JB0 契约）</b>，研究上不支持为了多 300bp 把持有期拉到 60 日。
            </div>
          </Panel>

          <Panel title="C · 价格止损值不值" hint="20 日兜底，先触发者算" flush>
            <table className="w-full">
              <thead>
                <tr><Th>止损</Th><Th>触发率</Th><Th>EV</Th><Th>中位</Th><Th>胜率</Th></tr>
              </thead>
              <tbody>
                {exit.stops.map(s => (
                  <tr key={s.stop_pct}>
                    <Td className="tabular-nums">{s.stop_pct.toFixed(0)}%</Td>
                    <Td className="tabular-nums text-muted">{s.fired}%</Td>
                    <Td><Signed v={s.ev_bp} /></Td>
                    <Td><Signed v={s.med_bp} /></Td>
                    <Td>{pct(s.win)}</Td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="border-t border-border px-3 py-2 text-[11px] text-muted">
              −3% 触发 47%、把 EV 从 +1095bp 砍到 +755bp；−8% 触发 18%、EV 基本不变。
              <b className="text-text">风险由 p10 定仓，不由止损定</b> —— 跳空面前止损无效。
            </div>
          </Panel>
        </div>
      )}

      {t && (
        <Panel title="D · 「11:30 卖、14:45 买回」被证伪" hint={`${t.units} 个 ETF×日 · ${t.days} 个交易日`} tone="warn" flush>
          <div className="grid gap-x-6 gap-y-3 px-3 py-3 sm:grid-cols-4">
            {[
              { k: 'd 均值（毛）', v: `${bp(t.d_mean_bp)}bp`, sub: `中位 ${bp(t.d_med_bp)}bp` },
              { k: '与当日收益相关', v: t.corr_day_ret.toFixed(2), sub: '越接近 −1 越是方向残影' },
              { k: '上涨日', v: `${bp(t.up.mean_bp)}bp`, sub: `胜率 ${pct(t.up.win)}` },
              { k: '下跌日', v: `${bp(t.down.mean_bp)}bp`, sub: `胜率 ${pct(t.down.win)}` },
            ].map(x => (
              <div key={x.k}>
                <div className="text-[10px] uppercase tracking-wide text-muted">{x.k}</div>
                <div className="font-mono text-[15px] tabular-nums text-text">{x.v}</div>
                <div className="text-[10.5px] text-muted">{x.sub}</div>
              </div>
            ))}
          </div>
          <div className="border-t border-border px-3 py-2 text-[11px] leading-relaxed text-muted">
            同样是「11:30 卖、14:45 买」，<b className="text-text">上涨日 −{Math.abs(t.up.mean_bp).toFixed(0)}bp、下跌日 +{t.down.mean_bp.toFixed(0)}bp</b>：
            它赚的不是日内结构，是当天跌了。整体毛 {t.d_mean_bp}bp 低于双边成本 {t.round_trip_cost_bp}bp。
            <b className="text-text">所以默认不做 T</b>；「哪些行业能做 T」那张表只作为研究读留存，不再是操作建议。
          </div>
        </Panel>
      )}

      {exec && (
        <Panel title="E · 什么时候成交" hint="价格偏移不稳定，成交额份额稳定" flush>
          <div className="overflow-x-auto">
            <table className="w-full">
              <thead>
                <tr><Th align="left">时点</Th><Th>相对收盘</Th><Th>成交额份额</Th><Th align="left">读法</Th></tr>
              </thead>
              <tbody>
                {exec.by_time.map(r => (
                  <tr key={r.hm}>
                    <Td align="left" className="tabular-nums">{r.hm}</Td>
                    <Td><CostBp v={r.dev_bp} /></Td>
                    <Td className="tabular-nums">{r.vshare.toFixed(1)}%</Td>
                    <Td align="left" className="text-[11px] text-muted">
                      {r.vshare >= 5 ? '流动性 3 倍于均匀，适合成交' : r.vshare <= 2.4 ? '流动性偏低' : ''}
                    </Td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="space-y-1 border-t border-border px-3 py-2 text-[11px] text-muted">
            <div>
              前半段最便宜的时点：
              {exec.halves[0]?.cheapest.map(c => `${c.hm}（${bp(c.dev_bp)}bp）`).join('、')}；
              后半段：
              {exec.halves[1]?.cheapest.map(c => `${c.hm}（${bp(c.dev_bp)}bp）`).join('、')}。
            </div>
            <div>
              两段的最优点不是一个地方 —— <b className="text-text">时点优势是样本噪声</b>；
              唯一稳定的是早盘成交额份额（09:35 单根 6.4% vs 均匀 2.1%）。所以规则只写「早盘成交」，不写「几点几分」。
            </div>
          </div>
        </Panel>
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
          <li>
            <b className="text-text">「11:30 卖、14:45 买回的日内 T 能赚钱」</b>：这个价差与当日涨跌的相关性
            是 −0.75（涨日 −74bp、跌日 +80bp），整体毛 8.4bp 低于双边成本 12bp。
            原来的高胜率是样本期偏跌的产物。已撤销这条操作建议。
          </li>
          <li>
            <b className="text-text">「每个候选给它一个计划仓位」</b>：核心 60% + 卫星 30%，
            6 个候选就是 240%，账户装不下。仓位不该由档位决定，应由「还剩几格」决定。
          </li>
          <li>
            <b className="text-text">「日内时点能挑」</b>：把样本对半分，前半段最便宜是 10:30、
            后半段是 09:35 —— 最优点不稳定。稳定的只有成交额份额（早盘 3 倍）。
          </li>
        </ol>
      </Panel>

      <Panel title="必须知道的四条局限">
        <ol className="px-4 py-3 space-y-2 text-[12.5px] text-muted leading-relaxed list-decimal list-inside">
          <li>
            <b className="text-text">样本期短，而且不是「往前拉就能变长」。</b>5min 数据 2026-08 之前是稀疏的
            （每只每天只有 10–19 根 bar），真正有 48 根 bar 的交易日只有 <b className="text-text">32 个</b>
            （2026-09-21 ~ 11-20），并且只覆盖一个市场状态。形状表 {d.shape.months} 个自然月，行业级事件 3–14 次/行业。
          </li>
          <li>
            <b className="text-text">策略证据里的事件只有 17 个 / 10 个自然月</b>（跨 2018–2026）。
            月度 bootstrap 只有 10 个簇 ⇒ 持有期与止损那两张表只能读方向，不能读显著性。
          </li>
          <li>
            <b className="text-text">研究快照不是每日数据。</b>恢复统计、半仓网格、行业 d 值、策略五组检验
            来自 <code>_diag_*.py</code>，不随行情更新；页面标了「研究快照」。要更新得重跑对应脚本。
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
            <TodayView d={data} holdings={holdings?.items} onPreview={(s, n) => setPreview({ symbol: s, name: n })} />
          )}
          {tab === 'timing' && <TimingView d={data} />}
          {tab === 'strategy' && <StrategyView d={data} />}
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
