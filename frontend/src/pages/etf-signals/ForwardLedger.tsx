import type { EtfForwardEntry, EtfForwardLedger } from '@/lib/api'
import { Badge, Callout } from '@/components/ui/primitives'
import { Panel, SectionHeading } from '@/components/ui/Panel'
import { StatStrip } from '@/components/ui/Stats'

import { fmtExc, fmtShare, TIER_META, toneOf } from './model'

function statusOf(e: EtfForwardEntry): { label: string; tone: 'accent' | 'warn' | 'danger' | 'neutral' } {
  if (e.status === 'matured') return { label: '已结算', tone: 'accent' }
  if (e.status === 'unavailable') return { label: '不可用', tone: 'danger' }
  return { label: '待成熟', tone: 'warn' }
}

function Pair({ gross, net }: { gross?: number | null; net?: number | null }) {
  return (
    <span className="font-mono text-[10px] tabular-nums">
      <span className={toneOf(gross)}>{fmtExc(gross)}</span>
      <span className="text-muted"> / </span>
      <span className={toneOf(net)}>{fmtExc(net)}</span>
    </span>
  )
}

export function ForwardLedgerView({ ledger }: { ledger: EtfForwardLedger }) {
  const s = ledger.summary
  const entries = ledger.entries.slice(0, 120)
  const costBp = ledger.cost_rt == null ? '—' : `${(ledger.cost_rt * 10000).toFixed(0)}bp`
  return (
    <div className="space-y-3">
      <Panel className="p-3">
        <SectionHeading
          no="01"
          title="前向账本"
          lead={`只统计信号日当天登记的记录；收益按 t+1 开盘→t+H 收盘，净额扣 ${costBp}`}
          right={`${s.total} 条`}
        />
        <div className="px-4 pb-3">
          <StatStrip
            divider
            cols={5}
            items={[
              { label: '按时登记', value: s.on_time, sub: `共 ${s.total} 条；迟到 ${s.late} 条` },
              { label: '已结算', value: s.matured, sub: `待成熟 ${s.pending}；不可用 ${s.unavailable}` },
              {
                label: '主题超额（毛/净）', value: `${fmtExc(s.theme_excess_mean_pct)} / ${fmtExc(s.net_theme_mean_pct)}`,
                sub: `胜率 ${fmtShare(s.theme_hit_rate_pct)}`,
                tone: (s.net_theme_mean_pct ?? 0) > 0 ? 'bull' : (s.net_theme_mean_pct ?? 0) < 0 ? 'bear' : 'neutral',
              },
              {
                label: '载体收益（毛/净）', value: `${fmtExc(s.exec_ret_mean_pct)} / ${fmtExc(s.net_exec_mean_pct)}`,
                sub: `胜率 ${fmtShare(s.exec_hit_rate_pct)}`,
                tone: (s.net_exec_mean_pct ?? 0) > 0 ? 'bull' : (s.net_exec_mean_pct ?? 0) < 0 ? 'bear' : 'neutral',
              },
              { label: '迟到记录', value: s.late, sub: '不计入正式汇总' },
            ]}
          />
        </div>
      </Panel>

      <Callout tone="neutral" title="账本纪律">
        {ledger.note} 当前没有历史回填：只从首次登记开始向前记录；迟到记录仍展示，但不混入正式均值。
        {s.corrupt_lines > 0 ? ` 账本有 ${s.corrupt_lines} 行损坏已跳过。` : ''}
      </Callout>

      <Panel>
        <SectionHeading
          no="02"
          title="登记记录"
          lead="新记录在前；已结算显示主题超额与执行载体收益（均毛/净）。"
          right={`${entries.length}/${s.total} 条`}
        />
        {entries.length === 0 ? (
          <div className="px-4 py-8 text-[11px] text-muted">
            尚无登记。请在数据日收盘数据入库后刷新页面，或运行 <code className="font-mono text-[10px]">python -m app.services.etf_signal_snapshot</code>。
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[980px] text-left text-[11px]">
              <thead>
                <tr className="border-b border-border text-muted">
                  <th className="px-2 py-1.5 font-medium">信号日</th>
                  <th className="px-2 py-1.5 font-medium">层级</th>
                  <th className="px-2 py-1.5 font-medium">主题 → 执行载体</th>
                  <th className="px-2 py-1.5 font-medium">形态 / H</th>
                  <th className="px-2 py-1.5 font-medium">登记</th>
                  <th className="px-2 py-1.5 font-medium">入场 → 退出</th>
                  <th className="px-2 py-1.5 text-right font-medium">主题超额（毛/净）</th>
                  <th className="px-2 py-1.5 text-right font-medium">载体收益（毛/净）</th>
                  <th className="px-2 py-1.5 font-medium">状态</th>
                </tr>
              </thead>
              <tbody>
                {entries.map(e => {
                  const st = statusOf(e)
                  const tier = TIER_META[e.tier]
                  return (
                    <tr key={e.id} className="border-b border-border/60">
                      <td className="px-2 py-1.5 font-mono text-[10px] tabular-nums">{e.as_of}</td>
                      <td className="px-2 py-1.5">
                        <Badge tone={tier.tone} variant="dot">{tier.label}</Badge>
                      </td>
                      <td className="px-2 py-1.5">
                        <span className="text-foreground">{e.theme}</span>
                        <span className="text-muted"> → {e.exec_name ?? '—'} </span>
                        <span className="font-mono text-[10px] tabular-nums text-muted">{e.exec_symbol ?? ''}</span>
                      </td>
                      <td className="px-2 py-1.5">{e.pattern_cn} <span className="font-mono text-[10px] text-muted">H{e.horizon}</span></td>
                      <td className="px-2 py-1.5 font-mono text-[10px] tabular-nums">
                        {e.recorded_at ? e.recorded_at.slice(5, 16).replace('T', ' ') : '—'}
                        {e.late && <span className="ml-1 text-warning">迟到</span>}
                      </td>
                      <td className="px-2 py-1.5 font-mono text-[10px] tabular-nums text-muted">
                        {e.entry_date ?? '—'} → {e.exit_date ?? '—'}
                      </td>
                      <td className="px-2 py-1.5 text-right">
                        <Pair gross={e.theme_excess_pct} net={e.net_theme_pct} />
                      </td>
                      <td className="px-2 py-1.5 text-right">
                        <Pair gross={e.exec_ret_pct} net={e.net_exec_pct} />
                      </td>
                      <td className="px-2 py-1.5">
                        <Badge tone={st.tone} variant="dot">{st.label}</Badge>
                        {e.reason && <span className="ml-1 text-[10px] text-muted">{e.reason}</span>}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </div>
  )
}
