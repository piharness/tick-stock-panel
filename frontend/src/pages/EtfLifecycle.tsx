/**
 * ETF 生命周期 —— 全市场股票型 ETF 处在哪个阶段、谁离底部最近、现在该不该止盈。
 *
 * 这一页只回答三个问题，顺序就是提问顺序：
 *   1) 谁离底部最近（距本轮低点升序）；
 *   2) 五态各有多少、代表人物是谁（标签不分好坏，位置才分远近）；
 *   3) 当前阶段该不该做日内止盈（五态 × 阈值的实测收益）。
 *
 * 口径全部由 `analysis/etf_lifecycle.py` 算完落盘，页面只读 `/api/etf-lifecycle`：
 *   - 状态：每只 ETF 自身不复权收盘价跑 Lifecycle（θ=25%），confirmed_index 因果重放；
 *   - 距底部 = 收盘 / 本轮低点 − 1；距确认 = toward_px / 收盘 − 1；
 *   - 止盈收益 = 卖在阈值 vs 当日收盘，扣双边 2bp（2024-01~2026-12，25 只主流 ETF）。
 *
 * 三条不要改回去：
 *   1) 状态用 CatBadge（互斥类别），不用涨跌红绿 —— 红绿只给价格；
 *   2) 「距底部小」不等于会涨，页面必须把这句话写在表头附近，不能只写在文末；
 *   3) 底部形成是会被同一波反弹批量点亮的（2026-11-27/30 共 275 只），
 *      所以分布条旁要标出批量日期，避免读者把标签读成独立信号。
 */
import { useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ArrowDownRight, Info, Loader2, RefreshCw } from 'lucide-react'
import {
  api,
  type EtfLifecycleItem,
  type EtfLifecyclePayload,
  type EtfLifecycleIndexState,
} from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import {
  Button, Callout, CatBadge, PageFrame, Panel, Segmented, SectionHeading, StatStrip, Tabs,
  type CatTone,
} from '@/components/ui'
import { StockPreviewDialog } from '@/components/StockPreviewDialog'
import { cn } from '@/lib/cn'

const TABS = [
  { key: 'bottom', label: '距底部', note: '谁离底部最近' },
  { key: 'all', label: '状态全景', note: '五态分布' },
  { key: 'proof', label: '止盈证据', note: '五态 × 阈值' },
] as const
type TabKey = (typeof TABS)[number]['key']

const TAB_HASHES: Record<string, TabKey> = { bottom: 'bottom', all: 'all', proof: 'proof' }
function tabFromHash(): TabKey {
  const h = window.location.hash.replace(/^#/, '')
  return TAB_HASHES[h] ?? 'bottom'
}

/** 五态是互斥类别，用 cat1–6；红绿只给价格。 */
const STATE_TONE: Record<string, CatTone> = {
  bottom_forming: 2, downtrend: 3, range: 6, top_forming: 4, uptrend: 1,
}

const signed = (v: number | null | undefined, d = 1) =>
  v == null || Number.isNaN(v) ? '—' : `${v >= 0 ? '+' : ''}${(v * 100).toFixed(d)}%`
const tone = (v: number | null | undefined) =>
  v == null ? 'text-secondary' : v > 0 ? 'text-bull' : v < 0 ? 'text-bear' : 'text-foreground'

function IndexCell({ label, s }: { label: string; s: EtfLifecycleIndexState }) {
  if (!s?.available) {
    return (
      <div>
        <div className="text-[10px] uppercase tracking-wider text-secondary">{label}</div>
        <div className="mt-1 font-mono text-[13px] text-secondary">无可用长历史</div>
      </div>
    )
  }
  return (
    <div>
      <div className="text-[10px] uppercase tracking-wider text-secondary">{label}</div>
      <div className="mt-1 flex items-baseline gap-2">
        <CatBadge tone={STATE_TONE[s.state ?? ''] ?? 6}>{s.label}</CatBadge>
        <span className="font-mono text-[10px] text-secondary">
          {s.since ?? '—'} · {s.age_days ?? '—'} 天
        </span>
      </div>
      <div className="mt-1 font-mono text-[10px] tabular-nums text-secondary">
        距低点 {signed(s.dist_from_low)} · 回撤 {signed(s.drawdown)}
      </div>
    </div>
  )
}

function Row({
  it, onPick,
}: { it: EtfLifecycleItem; onPick: (it: EtfLifecycleItem) => void }) {
  return (
    <tr
      onClick={() => onPick(it)}
      className="cursor-pointer border-b border-border/60 transition-colors hover:bg-elevated"
    >
      <td className="py-1.5 pl-3 pr-2 font-mono text-[11px] tabular-nums text-secondary">{it.symbol}</td>
      <td className="px-2 py-1.5 text-[11px] text-foreground">{it.name}</td>
      <td className="px-2 py-1.5">
        <CatBadge tone={STATE_TONE[it.state] ?? 6}>{it.state_label}</CatBadge>
      </td>
      <td className="px-2 py-1.5 text-right font-mono text-[11px] tabular-nums">{signed(it.dist_from_low)}</td>
      <td className={cn('px-2 py-1.5 text-right font-mono text-[11px] tabular-nums', 'text-secondary')}>
        {signed(it.drawdown)}
      </td>
      <td className="px-2 py-1.5 text-right font-mono text-[11px] tabular-nums text-secondary">
        {signed(it.toward_pct)}
      </td>
      <td className="px-2 py-1.5 text-right font-mono text-[11px] tabular-nums text-secondary">
        {it.age_days ?? '—'}
      </td>
      <td className={cn('py-1.5 pl-2 pr-3 text-right font-mono text-[11px] tabular-nums', tone(it.day_chg))}>
        {signed(it.day_chg)}
      </td>
    </tr>
  )
}

function Table({ rows, onPick }: { rows: EtfLifecycleItem[]; onPick: (it: EtfLifecycleItem) => void }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-[11px]">
        <thead>
          <tr className="border-b border-border text-[10px] uppercase tracking-wider text-secondary">
            <th className="py-2 pl-3 pr-2 text-left font-normal">代码</th>
            <th className="px-2 py-2 text-left font-normal">名称</th>
            <th className="px-2 py-2 text-left font-normal">状态</th>
            <th className="px-2 py-2 text-right font-normal">距本轮低点</th>
            <th className="px-2 py-2 text-right font-normal">距本轮高点</th>
            <th className="px-2 py-2 text-right font-normal">距确认还需</th>
            <th className="px-2 py-2 text-right font-normal">状态天数</th>
            <th className="py-2 pl-2 pr-3 text-right font-normal">今日</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(it => <Row key={it.symbol} it={it} onPick={onPick} />)}
        </tbody>
      </table>
    </div>
  )
}

function Empty({ text }: { text: string }) {
  return <div className="px-3 py-10 text-center text-[11px] text-secondary">{text}</div>
}

export function EtfLifecycle() {
  const q = useQuery({ queryKey: QK.etfLifecycle, queryFn: api.etfLifecycle, staleTime: 60_000 })
  const [tab, setTab] = useState<TabKey>(tabFromHash)
  const [filter, setFilter] = useState<'bottom' | 'down' | 'top' | 'up' | 'all'>('bottom')
  const [preview, setPreview] = useState<{ symbol: string; name: string } | null>(null)
  const data: EtfLifecyclePayload | undefined = q.data

  useEffect(() => {
    const onHash = () => setTab(tabFromHash())
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  const items = data?.items ?? []
  const byState = useMemo(() => {
    const map: Record<string, EtfLifecycleItem[]> = {}
    for (const it of items) (map[it.state] ??= []).push(it)
    for (const k of Object.keys(map)) map[k].sort((a, b) => a.dist_from_low - b.dist_from_low)
    return map
  }, [items])

  const segItems = useMemo(() => [
    { key: 'bottom' as const, label: '底部形成', count: byState.bottom_forming?.length ?? 0 },
    { key: 'down' as const, label: '下行', count: byState.downtrend?.length ?? 0 },
    { key: 'top' as const, label: '顶部形成', count: byState.top_forming?.length ?? 0 },
    { key: 'up' as const, label: '上行', count: byState.uptrend?.length ?? 0 },
    { key: 'all' as const, label: '全部', count: items.length },
  ], [byState, items.length])

  const visible = useMemo(() => {
    const key = { bottom: 'bottom_forming', down: 'downtrend', top: 'top_forming', up: 'uptrend' } as const
    if (filter === 'all') return items
    return byState[key[filter]] ?? []
  }, [filter, items, byState])

  const sse = data?.market.sse
  const canTakeProfit = sse?.state === 'uptrend'
  const dist = data?.distribution ?? {}

  if (q.isLoading) {
    return (
      <PageFrame title="ETF 生命周期" width="wide">
        <div className="flex h-60 items-center justify-center gap-2 text-[11px] text-secondary">
          <Loader2 className="h-3.5 w-3.5 animate-spin" /> 读取快照…
        </div>
      </PageFrame>
    )
  }

  if (q.isError || !data) {
    return (
      <PageFrame title="ETF 生命周期" width="wide">
        <Callout tone="warn" title="还没有快照">
          先跑 <code className="font-mono text-[11px]">backend/.venv/Scripts/python.exe analysis/etf_lifecycle.py</code>，
          它会把全市场股票型 ETF 的状态写到 <code className="font-mono text-[11px]">data/etf_lifecycle/latest.json</code>。
        </Callout>
      </PageFrame>
    )
  }

  return (
    <PageFrame
      title="ETF 生命周期"
      eyebrow="ETF 生命周期 · 谁在底部 · 现在该不该止盈"
      subtitle="同一批股票型 ETF 处在完全不同的阶段；标签不分好坏，位置才分远近。"
      meta={<>
        <span className="font-mono">{data.as_of}</span>
        <span>·</span>
        <span className="font-mono">{data.coverage.computed}</span>
        <span>只可判状态</span>
      </>}
      actions={<Button variant="outline" icon={RefreshCw} onClick={() => q.refetch()}>刷新</Button>}
      tabs={<Tabs items={TABS.map(t => ({ ...t }))} value={tab}
        onChange={k => { setTab(k); window.location.hash = k }} idPrefix="etflc" />}
      width="wide"
    >
      <div className="space-y-6">
        <div className="grid gap-4 lg:grid-cols-[1.15fr_1fr]">
          <div className="rounded-card border border-border bg-surface/70 p-3">
            <StatStrip
              cols={4}
              divider
              items={[
                { label: '上证 · 大盘', value: <IndexCell label="上证指数" s={data.market.sse} /> },
                { label: '中证有色 · 512400 的母指数', value: <IndexCell label="中证有色 000819" s={data.market.nonferrous} /> },
                {
                  label: '底部形成',
                  value: <span className="font-mono tabular-nums">{dist.bottom_forming ?? 0}</span>,
                  sub: `占 ${items.length ? Math.round((dist.bottom_forming ?? 0) / items.length * 100) : 0}%`,
                },
                {
                  label: '上行',
                  value: <span className="font-mono tabular-nums">{dist.uptrend ?? 0}</span>,
                  sub: `顶部形成 ${dist.top_forming ?? 0} · 下行 ${dist.downtrend ?? 0}`,
                },
              ]}
            />
          </div>
          <Callout tone={canTakeProfit ? 'accent' : 'warn'} title={canTakeProfit ? '今天允许止盈' : '今天不该止盈'}>
            {canTakeProfit
              ? '指数处于「上行」，日内涨幅到 6% 才进入实测为正的区间（+75.5bp/次，t=2.77）。'
              : `上证当前是「${sse?.label ?? '—'}」。只有在「上行」状态下、日内涨幅达到 6% 时止盈，
                 才在 2024–2026 的样本里稳定为正；其余档位一律为负。`}
          </Callout>
        </div>

        {tab === 'bottom' && (
          <Panel
            title={<>距本轮低点最近的股票型 ETF</>}
            hint={<span className="font-mono">{visible.length} 只</span>}
            flush
            className="overflow-hidden"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-3 py-2">
              <Segmented items={segItems} value={filter} onChange={setFilter} size="sm" />
              <span className="flex items-center gap-1 text-[10px] text-secondary">
                <ArrowDownRight className="h-3 w-3" /> 距低点小＝反弹得少，不等于会涨；点任意行看 K 线
              </span>
            </div>
            {visible.length ? <Table rows={visible} onPick={setPreview} /> : <Empty text="这一档今天没有标的" />}
          </Panel>
        )}

        {tab === 'all' && (
          <div className="space-y-5">
            <SectionHeading
              title="五态分布"
              lead={<>2026-11-27 / 11-30 两天内有 275 只被同一波反弹一起推进入「底部形成」，标签本身区分度低。</>}
            />
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
              {(['bottom_forming', 'downtrend', 'range', 'top_forming', 'uptrend'] as const).map(k => {
                const n = dist[k] ?? 0
                const ratio = items.length ? n / items.length : 0
                const top = (byState[k] ?? []).slice(0, 3)
                return (
                  <div key={k} className="rounded-card border border-border bg-surface/70 p-3">
                    <div className="flex items-center justify-between">
                      <CatBadge tone={STATE_TONE[k]}>{data.states[k]}</CatBadge>
                      <span className="font-mono text-[11px] tabular-nums text-secondary">
                        {n} · {Math.round(ratio * 100)}%
                      </span>
                    </div>
                    <div className="mt-2 h-1 w-full overflow-hidden rounded-chip bg-elevated">
                      <div className="h-full bg-accent/70" style={{ width: `${ratio * 100}%` }} />
                    </div>
                    <div className="mt-2 space-y-0.5">
                      {top.length ? top.map(it => (
                        <button
                          key={it.symbol}
                          onClick={() => setPreview({ symbol: it.symbol, name: it.name })}
                          className="flex w-full items-center justify-between rounded-chip px-1 py-0.5 text-left text-[11px] transition-colors hover:bg-elevated"
                        >
                          <span className="truncate">{it.name}</span>
                          <span className="ml-2 shrink-0 font-mono tabular-nums text-secondary">
                            {signed(it.dist_from_low)}
                          </span>
                        </button>
                      )) : <span className="text-[11px] text-secondary">—</span>}
                    </div>
                  </div>
                )
              })}
            </div>
          </div>
        )}

        {tab === 'proof' && (
          <div className="space-y-5">
            <Callout tone="accent" title={`唯一可执行的一条：${data.takeprofit.rule.state === 'uptrend' ? '上行' : data.takeprofit.rule.state} + ${(data.takeprofit.rule.x * 100).toFixed(0)}%`}>
              {data.takeprofit.rule.note}（每笔 <span className="font-mono">+{data.takeprofit.rule.bp.toFixed(1)}bp</span>，
              t=<span className="font-mono">{data.takeprofit.rule.t.toFixed(2)}</span>，n=<span className="font-mono">{data.takeprofit.rule.n}</span>）
            </Callout>

            <Panel title="日内涨幅达到 x% 时卖在 x，相对当日收盘（bp）" hint={<span className="font-mono">{data.takeprofit.as_of}</span>} flush>
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-[11px]">
                  <thead>
                    <tr className="border-b border-border text-[10px] uppercase tracking-wider text-secondary">
                      <th className="py-2 pl-3 text-left font-normal">状态</th>
                      {data.takeprofit.grid.map(g => (
                        <th key={g.x} className="px-2 py-2 text-right font-normal">{(g.x * 100).toFixed(0)}%</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {(['uptrend', 'top_forming', 'bottom_forming', 'downtrend'] as const).map(k => (
                      <tr key={k} className="border-b border-border/60">
                        <td className="py-1.5 pl-3 pr-2">
                          <CatBadge tone={STATE_TONE[k]}>{data.states[k]}</CatBadge>
                        </td>
                        {data.takeprofit.grid.map(g => {
                          const v = g[k] as number
                          return (
                            <td key={g.x} className={cn('px-2 py-1.5 text-right font-mono tabular-nums', tone(v))}>
                              {v > 0 ? '+' : ''}{v.toFixed(1)}
                            </td>
                          )
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="border-t border-border px-3 py-2 text-[10px] text-secondary">
                {data.takeprofit.universe}，扣双边 {data.takeprofit.cost_bp}bp。{data.takeprofit.caveat}。
              </div>
            </Panel>

            <SectionHeading title="口径与局限" />
            <ul className="space-y-1.5 text-[11px] text-secondary">
              {data.caveats.map((c, i) => (
                <li key={i} className="flex gap-2"><Info className="mt-0.5 h-3 w-3 shrink-0" />{c}</li>
              ))}
              <li className="flex gap-2">
                <Info className="mt-0.5 h-3 w-3 shrink-0" />
                覆盖：分类 {data.coverage.classified} 只 → 拉到日K {data.coverage.fetched} 只 →
                可判状态 {data.coverage.computed} 只；{data.coverage.insufficient} 只上市不足 500 个交易日。
                已剔除债/货币/现金理财/跨境/商品，以及红利与银行风格。
              </li>
            </ul>
          </div>
        )}
      </div>

      <StockPreviewDialog
        symbol={preview?.symbol ?? null}
        name={preview?.name}
        onClose={() => setPreview(null)}
      />
    </PageFrame>
  )
}
