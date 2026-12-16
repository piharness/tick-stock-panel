/**
 * 形态组合页 · 筹码阶段 tab。
 *
 * 作用只有一个：把「当前状态均值」这一个数，展开成「当前参与度档（成交额 3 年分位）
 * 下的条件均值」，让同一形态在冰点/冷清/中性/活跃/过热各档的证据并排可查。
 *
 * 纪律：
 *   1) 筹码档是成交额/换手的代理，不是散户人数，也不进入买点/回避分层；
 *   2) 每个格子的 n、事件日、轮次正一起看，样本不够就标出来，不补 0；
 *   3) 校准与反例复用 /lifecycle 的同一份后端计算（ChipReadout / ChipEvidence）。
 */
import { useMemo, useState } from 'react'
import type { K3Snapshot } from '@/lib/api'
import { Badge, Callout, Panel, SearchField, StatStrip } from '@/components/ui'
import { cn } from '@/lib/cn'
import { ChipEvidence, ChipReadout } from '@/pages/lifecycle/chipViews'
import {
  CHIP_BAND_LABEL,
  USAGE_META,
  chipBandLabel,
  chipStatOf,
  costBp,
  fmtExc,
  fmtNum,
  reasonLabel,
  sortRowsByChip,
  toneOf,
  type K3Row,
} from './model'

function usageTag(row: K3Row) {
  const { cell } = row
  const meta = USAGE_META[cell.usage]
  const missing = cell.reason === 'baseline_missing' || cell.reason === 'baseline_overlap'
  return (
    <Badge
      tone={missing ? 'warn' : meta.tone}
      variant="dot"
      title={cell.reason ? `${meta.hint}｜原因：${reasonLabel(cell.reason)}` : meta.hint}
    >
      {missing ? reasonLabel(cell.reason) : meta.label}
    </Badge>
  )
}

export function ChipStageView({
  snapshot, boardName, horizon, rows, onOpen,
}: {
  snapshot: K3Snapshot
  boardName: string
  horizon: number
  rows: K3Row[]
  onOpen: (code: string) => void
}) {
  const [query, setQuery] = useState('')
  const chip = snapshot.chip ?? null
  const bandKey = snapshot.chip_band ?? null
  const bandLabel = chipBandLabel(bandKey)
  const q = query.trim().toLowerCase()
  const entries = useMemo(() => {
    const filtered = rows.filter(({ pattern }) => {
      if (!q) return true
      return `${pattern.cn} ${pattern.code} ${pattern.definition}`.toLowerCase().includes(q)
    })
    return sortRowsByChip(filtered, 'desc')
  }, [rows, q])

  const withChip = entries.filter(r => chipStatOf(r) != null)
  const positive = withChip.filter(r => (chipStatOf(r)?.[0] ?? 0) > 0).length
  const currentCell = entries.find(r => (r.cell.baseline?.state_chip ?? null) != null)
  const stateChip = currentCell?.cell.baseline?.state_chip ?? null

  return (
    <div className="space-y-4">
      {chip?.available
        ? <ChipReadout c={chip} loading={false} />
        : (
          <Callout tone="neutral" title="筹码层不可用">
            当前快照没有筹码数据（缺少全市场日线或 2005 年起的历史面板）；形态与价格状态层不受影响。
          </Callout>
        )}

      <StatStrip
        divider
        items={[
          {
            label: '当前价格状态', value: snapshot.lifecycle.state_cn,
            sub: `#${snapshot.lifecycle.cycle ?? '—'} 轮 · 阈值 ${(snapshot.lifecycle.threshold * 100).toFixed(0)}%`,
          },
          {
            label: '当前筹码档', value: bandLabel,
            sub: chip?.available && chip.now
              ? `成交额 3 年分位 ${chip.now.amount_pct == null ? '—' : `${(chip.now.amount_pct * 100).toFixed(0)}%`} · 量能 ${chip.now.shrink == null ? '—' : `${chip.now.shrink.toFixed(2)}×`} 250 日峰值`
              : '无筹码读数',
          },
          {
            label: `当前档有结果`, value: withChip.length,
            sub: `共 ${entries.length} 个组合 · 其中正超额 ${positive}`,
          },
          {
            label: '状态×档 · 榜首组合', value: stateChip ? fmtExc(stateChip[0]) : '—',
            sub: stateChip && currentCell
              ? `${currentCell.pattern.cn} · ${snapshot.lifecycle.state_cn} × ${bandLabel} · 事件日 ${stateChip[1]} · t ${fmtNum(stateChip[3])}${(stateChip[1] ?? 0) < 60 ? ' · 事件日<60' : ''}`
              : `${snapshot.lifecycle.state_cn} × ${bandLabel} 无基线`,
            tone: stateChip && (stateChip[0] ?? 0) > 0 ? 'bull' : stateChip && (stateChip[0] ?? 0) < 0 ? 'bear' : 'neutral',
          },
        ]}
      />

      <Panel
        title={`当前筹码档条件均值 · ${boardName} · H${horizon}`}
        hint={`筹码档 = ${bandLabel}（${bandKey ?? '—'}）· 历史全样本按成交额 3 年分位分层 · 不是买卖信号`}
        actions={<Badge tone="neutral" variant="dot">不进入买点/回避分层</Badge>}
        flush
      >
        <div className="flex flex-wrap items-center gap-2 border-b border-border/60 px-3 py-2">
          <SearchField value={query} onChange={setQuery} placeholder="搜索组合名 / 代码 / 定义" width="w-52" />
          <span className="text-[10px] leading-4 text-muted">
            按当前档均值降序、空值沉底；点击行回趋势页看周度与定义；毛超额未扣 {costBp(snapshot.cost_rt)} 往返成本
          </span>
        </div>
        {entries.length === 0 ? (
          <div className="p-4 text-[11px] leading-5 text-muted">当前筛选下没有组合。</div>
        ) : (
          <div className="max-h-[560px] overflow-auto">
            <table className="w-full min-w-[900px] border-collapse text-[11px]">
              <thead className="sticky top-0 z-10 bg-surface/95 backdrop-blur">
                <tr className="text-[10px] tracking-[0.06em] text-muted">
                  <th className="px-2 py-2 text-left font-medium">组合</th>
                  <th className="px-2 py-2 text-right font-medium">当前档均值（{bandLabel}）</th>
                  <th className="px-2 py-2 text-right font-medium">t</th>
                  <th className="px-2 py-2 text-right font-medium">样本 n / 日</th>
                  <th className="px-2 py-2 text-right font-medium">轮次正</th>
                  <th className="px-2 py-2 text-right font-medium">状态×档</th>
                  <th className="px-2 py-2 text-right font-medium">历史全样本</th>
                  <th className="px-2 py-2 text-right font-medium">近3月</th>
                  <th className="px-2 py-2 text-left font-medium">用法</th>
                </tr>
              </thead>
              <tbody>
                {entries.map((row) => {
                  const { pattern, cell } = row
                  const b = cell.baseline
                  const stat = chipStatOf(row)
                  const sc = b?.state_chip ?? null
                  return (
                    <tr
                      key={pattern.code}
                      onClick={() => onOpen(pattern.code)}
                      className="cursor-pointer border-t border-border/60 transition-colors hover:bg-elevated/50"
                      title={pattern.definition}
                    >
                      <td className="max-w-[200px] px-2 py-1.5">
                        <div className="truncate font-medium text-foreground">{pattern.cn}</div>
                        <div className="text-[10px] text-muted">{pattern.code}</div>
                      </td>
                      <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', toneOf(stat?.[0]))}>
                        {stat ? fmtExc(stat[0]) : <span className="text-muted">—</span>}
                        {stat && stat[2] > 0 && stat[2] < 30 && (
                          <span className="ml-1 rounded-chip border border-border px-1 text-[10px] text-muted">薄</span>
                        )}
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono tabular-nums text-secondary">
                        {stat ? fmtNum(stat[3]) : '—'}
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono tabular-nums text-secondary">
                        {stat ? `${stat[2]} / ${stat[1]}日` : '—'}
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono tabular-nums text-secondary">
                        {stat ? `${stat[4]}/${stat[5]}` : '—'}
                      </td>
                      <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', toneOf(sc?.[0]))}>
                        {sc ? (
                          <>
                            {fmtExc(sc[0])}
                            <span className="text-[10px] text-muted">
                              {' '}· {sc[2]}次 / {sc[1]}日 · t {fmtNum(sc[3])}{sc[1] < 60 ? ' · 日数<60' : ''}
                            </span>
                          </>
                        ) : '—'}
                      </td>
                      <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', toneOf(b?.mean))}>
                        {b ? fmtExc(b.mean) : '—'}
                      </td>
                      <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', toneOf(cell.mean))}>
                        {fmtExc(cell.mean)}
                        <div className="font-mono text-[10px] text-muted">{cell.n}次 / {cell.days}日</div>
                      </td>
                      <td className="whitespace-nowrap px-2 py-1.5">{usageTag(row)}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      <Callout tone="warn" title="筹码档怎么看：增量在「同状态内的分化」，不是散户人数">
        <ul className="space-y-0.5">
          <li>· 参与度档 = 全市场 20 日均成交额在滚动 750 交易日中的分位（{Object.values(CHIP_BAND_LABEL).join(' / ')}），是参与行为的代理，不是开户数/搜索热度/资金流。</li>
          <li>· 全样本历史里顶部的高参与度较稳，但「底部 = 极致缩量」只在部分底部成立；缩量半衰期与下跌时长没有稳定相关，地量之后 250 日胜率并不高于基线（见下方「筹码校准」）。</li>
          <li>· 券商 20 日超额在底部当天并不可靠；「低位 + 券商 RS20 转正」是探索性定义（未做多重检验校正），不能当执行信号。</li>
          <li>· 形态 × 筹码档是历史分层描述：每个格子仍有重叠持有期与截面相关，轮次正 = 完整轮次里该档均值为正的轮数；样本薄（n&lt;30）只作观察，前向确认另算。</li>
        </ul>
      </Callout>

      {chip?.available && <ChipEvidence c={chip} />}
    </div>
  )
}
