/**
 * ETF 生命周期 —— 全市场股票型 ETF 处在哪个阶段、谁离底部最近、现在该不该止盈。
 *
 * 这一页只回答三个问题，顺序就是提问顺序：
 *   1) 谁离底部最近（距本轮低点升序，带主题/成交额/收盘价，选中即出重仓股）；
 *   2) 五态各有多少、代表人物是谁（标签不分好坏，位置才分远近）；
 *   3) 当前阶段该不该做日内止盈（五态 × 阈值的实测收益）。
 *
 * 口径全部由 `analysis/etf_lifecycle.py` 算完落盘，页面只读 `/api/etf-lifecycle`：
 *   - 状态：每只 ETF 自身不复权收盘价跑 Lifecycle（θ=25%），confirmed_index 因果重放；
 *   - 距底部 = 收盘 / 本轮低点 − 1；距确认 = toward_px / 收盘 − 1；
 *   - 成交额：官方 enriched 当日分区；主题：基金简称剥掉管理人后缀；
 *   - 止盈收益 = 卖在阈值 vs 当日收盘，扣双边 2bp（2024-01~2026-12，25 只主流 ETF）。
 *
 * 四条不要改回去：
 *   1) 状态用 CatBadge（互斥类别），不用涨跌红绿 —— 红绿只给价格；
 *   2) 「距底部小」不等于会涨，这句话必须写在表头，不能只写在文末；
 *   3) 点行是「选中」不是「弹窗」：右侧卡同时承载位置读数与前十大重仓，
 *      权重股才是第二个可点对象（它打开个股 K 线）；一次点击只做一件事；
 *   4) 重仓股只写「前十大、按占比降序」—— 数据源不给权重数值，写占比就是编。
 */
import { useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  ArrowDownRight, ChevronDown, ChevronsUpDown, ChevronUp, ExternalLink, Info, Loader2, RefreshCw,
} from 'lucide-react'
import {
  api,
  type EtfLifecycleItem,
  type EtfLifecyclePayload,
  type EtfLifecycleIndexState,
  type EtfGridDipPayload,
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
  { key: 'grid', label: '日内网格', note: '跌2~3%买 · +1.5%卖' },
] as const
type TabKey = (typeof TABS)[number]['key']

const TAB_HASHES: Record<string, TabKey> = { bottom: 'bottom', all: 'all', proof: 'proof', grid: 'grid' }
function tabFromHash(): TabKey {
  const h = window.location.hash.replace(/^#/, '')
  return TAB_HASHES[h] ?? 'bottom'
}

/** 表头排序：key 对应 items 字段；state 按五态顺序排而不是字典序。 */
type SortKey = 'symbol' | 'name' | 'theme' | 'state' | 'last' | 'amount' | 'dist_from_low' | 'drawdown' | 'excess_60d' | 'day_chg'
type SortDir = 'asc' | 'desc'
const STATE_ORDER = ['bottom_forming', 'downtrend', 'range', 'top_forming', 'uptrend']
/** 首次点某列时的方向：金额/价格/涨幅默认从大到小，其余从「近到远」升序。 */
const FIRST_DIR: Partial<Record<SortKey, SortDir>> = { last: 'desc', amount: 'desc', day_chg: 'desc', excess_60d: 'desc' }

/** 流动性档位。默认 ≥5000 万：单笔 60 万约占日成交 1.2%，限价单可接受；
 *  低于这个量级的 ETF 价差常有 10–50bp，会击穿止盈研究 2bp 的成本假设。
 *  无当日成交额（amount=null）视为「无法验证流动性」，同样排除 —— 判不了不写成已满足。 */
const LIQ_TIERS = [
  { key: '0', label: '全部' },
  { key: '3e7', label: '≥3000万' },
  { key: '5e7', label: '≥5000万' },
  { key: '1e8', label: '≥1亿' },
] as const

/** 五态是互斥类别，用 cat1–6；红绿只给价格。 */
const STATE_TONE: Record<string, CatTone> = {
  bottom_forming: 2, downtrend: 3, range: 6, top_forming: 4, uptrend: 1,
}

const signed = (v: number | null | undefined, d = 1) =>
  v == null || Number.isNaN(v) ? '—' : `${v >= 0 ? '+' : ''}${(v * 100).toFixed(d)}%`
const price = (v: number | null | undefined) =>
  v == null || Number.isNaN(v) ? '—' : v < 10 ? v.toFixed(3) : v.toFixed(2)
/** 成交额：≥1 亿走「亿」，否则「万」；入参单位是元。 */
const money = (v: number | null | undefined) => {
  if (v == null || Number.isNaN(v)) return '—'
  return v >= 1e8 ? `${(v / 1e8).toFixed(2)}亿` : `${Math.round(v / 1e4)}万`
}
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
        <span className="font-mono text-[10px] text-secondary">{s.since ?? '—'} · {s.age_days ?? '—'} 天</span>
      </div>
      <div className="mt-1 font-mono text-[10px] tabular-nums text-secondary">
        距低点 {signed(s.dist_from_low)} · 回撤 {signed(s.drawdown)}
      </div>
    </div>
  )
}

function Th({
  k, label, align = 'left', sort, onSort,
}: {
  k: SortKey; label: string; align?: 'left' | 'right'
  sort: { key: SortKey; dir: SortDir }
  onSort: (k: SortKey) => void
}) {
  const active = sort.key === k
  const Icon = !active ? ChevronsUpDown : sort.dir === 'asc' ? ChevronUp : ChevronDown
  return (
    <th
      className={cn('py-2 font-normal', align === 'right' ? 'text-right' : 'text-left')}
      aria-sort={active ? (sort.dir === 'asc' ? 'ascending' : 'descending') : 'none'}
    >
      <button
        onClick={() => onSort(k)}
        className={cn(
          'inline-flex items-center gap-1 rounded-chip px-1 py-0.5 transition-colors hover:text-foreground',
          align === 'right' && 'flex-row-reverse',
          active ? 'text-foreground' : 'text-secondary',
        )}
      >
        {label}
        <Icon className="h-3 w-3 shrink-0" strokeWidth={active ? 2.4 : 1.8} />
      </button>
    </th>
  )
}

function Row({
  it, selected, onSelect,
}: { it: EtfLifecycleItem; selected: boolean; onSelect: (it: EtfLifecycleItem) => void }) {
  return (
    <tr
      onClick={() => onSelect(it)}
      className={cn(
        'cursor-pointer border-b border-border/60 transition-colors hover:bg-elevated',
        selected && 'bg-accent/[0.06]',
      )}
    >
      <td className={cn('py-1.5 pl-3 pr-2 font-mono text-[11px] tabular-nums',
        selected ? 'text-accent' : 'text-secondary')}>{it.symbol}</td>
      <td className="px-2 py-1.5 text-[11px] text-foreground">{it.name}</td>
      <td className="px-2 py-1.5 text-[11px]">
        {it.theme}
        {it.category === 'broad' && <span className="ml-1 text-[10px] text-secondary">宽基</span>}
      </td>
      <td className="px-2 py-1.5">
        <CatBadge tone={STATE_TONE[it.state] ?? 6}>{it.state_label}</CatBadge>
      </td>
      <td className="px-2 py-1.5 text-right font-mono text-[11px] tabular-nums">{price(it.last)}</td>
      <td className="px-2 py-1.5 text-right font-mono text-[11px] tabular-nums text-secondary">{money(it.amount)}</td>
      <td className="px-2 py-1.5 text-right font-mono text-[11px] tabular-nums">{signed(it.dist_from_low)}</td>
      <td className="px-2 py-1.5 text-right font-mono text-[11px] tabular-nums text-secondary">{signed(it.drawdown)}</td>
      <td className="px-2 py-1.5 text-right font-mono text-[11px] tabular-nums text-secondary" title="60 日收益 − 上证同期；百分位为全市场截面排名">
        {signed(it.excess_60d)}
        {it.rs_pct != null && <span className="ml-1 text-[9px] opacity-70">#{Math.round(it.rs_pct * 100)}</span>}
      </td>
      <td className={cn('py-1.5 pl-2 pr-3 text-right font-mono text-[11px] tabular-nums', tone(it.day_chg))}>
        {signed(it.day_chg)}
      </td>
    </tr>
  )
}

function Table({
  rows, selected, onSelect, sort, onSort,
}: {
  rows: EtfLifecycleItem[]; selected: string | null
  onSelect: (it: EtfLifecycleItem) => void
  sort: { key: SortKey; dir: SortDir }
  onSort: (k: SortKey) => void
}) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[800px] border-collapse text-[11px]">
        <thead>
          <tr className="border-b border-border text-[10px] uppercase tracking-wider text-secondary">
            <th className="py-2 pl-3 pr-2"><Th k="symbol" label="代码" sort={sort} onSort={onSort} /></th>
            <th className="px-2 py-2"><Th k="name" label="名称" sort={sort} onSort={onSort} /></th>
            <th className="px-2 py-2"><Th k="theme" label="主题" sort={sort} onSort={onSort} /></th>
            <th className="px-2 py-2"><Th k="state" label="状态" sort={sort} onSort={onSort} /></th>
            <th className="px-2 py-2"><Th k="last" label="收盘" align="right" sort={sort} onSort={onSort} /></th>
            <th className="px-2 py-2"><Th k="amount" label="成交额" align="right" sort={sort} onSort={onSort} /></th>
            <th className="px-2 py-2"><Th k="dist_from_low" label="距低点" align="right" sort={sort} onSort={onSort} /></th>
            <th className="px-2 py-2"><Th k="drawdown" label="回撤" align="right" sort={sort} onSort={onSort} /></th>
            <th className="px-2 py-2"><Th k="excess_60d" label="超大盘" align="right" sort={sort} onSort={onSort} /></th>
            <th className="py-2 pl-2 pr-3"><Th k="day_chg" label="今日" align="right" sort={sort} onSort={onSort} /></th>
          </tr>
        </thead>
        <tbody>
          {rows.map(it => (
            <Row key={it.symbol} it={it} selected={selected === it.symbol} onSelect={onSelect} />
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Figures({ it }: { it: EtfLifecycleItem }) {
  const cells = [
    { k: '收盘', v: price(it.last), cls: '' },
    { k: '成交额', v: money(it.amount), cls: '' },
    { k: '今日', v: signed(it.day_chg), cls: tone(it.day_chg) },
    { k: '距本轮低点', v: signed(it.dist_from_low), cls: '' },
    { k: '距本轮高点', v: signed(it.drawdown), cls: '' },
    { k: '距确认还需', v: signed(it.toward_pct), cls: '' },
  ]
  return (
    <div className="grid grid-cols-3 gap-x-2 gap-y-2">
      {cells.map(c => (
        <div key={c.k}>
          <div className="text-[10px] tracking-wide text-secondary">{c.k}</div>
          <div className={cn('mt-0.5 font-mono text-[12px] tabular-nums', c.cls)}>{c.v}</div>
        </div>
      ))}
    </div>
  )
}

/** 选中卡：位置读数 + 前十大重仓。重仓股行可点 → 打开个股 K 线。 */
function DetailCard({
  it, holdingsMeta, onOpen, onPickStock,
}: {
  it: EtfLifecycleItem | null
  holdingsMeta: EtfLifecyclePayload['holdings_meta']
  onOpen: (it: EtfLifecycleItem) => void
  onPickStock: (symbol: string, name: string) => void
}) {
  if (!it) {
    return (
      <Panel title="选中标的" hint={<span className="font-mono text-[10px]">点左侧任意一行</span>}>
        <p className="px-3 py-6 text-[11px] leading-relaxed text-secondary">
          选中后这里显示它的位置读数与前十大重仓股；重仓股可以继续点开看 K 线。
        </p>
      </Panel>
    )
  }
  const hs = it.holdings
  return (
    <Panel
      title={<span className="truncate">{it.name}</span>}
      hint={<span className="font-mono text-[10px]">{it.symbol}</span>}
      actions={
        <Button variant="ghost" size="sm" icon={ExternalLink} onClick={() => onOpen(it)}>
          K 线
        </Button>
      }
    >
      <div className="space-y-3 px-3 pb-3">
        <div className="flex items-center gap-2">
          <CatBadge tone={STATE_TONE[it.state] ?? 6}>{it.state_label}</CatBadge>
          <span className="font-mono text-[10px] text-secondary">{it.since ?? '—'} · {it.age_days ?? '—'} 天</span>
          <span className="ml-auto truncate text-[10px] text-secondary">{it.theme}</span>
        </div>

        <Figures it={it} />

        <div className="border-t border-border pt-2">
          <div className="mb-1 flex items-baseline justify-between">
            <span className="text-[10px] uppercase tracking-wider text-secondary">前十大重仓</span>
            <span className="text-[10px] text-secondary">按占比降序</span>
          </div>
          {hs?.codes?.length ? (
            <ol className="space-y-0.5">
              {hs.codes.map((code, i) => (
                <li key={code}>
                  <button
                    onClick={() => onPickStock(code, hs.names[i] ?? code)}
                    className="flex w-full items-center gap-2 rounded-chip px-1 py-0.5 text-left text-[11px] transition-colors hover:bg-elevated"
                  >
                    <span className="w-4 shrink-0 font-mono text-[10px] tabular-nums text-secondary">{i + 1}</span>
                    <span className="truncate text-foreground">{hs.names[i] ?? code}</span>
                    <span className="ml-auto shrink-0 font-mono text-[10px] tabular-nums text-secondary">{code}</span>
                  </button>
                </li>
              ))}
            </ol>
          ) : (
            <p className="py-2 text-[11px] text-secondary">暂无重仓数据（该标的未在已抓取清单内）</p>
          )}
          <p className="mt-2 text-[10px] leading-relaxed text-secondary">
            来源：{holdingsMeta.source ?? '—'}；抓取 {holdingsMeta.built_at ?? '—'}，覆盖 {holdingsMeta.covered} 只。
            数据源只给前十大、不给权重数值。
          </p>
        </div>
      </div>
    </Panel>
  )
}

function Empty({ text }: { text: string }) {
  return <div className="px-3 py-10 text-center text-[11px] text-secondary">{text}</div>
}

/* ---------------------------------------------------------------- 日内网格 */
const GRID_TEXT =
  '只做「底部形成且 20 日收益仍为负」的股票型 ETF：成交额 ≥2 亿、20 日均振幅 ≥2%；盘中跌到昨收 −2%~−3% 买半仓，自入场价 +1.5% 卖出。跌超 −3% 不做，前一日刚触发过也不加。'
const GRID_WHY =
  '状态按每只 ETF 自身收盘序列因果重放，不借用上证指数判断周期 —— 2026 上半年是科技结构牛，行业/主题与宽基不同频。'

function GridDipView({ data, loading }: { data?: EtfGridDipPayload; loading: boolean }) {
  const [onlyShare, setOnlyShare] = useState(true)
  /** 网格总资金（元）：只算每档挂多少钱、多少股，不进 API。 */
  const [fund, setFund] = useState(100_000)
  const [picked, setPicked] = useState<string | null>(null)
  if (loading) {
    return <div className="flex h-40 items-center justify-center gap-2 text-[11px] text-secondary">
      <Loader2 className="h-3.5 w-3.5 animate-spin" /> 读取网格读数…
    </div>
  }
  if (!data) {
    return <Callout tone="warn" title="还没有网格读数">
      先跑 <code className="font-mono text-[11px]">backend/.venv/Scripts/python.exe analysis/etf_grid_dip.py</code>，
      它会把可挂单清单与实测写到 <code className="font-mono text-[11px]">data/etf_grid_dip/latest.json</code>。
    </Callout>
  }

  const st = data.stats
  const rows = onlyShare ? data.watch.filter(w => (w.share_chg20 ?? -1) > 0) : data.watch
  const sel = rows.find(w => w.symbol === picked) ?? rows[0] ?? null
  const lots = (price: number, weight: number) =>
    Math.floor((fund * weight) / price / 100) * 100
  const pct = (v?: number | null, d = 1) => (v == null ? '—' : `${(v * 100).toFixed(d)}%`)
  const exp = (v?: number | null) => (v == null ? '—' : `${v >= 0 ? '+' : ''}${(v * 100).toFixed(2)}%`)
  const themes = Object.entries(st.by_theme ?? {}).sort((a, b) => b[1].n - a[1].n)

  return (
    <div className="space-y-5">
      <Callout tone="accent" title="跌 2~3% 买半仓 · 自入场价 +1.5% 卖出">
        {GRID_TEXT}
        <span className="mt-1 block text-secondary">{GRID_WHY}</span>
      </Callout>

      <div className="rounded-card border border-border bg-surface/70 p-3">
        <StatStrip
          cols={4}
          divider
          items={[
            {
              label: '可挂单 / 通过门槛',
              value: <span className="font-mono tabular-nums">{rows.length}{onlyShare ? ` / ${data.watch.length}` : ''}</span>,
              sub: onlyShare ? '份额 20 日为正优先' : '含净赎回',
            },
            {
              label: `样本 · ${st.window ? `${st.window[0]}~${st.window[1]}` : '未校准'}`,
              value: <span className="font-mono tabular-nums">{st.n ?? '—'}</span>,
              sub: st.available ? '同一个窄格子' : (st.reason ?? '5min 数据缺失'),
            },
            {
              label: '命中率',
              value: <span className="font-mono tabular-nums">{pct(st.hit)}</span>,
              sub: '自入场价到 +1.5%',
            },
            {
              label: '单次期望（扣 9bp）',
              value: <span className="font-mono tabular-nums">{exp(st.e_net)}</span>,
              sub: `MAE p10 ${pct(st.mae_p10)}`,
            },
          ]}
        />
      </div>

      <Panel
        title="明日触发价"
        hint={<span className="font-mono">{rows.length} 只</span>}
        flush
        className="overflow-hidden"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-3 py-2">
          <Segmented
            items={[{ key: 'pos', label: '份额为正' }, { key: 'all', label: '全部' }]}
            value={onlyShare ? 'pos' : 'all'}
            onChange={v => setOnlyShare(v === 'pos')}
            size="sm"
          />
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[10px] text-secondary">网格总资金</span>
            <input
              type="number"
              step={10000}
              min={0}
              value={fund}
              onChange={e => setFund(Math.max(0, Number(e.target.value) || 0))}
              className="w-24 rounded-btn border border-border bg-elevated px-2 py-1 font-mono text-[11px] tabular-nums outline-none focus:border-accent"
            />
            <span className="text-[10px] text-secondary">
              每档 <span className="font-mono tabular-nums">{(fund * 0.25).toLocaleString('zh-CN')}</span> 元
            </span>
          </div>
        </div>
        {rows.length ? (
          <div className="max-h-[30rem] overflow-auto">
            <table className="w-full border-collapse text-[11px]">
              <thead className="sticky top-0 z-10 bg-surface">
                <tr className="border-b border-border">
                  {[
                    ['名称', 'left'], ['主题', 'left'], ['现价', 'right'], ['四档', 'right'],
                    ['止损', 'right'], ['振幅', 'right'], ['20日', 'right'],
                    ['份额20日', 'right'], ['距低点', 'right'], ['主题命中', 'right'],
                  ].map(([h, al]) => (
                    <th
                      key={h}
                      className={cn(
                        'px-3 py-1.5 text-[10px] font-normal uppercase tracking-wider text-secondary',
                        al === 'right' ? 'text-right' : 'text-left',
                      )}
                    >
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.map(w => (
                  <tr
                    key={w.symbol}
                    onClick={() => setPicked(w.symbol)}
                    className={cn(
                      'cursor-pointer border-b border-border/50 transition-colors hover:bg-elevated',
                      sel?.symbol === w.symbol && 'bg-elevated',
                    )}
                  >
                    <td className="px-3 py-1.5">
                      <div className="max-w-[10rem] truncate">{w.name ?? w.symbol}</div>
                      <div className="font-mono text-[10px] tabular-nums text-secondary">{w.symbol}</div>
                    </td>
                    <td className="px-3 py-1.5 text-secondary">{w.theme ?? '—'}</td>
                    <td className="px-3 py-1.5 text-right font-mono tabular-nums">{price(w.last)}</td>
                    <td className="px-3 py-1.5 text-right font-mono tabular-nums text-accent">
                      {price(w.grid.tiers[0]?.price)}→{price(w.grid.tiers[w.grid.tiers.length - 1]?.price)}
                    </td>
                    <td className="px-3 py-1.5 text-right font-mono tabular-nums text-warning">
                      {price(w.grid.stop_loss)}
                    </td>
                    <td
                      className={cn(
                        'px-3 py-1.5 text-right font-mono tabular-nums',
                        (w.share_chg20 ?? 0) > 0 ? 'text-accent' : 'text-secondary',
                      )}
                    >
                      {signed(w.share_chg20)}
                    </td>
                    <td className="px-3 py-1.5 text-right font-mono tabular-nums text-secondary">
                      {w.amp20 == null ? '—' : `${(w.amp20 * 100).toFixed(1)}%`}
                    </td>
                    <td className="px-3 py-1.5 text-right font-mono tabular-nums text-secondary">
                      {signed(w.r20)}
                    </td>
                    <td className="px-3 py-1.5 text-right font-mono tabular-nums text-secondary">
                      {signed(w.dist_from_low)}
                    </td>
                    <td className="px-3 py-1.5 text-right font-mono tabular-nums text-secondary">
                      {w.theme_hit == null ? '样本不足' : `${pct(w.theme_hit)} · ${w.theme_n}`}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : <Empty text="这一档今天没有可挂单的标的" />}
      </Panel>

      {sel && (
        <Panel
          title={<>{sel.name ?? sel.symbol} · 四档挂单</>}
          hint={<span className="font-mono">{sel.symbol}</span>}
          flush
        >
          <div className="flex flex-wrap items-center gap-x-6 gap-y-2 border-b border-border px-3 py-2 text-[11px]">
            <span className="text-secondary">
              硬止损 <span className="font-mono tabular-nums text-warning">{price(sel.grid.stop_loss)}</span>
            </span>
            <span className="text-secondary">
              恢复线 <span className="font-mono tabular-nums">{price(sel.grid.resume_price)}</span>
            </span>
            <span className="text-secondary">
              最多加仓 <span className="font-mono tabular-nums">{sel.grid.max_adds}</span> 次
            </span>
            <span className="text-secondary">
              加仓时段 <span className="font-mono">{sel.grid.window.start}–{sel.grid.window.end}</span>
              （{sel.grid.window.half_after} 后仓位减半，{sel.grid.window.no_new_after} 后不开新仓）
            </span>
          </div>
          <table className="w-full border-collapse text-[11px]">
            <thead>
              <tr className="border-b border-border">
                {['档位', '触发价', '本档金额', '股数', '止盈价'].map((h, i) => (
                  <th
                    key={h}
                    className={cn(
                      'px-3 py-1.5 text-[10px] font-normal uppercase tracking-wider text-secondary',
                      i > 0 ? 'text-right' : 'text-left',
                    )}
                  >
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {sel.grid.tiers.map(t => (
                <tr key={t.tier} className="border-b border-border/50">
                  <td className="px-3 py-1.5">
                    <span className="font-mono tabular-nums text-secondary">T{t.tier}</span>
                    <span className="ml-2 text-secondary">{t.label}</span>
                    <span className="ml-2 font-mono tabular-nums text-secondary">
                      {signed(t.level, 0)}
                    </span>
                  </td>
                  <td className="px-3 py-1.5 text-right font-mono tabular-nums text-accent">{price(t.price)}</td>
                  <td className="px-3 py-1.5 text-right font-mono tabular-nums">
                    {(fund * t.weight).toLocaleString('zh-CN')}
                  </td>
                  <td className="px-3 py-1.5 text-right font-mono tabular-nums text-secondary">
                    {lots(t.price, t.weight).toLocaleString('zh-CN')}
                  </td>
                  <td className="px-3 py-1.5 text-right font-mono tabular-nums">{price(t.take_profit)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="px-3 py-2 text-[10px] leading-relaxed text-secondary">
            四档等额、不加倍：资金消耗是线性的，不是马丁的等比数列。每档各自 +1.5% 止盈，卖飞不追。
            跌破 <span className="font-mono tabular-nums">{price(sel.grid.stop_loss)}</span> 清仓本轮，收盘站回{' '}
            <span className="font-mono tabular-nums">{price(sel.grid.resume_price)}</span> 才允许重启。
          </div>
        </Panel>
      )}

      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title="最近触发与结果" hint={<span className="font-mono">{data.recent.length} 条</span>} flush>
          {data.recent.length ? (
            <div className="max-h-[22rem] overflow-auto">
              <table className="w-full border-collapse text-[11px]">
                <thead className="sticky top-0 z-10 bg-surface">
                  <tr className="border-b border-border">
                    {['日期', '标的', '入场', '出场', '收益', '结果'].map((h, i) => (
                      <th
                        key={h}
                        className={cn(
                          'px-3 py-1.5 text-[10px] font-normal uppercase tracking-wider text-secondary',
                          i >= 2 ? 'text-right' : 'text-left',
                        )}
                      >
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {data.recent.map(r => (
                    <tr key={`${r.date}-${r.symbol}`} className="border-b border-border/50">
                      <td className="px-3 py-1.5 font-mono tabular-nums text-secondary">{r.date.slice(5)}</td>
                      <td className="max-w-[9rem] truncate px-3 py-1.5">{r.name ?? r.symbol}</td>
                      <td className="px-3 py-1.5 text-right font-mono tabular-nums">{price(r.entry)}</td>
                      <td className="px-3 py-1.5 text-right font-mono tabular-nums">{price(r.exit)}</td>
                      <td className="px-3 py-1.5 text-right font-mono tabular-nums">{signed(r.ret, 2)}</td>
                      <td className={cn('px-3 py-1.5 text-right', r.win ? 'text-accent' : 'text-secondary')}>
                        {r.win ? '止盈' : '未达'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : <Empty text="近 12 个交易日没有触发" />}
        </Panel>

        <Panel title="主题命中率" hint={<span className="text-[10px] text-secondary">样本 ≥40 才列</span>} flush>
          {themes.length ? (
            <table className="w-full border-collapse text-[11px]">
              <thead>
                <tr className="border-b border-border">
                  {['主题', '样本', '命中', '单次期望'].map((h, i) => (
                    <th
                      key={h}
                      className={cn(
                        'px-3 py-1.5 text-[10px] font-normal uppercase tracking-wider text-secondary',
                        i > 0 ? 'text-right' : 'text-left',
                      )}
                    >
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {themes.map(([name, v]) => (
                  <tr key={name} className="border-b border-border/50">
                    <td className="px-3 py-1.5">{name}</td>
                    <td className="px-3 py-1.5 text-right font-mono tabular-nums text-secondary">{v.n}</td>
                    <td className="px-3 py-1.5 text-right font-mono tabular-nums">{pct(v.hit)}</td>
                    <td className="px-3 py-1.5 text-right font-mono tabular-nums">{exp(v.e_net)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <Empty text="主题样本都不足 40，只给全口径" />}
        </Panel>
      </div>

      <Callout tone="warn" title="口径与不要越界的地方">
        <ul className="mt-1 list-disc space-y-1 pl-4">
          {data.caveats.map(c => <li key={c}>{c}</li>)}
        </ul>
      </Callout>
    </div>
  )
}


export function EtfLifecycle() {
  const q = useQuery({ queryKey: QK.etfLifecycle, queryFn: api.etfLifecycle, staleTime: 60_000 })
  const [tab, setTab] = useState<TabKey>(tabFromHash)
  const grid = useQuery({
    queryKey: ['etf-grid-dip'],
    queryFn: api.etfGridDip,
    staleTime: 60_000,
    enabled: tab === 'grid',
    retry: false,
  })
  const [filter, setFilter] = useState<'bottom' | 'down' | 'top' | 'up' | 'all'>('bottom')
  /** 流动性下限（元）。0 = 不过滤。只作用于距底部这个交易视图；状态全景保持结构全集。 */
  const [liq, setLiq] = useState(5e7)
  const [selected, setSelected] = useState<EtfLifecycleItem | null>(null)
  const [sort, setSort] = useState<{ key: SortKey; dir: SortDir }>({ key: 'dist_from_low', dir: 'asc' })
  const [preview, setPreview] = useState<{ symbol: string; name: string } | null>(null)
  const data: EtfLifecyclePayload | undefined = q.data

  useEffect(() => {
    const onHash = () => setTab(tabFromHash())
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  const items = data?.items ?? []
  /** 交易视图的候选池：先过流动性，再分状态。counts、表格、右卡都用这一份。 */
  const liquid = useMemo(() => (liq <= 0 ? items
    : items.filter(it => it.amount != null && it.amount >= liq)), [items, liq])
  const byState = useMemo(() => {
    const map: Record<string, EtfLifecycleItem[]> = {}
    for (const it of liquid) (map[it.state] ??= []).push(it)
    for (const k of Object.keys(map)) map[k].sort((a, b) => a.dist_from_low - b.dist_from_low)
    return map
  }, [liquid])

  /** 状态全景（结构视图）的代表标的：不受流动性筛选影响，与 distribution 同一口径。 */
  const byStateAll = useMemo(() => {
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
    { key: 'all' as const, label: '全部', count: liquid.length },
  ], [byState, liquid.length])

  const liqItems = useMemo(() => LIQ_TIERS.map(t => ({
    key: t.key as string, label: t.label,
  })), [])

  const visible = useMemo(() => {
    const key = { bottom: 'bottom_forming', down: 'downtrend', top: 'top_forming', up: 'uptrend' } as const
    if (filter === 'all') return liquid
    return byState[key[filter]] ?? []
  }, [filter, liquid, byState])

  const onSort = (k: SortKey) =>
    setSort(s => (s.key === k ? { key: k, dir: s.dir === 'asc' ? 'desc' : 'asc' }
      : { key: k, dir: FIRST_DIR[k] ?? 'asc' }))

  const sorted = useMemo(() => {
    const mult = sort.dir === 'asc' ? 1 : -1
    const arr = [...visible]
    arr.sort((a, b) => {
      if (sort.key === 'state') {
        const d = STATE_ORDER.indexOf(a.state) - STATE_ORDER.indexOf(b.state)
        return (d || a.dist_from_low - b.dist_from_low) * mult
      }
      if (sort.key === 'symbol' || sort.key === 'name' || sort.key === 'theme') {
        return a[sort.key].localeCompare(b[sort.key], 'zh-Hans-CN') * mult
      }
      const av = a[sort.key] as number | null
      const bv = b[sort.key] as number | null
      if (av == null && bv == null) return 0
      if (av == null) return 1       // 缺值永远沉底，不随方向翻转
      if (bv == null) return -1
      return (av - bv) * mult
    })
    return arr
  }, [visible, sort])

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
          <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_292px]">
            <Panel
              title={<>{sort.key === 'dist_from_low' && sort.dir === 'asc'
                ? '距本轮低点最近的股票型 ETF'
                : '股票型 ETF · 按表头排序'}</>}
              hint={<span className="font-mono">{sorted.length} 只</span>}
              flush
              className="overflow-hidden"
            >
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-3 py-2">
                <Segmented items={segItems} value={filter} onChange={setFilter} size="sm" />
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-[10px] text-secondary">成交额</span>
                  <Segmented items={liqItems} value={String(liq)} onChange={v => setLiq(Number(v))} size="sm" />
                  <span className="flex items-center gap-1 text-[10px] text-secondary">
                    <ArrowDownRight className="h-3 w-3" /> 距低点小＝反弹得少，不等于会涨
                  </span>
                </div>
              </div>
              {sorted.length
                ? <Table rows={sorted} selected={selected?.symbol ?? null} onSelect={setSelected}
                    sort={sort} onSort={onSort} />
                : <Empty text={liq <= 0 ? '这一档今天没有标的' : '这一档没有达标流动性的标的'} />}
            </Panel>

            <aside className="lg:sticky lg:top-[calc(var(--tf-header-h)+16px)] lg:self-start">
              <DetailCard
                it={selected}
                holdingsMeta={data.holdings_meta}
                onOpen={it => setPreview({ symbol: it.symbol, name: it.name })}
                onPickStock={(symbol, name) => setPreview({ symbol, name })}
              />
            </aside>
          </div>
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
                const top = (byStateAll[k] ?? []).slice(0, 3)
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

        {tab === 'grid' && <GridDipView data={grid.data} loading={grid.isLoading} />}
      </div>

      <StockPreviewDialog
        symbol={preview?.symbol ?? null}
        name={preview?.name}
        onClose={() => setPreview(null)}
      />
    </PageFrame>
  )
}
