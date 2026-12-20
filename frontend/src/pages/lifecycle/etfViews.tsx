/**
 * 生命周期融合页的 ETF 视图组件库（/lifecycle 的「截面 / 证据 / 执行」三个 tab 共用）。
 *
 * 2026-12-14 融合：/etf-lifecycle 整页并入 /lifecycle，本文件从「独立页面」降级为
 * 「视图组件库」——所有组件只收 props，不发请求（数据由 Lifecycle.tsx 按需拉取后传入），
 * 与「API 不合并、融合只在前端路由层」的裁决一致（docs/lifecycle-fusion-plan-20261214.md）。
 *
 * 内容与它们的来源：
 *   - EtfCarriersView       —— 旧「距底部」+「状态全景」两个 tab 的合体（一个 Segmented 三种密度）；
 *                              上证 IndexCell 读 board 链（sseBoard prop），不再用 ETF 快照的 market.sse
 *                              ——上证状态唯一前端来源（D5）。
 *   - EtfTakeProfitEvidence —— 旧「止盈证据」tab 原样，挂到证据 tab 尾部。
 *   - TakeProfitCallout     —— 旧页首屏的止盈结论 Callout，挂到判定 tab（hero 之后、出路之前）。
 *   - GridDipView / GridRulesView —— 旧「日内网格」+「规则」两个 tab，合成执行 tab 的上下两节。
 *
 * 口径全部由 `analysis/etf_lifecycle.py` 算完落盘，页面只读 `/api/etf-lifecycle`：
 *   - 状态：每只 ETF 自身份额拆分前复权收盘价（不含分红）跑 Lifecycle（θ=25%），
 *     confirmed_index 因果重放；
 *   - 距底部 = 收盘 / 本轮低点 − 1；距确认 = toward_px / 收盘 − 1；
 *   - 成交额：官方 enriched 当日分区；主题：基金简称剥掉管理人后缀；
 *   - 止盈收益 = 卖在阈值 vs 当日收盘，扣双边 2bp（2024-01~2026-12，25 只主流 ETF）。
 *
 * 四条不要改回去（沿承原页面）：
 *   1) 状态用 CatBadge（互斥类别），不用涨跌红绿 —— 红绿只给价格；
 *   2) 「距底部小」不等于会涨，这句话必须写在表头，不能只写在文末；
 *   3) 点行是「选中」不是「弹窗」：右侧卡同时承载位置读数与前十大重仓，
 *      权重股才是第二个可点对象（它打开个股 K 线）；一次点击只做一件事；
 *   4) 重仓股只写「前十大、按占比降序」—— 数据源不给权重数值，写占比就是编。
 */
import { useMemo, useState } from 'react'
import {
  ArrowDownRight, ChevronDown, ChevronsUpDown, ChevronUp, ExternalLink, Info, Loader2,
} from 'lucide-react'
import {
  type EtfGridDipPayload,
  type EtfGridDipWatch,
  type EtfLifecycleGroup,
  type EtfLifecycleGroups,
  type EtfLifecycleIndexState,
  type EtfLifecycleItem,
  type EtfLifecyclePayload,
  type LifecyclePayload,
} from '@/lib/api'
import {
  Badge, Button, Callout, Card, CatBadge, Panel, SearchField, Segmented, SectionHeading, StatStrip, SubHeading,
} from '@/components/ui'
import { EtfGroupTable } from '@/pages/EtfLifecycleGroups'
import {
  STATE_CN, STATE_ORDER, STATE_TONE, money, price, signed, tone,
} from '@/lib/etfLifecycleState'
import { StockPreviewDialog } from '@/components/StockPreviewDialog'
import { cn } from '@/lib/cn'

/** 表头排序：key 对应 items 字段；state 按五态顺序排而不是字典序。 */
type SortKey = 'symbol' | 'name' | 'theme' | 'state' | 'last' | 'amount' | 'dist_from_low' | 'drawdown' | 'excess_60d' | 'day_chg'
type SortDir = 'asc' | 'desc'
/** 首次点某列时的方向：金额/价格/涨幅默认从大到小，其余从「近到远」升序。 */
const FIRST_DIR: Partial<Record<SortKey, SortDir>> = { last: 'desc', amount: 'desc', day_chg: 'desc', excess_60d: 'desc' }

type StateFilter = 'bottom' | 'down' | 'top' | 'up' | 'all'
const STATE_TO_FILTER = {
  bottom_forming: 'bottom', downtrend: 'down', top_forming: 'top', uptrend: 'up',
} as const

/** 表格里主题后的「宽基」角标也是可搜索文本；否则搜「宽基」/「沪深300宽基」会 0 行。 */
function categoryLabel(category: 'broad' | 'sector') {
  return category === 'broad' ? '宽基' : '行业'
}

function matchesEtfQuery(it: EtfLifecycleItem, query: string) {
  const q = query.trim().toLowerCase()
  if (!q) return true
  const label = categoryLabel(it.category)
  const hay = [it.symbol, it.name, it.theme, label, `${it.theme}${label}`, `${it.theme} ${label}`]
  return hay.some(v => v.toLowerCase().includes(q))
}

function groupMatchesQuery(g: EtfLifecycleGroup, query: string) {
  const q = query.trim().toLowerCase()
  if (!q) return true
  const label = categoryLabel(g.category)
  const hay = [g.theme, g.leader, g.leader_name, label, `${g.theme}${label}`, `${g.theme} ${label}`]
  return (
    hay.some(v => v.toLowerCase().includes(q))
    || g.members.some(m => m.symbol.toLowerCase().includes(q) || m.name.toLowerCase().includes(q))
  )
}

/** 表格排序：state 按五态顺序、文本按中文拼音、缺值永远沉底（不随方向翻转）。 */
function sortItems(rows: EtfLifecycleItem[], sort: { key: SortKey; dir: SortDir }) {
  const mult = sort.dir === 'asc' ? 1 : -1
  const arr = [...rows]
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
    if (av == null) return 1
    if (bv == null) return -1
    return (av - bv) * mult
  })
  return arr
}

/** 流动性档位。默认 ≥5000 万：单笔 60 万约占日成交 1.2%，限价单可接受；
 *  低于这个量级的 ETF 价差常有 10–50bp，会击穿止盈研究 2bp 的成本假设。
 *  无当日成交额（amount=null）视为「无法验证流动性」，同样排除 —— 判不了不写成已满足。 */
const LIQ_TIERS = [
  { key: '0', label: '全部' },
  { key: '3e7', label: '≥3000万' },
  { key: '5e7', label: '≥5000万' },
  { key: '1e8', label: '≥1亿' },
] as const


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
        {/* stale 时 label 已是「区间」；颜色跟标签走（区间灰），与表格行的口径一致 */}
        <CatBadge tone={s.stale ? (STATE_TONE.range ?? 6) : (STATE_TONE[s.state ?? ''] ?? 6)}>{s.label}</CatBadge>
        {s.stale && <span className="text-[10px] text-warning">过期</span>}
        <span className="font-mono text-[10px] text-secondary">{s.since ?? '—'} · {s.age_days ?? '—'} 天</span>
      </div>
      <div className="mt-1 font-mono text-[10px] tabular-nums text-secondary">
        距低点 {signed(s.dist_from_low)} · 回撤 {signed(s.drawdown)}
      </div>
      {s.as_of && (
        <div className="mt-0.5 font-mono text-[10px] tabular-nums text-secondary">数据日 {s.as_of}</div>
      )}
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
        {/* stale 时后端 label 已写「区间」；颜色跟标签走（区间灰），不再用原态的 cat 色 */}
        <CatBadge tone={it.stale ? (STATE_TONE.range ?? 6) : (STATE_TONE[it.state] ?? 6)}>{it.state_label}</CatBadge>
        {it.stale && <span className="ml-1 text-[10px] text-warning">过期</span>}
        {it.data_stale && (
          <span className="ml-1 text-[10px] text-warning" title={`最后交易日 ${it.last_date ?? '—'}；今日涨跌与超额不可读`}>停更</span>
        )}
      </td>
      <td className="px-2 py-1.5 text-right font-mono text-[11px] tabular-nums">{price(it.last)}</td>
      <td className="px-2 py-1.5 text-right font-mono text-[11px] tabular-nums text-secondary">{money(it.amount)}</td>
      <td className="px-2 py-1.5 text-right font-mono text-[11px] tabular-nums">{signed(it.dist_from_low)}</td>
      <td className="px-2 py-1.5 text-right font-mono text-[11px] tabular-nums text-secondary">{signed(it.drawdown)}</td>
      <td className="px-2 py-1.5 text-right font-mono text-[11px] tabular-nums text-secondary" title="60 日收益 − 上证同期；百分位为全市场截面排名">
        {signed(it.excess_60d)}
        {it.rs_pct != null && <span className="ml-1 text-[9px] opacity-70">#{Math.round(it.rs_pct * 100)}</span>}
      </td>
      <td className={cn('py-1.5 pl-2 pr-3 text-right font-mono text-[11px] tabular-nums',
        it.data_stale ? 'text-secondary' : tone(it.day_chg))}
        title={it.data_stale ? `最后交易日 ${it.last_date ?? '—'}` : undefined}>
        {it.data_stale ? '—' : signed(it.day_chg)}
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
    { k: '今日', v: it.data_stale ? '—' : signed(it.day_chg), cls: it.data_stale ? '' : tone(it.day_chg) },
    ...(it.data_stale ? [{ k: '数据日', v: it.last_date ?? '—', cls: '' }] : []),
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
          <CatBadge tone={it.stale ? (STATE_TONE.range ?? 6) : (STATE_TONE[it.state] ?? 6)}>{it.state_label}</CatBadge>
          {it.stale && <Badge tone="warn" variant="soft">结构过期 · 按区间读</Badge>}
          {it.data_stale && (
            <Badge tone="warn" variant="soft">数据停更 · {it.last_date ?? '—'}</Badge>
          )}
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

/* ------------------------------------------------------------- 截面 · ETF 载体 */
/** 截面 tab 的第一节：旧「距底部」+「状态全景」的合体。
 *  上证读 board 链（sseBoard），有色读 ETF 快照链（唯一来源）；两链数据日不一致时显式告警。 */
export function EtfCarriersView({
  etf, etfLoading, etfError, sseBoard,
}: {
  etf?: EtfLifecyclePayload
  etfLoading: boolean
  etfError: unknown
  /** board 链的上证@25% payload（与判定页同一来源；undefined = 还没到） */
  sseBoard?: LifecyclePayload
}) {
  const [mode, setMode] = useState<'fold' | 'flat' | 'pool'>('fold')
  const [filter, setFilter] = useState<StateFilter>('bottom')
  /** 流动性下限（元）。0 = 不过滤。只作用于观察池；结构视图保持全集。 */
  const [liq, setLiq] = useState(5e7)
  const [selected, setSelected] = useState<EtfLifecycleItem | null>(null)
  const [query, setQuery] = useState('')
  /** 观察池的默认排序：按成交额降序（成本轴）。距低点**不进默认排序** ——
   *  主题内去均值后位置类指标信息为 0（etf-lifecycle-shape-20261213.md §1），
   *  给它默认排序等于邀请读者用它选品；列保留但仅描述。 */
  const [sort, setSort] = useState<{ key: SortKey; dir: SortDir }>({ key: 'amount', dir: 'desc' })
  /** 结构视图（折叠单只主题/全部标的）默认按成交额降序：同一指数的多个壳要能横向比成本 */
  const [sortAll, setSortAll] = useState<{ key: SortKey; dir: SortDir }>({ key: 'amount', dir: 'desc' })
  const [preview, setPreview] = useState<{ symbol: string; name: string } | null>(null)

  const data = etf
  const items = data?.items ?? []
  const dist = data?.distribution ?? {}
  const dataStaleN = data?.coverage?.data_stale ?? items.filter(it => it.data_stale).length
  const lowVolN = data?.coverage?.low_vol ?? 0
  /** 搜索作用于表格/折叠/观察池；五态分布仍用全量，避免搜索时卡片数字跟着跳动。 */
  const searchItems = useMemo(
    () => (query.trim() ? items.filter(it => matchesEtfQuery(it, query)) : items),
    [items, query],
  )
  /** 交易视图（观察池）的候选池：先过搜索/流动性/数据新鲜度，再分状态。counts、表格、右卡都用这一份。
   *  停牌/数据停更的标的即使旧成交额很大，也不进当日观察池。 */
  const liquid = useMemo(() => {
    const fresh = searchItems.filter(it => !it.data_stale)
    return liq <= 0 ? fresh : fresh.filter(it => it.amount != null && it.amount >= liq)
  }, [searchItems, liq])
  const byState = useMemo(() => {
    const map: Record<string, EtfLifecycleItem[]> = {}
    for (const it of liquid) (map[it.state] ??= []).push(it)
    for (const k of Object.keys(map)) map[k].sort((a, b) => a.dist_from_low - b.dist_from_low)
    return map
  }, [liquid])
  /** 五态卡片的统计单位是「只 + 主题」：同一指数的 11 只克隆不是 11 个独立机会。 */
  const stateStats = useMemo(() => {
    const out: Record<string, { n: number; themes: number }> = {}
    const themes: Record<string, Set<string>> = {}
    for (const it of items) {
      out[it.state] ??= { n: 0, themes: 0 }
      out[it.state].n += 1
      ;(themes[it.state] ??= new Set()).add(it.theme)
    }
    for (const k of Object.keys(out)) out[k].themes = themes[k]?.size ?? 0
    return out
  }, [items])
  /** 底部形成里最集中的两个进入日：让「批量推入」的读数由数据决定，不写死 275。 */
  const bottomBatch = useMemo(() => {
    const counts = new Map<string, number>()
    for (const it of items) {
      if (it.state !== 'bottom_forming' || !it.since) continue
      counts.set(it.since, (counts.get(it.since) ?? 0) + 1)
    }
    const top = [...counts.entries()]
      .sort((a, b) => b[1] - a[1] || b[0].localeCompare(a[0]))
      .slice(0, 2)
    return { n: top.reduce((sum, [, c]) => sum + c, 0), dates: top.map(([d]) => d) }
  }, [items])

  const segItems = useMemo(() => {
    const themeCount = (rows: EtfLifecycleItem[] | undefined) =>
      new Set((rows ?? []).map(it => it.theme)).size
    return [
      { key: 'bottom' as const, label: '底部形成', count: `${byState.bottom_forming?.length ?? 0}只/${themeCount(byState.bottom_forming)}主题` },
      { key: 'down' as const, label: '下行', count: `${byState.downtrend?.length ?? 0}只/${themeCount(byState.downtrend)}主题` },
      { key: 'top' as const, label: '顶部形成', count: `${byState.top_forming?.length ?? 0}只/${themeCount(byState.top_forming)}主题` },
      { key: 'up' as const, label: '上行', count: `${byState.uptrend?.length ?? 0}只/${themeCount(byState.uptrend)}主题` },
      { key: 'all' as const, label: '全部', count: `${liquid.length}只/${themeCount(liquid)}主题` },
    ]
  }, [byState, liquid])

  const liqItems = useMemo(() => LIQ_TIERS.map(t => ({
    key: t.key as string, label: t.label,
  })), [])

  const visible = useMemo(() => {
    const key = { bottom: 'bottom_forming', down: 'downtrend', top: 'top_forming', up: 'uptrend' } as const
    if (filter === 'all') return liquid
    return byState[key[filter]] ?? []
  }, [filter, liquid, byState])

  /** 搜索是全局的：一旦输入关键词就切到「全部」状态，避免停在某个状态里搜出 0 行。 */
  const onSearch = (value: string) => {
    setQuery(value)
    if (value.trim() && filter !== 'all') setFilter('all')
  }

  const onSort = (k: SortKey) =>
    setSort(s => (s.key === k ? { key: k, dir: s.dir === 'asc' ? 'desc' : 'asc' }
      : { key: k, dir: FIRST_DIR[k] ?? 'asc' }))
  const onSortAll = (k: SortKey) =>
    setSortAll(s => (s.key === k ? { key: k, dir: s.dir === 'asc' ? 'desc' : 'asc' }
      : { key: k, dir: FIRST_DIR[k] ?? 'asc' }))

  const sorted = useMemo(() => sortItems(visible, sort), [visible, sort])
  const sortedAll = useMemo(() => sortItems(searchItems, sortAll), [searchItems, sortAll])
  /** 默认选中：未手动选过，或当前筛选/搜索把选中项筛掉时，落到可见第一行。 */
  const activeSelected = useMemo(() => {
    if (selected && visible.some(it => it.symbol === selected.symbol)) return selected
    return sorted[0] ?? null
  }, [selected, visible, sorted])

  /** 折叠视图数据；老快照没有 groups 键 → 折叠分支降级为提示，平铺/观察池照常 */
  const groupsData: EtfLifecycleGroups | undefined = data?.groups
  /** 前端也守一次：API 守卫失效/缓存旧包时，绝不让不同日/不同批的分组上屏。 */
  const groupsStale = Boolean(groupsData?.as_of && data?.as_of && groupsData.as_of !== data.as_of)
  const groupsError = groupsData?.error ?? (
    groupsStale
      ? `分组数据日 ${groupsData?.as_of} 与 ETF 快照 ${data?.as_of} 不一致；分组已隐藏，请重跑 analysis/etf_lifecycle_groups.py`
      : null
  )
  const groups: EtfLifecycleGroup[] = groupsError ? [] : (groupsData?.groups ?? [])
  const groupsAsOf = groupsError ? (data?.as_of ?? null) : (groupsData?.as_of ?? null)
  const filteredGroups = useMemo(
    () => (query.trim() ? groups.filter(g => groupMatchesQuery(g, query)) : groups),
    [groups, query],
  )
  /** 搜索命中的组自动展开；无搜索词时不给 autoOpen，用户手动开合不被覆盖。 */
  const autoOpenThemes = useMemo(
    () => (query.trim() ? filteredGroups.map(g => g.theme) : []),
    [query, filteredGroups],
  )
  /** symbol → 五态。组对象里不带状态，这里从 items 直接给，避免两处各算一次。 */
  const groupStateOf = useMemo(
    () => new Map(items.map(it => [it.symbol, { state: it.state, label: it.state_label }])),
    [items],
  )
  /** 只含 1 只、不生成组行的主题：全集里减掉已折叠的，单独列，避免折叠后凭空少 145 只 */
  const singletons = useMemo(() => {
    if (!groups.length) return []
    const folded = new Set(groups.flatMap(g => g.members.map(m => m.symbol)))
    return items.filter(it => !folded.has(it.symbol))
  }, [groups, items])
  const filteredSingletons = useMemo(
    () => sortItems(singletons.filter(it => matchesEtfQuery(it, query)), sortAll),
    [singletons, query, sortAll],
  )

  /** 上证：board 链（与判定页同源）。ETF 快照的 market.sse 不再渲染——上证状态唯一前端来源（D5）。 */
  const sseCell: EtfLifecycleIndexState = sseBoard?.state
    ? {
        symbol: '000001.SH',
        available: true,
        state: sseBoard.state.state,
        label: sseBoard.state.state_label,
        since: sseBoard.state.since,
        age_days: sseBoard.state.age_days,
        stale: sseBoard.state.stale,
        as_of: sseBoard.as_of,
        dist_from_low: sseBoard.current?.gain_from_low ?? null,
        drawdown: sseBoard.current?.drawdown ?? null,
      }
    : { symbol: '000001.SH', available: false }
  /** 跨链 as_of 对齐：board 链（上证@25%）与本页 ETF 快照链各自独立重算，新鲜度不同步时显式告警。 */
  const sseAsOf = sseBoard?.as_of ?? null
  const etfAsOf = data?.as_of ?? null
  const asOfMismatch = sseAsOf != null && etfAsOf != null && sseAsOf !== etfAsOf

  // 数据守卫放在**所有 hooks 之后**：early return 再调 hook 会因前后两次渲染
  // hooks 数量不一致而崩溃（直接打开 #carriers 且缓存为空的路径必现）。
  if (etfLoading) {
    return <div className="flex h-40 items-center justify-center gap-2 text-[11px] text-secondary">
      <Loader2 className="h-3.5 w-3.5 animate-spin" /> 读取 ETF 载体截面…
    </div>
  }
  if (etfError || !data) {
    return (
      <Callout tone="warn" title="还没有 ETF 快照">
        先跑 <code className="font-mono text-[11px]">backend/.venv/Scripts/python.exe analysis/etf_lifecycle.py</code>，
        它会把全市场股票型 ETF 的状态写到 <code className="font-mono text-[11px]">data/etf_lifecycle/latest.json</code>。
        这一节缺失不影响判定与证据。
      </Callout>
    )
  }

  return (
    <div className="space-y-6">
      {asOfMismatch && (
        <Callout tone="warn" title="指数层与 ETF 层数据日不一致">
          指数层（board 链，判定页同源）是 <span className="font-mono tabular-nums">{sseAsOf}</span>，
          ETF 快照链是 <span className="font-mono tabular-nums">{etfAsOf}</span>
          ——两链各自独立重算，先重算的先显示。以数据日新的为准。
        </Callout>
      )}

      <div className="grid gap-4 lg:grid-cols-[1.15fr_1fr]">
        <Card className="p-3">
          <StatStrip
            cols={3}
            divider
            items={[
              { label: '上证 · 大盘', value: <IndexCell label="上证指数" s={sseCell} /> },
              { label: '中证有色 · 512400 的母指数', value: <IndexCell label="中证有色 000819" s={data.market.nonferrous} /> },
              {
                label: '覆盖',
                value: <span className="font-mono tabular-nums">{data.coverage.computed}<span className="text-[11px]"> 只可判</span></span>,
                sub: `分类 ${data.coverage.classified} → 有日K ${data.coverage.fetched} → 可判 ${data.coverage.computed}（其中数据停更 ${dataStaleN}）；低波动 ${lowVolN}、不足 500 日 ${data.coverage.insufficient} 已剔除（数据日 ${data.as_of}）`,
              },
            ]}
          />
          <p className="mt-2 text-[10px] leading-relaxed text-secondary">
            上证状态与「判定」tab 同一来源（board 链，θ=25%）；ETF 状态按每只自身份额拆分前复权收盘
            （不含分红）跑同一台五态机（θ=25%）——两处用的不是同一条价格序列：一个是权重层指数，一个是各自 ETF。
            大盘与行业可以背离：这是 2026 上半年结构牛里 ETF 状态与宽基不同频的原因。
            低波动按最近 60 个交易日年化波动率 &lt;25% 剔除；名称含低波/高股息/红利/券商/证券ETF/证券保险等，
            以及债券/货币/黄金等另在 EXCLUDE。
          </p>
        </Card>
        <Callout tone="neutral" title="三个宇宙，分母不同">
          个股、ETF、指数是三个宇宙：同一个「底部形成」在个股（≈5500 只各自跑五态）、
          ETF（本节 {items.length} 只）、指数（1 个，权重层的投影）里的分母不同，占比不可互比。
          本节的分布只描述 ETF 载体层。
        </Callout>
      </div>

      <SectionHeading
        title="五态分布"
        lead={items.length ? (
          <>
            底部形成 <span className="font-mono tabular-nums">{dist.bottom_forming ?? 0}</span> 只 /
            {' '}<span className="font-mono tabular-nums">{stateStats.bottom_forming?.themes ?? 0}</span> 个主题
            {bottomBatch.n > 0 && (
              <>；其中 <span className="font-mono tabular-nums">{bottomBatch.n}</span> 只（
                {Math.round((bottomBatch.n / Math.max(1, dist.bottom_forming ?? 0)) * 100)}%）的进入日集中在
                {' '}{bottomBatch.dates.map(d => d.slice(5)).join('、')}</>
            )}
            ——同一波反弹批量推入，标签本身区分度低。点卡片清空搜索，到观察池按当前成交额门槛只看该状态
            （默认 ≥5000 万，并排除数据停更），因此可能少于卡片上的全量只数；不再按「距低点」挑代表。
          </>
        ) : undefined}
      />
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {(['bottom_forming', 'downtrend', 'range', 'top_forming', 'uptrend'] as const).map(k => {
          const n = dist[k] ?? 0
          const ratio = items.length ? n / items.length : 0
          const stats = stateStats[k] ?? { n: 0, themes: 0 }
          const filterKey = STATE_TO_FILTER[k as keyof typeof STATE_TO_FILTER]
          return (
            <Card key={k} className="p-0">
              <button
                type="button"
                data-state={k}
                disabled={!filterKey}
                onClick={filterKey
                  ? () => { setMode('pool'); setFilter(filterKey); setSelected(null); setQuery('') }
                  : undefined}
                title={filterKey ? `到观察池只看「${data.states[k]}」（按当前成交额门槛）` : undefined}
                className={cn(
                  'w-full p-3 text-left transition-colors',
                  filterKey && 'cursor-pointer hover:bg-elevated focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40',
                )}
              >
              <div className="flex items-center justify-between">
                <CatBadge tone={STATE_TONE[k]}>{data.states[k]}</CatBadge>
                <span className="font-mono text-[11px] tabular-nums text-secondary">
                  {stats.themes} 主题
                </span>
              </div>
              <div className="mt-1 flex items-baseline justify-between font-mono text-[10px] tabular-nums text-secondary">
                <span>{n} 只 · {Math.round(ratio * 100)}%</span>
                {filterKey && <span className="font-sans">看观察池</span>}
              </div>
              <div className="mt-2 h-1 w-full overflow-hidden rounded-chip bg-elevated">
                <div className="h-full bg-accent/70" style={{ width: `${ratio * 100}%` }} />
              </div>
              </button>
            </Card>
          )
        })}
      </div>

      {/* 密度切换始终可用：groups 缺失只影响「折叠」模式（降级为提示，平铺/观察池照常）——
          折叠方案 §5 的降级纪律：缺 groups 不许把整张表藏掉。 */}
      <Panel
        title="ETF 载体截面"
        hint={<span className="font-mono tabular-nums">{groupsAsOf ?? data.as_of} · {groups.length ? `${groupsData?.summary?.groups ?? groups.length} 组 / ${groupsData?.summary?.etfs ?? items.length} 只` : `${items.length} 只`}</span>}
        flush
      >
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-3 py-2">
          <Segmented
            items={[
              { key: 'fold' as const, label: '按主题折叠' },
              { key: 'flat' as const, label: '全部标的' },
              { key: 'pool' as const, label: '观察池' },
            ]}
            value={mode}
            onChange={setMode}
            size="sm"
          />
          <div className="flex flex-wrap items-center gap-2">
            <SearchField
              value={query}
              onChange={onSearch}
              placeholder="搜索主题 / 名称 / 代码"
              width="w-52"
            />
            <span className="text-[10px] leading-relaxed text-secondary">
              折叠视图（组代表/成员）：费率=管理+托管（年，源天天基金）；规模=最新份额×收盘（份额日 {groupsData?.shares_as_of ?? '—'}）；缺失显示「—」。
            </span>
          </div>
        </div>

        {mode === 'fold' && (
          groupsError ? (
            <Callout tone="warn" title="主题分组不可用">{groupsError}</Callout>
          ) : groups.length > 0 ? (
            filteredGroups.length > 0 || filteredSingletons.length > 0 ? (
              <>
                {filteredGroups.length > 0 && (
                  <EtfGroupTable
                    groups={filteredGroups}
                    summary={groupsData?.summary}
                    stateOf={groupStateOf}
                    selectedSymbol={preview?.symbol ?? null}
                    onPick={(symbol, name) => setPreview({ symbol, name })}
                    labels={data.states}
                    autoOpenThemes={autoOpenThemes}
                  />
                )}
                {filteredSingletons.length > 0 && (
                  <div className={filteredGroups.length > 0 ? 'border-t border-border' : ''}>
                    <div className="px-3 pb-1 pt-2">
                      <SubHeading right={<span className="font-mono text-[10px] tabular-nums">{filteredSingletons.length} 只</span>}>
                        单只主题（没有「选哪只」的问题，不进组行）
                      </SubHeading>
                    </div>
                    <Table
                      rows={filteredSingletons}
                      selected={null}
                      onSelect={it => setPreview({ symbol: it.symbol, name: it.name })}
                      sort={sortAll}
                      onSort={onSortAll}
                    />
                  </div>
                )}
              </>
            ) : (
              <Empty text="没有匹配的主题 / 标的" />
            )
          ) : (
            <Callout tone="warn" title="还没有主题分组">
              {groupsData?.error
                ?? '快照里没有 groups 键（老版本产出）。先跑 analysis/etf_lifecycle_groups.py 再刷新；切「全部标的」或「观察池」不受影响。'}
            </Callout>
          )
        )}

        {mode === 'flat' && (
          sortedAll.length
            ? <Table
                rows={sortedAll}
                selected={null}
                onSelect={it => setPreview({ symbol: it.symbol, name: it.name })}
                sort={sortAll}
                onSort={onSortAll}
              />
            : <Empty text={query.trim() ? '没有匹配的标的' : '没有可展示的标的'} />
        )}

        {mode === 'pool' && (
          <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_292px]">
            <div>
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
                ? <Table rows={sorted} selected={activeSelected?.symbol ?? null} onSelect={setSelected}
                    sort={sort} onSort={onSort} />
                : <Empty text={query.trim() ? '没有匹配的标的' : liq <= 0 ? '这一档今天没有标的' : '这一档没有达标流动性的标的'} />}
            </div>
            <aside className="p-3 lg:sticky lg:top-[calc(var(--tf-header-h)+16px)] lg:self-start lg:p-0 lg:py-3 lg:pr-3">
              <DetailCard
                it={activeSelected}
                holdingsMeta={data.holdings_meta}
                onOpen={it => setPreview({ symbol: it.symbol, name: it.name })}
                onPickStock={(symbol, name) => setPreview({ symbol, name })}
              />
            </aside>
          </div>
        )}
      </Panel>

      <StockPreviewDialog
        symbol={preview?.symbol ?? null}
        name={preview?.name}
        onClose={() => setPreview(null)}
      />
    </div>
  )
}

/* ------------------------------------------------------------- 证据 · ETF 日内止盈 */
/** 证据 tab 尾部的「执行证据」节：旧「止盈证据」tab 原样下移。
 *  loading 与缺失分开：加载中显示读取态，只有真的没有产出物才说「缺快照」——判不了不写成已满足。 */
export function EtfTakeProfitEvidence({ data, loading }: { data?: EtfLifecyclePayload; loading?: boolean }) {
  if (loading) {
    return <div className="flex h-40 items-center justify-center gap-2 text-[11px] text-secondary">
      <Loader2 className="h-3.5 w-3.5 animate-spin" /> 读取 ETF 快照…
    </div>
  }
  if (!data) {
    return (
      <Callout tone="warn" title="止盈证据缺 ETF 快照">
        先跑 <code className="font-mono text-[11px]">backend/.venv/Scripts/python.exe analysis/etf_lifecycle.py</code>，
        它会把全市场股票型 ETF 的状态写到 <code className="font-mono text-[11px]">data/etf_lifecycle/latest.json</code>。
      </Callout>
    )
  }
  return (
    <div className="space-y-5">
      <SectionHeading title="执行证据 · 五态 × 日内涨幅的 ETF 实测" />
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
  )
}

/* ------------------------------------------------------------- 判定 · 止盈结论 */
/** 判定 tab 的执行含义 Callout（D6）：上证状态来自 board 链（sseState），
 *  止盈规则来自 ETF 快照的预注册字段（收益数字一律从 payload 读，不写死）。 */
export function TakeProfitCallout({
  sseState, sseLabel, rule,
}: {
  sseState?: string
  sseLabel?: string
  rule?: EtfLifecyclePayload['takeprofit']['rule']
}) {
  if (!rule) return null
  const can = sseState === rule.state
  const ruleLabel = STATE_CN[rule.state] ?? rule.state
  return (
    <Callout tone={can ? 'accent' : 'warn'} title={can ? '今天允许止盈' : '今天不该止盈'} className="mt-3">
      {can
        ? `指数处于「${ruleLabel}」，日内涨幅到 ${(rule.x * 100).toFixed(0)}% 才进入实测为正的区间（+${rule.bp.toFixed(1)}bp/次，t=${rule.t.toFixed(2)}）。`
        : `上证当前是「${sseLabel ?? '—'}」。只有在「${ruleLabel}」状态下、日内涨幅达到 ${(rule.x * 100).toFixed(0)}% 时止盈，
           才在 2024–2026 的样本里稳定为正；其余档位一律为负。`}
    </Callout>
  )
}

/* ------------------------------------------------------------- 执行 · 日内网格 */
const GRID_TEXT =
  '只做「底部形成且 20 日收益仍为负」的股票型 ETF：成交额 ≥2 亿、20 日均振幅 ≥2%；盘中跌到昨收 −2%~−3% 买半仓，自入场价 +1.5% 卖出。跌超 −3% 不做，前一日刚触发过也不加。'
const GRID_WHY =
  '状态按每只 ETF 自身收盘序列因果重放，不借用上证指数判断周期 —— 2026 上半年是科技结构牛，行业/主题与宽基不同频。'

/** 网格候选筛选：后端 build_watch 把「份额 20 日为正」当排序优先级（不改入池条件），
 *  所以默认保留全部通过四道门槛的标的，只看份额为正只是可选筛选。 */
export function selectGridWatch(watch: EtfGridDipWatch[], onlyShare: boolean): EtfGridDipWatch[] {
  return onlyShare ? watch.filter(w => (w.share_chg20 ?? -1) > 0) : watch
}

export function GridDipView({ data, loading }: { data?: EtfGridDipPayload; loading: boolean }) {
  /** 默认不按份额过滤：保留全部合格候选，可选筛选默认关。 */
  const [onlyShare, setOnlyShare] = useState(false)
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
  const rows = selectGridWatch(data.watch, onlyShare)
  const sel = rows.find(w => w.symbol === picked) ?? rows[0] ?? null
  const lots = (price: number, weight: number) =>
    Math.floor((fund * weight) / price / 100) * 100
  const pct = (v?: number | null, d = 1) => (v == null ? '—' : `${(v * 100).toFixed(d)}%`)
  const exp = (v?: number | null) => (v == null ? '—' : `${v >= 0 ? '+' : ''}${(v * 100).toFixed(2)}%`)
  const themes = Object.entries(st.by_theme ?? {}).sort((a, b) => b[1].n - a[1].n)

  const gate = data.gate
  return (
    <div className="space-y-5">
      {gate && (
        <Callout
          tone={gate.blocked ? 'danger' : 'neutral'}
          title={gate.blocked ? '宏观闸门：停止新建档位（只减不加）' : '宏观闸门：放行'}
        >
          {gate.blocked
            ? gate.reasons.join('；')
            : `底部形成占比 ${((gate.bf_share ?? 0) * 100).toFixed(0)}%，事件流 ${gate.event_verdict ?? '无'}（${gate.event_date ?? '—'}）。`}
          <span className="mt-1 block text-secondary">{gate.note}</span>
        </Callout>
      )}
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
              sub: onlyShare ? '只看份额 20 日为正（已筛掉净赎回/缺失）' : '全部合格 · 份额为正优先排序，不过滤',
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
        hint={<span className="font-mono">{rows.length} 只 · 日内池加分 {data.watch.filter(w => w.intraday?.boost).length}</span>}
        flush
        className="overflow-hidden"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-3 py-2">
          <Segmented
            items={[{ key: 'all', label: '全部' }, { key: 'pos', label: '只看份额为正' }]}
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
                    <td className="px-3 py-1.5 text-secondary">
                      {w.theme ?? '—'}
                      {w.intraday?.boost && (
                        <span
                          className="ml-1 rounded-chip bg-accent/10 px-1 py-0.5 text-[10px] text-accent"
                          title={`日内池 ${w.intraday.industry ?? ''} · ${w.intraday.verdict ?? ''}：只提前排序，不改变入池`}
                        >
                          日内
                        </span>
                      )}
                    </td>
                    <td className="px-3 py-1.5 text-right font-mono tabular-nums">{price(w.last)}</td>
                    <td className="px-3 py-1.5 text-right font-mono tabular-nums text-accent">
                      {price(w.grid.tiers[0]?.price)}→{price(w.grid.tiers[w.grid.tiers.length - 1]?.price)}
                    </td>
                    <td className="px-3 py-1.5 text-right font-mono tabular-nums text-warning">
                      {price(w.grid.stop_loss)}
                    </td>
                    <td className="px-3 py-1.5 text-right font-mono tabular-nums text-secondary">
                      {w.amp20 == null ? '—' : `${(w.amp20 * 100).toFixed(1)}%`}
                    </td>
                    <td className="px-3 py-1.5 text-right font-mono tabular-nums text-secondary">
                      {signed(w.r20)}
                    </td>
                    <td
                      className={cn(
                        'px-3 py-1.5 text-right font-mono tabular-nums',
                        (w.share_chg20 ?? 0) > 0 ? 'text-accent' : 'text-secondary',
                      )}
                    >
                      {w.share_chg20 == null
                        ? <span title="份额数据缺失">—</span>
                        : signed(w.share_chg20)}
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

/* ------------------------------------------------------------- 执行 · 规则手册 */
type Align = 'l' | 'r'

function RuleTable({ head, rows }: { head: [string, Align][]; rows: React.ReactNode[][] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-[11px]">
        <thead>
          <tr className="border-b border-border">
            {head.map(([h, al]) => (
              <th
                key={h}
                className={cn(
                  'px-3 py-2 text-[10px] font-normal uppercase tracking-wider text-secondary',
                  al === 'r' ? 'text-right' : 'text-left',
                )}
              >
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i} className="border-b border-border/50">
              {row.map((cell, j) => (
                <td
                  key={j}
                  className={cn(
                    'px-3 py-1.5 align-top',
                    head[j]?.[1] === 'r' ? 'text-right font-mono tabular-nums' : 'text-left',
                  )}
                >
                  {cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export function GridRulesView({ data, loading }: { data?: EtfGridDipPayload; loading: boolean }) {
  if (loading) {
    return <div className="flex h-40 items-center justify-center gap-2 text-[11px] text-secondary">
      <Loader2 className="h-3.5 w-3.5 animate-spin" /> 读取规则参数…
    </div>
  }
  const rule = data?.rule
  const st = data?.stats
  const stopLoss = rule?.grid?.stop_loss ?? -0.10
  const resume = rule?.grid?.resume_level ?? -0.04
  const tiers = rule?.grid?.tiers ?? [-0.02, -0.04, -0.06, -0.08]
  const weights = rule?.grid?.weights ?? [0.25, 0.25, 0.25, 0.25]
  const pct = (v?: number | null, d = 1) => (v == null ? '—' : `${(v * 100).toFixed(d)}%`)

  return (
    <div className="space-y-6">
      <Callout tone="accent" title="一分钟版">
        <ol className="mt-1 list-decimal space-y-1 pl-4">
          <li>只在「底部形成且 20 日收益仍为负」的 ETF 上做，成交额 ≥2 亿、20 日均振幅 ≥2%。</li>
          <li>跌到昨收 −2% 买第一档（25%），之后每再跌 2% 加一档，<strong>最多加到 −8%</strong>。</li>
          <li>每档各自 +1.5% 止盈，卖飞不追。</li>
          <li>跌破 −10% 清仓本轮，收盘站回 −4% 才允许重启。</li>
          <li>加仓只在 <span className="font-mono">09:30–10:15</span>；10:15 后减半；13:00 后不开新仓。</li>
          <li>全部网格合计 ≤ 净值 60%，单标的 ≤ 30%。</li>
        </ol>
      </Callout>

      <section className="space-y-3">
        <SectionHeading
          title="1 选标的：四道门槛"
          lead={<>按顺序过，任何一条不过就跳过。四道同时成立的标的在当前市场约 24 只，不是几百只。</>}
        />
        <div className="rounded-card border border-border bg-surface/70">
          <RuleTable
            head={[['门槛', 'l'], ['阈值', 'r'], ['怎么算', 'l']]}
            rows={[
              ['状态', 'bottom_forming', '五态机因果重放（Lifecycle._replay），不是价格近似'],
              ['仍在跌', '20 日收益 &lt; 0', '收盘 ÷ 20 日前收盘 − 1'],
              ['流动性', '成交额 ≥ 2 亿', '官方 enriched 当日分区；60 万单占日成交 &lt;0.3%'],
              ['振幅', '20 日均 ≥ 2%', '(high − low) ÷ 前收 的 20 日均；没有 2% 撑不起 1.5%'],
            ]}
          />
        </div>
        <Callout tone="warn" title="簇去重（软约束，强烈建议）">
          60 日收益相关性 ρ ≥ 0.85 的算同一簇，同簇只留一只。实测 24 只名单在 ρ≥0.85 下只有
          <span className="font-mono"> 7 个独立赌注</span>，前两簇占了 19 只——按名字挑前五，等于同一个赌注下五次。
        </Callout>
      </section>

      <section className="space-y-3">
        <SectionHeading
          title="2 建仓：四档等额"
          lead={<>以网格总资金 F 计，每档 25%。等额的资金消耗是线性的；马丁加倍第 10 层是首仓的 512 倍。</>}
        />
        <div className="rounded-card border border-border bg-surface/70">
          <RuleTable
            head={[['档', 'l'], ['相对昨收', 'r'], ['占比', 'r'], ['动作', 'l']]}
            rows={tiers.map((lv, i) => [
              `T${i + 1}`,
              pct(lv, 0),
              pct(weights[i], 0),
              i === 0 ? '首笔' : i === tiers.length - 1 ? '末档（买完即满额）' : `加 ${i}`,
            ])}
          />
        </div>
        <p className="text-[11px] leading-relaxed text-secondary">
          达到某档价格即挂单，不预测会不会到。单档金额 = 0.25F，股数 = ⌊金额 ÷ 触发价 ÷ 100⌋ × 100。
          <strong className="text-foreground"> F ≤ 净值 × 30%</strong>，全部网格合计 ≤ 净值 × 60%。
        </p>
      </section>

      <section className="space-y-3">
        <SectionHeading
          title="3 时段门"
          lead={<>跌 2% 后要涨回 1.5%，需要剩余交易时间。下午才跌的，没有时间修复。</>}
        />
        <div className="rounded-card border border-border bg-surface/70">
          <RuleTable
            head={[['时段', 'l'], ['规则', 'l'], ['实测单次期望', 'r'], ['命中', 'r']]}
            rows={[
              ['09:30–10:15', '正常加仓', <span className="text-accent">+1.18%</span>, '84.0%'],
              ['10:15–11:30', '可加，仓位减半', '+0.47%', '46.5%'],
              ['13:00–14:30', '不开新档，只做止盈', <span className="text-warning">−0.15%</span>, '16.4%'],
              ['14:30–15:00', '只减不加', '−0.11%', '1.5%'],
              ['09:25 / 15:00', '集合竞价：只卖不买', '—', '—'],
            ]}
          />
        </div>
        <p className="text-[11px] leading-relaxed text-secondary">
          实测来自 5min 回放：bottom_forming 内「−2% 首触」按触发时刻分层，样本 480 / 230 / 385 / 110 / 65。
          竞价成交价不可控、滑点最大，所以买单不走 09:25 和 15:00。
        </p>
      </section>

      <section className="space-y-3">
        <SectionHeading title="4 止盈、止损与恢复" lead={<>每档各自止盈；跌破清仓；站回才重启。</>} />
        <div className="rounded-card border border-border bg-surface/70">
          <RuleTable
            head={[['项', 'l'], ['阈值', 'r'], ['执行', 'l']]}
            rows={[
              ['单档止盈', '+1.5%', '从该档入场价算，卖飞不追；不设移动止盈'],
              ['硬止损', pct(stopLoss, 0), '收盘跌破即清掉本轮全部四档，不再补'],
              ['恢复线', pct(resume, 0), '收盘站回这一档，才允许重启新一轮'],
              ['加仓次数', '最多 3 次', 'T4 买完，无论再跌多少都不加'],
            ]}
          />
        </div>
        <p className="text-[11px] leading-relaxed text-secondary">
          止损按<strong className="text-foreground">收盘价</strong>判定，不按盘中——盘中击穿再收回是常态，按盘中会被反复止损。
          跳空低开直接按开盘价处理，不摊平、不等回抽。
        </p>
      </section>

      <section className="space-y-3">
        <SectionHeading
          title="5 仓位上限与最坏情况"
          lead={<>上限必须事前能算出来，不是事后才知道。</>}
        />
        <div className="rounded-card border border-border bg-surface/70">
          <RuleTable
            head={[['层', 'l'], ['上限', 'r'], ['含义', 'l']]}
            rows={[
              ['单标的网格资金', '净值 30%', '一个标的最坏亏到底 = 净值 −3%'],
              ['全部网格合计', '净值 60%', '留 40% 现金应对极端'],
              ['单日总成交额', '净值 1.5 倍', '防止手痒型高频'],
              ['同簇总暴露', '净值 40%', '同簇只能一个方向在跑'],
            ]}
          />
        </div>
        <Callout tone="warn" title="单标的最坏损失：净值 −1.6%">
          四档建满后跌到 {pct(stopLoss, 0)} 止损：平均成本 ≈ 昨收 × 0.95，止损价 0.90 → 亏损约 5.3% × 该标的网格资金。
          若网格资金 = 净值 30%，单标的最坏 = 净值 −1.6%。
        </Callout>
      </section>

      <section className="space-y-3">
        <SectionHeading title="6 每日清单" lead={<>三段：开盘前、盘中、收盘后。</>} />
        <div className="grid gap-3 sm:grid-cols-3">
          {[
            {
              t: '开盘前 09:15',
              items: [
                '确认 as_of 是最近交易日',
                '看全部合格名单（份额为正优先排序），记下四档与止损',
                '按权益算 F，单标的 ≤30%、合计 ≤60%',
                '挂 T1–T4 四笔限价买单（整手）',
              ],
            },
            {
              t: '盘中',
              items: [
                '09:30–10:15 让挂单成交，不追价',
                '10:15–11:30 只补一档，不加第二档',
                '13:00 后不开新档，只挂止盈',
                '收盘前 5 分钟核对止损价',
              ],
            },
            {
              t: '收盘后',
              items: [
                '记录档位、价格、数量、触发时刻',
                '触发止损则标记本轮结束，等恢复线',
                '每周五复盘：触发几次、命中几次',
                '资金占用率是否超 60%',
              ],
            },
          ].map(g => (
            <div key={g.t} className="rounded-card border border-border bg-surface/70 p-3">
              <div className="text-[10px] uppercase tracking-wider text-secondary">{g.t}</div>
              <ul className="mt-2 space-y-1 text-[11px] leading-relaxed">
                {g.items.map(x => <li key={x} className="flex gap-1.5"><span className="text-secondary">·</span><span>{x}</span></li>)}
              </ul>
            </div>
          ))}
        </div>
      </section>

      <section className="space-y-3">
        <SectionHeading
          title="7 失效判据"
          lead={<>这套规则不是永久有效的。出现任一情况，停止使用并重新评估。</>}
        />
        <div className="rounded-card border border-border bg-surface/70">
          <RuleTable
            head={[['信号', 'l'], ['阈值', 'r'], ['含义', 'l']]}
            rows={[
              ['滚动命中率', '&lt; 40%', '最近 30 次触发；均值回复消失'],
              ['连续止损', '30 日内 2 次', '同一标的触及硬止损'],
              ['份额转负', '连续为负', '有人在跑，不是出清'],
              ['月度亏损', '&gt; 净值 2%', '超过单标的最坏预算，说明多标的同向'],
              ['样本外', '连续 3 月 &lt;45%', '5min 校准窗口（109 天）已过期'],
            ]}
          />
        </div>
      </section>

      <section className="space-y-3">
        <SectionHeading title="8 依据与局限" lead={<>这些数字是页面上方读数的来源，不是承诺。</>} />
        <div className="rounded-card border border-border bg-surface/70 p-4">
          <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
            {[
              ['触发次数', st?.n ?? '—'],
              ['命中率', pct(st?.hit)],
              ['扣 9bp 单次', pct(st?.e_net, 2)],
              ['MAE p10', pct(st?.mae_p10)],
            ].map(([k, v]) => (
              <div key={String(k)}>
                <div className="text-[10px] uppercase tracking-wider text-secondary">{k}</div>
                <div className="mt-0.5 font-mono text-[13px] tabular-nums">{v}</div>
              </div>
            ))}
          </div>
          <ul className="mt-4 space-y-1.5 text-[11px] leading-relaxed text-secondary">
            <li>· 样本 {st?.window ? `${st.window[0]}~${st.window[1]}` : '—'}，仅 109 个交易日、单一 regime（下跌+反弹），绝对概率不可外推。</li>
            <li>· n={st?.n ?? '—'}，95% 区间约 [49%, 66%]；主题细分样本 40–56，只能当参考。</li>
            <li>· 成本按 9bp（佣金万 0.5 双边 + 价差约 4bp/边）；跨境/小票要上调。</li>
            <li>· 「安全」与「底部」成立（急跌 2.0%、不破前低 97.4%），但「区间震荡」不成立（20 日不出 ±5% 只有 21.3%），
              所以本页不用「震荡」做判据，用振幅 + 时段。</li>
            <li>· 网格是卖波动率：震荡里胜率高、单笔小，趋势里一路加仓到满额。<strong className="text-foreground">它只能减速，不能救命。</strong></li>
          </ul>
        </div>
      </section>
    </div>
  )
}
