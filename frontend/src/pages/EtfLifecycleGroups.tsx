/**
 * /etf-lifecycle 折叠视图 —— 同一指数的多只 ETF 折成一行，展开才是成员。
 *
 * 为什么要有这一层：当前 647 只里有 489 只挤在 117 个主题上（沪深300 22 只、中证500 16 只），
 * 平铺表把「同一根指数的 22 个副本」当成 22 个独立选项，读者无法判断该看哪一行。
 * 折叠之后，一行 = 一个真实的标的，展开才是「这只指数有哪几个壳、每个壳贵不贵」。
 *
 * 四条不要改回去：
 *   1) 组行按 20 日日均额降序，成员也按它降序；**不提供按距低点排序** ——
 *      主题内去均值后 structural 位置的信息为 0（见 etf-lifecycle-shape-20261213.md §1），
 *      给它排序入口等于邀请读者用它选品。
 *   2) 距低点/回撤**不上色**：只有涨跌（60 日收益）走 bull/bear。
 *   3) 组内状态同态（某态 ≥90%）时只写一个态名、不写计数 —— 同指数的 ETF 会同态进出，
 *      「底部形成 11」会被读成「11 只都在底部」，实际是「11 只在跟踪同一根指数」。
 *   4) 费率/规模/份额变化缺失时显示「—」，不显示 0；口径写在成员表头和页脚，不在每行重复。
 */
import { useEffect, useState } from 'react'
import { ChevronRight } from 'lucide-react'
import type { EtfLifecycleGroup, EtfLifecycleGroups } from '@/lib/api'
import { CatBadge } from '@/components/ui'
import { cn } from '@/lib/cn'
import { STATE_ORDER, STATE_TONE, money, signed } from '@/lib/etfLifecycleState'

type StateCell = { state: string; label: string }

/** 成员行内部网格：与组行的列宽无关，成员是另一个粒度（一只一行的成本可比项）。
 *  2026-12-14 删「距低点/回撤」两列：groups.json 的 dist_from_low 是 **250 日低点**口径
 *  （groups.py 的 lo250），主表 items 的同名字段是**本轮低点**（状态机 run_low）——
 *  同名列两种口径，且 12-13 shape 裁决已证位置类指标在主题内信息为 0。
 *  2026-12-20 补成本四列：费率（管理+托管）、规模（份额×收盘）、份额变化（20 披露日）；
 *  加上 20 日均额，同一个主题的壳才有「贵不贵、有没有人在跑」的可比口径。 */
const MEMBER_GRID =
  'grid grid-cols-[78px_minmax(120px,1fr)_74px_44px_78px_54px_68px_62px_54px_52px] items-center gap-2'

function stateMix(g: EtfLifecycleGroup, stateOf: Map<string, StateCell>) {
  const counts = new Map<string, { label: string; n: number }>()
  for (const m of g.members) {
    const s = stateOf.get(m.symbol)
    if (!s) continue
    const cur = counts.get(s.state)
    if (cur) cur.n += 1
    else counts.set(s.state, { label: s.label, n: 1 })
  }
  const total = g.members.length || 1
  const order: readonly string[] = STATE_ORDER
  const rows = [...counts.entries()]
    .map(([state, v]) => ({ state, ...v }))
    .sort((a, b) => b.n - a.n || order.indexOf(a.state) - order.indexOf(b.state))
  return { rows, total }
}

function GroupState({ g, stateOf, labels }: { g: EtfLifecycleGroup; stateOf: Map<string, StateCell>; labels?: Record<string, string> }) {
  const { rows, total } = stateMix(g, stateOf)
  if (!rows.length) return <span className="text-[11px] text-secondary">—</span>
  // 同态：一个态覆盖 ≥90% 的成员 —— 只写态名，不写计数（同指数同态进出，计数会被误读）
  if (rows[0].n / total >= 0.9) {
    const label = labels?.[rows[0].state] ?? rows[0].label
    return <CatBadge tone={STATE_TONE[rows[0].state] ?? 6}>{label}</CatBadge>
  }
  return (
    <span className="font-mono text-[10px] tabular-nums text-secondary">
      {rows.slice(0, 3).map(r => `${labels?.[r.state] ?? r.label} ${r.n}`).join(' · ')}
    </span>
  )
}

export function EtfGroupTable({
  groups, summary, stateOf, onPick, selectedSymbol, labels, autoOpenThemes,
}: {
  groups: EtfLifecycleGroup[]
  summary?: EtfLifecycleGroups['summary']
  /** symbol → 五态。成员对象里不带状态，页面从 items 直接给，避免两处各算一次。 */
  stateOf: Map<string, StateCell>
  onPick: (symbol: string, name: string) => void
  selectedSymbol?: string | null
  /** state → 中文文案（payload.states）。stale 改写后同桶成员的 label 可能不一致，
   *  聚合显示必须按 state 唯一取值，不能用「桶里第一个成员的 label」。 */
  labels?: Record<string, string>
  /** 搜索命中的组：自动展开，避免「搜到了组却还要手动点开」 */
  autoOpenThemes?: string[]
}) {
  // 默认只展开第一组：首屏能看见「组 → 成员」的层级，又不至于 647 行全铺开
  const [open, setOpen] = useState<Set<string>>(() => new Set(groups.slice(0, 1).map(g => g.theme)))
  const toggle = (theme: string) =>
    setOpen(prev => {
      const next = new Set(prev)
      if (next.has(theme)) next.delete(theme)
      else next.add(theme)
      return next
    })

  useEffect(() => {
    if (!autoOpenThemes?.length) return
    setOpen(prev => {
      const next = new Set(prev)
      let changed = false
      for (const theme of autoOpenThemes) {
        if (!next.has(theme)) { next.add(theme); changed = true }
      }
      return changed ? next : prev
    })
  }, [autoOpenThemes])

  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[1000px] border-collapse text-[11px]">
        <colgroup>
          <col style={{ width: 210 }} />
          <col style={{ width: 44 }} />
          <col style={{ width: 168 }} />
          <col />
          <col style={{ width: 92 }} />
          <col style={{ width: 84 }} />
          <col style={{ width: 92 }} />
        </colgroup>
        <thead>
          <tr className="border-b border-border text-[10px] uppercase tracking-wider text-secondary">
            <th className="py-2 pl-3 pr-2 text-left font-normal">主题</th>
            <th className="px-2 py-2 text-right font-normal">只数</th>
            <th className="px-2 py-2 text-left font-normal">组内状态</th>
            <th className="px-2 py-2 text-left font-normal">代表（20 日额最大）</th>
            <th className="px-2 py-2 text-right font-normal">20 日均额</th>
            <th className="px-2 py-2 text-right font-normal">跟踪偏差</th>
            <th className="py-2 pl-2 pr-3 text-right font-normal">60 日极差</th>
          </tr>
        </thead>
        <tbody>
          {groups.map(g => {
            const isOpen = open.has(g.theme)
            const leader = g.members.find(m => m.is_leader)
            const feeText = (v: number | null | undefined) =>
              v == null ? '—' : `${(v * 100).toFixed(2)}%`
            return [
              <tr
                key={g.theme}
                role="button"
                tabIndex={0}
                aria-expanded={isOpen}
                onClick={() => toggle(g.theme)}
                onKeyDown={e => {
                  if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(g.theme) }
                }}
                className={cn(
                  'cursor-pointer border-b border-border/60 transition-colors hover:bg-elevated',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40',
                  isOpen && 'bg-elevated/60',
                )}
              >
                <td className="py-1.5 pl-3 pr-2">
                  <ChevronRight
                    className={cn('mr-1 inline h-3 w-3 shrink-0 text-secondary transition-transform',
                      isOpen && 'rotate-90')}
                    aria-hidden
                  />
                  <span className="text-[12px] font-medium text-foreground">{g.theme}</span>
                  {g.category === 'broad' && (
                    <span className="ml-1 text-[10px] text-secondary">宽基</span>
                  )}
                </td>
                <td className="px-2 py-1.5 text-right font-mono text-[11px] tabular-nums">{g.n}</td>
                <td className="px-2 py-1.5"><GroupState g={g} stateOf={stateOf} labels={labels} /></td>
                <td className="px-2 py-1.5">
                  <div>
                    <span className="text-accent">{g.leader_name}</span>
                    <span className="ml-1 font-mono text-[10px] text-secondary">{g.leader}</span>
                  </div>
                  <div className="mt-0.5 flex flex-wrap gap-x-2 font-mono text-[10px] tabular-nums text-secondary">
                    <span>费率 {feeText(leader?.fee_rate)}</span>
                    <span>规模 {money(leader?.scale)}</span>
                    {leader?.data_stale && (
                      <span className="text-warning" title={`最后交易日 ${leader.last_date ?? '—'}；规模用最后可得收盘`}>
                        停更 {leader.last_date ?? '—'}
                      </span>
                    )}
                  </div>
                </td>
                <td className="px-2 py-1.5 text-right font-mono text-[11px] tabular-nums">{money(g.amount_20d)}</td>
                <td className="px-2 py-1.5 text-right font-mono text-[11px] tabular-nums text-secondary"
                  title="相对组内龙头的日收益差稳健 σ（MAD→σ，非年化）">
                  {g.te_median_bp == null ? '—' : `${g.te_median_bp.toFixed(1)} bp`}
                </td>
                <td className="py-1.5 pl-2 pr-3 text-right font-mono text-[11px] tabular-nums text-secondary"
                  title="组内 60 日收益极差；份额拆分前复权（不含分红），仍含除息跳空，只标「同指数也会差多少」">
                  {g.spread_60d_bp == null ? '—' : `${g.spread_60d_bp.toFixed(0)} bp`}
                </td>
              </tr>,
              isOpen && (
                <tr key={`${g.theme}-members`} className="border-b border-border/60 bg-elevated/25">
                  <td colSpan={7} className="px-0 py-0">
                    <div className="px-3 pb-2 pt-1">
                      <div className={cn(MEMBER_GRID, 'px-1 pb-1 text-[9px] uppercase tracking-wider text-muted')}>
                        <span>代码</span>
                        <span>名称</span>
                        <span>状态</span>
                        <span>额</span>
                        <span className="text-right">20日均额</span>
                        <span className="text-right">费率</span>
                        <span className="text-right">规模</span>
                        <span className="text-right">份额20日</span>
                        <span className="text-right">跟踪偏差</span>
                        <span className="text-right">60日</span>
                      </div>
                      {g.members.map(m => {
                        const st = stateOf.get(m.symbol)
                        const pct = g.members[0]?.amount_20d
                          ? Math.max(2, Math.min(100, (m.amount_20d / g.members[0].amount_20d) * 100))
                          : 2
                        return (
                          <button
                            key={m.symbol}
                            type="button"
                            onClick={() => onPick(m.symbol, m.name)}
                            className={cn(
                              'w-full rounded-chip text-left transition-colors hover:bg-elevated',
                              MEMBER_GRID,
                              'px-1 py-1',
                              selectedSymbol === m.symbol && 'bg-accent/[0.06]',
                            )}
                          >
                            <span className="font-mono text-[10px] tabular-nums text-secondary">{m.symbol}</span>
                            <span className={cn('truncate text-[11px]', m.is_leader ? 'text-accent' : 'text-foreground')}>
                              {m.name}
                            </span>
                            <span className="whitespace-nowrap text-[10px] text-secondary">
                              {st?.label ?? '未判定'}
                              {m.data_stale && (
                                <span className="ml-1 text-warning" title={`最后交易日 ${m.last_date ?? '—'}`}>停更</span>
                              )}
                            </span>
                            <span className="block h-[3px] rounded-chip bg-accent/55" style={{ width: `${pct}%` }} />
                            <span className="text-right font-mono text-[10px] tabular-nums">{money(m.amount_20d)}</span>
                            <span className="text-right font-mono text-[10px] tabular-nums text-secondary"
                              title="管理费 + 托管费（年化）">
                              {m.fee_rate == null ? '—' : `${(m.fee_rate * 100).toFixed(2)}%`}
                            </span>
                            <span className="text-right font-mono text-[10px] tabular-nums"
                              title="最新份额 × 最新不复权收盘（近似 AUM；份额日见页脚）">
                              {money(m.scale)}
                            </span>
                            <span className="text-right font-mono text-[10px] tabular-nums text-secondary"
                              title="最新份额 / 20 个披露日前 - 1">
                              {signed(m.share_chg20_pct)}
                            </span>
                            <span className="text-right font-mono text-[10px] tabular-nums text-secondary">
                              {m.te_bp == null ? '—' : `${m.te_bp.toFixed(1)}bp`}
                            </span>
                            <span className={cn('text-right font-mono text-[10px] tabular-nums',
                              m.ret_60d == null ? 'text-secondary' : m.ret_60d > 0 ? 'text-bull' : m.ret_60d < 0 ? 'text-bear' : '')}>
                              {signed(m.ret_60d)}
                            </span>
                          </button>
                        )
                      })}
                      <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 pl-1 text-[10px] text-secondary">
                        <span>份额条 = 该只 20 日均额 ÷ 组内最大</span>
                        <span>费率 = 管理 + 托管（年化）</span>
                        <span>规模 = 最新份额 × 最新不复权收盘</span>
                        <span>份额20日 = 最新 / 20 个披露日前 - 1</span>
                        <span>跟踪偏差 = 相对龙头日偏差稳健 σ（非年化）</span>
                        <span>停更 = 最后交易日早于快照数据日</span>
                        {summary?.spread_60d_p90_bp != null && (
                          <span>全市场组内极差 p90 {summary.spread_60d_p90_bp.toFixed(0)}bp</span>
                        )}
                      </div>
                    </div>
                  </td>
                </tr>
              ),
            ]
          })}
        </tbody>
      </table>
    </div>
  )
}
