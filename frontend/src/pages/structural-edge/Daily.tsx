/**
 * 机会雷达 —— 每天找机会的那一页（/handbook）。
 *
 * 2026-11-24 手册拆分后的另一半：原来六章里的「执行」章升级成这一页。
 * 它与图书馆（/library）的分工用一句话说清：
 *   雷达回答「今天做什么」，图书馆回答「凭什么这么做」。
 *
 * 2026-12 视觉重做（v3）：
 *   上一版是「发丝线文档」，首屏还是靠读文字找答案；这一版改成「卡片看板」——
 *   每个可独立回答一个问题的对象都是一张卡（Panel），首屏是「今天有没有可下注的」
 *   （hero 判定卡），账本统计 / 权益曲线 / 仓位计算器补齐「历史收益 + 成功/失败回撤 +
 *   下单金额」三块此前只能去图书馆里读文字才能得到的东西。时间选择让这一页能回看
 *   任意一天已冻结的扫描快照。
 *
 * 判据仍只有一份（analysis/etf_watch.py）；页面不内联阈值、不复算指标 ——
 *   数字来自 /api/etf-watch、/api/etf-watch/account、/api/etf-watch/cash-leg、
 *   /api/etf-watch/daily/{date}、/api/etf-watch/replay、/api/position-art。
 */
import { useMemo, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowUpRight, CalendarDays, Check, Crosshair, LineChart, Plus, Scale, Wallet,
  type LucideIcon,
} from 'lucide-react'
import type { EtfWatchIndustry, EtfWatchPayload, EtfWatchReplay } from '@/lib/api'
import { api } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { cn } from '@/lib/cn'
import { StockPreviewDialog } from '@/components/StockPreviewDialog'
import { Badge, Callout, Panel, Stat, StatStrip } from '@/components/ui'
import { AccountCard, CashLegCard, Ledger, NextSteps, RegisterCard, SymbolButton } from './Execution'
import { ScanTable } from './ScanTable'
import { coverageGap, lagSessions } from './live'
import { Note, Empty, Fold } from './ui'
import { PageFrame } from '@/components/ui'
import { useWatchData } from './useWatch'

/** 雷达页的卡片材质：浅底一层极淡投影，深底换 4% 白描边（阴影在黑底上不可见）。 */
const CARD =
  'rounded-card border border-border bg-surface transition-all duration-200 hover:-translate-y-px hover:border-accent/40 hover:bg-surface'

const WEEKDAY = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'] as const

/** "2026-11-24" → "11 月 24 日 · 周一"。解析失败原样返回（接口日期格式是稳定的）。 */
function dateLabel(iso: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso)
  if (!m) return iso
  const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]))
  if (Number.isNaN(d.getTime())) return iso
  return `${Number(m[2])} 月 ${Number(m[3])} 日 · ${WEEKDAY[d.getDay()]}`
}

const MARKET_STATE: Record<string, string> = { down: '下行', up: '上行', flat: '横盘' }

const fmtMoney = (v: number) => Math.round(v).toLocaleString('zh-CN')
const pct = (v: number) => `${(v * 100).toFixed(1)}%`
const fmtBp = (v: number) => `${v > 0 ? '+' : '−'}${Math.abs(Math.round(v * 1e4))}`

/**
 * 内联 tip：把「这条规则是什么」收进悬停提示，正文只留一个可点问号。
 * 用 CSS-only（group-hover + focus-within），不引浮层组件 —— 密集正文里浮层会挡字。
 */
function Tip({ label, children }: { label: string; children: ReactNode }) {
  return (
    <span
      tabIndex={0}
      className="group/tip relative inline-flex cursor-help items-center gap-0.5 border-b border-dotted border-border text-[11px] text-secondary transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
    >
      {label}
      <span
        role="tooltip"
        className="pointer-events-none absolute left-0 top-full z-30 mt-1.5 hidden w-64 rounded-card border border-border bg-surface p-2.5 text-[11px] font-normal leading-[1.6] text-secondary shadow-lg group-hover/tip:block group-focus-within/tip:block"
      >
        {children}
      </span>
    </span>
  )
}

export function Daily() {
  const { payload, err, account, accountErr, cashLeg, cashErr, art } = useWatchData({ cashLeg: true })
  const artErr = art.error ? (art.error as Error).message : ''
  const qc = useQueryClient()

  // ---- 时间选择：最新 = null，其余取 daily/{date} 的冻结快照 ------------------
  const [selectedDay, setSelectedDay] = useState<string | null>(null)
  const daysQ = useQuery({
    queryKey: ['etf-watch', 'days'],
    queryFn: () => (api.etfWatchDays ? api.etfWatchDays() : Promise.resolve({ days: [] as string[] })),
    staleTime: 5 * 60 * 1000,
    retry: false,
  })
  const dayQ = useQuery({
    queryKey: ['etf-watch', 'day', selectedDay],
    queryFn: () => (selectedDay && api.etfWatchDay ? api.etfWatchDay(selectedDay) : Promise.resolve(null)),
    enabled: !!selectedDay,
    staleTime: Infinity,
    retry: false,
  })
  // 历史回放：只取 outcomes，用于「账本统计」的样本回撤（成功/失败）读数。
  const replayQ = useQuery({
    queryKey: ['etf-watch', 'replay', 'outcomes'],
    queryFn: () => (api.etfWatchReplay ? api.etfWatchReplay() : Promise.resolve(null)),
    staleTime: 5 * 60 * 1000,
    retry: false,
  })

  const effective = selectedDay ? (dayQ.data ?? null) : payload
  const viewingHistory = selectedDay != null

  // 预览与加自选：候选卡的两条「不用离开本页就能做」的动线。
  const [preview, setPreview] = useState<{ symbol: string; name: string | null; industry?: EtfWatchIndustry } | null>(null)
  const openSymbol = (symbol: string, name: string | null) => setPreview({ symbol, name })
  const [added, setAdded] = useState<Record<string, boolean>>({})
  const groupsQ = useQuery({ queryKey: QK.watchlistGroups, queryFn: api.watchlistGroups, staleTime: 60_000 })
  const poolGroupId = useMemo(
    () => groupsQ.data?.groups.find(g => g.name === '观察池')?.id ?? null,
    [groupsQ.data],
  )
  const addWatch = useMutation({
    mutationFn: async ({ symbol }: { symbol: string }) => {
      let groupId = poolGroupId
      if (!groupId) {
        const r = await api.watchlistGroupCreate('观察池', 'sky')
        groupId = r.group.id
        qc.invalidateQueries({ queryKey: QK.watchlistGroups })
      }
      return api.watchlistAdd(symbol, '', groupId)
    },
    onSuccess: (_d, v) => {
      qc.invalidateQueries({ queryKey: QK.watchlist })
      setAdded(m => ({ ...m, [v.symbol]: true }))
      window.setTimeout(() => setAdded(m => ({ ...m, [v.symbol]: false })), 2500)
    },
  })

  const lag = lagSessions(effective)
  const gap = coverageGap(effective)
  const candidates = effective
    ? [...effective.industries].filter(i => i.status === 'CANDIDATE').sort((a, b) => a.dd - b.dd)
    : []
  const asof = effective?.meta.asof
  const symbolNames = useMemo(() => {
    const m = new Map<string, string>()
    for (const c of effective?.industries ?? []) {
      if (c.best_symbol && c.best_name) m.set(c.best_symbol, c.best_name)
    }
    return m
  }, [effective])
  // 段首口径只有一份：账户脚本的「候选段首」，与「明日待办」的 BUY 指令同集合。
  const segFirstSet = useMemo(() => new Set(account?.seg_first ?? []), [account])
  const segKnown = Array.isArray(account?.seg_first)
  const segFirst = segKnown ? candidates.filter(c => segFirstSet.has(c.industry)) : []
  const ongoing = segKnown ? candidates.filter(c => !segFirstSet.has(c.industry)) : candidates
  // 弹窗顶栏的判定四条（CANDIDATE 才会出现在这里，所以四条都是过）
  const previewContext = preview?.industry && effective
    ? {
        label: '雷达判定 · 四条全过',
        chips: [
          `位置 ${(preview.industry.dd * 100).toFixed(1)}%`,
          `形态 分位 ${preview.industry.vol_pct != null ? `${Math.round(preview.industry.vol_pct * 100)}%` : '—'}`,
          `市况 ${MARKET_STATE[effective.market.state] ?? effective.market.state}`,
          `容量 ${(preview.industry.amt20 / 1e8).toFixed(1)}亿`,
        ],
      }
    : null

  const days = daysQ.data?.days ?? []
  const title = viewingHistory
    ? asof ? dateLabel(asof) : '读取中…'
    : asof ? dateLabel(asof) : err ? '等待盘后扫描' : '读取中…'

  return (
    <PageFrame
      width="wide"
      title={title}
      eyebrow={viewingHistory ? '机会雷达 · 历史快照 · 冻结不可改' : '机会雷达 · 事件低吸 · 收盘后判定'}
      subtitle={effective
        ? (
          <>
            市场状态 · {MARKET_STATE[effective.market.state] ?? effective.market.state}
            <span aria-hidden className="mx-1.5 text-border">·</span>
            沪深300 {effective.market.hs300_close}
            <span aria-hidden className="mx-1.5 text-border">·</span>
            V1 结算 {effective.ledger.v1.progress ?? '—'}
          </>
        )
        : undefined}
      actions={(
        <>
          {days.length > 0 && (
            <label className="inline-flex h-7 items-center gap-1.5 rounded-btn border border-border bg-surface px-2 text-[11px] text-secondary transition-colors focus-within:border-accent/40">
              <CalendarDays className="h-3 w-3 text-muted" />
              <select
                value={selectedDay ?? ''}
                onChange={e => setSelectedDay(e.target.value || null)}
                aria-label="查看某一天的冻结快照"
                className="max-w-[128px] bg-transparent font-mono text-[11px] tabular-nums text-foreground outline-none"
              >
                <option value="">最新</option>
                {days.map(d => <option key={d} value={d}>{d}</option>)}
              </select>
            </label>
          )}
          <Link
            to="/library"
            className="group inline-flex h-7 items-center gap-1.5 rounded-btn border border-border bg-surface px-2.5 text-[11px] text-secondary transition-colors hover:border-foreground/20 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
          >
            策略图书馆
            <ArrowUpRight className="h-3 w-3 transition-transform group-hover:-translate-y-0.5 group-hover:translate-x-0.5" />
          </Link>
          <Badge tone={effective ? 'accent' : 'neutral'} variant="dot" mono>
            {viewingHistory ? `快照 ${effective?.meta.asof}` : effective ? `扫描完成 ${effective.meta.asof}` : err ? '扫描未就绪' : '正在读取…'}
          </Badge>
        </>
      )}
    >
      {(lag > 0 || gap) && (
        <Note tone="warn" label="数据滞后" className="mb-5">
          {lag > 0 && <p>行情落后 {lag} 个交易日：先补数据再重跑扫描，下面的判定不能直接用于下单。</p>}
          {gap && (
            <p className={lag > 0 ? 'mt-1' : undefined}>
              {gap.text}：今天的盘后链路没跑。补跑{' '}
              <code className="rounded bg-base px-1 py-0.5 font-mono text-[10px]">analysis/etf_watch.py</code>、
              <code className="rounded bg-base px-1 py-0.5 font-mono text-[10px]">etf_watch_account.py</code>。
            </p>
          )}
        </Note>
      )}

      {viewingHistory && (
        <Callout tone="neutral" className="mb-5">
          正在查看 {selectedDay} 的冻结快照。账户权益、反例登记与仓位计算器只在「最新」快照下可用；
          本页的历史收益结论请以「账本统计 · 历史回放样本」与图书馆证据章为准。
        </Callout>
      )}

      {/* ------------------------------------------------ 01 今天（hero 判定卡） */}
      <section id="today" className="mt-6 scroll-mt-24">
        {effective
          ? <Today payload={effective} segFirst={segKnown ? segFirst.length : null} onOpenSymbol={openSymbol} />
          : <Offline err={err} />}
      </section>

      {/* ------------------------------------------------ 02 账本统计 + 权益曲线 */}
      <div className="mt-6 grid gap-4 lg:grid-cols-2">
        <LedgerStats payload={effective} replay={replayQ.data ?? null} />
        <EquityCard account={account} err={accountErr} viewingHistory={viewingHistory} />
      </div>

      {/* ------------------------------------------------ 03 候选卡 */}
      {effective && candidates.length > 0 && (
        <section className="mt-7">
          <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
            <h2 className="flex items-center gap-2.5 text-[14px] font-semibold tracking-[-0.01em] text-foreground">
              <span aria-hidden className="h-3 w-[2px] rounded-full bg-gradient-to-b from-accent to-accent/20" />
              候选观察
              <span className="rounded-full bg-accent/[0.08] px-2 py-0.5 font-mono text-[11px] font-medium tabular-nums text-accent">
                {candidates.length}
              </span>
            </h2>
            <span className="text-[11px] text-muted">
              候选 ≠ 买入 · 只有段首会生成指令 · 点卡片看 K 线
            </span>
          </div>
          {segFirst.length > 0 && (
            <div className="mt-5 text-[11px] font-medium tracking-[0.1em] text-accent">段首 · 今日首次满足四条，账户按此买入</div>
          )}
          {segFirst.length > 0 && (
            <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4">
              {segFirst.map(c => (
                <CandidateCard key={c.industry} c={c} onOpen={setPreview} onAdd={() => c.best_symbol && addWatch.mutate({ symbol: c.best_symbol })} added={c.best_symbol ? !!added[c.best_symbol] : false} />
              ))}
            </div>
          )}
          {segKnown && ongoing.length > 0 && (
            <div className={cn('text-[11px] font-medium tracking-[0.1em] text-muted', segFirst.length > 0 ? 'mt-7' : 'mt-5')}>
              延续 · 已在候选段内，账户不重复买入
            </div>
          )}
          {ongoing.length > 0 && (
            <div className={cn('grid gap-3 sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4', segKnown ? 'mt-3' : 'mt-5')}>
              {ongoing.map(c => (
                <CandidateCard key={c.industry} c={c} onOpen={setPreview} onAdd={() => c.best_symbol && addWatch.mutate({ symbol: c.best_symbol })} added={c.best_symbol ? !!added[c.best_symbol] : false} />
              ))}
            </div>
          )}
        </section>
      )}

      {/* ------------------------------------------------ 04 明日待办 */}
      <DailySection id="account" icon={Wallet} title="明日待办" note="仅列下一交易日的动作">
        <AccountCard account={account} err={accountErr} symbolNames={symbolNames} onOpenSymbol={openSymbol} />
      </DailySection>

      {/* ------------------------------------------------ 05 反例登记 */}
      <DailySection id="register" icon={Scale} title="反例登记" note="那条被证伪的规则今天在说什么">
        <RegisterCard art={art.data ?? null} err={artErr} />
      </DailySection>

      {/* ------------------------------------------------ 06 仓位计算器 */}
      <SizingCalc />

      {/* ------------------------------------------------ 07 参考区（默认收起） */}
      <div className="mt-9 border-t border-border pt-1">
        <Fold id="scan" title="判定明细：四条判据逐行业" hint="按判定优先级排，同档按回撤深度">
          {effective
            ? <ScanTable payload={effective} swipeHint />
            : <Empty text="扫描结果未就绪，判定表暂不可用。先看上方命令。" />}
        </Fold>
        <Fold id="ledger" title="事件账本" hint="触发日、当时 ETF 与 20 日持有/结算进度">
          {effective ? <Ledger payload={effective} onOpenSymbol={openSymbol} /> : <Empty text="还没有账本记录。第一条信号会在触发日写入。" />}
        </Fold>
        <Fold id="cash" title="现金腿：短融打底 + 国债锚（影子方案）" hint="腿 1 空仓时钱放在哪 · 不构成 02 的下单依据">
          <Note tone="warn" label="政策关系">
            02 的账户曲线在跑 JB0（债券 = 权益 − 腿 1）；本节是影子方案 R1/R2/R3，尚未进入账户曲线。
            同一天两者给出不同金额时，以 02 为准。
          </Note>
          <div className="mt-5"><CashLegCard leg={cashLeg} err={cashErr} onOpenSymbol={openSymbol} /></div>
        </Fold>
        <Fold id="next" title="如果今天触发：按这四步做完" hint="执行顺序，不产生新判定">
          <NextSteps />
        </Fold>
      </div>

      {/* ------------------------------------------------ 页脚 */}
      <footer className="mt-9 flex flex-wrap items-start justify-between gap-x-8 gap-y-2 border-t border-border pt-3 text-[10px] leading-[1.7] text-muted">
        <span className="max-w-[52em]">
          判定口径只有一份：<code className="font-mono text-secondary">analysis/etf_watch.py</code>。
          为什么是这些条件，读{' '}
          <Link to="/library#rules" className="text-secondary underline-offset-2 hover:text-foreground hover:underline">规则</Link>
          ；反例的完整验收在{' '}
          <Link to="/library#sizing-audit" className="text-secondary underline-offset-2 hover:text-foreground hover:underline">证据 · 仓位择时的验收</Link>
          ；回放某一天在{' '}
          <Link to="/library#replay-day" className="text-secondary underline-offset-2 hover:text-foreground hover:underline">图书馆 · 工具</Link>
          。本页不构成投资建议。
        </span>
        <span className="shrink-0 font-mono tracking-[0.08em]">radar · daily</span>
      </footer>

      <StockPreviewDialog
        symbol={preview?.symbol ?? null}
        name={preview?.name ?? undefined}
        contextBar={previewContext}
        onClose={() => setPreview(null)}
      />
    </PageFrame>
  )
}

/** 带图标的页内节标题（卡片化后的统一小节外壳）。 */
function DailySection({ id, icon: Icon, title, note, children }: { id: string; icon: LucideIcon; title: string; note?: string; children: ReactNode }) {
  return (
    <section id={id} className="mt-9 scroll-mt-24">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h2 className="flex items-center gap-2 text-[14px] font-semibold tracking-[-0.01em] text-foreground">
          <Icon className="h-3.5 w-3.5 text-accent" strokeWidth={2} />
          {title}
        </h2>
        {note && <span className="text-[11px] text-muted">{note}</span>}
      </div>
      <div className="mt-5">{children}</div>
    </section>
  )
}

/** 01 今天：先回答「下一交易日做什么」，候选与入账只作次级证据，不抢注意力。 */
function Today({ payload, segFirst, onOpenSymbol }: {
  payload: EtfWatchPayload
  segFirst: number | null
  onOpenSymbol: (symbol: string, name: string | null) => void
}) {
  const { candidate } = payload.counts
  const todayEvents = [...payload.ledger.events].filter(e => e.date === payload.meta.asof)
  const headline = segFirst == null
    ? '等待账户确认'
    : segFirst > 0
      ? `明日买入 ${segFirst} 个行业`
      : '明日无新买入'
  const sub = segFirst == null
    ? '账户快照未就绪，段首暂分不清；明日买不买以下方「明日待办」为准。'
    : segFirst > 0
      ? '段首首次满足四条，按限价买入，详见「明日待办」。'
      : candidate > 0
        ? `${candidate} 个候选都是延续段：只观察、不重复买入。${todayEvents.length ? `今日新入账 ${todayEvents.length} 条只记账本位置，不是买点，仍不买入。` : '等下一个段首。'}`
        : '当前无四条全过行业，保持空仓等待。'

  const buy = segFirst != null && segFirst > 0
  return (
    <Panel
      icon={Crosshair}
      title="下一交易日"
      hint={payload.meta.asof}
      tone={buy ? 'accent' : undefined}
    >
      <div className="text-[22px] font-semibold leading-[1.15] tracking-[-0.02em] text-foreground">{headline}</div>
      <p className="mt-2 max-w-[46em] text-[13px] leading-[1.7] text-secondary">{sub}</p>
      <div className="mt-5 grid gap-x-5 gap-y-4 sm:grid-cols-3">
        <Stat
          label="当前候选"
          value={`${candidate} 个`}
          sub={candidate > 0 ? '四条全过，非买入清单' : '今日无四条全过'}
          tone={candidate > 0 ? 'accent' : 'neutral'}
        />
        <Stat
          label="今日新入账"
          value={`${todayEvents.length} 个`}
          sub={
            todayEvents.length
              ? (
                  <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    {todayEvents.map(e => (
                      <span key={e.id} className="inline-flex items-center gap-1.5">
                        <span>{e.industry}</span>
                        {e.best_symbol
                          ? <SymbolButton symbol={e.best_symbol} name={e.best_name} onClick={() => onOpenSymbol(e.best_symbol!, e.best_name)} />
                          : <span className="text-muted">—</span>}
                      </span>
                    ))}
                    <span className="text-muted">（账本位置，非买点）</span>
                  </span>
                )
              : '账本无新增事件'
          }
        />
        <Stat
          label="市场状态"
          value={MARKET_STATE[payload.market.state] ?? payload.market.state}
          sub={`沪深300 ${payload.market.hs300_close}`}
        />
      </div>
      <div className="mt-4 flex items-center gap-3 border-t border-border/60 pt-3 text-[11px] text-muted">
        <Tip label="候选 / 段首 / 延续 怎么分？">
          候选 = 四条全过（只观察）；段首 = 今日首次满足四条（账户据此买入）；
          延续 = 此前已在候选段内（只观察、不重复买）。账本事件是位置证据，不是买点。
        </Tip>
      </div>
    </Panel>
  )
}

/** 账本统计：实盘结算进度 + 历史回放样本（成功/失败回撤）。 */
function LedgerStats({ payload, replay }: { payload: EtfWatchPayload | null; replay: EtfWatchReplay | null }) {
  const settles = payload?.ledger.settles ?? []
  const pending = payload?.ledger.pending ?? []
  const v1 = payload?.ledger.v1

  const n = settles.length
  const wins = settles.filter(s => s.rel20 > 0).length
  const live = n > 0
    ? {
        winRate: `${Math.round((wins / n) * 100)}%`,
        meanRel: `${fmtBp(settles.reduce((a, s) => a + s.rel20, 0) / n)}bp`,
        worstMae: `${Math.round(Math.min(...settles.map(s => s.mae)) * 100)}%`,
      }
    : null

  // 历史回放：outcomes 里已结算（ret20 非空）的那批，是「成功/失败回撤」的唯一来源。
  const settledOutcomes = (replay?.outcomes ?? []).filter(o => o.ret20 != null)
  const hn = settledOutcomes.length
  const hist = hn > 0
    ? {
        n: hn,
        winRate: `${Math.round((settledOutcomes.filter(o => (o.ret20 ?? 0) > 0).length / hn) * 100)}%`,
        meanRetRaw: settledOutcomes.reduce((a, o) => a + (o.ret20 ?? 0), 0) / hn,
        meanRet: `${(settledOutcomes.reduce((a, o) => a + (o.ret20 ?? 0), 0) / hn * 100).toFixed(1)}%`,
        worstMae: `${Math.round(Math.min(...settledOutcomes.map(o => o.mae ?? 0)) * 100)}%`,
        meanMfe: `${(settledOutcomes.reduce((a, o) => a + (o.mfe ?? 0), 0) / hn * 100).toFixed(1)}%`,
      }
    : null

  return (
    <Panel icon={LineChart} title="账本统计" hint={payload ? `截至 ${payload.meta.asof}` : undefined}>
      <StatStrip
        cols={3}
        items={[
          { label: '实盘已结算', value: `${n} 笔`, tone: 'accent' },
          { label: '待结算', value: `${pending.length} 笔` },
          {
            label: 'V1 预注册',
            value: v1?.progress ?? '—',
            sub: `按自然月聚簇 · 攒满 ${v1?.required ?? 3} 簇才判定`,
          },
        ]}
      />
      {live
        ? (
            <div className="mt-4 grid gap-x-5 gap-y-3 border-t border-border/60 pt-4 sm:grid-cols-3">
              <Stat label="实盘胜率" value={live.winRate} tone="accent" />
              <Stat label="平均 20 日超额" value={live.meanRel} />
              <Stat label="最差回撤（MAE）" value={live.worstMae} tone="bear" />
            </div>
          )
        : (
            <Callout tone="neutral" className="mt-4">
              实盘账本还没有结算样本（{n} 笔已结算 · {pending.length} 笔在途）。
              成功/失败的回撤结论看下方「历史回放样本」，完整口径在{' '}
              <Link to="/library#exits" className="text-accent underline-offset-2 hover:underline">图书馆 · 证据 · 持有与退出</Link>。
            </Callout>
          )}
      {hist && (
        <div className="mt-4 border-t border-border/60 pt-4">
          <div className="flex items-baseline justify-between">
            <span className="text-[11px] font-medium text-foreground">历史回放样本</span>
            <span className="text-[10px] text-muted">事后评价 · 不参与判定 · {hist.n} 笔已结算</span>
          </div>
          <StatStrip
            cols={4}
            className="mt-3"
            items={[
              { label: '胜率', value: hist.winRate, tone: 'accent' },
              { label: '平均 20 日', value: hist.meanRet, tone: hist.meanRetRaw >= 0 ? 'bull' : 'bear' },
              { label: '最差回撤', value: hist.worstMae, tone: 'bear' },
              { label: '平均浮盈', value: hist.meanMfe, tone: 'bull' },
            ]}
          />
        </div>
      )}
    </Panel>
  )
}

/** 权益曲线：账户快照的 equity_tail 折线 + 起止收益。 */
function EquityCard({ account, err, viewingHistory }: { account: ReturnType<typeof useWatchData>['account']; err: string; viewingHistory: boolean }) {
  const tail = account?.equity_tail ?? []
  const init = account?.meta.init
  const equity = account?.state.equity

  return (
    <Panel icon={Wallet} title="账户权益" hint={account?.asof}>
      {viewingHistory
        ? <Empty text="历史快照不冻结账户权益；回到「最新」查看。" />
        : !account
          ? <Empty text={`先跑 python analysis/etf_watch_account.py 生成账户快照${err ? `（${err}）` : ''}。`} />
          : (
              <div>
                <div className="flex items-baseline justify-between gap-4">
                  <Stat label="当前权益" value={fmtMoney(equity ?? 0)} tone="neutral" size="lg" />
                  {init != null && equity != null && (
                    <span className={cn('font-mono text-[13px] font-semibold tabular-nums', equity >= init ? 'text-bull' : 'text-bear')}>
                      {equity >= init ? '+' : '−'}{Math.abs(((equity - init) / init) * 100).toFixed(2)}%
                    </span>
                  )}
                </div>
                {tail.length >= 2 && <EquitySpark points={tail} />}
                <p className="mt-3 text-[10px] leading-[1.6] text-muted">
                  纸面账户 · 初始 {init != null ? fmtMoney(init) : '—'} · 权益序列仅记录最近 {tail.length} 个交易日。
                </p>
              </div>
            )}
    </Panel>
  )
}

/** 权益折线：纯 SVG 迷你图，跟随涨跌色（bull/bear），不引 echarts 重库。 */
function EquitySpark({ points }: { points: Array<[string, number]> }) {
  const w = 320
  const h = 64
  const pad = 4
  const vals = points.map(p => p[1])
  const min = Math.min(...vals)
  const max = Math.max(...vals)
  const range = max - min || 1
  const step = (w - pad * 2) / (points.length - 1)
  const xy = points.map((p, i) => [
    pad + i * step,
    h - pad - ((p[1] - min) / range) * (h - pad * 2),
  ] as const)
  const line = xy.map(c => `${c[0].toFixed(1)},${c[1].toFixed(1)}`).join(' ')
  const up = vals[vals.length - 1] >= vals[0]
  return (
    <svg viewBox={`0 0 ${w} ${h}`} className={cn('mt-4 w-full', up ? 'text-bull' : 'text-bear')} role="img" aria-label="账户权益走势">
      <polygon points={`${pad},${h - pad} ${line} ${w - pad},${h - pad}`} fill="currentColor" opacity="0.12" />
      <polyline points={line} fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" strokeLinecap="round" />
      {xy.map((c, i) => (
        <circle key={i} cx={c[0]} cy={c[1]} r="2" fill="currentColor" />
      ))}
    </svg>
  )
}

/** 仓位计算器：权益 ÷ 6 的下单金额，交互式。 */
function SizingCalc() {
  const [equity, setEquity] = useState(600000)
  const per = Math.round(equity / 6)
  return (
    <section id="sizing" className="mt-9 scroll-mt-24">
      <Panel icon={Scale} title="仓位计算器" hint="六格 · 每笔 = 当时权益 ÷ 6">
        <div className="flex flex-wrap items-end gap-x-5 gap-y-3">
          <label className="block min-w-0">
            <span className="text-[10px] font-medium leading-4 tracking-[0.08em] text-muted">当时权益（元）</span>
            <input
              type="number"
              value={equity}
              min={0}
              step={10000}
              onChange={e => setEquity(Math.max(0, Number(e.target.value) || 0))}
              className="mt-1 h-7 w-44 rounded-btn border border-border bg-base/50 px-2 font-mono text-[13px] tabular-nums text-foreground outline-none transition-colors focus:border-accent/40 focus:bg-surface"
            />
          </label>
          <div className="min-w-0">
            <div className="text-[10px] font-medium leading-4 tracking-[0.08em] text-muted">每格金额</div>
            <div className="font-mono text-[22px] font-semibold leading-none tabular-nums text-accent">{fmtMoney(per)}</div>
          </div>
        </div>
        <Callout tone="neutral" className="mt-4">
          只买新「段首」信号，其余现金每日对齐 511010 国债ETF；六只两两相关中位 0.51、第一主成分 58%，
          同时满六格时组合 beta ≈ 1.51，所以上限是六格、不加杠杆。完整口径见{' '}
          <Link to="/library#sizing" className="text-accent underline-offset-2 hover:underline">图书馆 · 规则 · 仓位</Link>。
        </Callout>
      </Panel>
    </section>
  )
}

/** 02 候选卡：一卡一个行业，写明载体代码与名称，可点开 K 线、可加自选。 */
function CandidateCard({
  c, onOpen, onAdd, added,
}: {
  c: EtfWatchIndustry
  onOpen: (v: { symbol: string; name: string | null; industry: EtfWatchIndustry }) => void
  onAdd: () => void
  added: boolean
}) {
  const amt = c.amt20 >= 1e8 ? `${(c.amt20 / 1e8).toFixed(1)} 亿` : `${(c.amt20 / 1e4).toFixed(0)} 万`
  return (
    <div
      role="button"
      tabIndex={0}
      onClick={() => c.best_symbol && onOpen({ symbol: c.best_symbol, name: c.best_name, industry: c })}
      onKeyDown={e => { if (e.key === 'Enter' && c.best_symbol) onOpen({ symbol: c.best_symbol, name: c.best_name, industry: c }) }}
      className={cn(
        CARD,
        'group cursor-pointer p-3 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40',
      )}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-baseline gap-2">
            <span className="text-[13px] font-semibold text-foreground">{c.industry}</span>
            {/* 回撤 = 已跌到的位置：A 股语义里「跌」用绿，这一页红绿只表示涨跌 */}
            <span className="font-mono text-[13px] tabular-nums text-bear">{pct(c.dd)}</span>
          </div>
          <div className="mt-1 truncate text-[12px] text-secondary" title={c.best_name ?? undefined}>
            {c.best_name ?? '—'}
          </div>
          <div className="mt-0.5">
            {c.best_symbol
              ? <SymbolButton symbol={c.best_symbol} name={c.best_name} onClick={() => onOpen({ symbol: c.best_symbol!, name: c.best_name, industry: c })} />
              : <span className="font-mono text-[11px] tabular-nums text-muted">无载体</span>}
          </div>
        </div>
        <button
          type="button"
          onClick={e => { e.stopPropagation(); onAdd() }}
          disabled={!c.best_symbol || added}
          title={added ? '已加入自选 · 观察池' : '加入自选 · 观察池（分组不存在时会自动创建）'}
          aria-label={`把 ${c.industry} 的载体加入自选观察池`}
          className={cn(
            'flex h-7 w-7 shrink-0 items-center justify-center rounded-full border transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40',
            added
              ? 'border-accent/40 bg-accent/[0.08] text-accent'
              : 'border-border text-muted hover:border-accent/40 hover:text-accent',
          )}
        >
          {added ? <Check className="h-3.5 w-3.5" /> : <Plus className="h-3.5 w-3.5" />}
        </button>
      </div>

      <div className="mt-4 grid grid-cols-2 gap-x-3 border-t border-border/60 pt-3">
        <Figure
          k="波动分位"
          v={c.vol_pct != null ? `${Math.round(c.vol_pct * 100)}%` : '—'}
          tone={c.vol_pct != null && c.vol_pct > 0.66 ? 'accent' : undefined}
          hint="20 日已实现波动的 500 日分位；蓝色 = 满足形态闸（>66%）"
        />
        <Figure k="20日均额" v={amt} />
      </div>
      {c.reasons.length > 0 && (
        <p className="mt-3 line-clamp-2 text-[11px] leading-[1.6] text-muted" title={c.reasons.join('；')}>
          {c.reasons.join('；')}
        </p>
      )}
    </div>
  )
}

function Figure({ k, v, d, tone, hint }: { k: string; v: string; d?: ReactNode; tone?: 'accent'; hint?: string }) {
  return (
    <div className="border-t border-border/70 pt-2.5">
      <div className="text-[11px] text-muted" title={hint}>{k}</div>
      <div className={cn('mt-1 font-mono text-[16px] font-semibold leading-none tabular-nums', tone === 'accent' ? 'text-accent' : 'text-foreground')}>{v}</div>
      {d != null && <div className="mt-1.5 text-[12px] leading-[1.6] text-muted">{d}</div>}
    </div>
  )
}

/** 接口未就绪：给命令，不给空白（与图书馆的空态同一原则）。 */
function Offline({ err }: { err: string }) {
  return (
    <Panel icon={Crosshair} title="下一交易日">
      <div className="flex flex-wrap items-end gap-x-6 gap-y-4">
        <span className="font-mono text-[72px] font-semibold leading-none tracking-[-0.04em] text-muted/30">—</span>
        <div className="pb-2">
          <div className="text-[17px] font-medium text-foreground">还没有盘后扫描结果</div>
          <div className="mt-1.5 text-[13px] text-secondary">
            {err || '正在读取扫描结果…'}
          </div>
        </div>
      </div>
      {err && (
        <>
          <pre className="mt-6 inline-block rounded-lg border border-border px-3.5 py-2 font-mono text-[12px] text-foreground">
            python analysis/etf_watch.py
          </pre>
          <p className="mt-4 max-w-[42em] text-[12px] leading-[1.7] text-muted">
            每天记录一次，攒满 3 个事件簇才做 V1 判定 —— 不要回测，回测的 N 已经用到头了。
          </p>
        </>
      )}
      <div className="mt-5 grid gap-x-7 gap-y-4 sm:grid-cols-3">
        <Stat label="当前候选" value="—" />
        <Stat label="今日新入账" value="—" />
        <Stat label="市场状态" value="—" />
      </div>
    </Panel>
  )
}
