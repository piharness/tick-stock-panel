/**
 * 形态组合页 · 买点与风控（股票标的中心）。
 *
 * 旧版在这里把「每个组合」再列一遍，点击还会跳到趋势页，等于把形态手册重复了一遍。
 * 这里改为：组合只决定“谁入选”，页面只展示最新交易日符合条件的股票标的；
 * 同一只股票命中多个组合/多类信号时合并成一行，点击行打开个股详情弹窗（不切 tab）。
 */
import { useMemo, useState } from 'react'
import { ExternalLink, Search } from 'lucide-react'
import type { K3Snapshot } from '@/lib/api'
import { StockPreviewDialog } from '@/components/StockPreviewDialog'
import { Badge, Callout, Panel, SearchField, Segmented, StatStrip } from '@/components/ui'
import { cn } from '@/lib/cn'
import {
  costBp,
  fmtAmountYi,
  fmtExc,
  fmtTurnover,
  hasStockConflict,
  stockPoolOf,
  stockRows,
  toneOf,
  volumeLabel,
  type K3StockPool,
  type K3StockRow,
} from './model'

type PoolFilter = K3StockPool | 'all'
type SortKey = 'hits' | 'change' | 'amount'

const USAGE_POOL: Array<{ key: K3StockPool; label: string; tone: 'accent' | 'warn' | 'danger' }> = [
  { key: 'buy', label: '买点', tone: 'accent' },
  { key: 'turn', label: '转折', tone: 'warn' },
  { key: 'avoid', label: '回避', tone: 'danger' },
]

function SignalCell({ row }: { row: K3StockRow }) {
  const groups = USAGE_POOL
    .map(meta => ({ ...meta, items: stockPoolOf(row, meta.key) }))
    .filter(g => g.items.length > 0)
  if (groups.length === 0) return <span className="text-muted">—</span>
  return (
    <div className="space-y-1">
      {groups.map(g => {
        const shown = g.items.slice(0, 2)
        const rest = g.items.length - shown.length
        return (
          <div key={g.key} className="flex flex-wrap items-center gap-1">
            <Badge tone={g.tone} variant="dot">{g.label} {g.items.length}</Badge>
            {shown.map(p => (
              <span key={p.code} title={p.definition} className="text-[11px] leading-4 text-foreground/85">
                {p.cn}
              </span>
            ))}
            {rest > 0 && (
              <span
                className="text-[10px] leading-4 text-muted"
                title={g.items.slice(2).map(p => `${p.cn}：${p.definition}`).join('\n')}
              >
                +{rest}
              </span>
            )}
          </div>
        )
      })}
    </div>
  )
}

function SortTh({
  k, label, sort, onSort,
}: {
  k: SortKey
  label: string
  sort: { key: SortKey; dir: 'asc' | 'desc' }
  onSort: (k: SortKey) => void
}) {
  const on = sort.key === k
  return (
    <th className="whitespace-nowrap px-2 py-2 text-right font-medium">
      <button
        type="button"
        onClick={() => onSort(k)}
        className={cn(
          'inline-flex items-center gap-0.5 rounded px-0.5 transition-colors hover:text-foreground',
          on ? 'text-foreground' : 'text-muted',
        )}
        title="点击切换排序"
      >
        {label}
        {on && <span aria-hidden className="font-mono text-[10px]">{sort.dir === 'desc' ? '↓' : '↑'}</span>}
      </button>
    </th>
  )
}

function contextBar(row: K3StockRow, asOf: string, horizon: number) {
  const chips = [`${asOf} 收盘`, `H${horizon}`]
  if (row.volClass) chips.push(`量能 ${volumeLabel(row.volClass)}`)
  for (const meta of USAGE_POOL) {
    const items = stockPoolOf(row, meta.key)
    if (items.length === 0) continue
    const names = items.slice(0, 3).map(p => p.cn).join('、')
    chips.push(`${meta.label} ${items.length}：${names}${items.length > 3 ? '…' : ''}`)
  }
  if (hasStockConflict(row)) chips.push('多空信号并存')
  return { label: '形态信号', chips }
}

export function StockTargetsView({
  snapshot, board, boardName, horizon,
}: {
  snapshot: K3Snapshot
  board: number
  boardName: string
  horizon: number
}) {
  const [pool, setPool] = useState<PoolFilter>('buy')
  const [query, setQuery] = useState('')
  const [sort, setSort] = useState<{ key: SortKey; dir: 'asc' | 'desc' }>({ key: 'hits', dir: 'desc' })
  const [preview, setPreview] = useState<{ symbol: string; name?: string } | null>(null)

  const rows = useMemo(() => stockRows(snapshot, board, horizon), [snapshot, board, horizon])
  const volDefs = useMemo(() => {
    const out: Record<string, string> = {}
    for (const v of snapshot.volume_classes ?? []) out[v.key] = v.definition
    return out
  }, [snapshot.volume_classes])
  const buyRows = useMemo(() => rows.filter(r => r.buy.length > 0), [rows])
  const turnRows = useMemo(() => rows.filter(r => r.turn.length > 0), [rows])
  const avoidRows = useMemo(() => rows.filter(r => r.avoid.length > 0), [rows])
  const conflictRows = useMemo(() => rows.filter(hasStockConflict), [rows])

  const poolRows = useMemo(() => {
    if (pool === 'all') return rows
    return rows.filter(r => r[pool].length > 0)
  }, [rows, pool])

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase()
    const matched = q
      ? poolRows.filter(r => {
          const pats = [...r.buy, ...r.turn, ...r.avoid].map(p => `${p.cn} ${p.code}`).join(' ')
          return `${r.symbol} ${r.name} ${pats} ${volumeLabel(r.volClass)}`.toLowerCase().includes(q)
        })
      : poolRows
    const countOf = (r: K3StockRow) => pool === 'all'
      ? r.buy.length + r.turn.length + r.avoid.length
      : r[pool].length
    const valOf = (r: K3StockRow): number | null => {
      if (sort.key === 'hits') return countOf(r)
      if (sort.key === 'change') return r.changePct
      return r.amountYi
    }
    const sign = sort.dir === 'desc' ? -1 : 1
    return [...matched].sort((a, b) => {
      const va = valOf(a)
      const vb = valOf(b)
      if (va == null && vb == null) return a.symbol.localeCompare(b.symbol)
      if (va == null) return 1
      if (vb == null) return -1
      if (va !== vb) return sign * (va - vb)
      return a.symbol.localeCompare(b.symbol)
    })
  }, [poolRows, query, pool, sort])

  const onSort = (key: SortKey) => {
    setSort(prev => prev.key === key
      ? { key, dir: prev.dir === 'desc' ? 'asc' : 'desc' }
      : { key, dir: 'desc' })
  }

  const previewRow = preview ? rows.find(r => r.symbol === preview.symbol) ?? null : null
  const navList = useMemo(() => visible.map(r => ({ symbol: r.symbol, name: r.name })), [visible])
  const poolHint = pool === 'all'
    ? '全部命中池'
    : pool === 'buy' ? '买点观察' : pool === 'turn' ? '转折观察' : '风险回避'
  const emptyText = query.trim() && poolRows.length > 0
    ? `当前搜索没有匹配的股票（${boardName} · H${horizon} 的${poolHint}共 ${poolRows.length} 只）；清空搜索词试试。`
    : pool === 'buy'
      ? '当前板块/H 没有达到规则的买点观察股票。宁可空着，也不把「证据不足」写成买点；可切「转折观察」「风险回避」「全部命中」查看。'
      : pool === 'turn'
        ? '当前板块/H 没有转折观察股票。'
        : pool === 'avoid'
          ? '当前板块/H 没有达到回避规则的股票。'
          : '最新交易日没有命中任何买点/转折/回避池的股票。'

  return (
    <div className="space-y-5">
      <StatStrip
        divider
        items={[
          {
            label: '买点观察', value: buyRows.length,
            sub: `只 · 命中组合 ${buyRows.reduce((s, r) => s + r.buy.length, 0)} 个次 · 收盘筛选`,
          },
          {
            label: '转折观察', value: turnRows.length,
            sub: `只 · 历史显著负但近 3 月转正（逆势，待验证）`,
          },
          {
            label: '风险回避', value: avoidRows.length,
            sub: '只 · 近 3 月为负或有历史负向支持',
            tone: avoidRows.length ? 'danger' : 'neutral',
          },
          {
            label: '多空信号并存', value: conflictRows.length,
            sub: '只 · 正向与回避信号同时出现',
            tone: conflictRows.length ? 'warn' : 'neutral',
          },
        ]}
      />

      <Panel
        title={`最新交易日命中股票 · ${snapshot.as_of}`}
        hint={`${boardName} · H${horizon} · 收盘信号，未计次日开盘涨停与 ${costBp(snapshot.cost_rt)} 成本`}
        actions={<Badge tone="neutral" variant="dot">点击标的看个股详情</Badge>}
        flush
      >
        <div className="flex flex-wrap items-center gap-2 border-b border-border/60 px-3 py-2">
          <Segmented
            size="sm"
            value={pool}
            onChange={k => { setPool(k as PoolFilter); setPreview(null) }}
            items={[
              { key: 'buy', label: '买点观察', count: buyRows.length },
              { key: 'turn', label: '转折观察', count: turnRows.length },
              { key: 'avoid', label: '风险回避', count: avoidRows.length },
              { key: 'all', label: '全部命中', count: rows.length },
            ]}
          />
          <SearchField value={query} onChange={setQuery} placeholder="搜索代码 / 简称 / 组合 / 量能" width="w-56" />
          <span className="ml-auto inline-flex items-center gap-1 text-[10px] leading-4 text-muted">
            <Search className="h-3 w-3" aria-hidden />
            {poolHint} {visible.length} 只
          </span>
        </div>

        {visible.length === 0 ? (
          <p className="p-4 text-[11px] leading-5 text-muted">{emptyText}</p>
        ) : (
          <div className="max-h-[560px] overflow-auto">
            <table className="w-full min-w-[1020px] border-collapse text-[11px]">
              <thead className="sticky top-0 z-10 bg-surface/95 backdrop-blur">
                <tr className="text-[10px] tracking-[0.06em] text-muted">
                  <th className="px-2 py-2 text-left font-medium">股票标的</th>
                  <th className="px-2 py-2 text-left font-medium">信号组合（买点 / 转折 / 回避）</th>
                  <th className="px-2 py-2 text-left font-medium">量能形态</th>
                  <th className="px-2 py-2 text-right font-medium">收盘价</th>
                  <SortTh k="change" label="涨跌幅" sort={sort} onSort={onSort} />
                  <SortTh k="amount" label="成交额" sort={sort} onSort={onSort} />
                  <th className="px-2 py-2 text-right font-medium">换手率</th>
                  <SortTh k="hits" label="命中数" sort={sort} onSort={onSort} />
                  <th className="px-2 py-2 text-left font-medium">冲突</th>
                </tr>
              </thead>
              <tbody>
                {visible.map(row => {
                  const conflict = hasStockConflict(row)
                  return (
                    <tr
                      key={row.symbol}
                      tabIndex={0}
                      role="button"
                      onClick={() => setPreview({ symbol: row.symbol, name: row.name })}
                      onKeyDown={e => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault()
                          setPreview({ symbol: row.symbol, name: row.name })
                        }
                      }}
                      className="cursor-pointer border-t border-border/60 transition-colors hover:bg-elevated/50 focus-visible:bg-elevated/50 focus-visible:outline-none"
                      title="点击查看个股详情"
                    >
                      <td className="px-2 py-1.5">
                        <div className="flex items-center gap-1.5">
                          <span className="font-medium text-foreground">{row.name}</span>
                          <ExternalLink className="h-3 w-3 text-muted" aria-hidden />
                        </div>
                        <div className="font-mono text-[10px] text-muted">{row.symbol}</div>
                      </td>
                      <td className="max-w-[360px] px-2 py-1.5"><SignalCell row={row} /></td>
                      <td
                        className="whitespace-nowrap px-2 py-1.5 text-[11px] text-secondary"
                        title={row.volClass ? (volDefs[row.volClass] ?? volumeLabel(row.volClass)) : '缺少 3 根成交额中的任一根'}
                      >
                        {volumeLabel(row.volClass)}
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono tabular-nums text-secondary">
                        {row.close == null ? '—' : row.close.toFixed(2)}
                      </td>
                      <td className={cn('px-2 py-1.5 text-right font-mono tabular-nums', toneOf(row.changePct))}>
                        {fmtExc(row.changePct)}
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono tabular-nums text-secondary">
                        {fmtAmountYi(row.amountYi)}
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono tabular-nums text-secondary">
                        {fmtTurnover(row.turnoverRate)}
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono tabular-nums text-foreground">
                        {pool === 'all'
                          ? row.buy.length + row.turn.length + row.avoid.length
                          : row[pool].length}
                      </td>
                      <td className="px-2 py-1.5">
                        {conflict
                          ? <Badge tone="warn" variant="dot" title="同一标的既命中正向池（买点/转折）又命中回避池，证据冲突">多空并存</Badge>
                          : <span className="text-muted">—</span>}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-border/60 px-3 py-2 text-[10px] leading-4 text-muted">
          <span>同一标的可命中多个组合/多类信号，已合并为一行；「{poolHint}」筛选与搜索只影响展示，不改变分层。</span>
          <span>报价为 {snapshot.as_of} 收盘：市价用 raw_close 展示，涨跌幅用复权 change_pct。</span>
          <span>
            量能形态 = 三根成交额逐根比例（相邻放/缩阈值 ±{((snapshot.volume_step ?? 0.1) * 100).toFixed(0)}%），同一股票当日所有信号共用；只展示、不改变分层。
          </span>
        </div>
      </Panel>

      <Callout tone="neutral" title="分层规则（后端 k3_snapshot._classify 统一计算，页面不重算）">
        <span className="text-foreground">买点观察</span>：近 3 月 n≥3、≥2 个事件日、日均超额 &gt;0 且后半段 &gt;0；且正向背景成立——历史全样本 mean&gt;0、t≥1.5、轮次正≥60%，或当前状态 mean&gt;0、状态 t≥1.5、状态事件日≥60；
        {' '}<span className="text-foreground">转折观察</span>：历史显著负（t≤−2）但近 3 月转正且无正向背景——只作逆势异动观察，不并入正向建筑块；
        {' '}<span className="text-foreground">风险回避</span>：近 3 月（n≥3、≥2 日）为负且后半段≤0，并有历史显著负或近期强负（n≥8、≥3 日、t≤−1.5）；或历史显著负且近 3 月无正向证据（含无信号）。
        其余归入「只观察」（基线缺失/重叠单列原因码「基线缺失」「基线重叠被拒」）。门槛只做证据筛选，不是收益承诺；最新交易日信号未计次日开盘涨停与成本。同一标的可能同时命中正向与回避信号，「多空并存」只提示冲突，不构成买卖建议。
        「量能形态」是 3 根成交额的比例关系（五档），用于观察量价配合，<span className="text-foreground">不进入</span> _classify 分层。
      </Callout>

      <StockPreviewDialog
        symbol={preview?.symbol ?? null}
        name={preview?.name}
        navList={navList}
        onNavigate={(symbol, name) => setPreview({ symbol, name })}
        onClose={() => setPreview(null)}
        contextBar={previewRow ? contextBar(previewRow, snapshot.as_of, horizon) : null}
      />
    </div>
  )
}
