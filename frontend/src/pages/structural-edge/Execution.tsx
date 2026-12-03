/**
 * 机会雷达的可复用卡片：账户指令、现金腿、反例登记、事件账本、触发四步。
 *
 * 2026-11-24 手册拆分后，原「执行」章升级为独立页面 /handbook（Daily.tsx）；
 * 本文件只保留那页真正渲染的内容块。其中 RegisterCard / Ledger / NextSteps
 * 也导出给 Daily 使用 —— 它们的数据只来自 /api/etf-watch 与 /api/position-art，
 * 页面里不写任何阈值字面量（阈值来自 payload.meta.thresholds）。
 */
import type { ReactNode } from 'react'
import type { EtfWatchAccount, EtfWatchCashLeg, EtfWatchPayload, PositionArtPayload } from '@/lib/api'
import { cn } from '@/lib/cn'
import { StatStrip } from '@/components/ui'
import { CrossLink } from './Shell'
import { Note, DataTable, type Col, Empty, Figure, fmtBp, StatGrid, Tag, Tile } from './ui'

const pct = (v: number) => `${(v * 100).toFixed(1)}%`

type Ev = EtfWatchPayload['ledger']['events'][number]


// 以下三个卡片组件被机会雷达（/handbook · Daily.tsx）复用；
// 原来的「执行」章面板已随 2026-11-24 的手册拆分迁往那里。

// ---------------------------------------------------------------- 02 账户

const fmtMoney = (v: number) => Math.round(v).toLocaleString('zh-CN')

/** 标的代码：可点击，点击打开个股预览。title 带上名称，便于一眼辨认。 */
export function SymbolButton({ symbol, name, onClick }: {
  symbol: string
  name?: string | null
  onClick?: () => void
}) {
  return (
    <button
      type="button"
      title={name ? `${symbol} ${name}` : symbol}
      aria-label={`查看 ${symbol}${name ? ` ${name}` : ''} 的 K 线`}
      onClick={e => { e.stopPropagation(); onClick?.() }}
      className="font-mono text-[11px] tabular-nums text-muted underline-offset-2 transition-colors hover:text-accent hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
    >
      {symbol}
    </button>
  )
}

export function AccountCard({ account, err, symbolNames, onOpenSymbol }: {
  account: EtfWatchAccount | null
  err: string
  symbolNames?: ReadonlyMap<string, string>
  onOpenSymbol?: (symbol: string, name: string | null) => void
}) {
  if (!account) {
    return <Empty text={`先跑 python analysis/etf_watch_account.py 生成账户快照${err ? `（${err}）` : ''}。`} />
  }
  const s = account.state
  const positions = s.leg1.positions
  return (
    <div>
      <StatStrip
        cols={4}
        divider
        items={[
          { label: '权益', value: fmtMoney(s.equity), sub: `纸面 · 初始 ${fmtMoney(account.meta.init)}` },
          {
            label: '策略 ETF',
            value: positions.length ? `${positions.length} 只` : '空仓',
            sub: positions.length ? fmtMoney(s.leg1.value) : '等待下一个段首信号',
          },
          {
            label: '债券 511010',
            value: fmtMoney(s.defensive.value),
            sub: `占权益 ${(s.defensive.weight * 100).toFixed(1)}%`,
          },
          {
            label: '现金',
            value: fmtMoney(s.cash),
            sub: s.cash > 0 ? '货币基金口径计息' : '无闲置现金',
            tone: s.cash > 0 ? 'neutral' : 'muted',
          },
        ]}
      />

      <SlotsRow
        equity={s.equity}
        slots={account.meta.slots}
        positions={positions}
      />

      {positions.length > 0 && (
        <>
          <div className="mt-7 border-t border-border pt-3">
            <div className="text-[11px] font-medium tracking-[0.1em] text-muted">
              当前持仓 · {positions.length} 只
              <span className="ml-3 font-normal tracking-normal text-muted/80">价格=市价（原始），浮盈按复权口径</span>
            </div>
          </div>
          <ol className="mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {positions.map(p => (
              <PositionCard
                key={`${p.industry}-${p.symbol}`}
                p={p}
                name={(p.symbol && symbolNames?.get(p.symbol)) || '行业 ETF'}
                onOpenSymbol={onOpenSymbol}
              />
            ))}
          </ol>
        </>
      )}

      {account.instructions.length ? (
        <ol className="mt-7 border-t border-border">
          {account.instructions.map((i: EtfWatchAccount['instructions'][number]) => (
            <li key={i.no} className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-border/60 py-2.5 text-[13px]">
              <span className={cn(
                'w-8 shrink-0 text-[11px] font-medium tracking-[0.06em]',
                i.action === 'BUY' ? 'text-bull' : i.action === 'SELL' ? 'text-bear' : 'text-muted',
              )}>
                {i.action === 'BUY' ? '买入' : i.action === 'SELL' ? '卖出' : '不动'}
              </span>
              <span className="font-medium text-foreground">{i.what}</span>
              <span className="font-mono tabular-nums text-secondary">≈{fmtMoney(i.est_amount)}</span>
              {i.limit_price != null && (
                <span className="font-mono text-[12px] tabular-nums text-foreground">限价 {i.limit_price.toFixed(3)}</span>
              )}
              <span className="text-[12px] text-muted">{i.why}</span>
              <span className="ml-auto shrink-0 text-[12px] text-muted">{i.when}</span>
            </li>
          ))}
        </ol>
      ) : (
        /* 无指令 ≠ 没有答案。每天要回答的正是「明天什么都不做对不对」，
         * 所以无指令时把三条腿的「不操作」逐条列出来，而不是一句带过。 */
        <div className="mt-7 border-t border-border">
          <TodoRow label="策略 ETF" action="继续持有" why={positions.length ? `${positions.length} 只 · 明日无卖出指令` : '空仓 · 无新信号'} />
          <TodoRow label="债券" action="不调整" why={`占比 ${(s.defensive.weight * 100).toFixed(1)}%，已对齐目标`} />
          <TodoRow label="现金" action="不动" why={s.cash > 0 ? '货币基金口径计息' : '无闲置现金'} />
        </div>
      )}
      <p className="mt-4 max-w-[46em] text-[12px] leading-[1.7] text-muted">
        {account.asof} 收盘 · 纸面账户 · 指令金额为估算，实际按成交时权益计算
      </p>
    </div>
  )
}

/**
 * 六格容量：腿 1 的仓位上限是 `meta.slots` 个「格」，每格 = 当时权益 ÷ 格数。
 *
 * 为什么「2 只」不够：「我还剩多少钱、还能开几枪」这两问，只数都答不出来。这条腿
 * 本来就是金额制 —— 引擎进场时每笔取 `min(格, 现金)`（缺钱先卖债券，不足半格就放弃），
 * 所以一个仓可能只占 0.6 格，也可能因为浮盈涨到 1.16 格。按只数画六格会把这些全抹平，
 * 画出来是「买了几个」，不是「用掉多少钱」。
 *
 * 四条规矩：
 *   1. 格数只认快照的 `meta.slots`（源头 `etf_watch_portfolio.SLOTS`）；缺字段就不画，
 *      不拿 6 兜底 —— 老快照缺它只说明「不知道」，编一个数会把容量说错。
 *   2. 每格填充按 `min(1, 市值 ÷ 每格)` 截顶；超过 1 格的百分比用 bull 标出来。
 *      这里红不是「危险」，是字面意思：进场时 `want ≤ 格`，所以比例 > 1 只能来自浮盈，
 *      红 = A 股的涨，语义正好对上（没涨的仓位永远不会红）。
 *   3. 「已用」按截顶后的和算（两格满就是 2），不按金额和 —— 后者把浮盈当成新仓位，
 *      会与格子的画法对不上（2 个仓、2.17 格的差额正是浮盈，不该悄悄加进容量）。
 *   4. 格子的顺序是进场顺序（快照里 positions 的顺序），不排序：排序会让同一格
 *      在两天之间换名字，看的人会以为换了仓。
 */
function SlotsRow({ equity, slots, positions }: {
  equity: number
  slots?: number
  positions: EtfWatchAccount['state']['leg1']['positions']
}) {
  if (!slots || slots <= 0 || !(equity > 0)) return null
  const per = equity / slots
  const cells = [
    ...positions.map(p => ({
      key: `${p.industry}-${p.symbol}`,
      label: p.industry,
      ratio: p.value / per,
    })),
    // 只数理论上不会超过格数，但状态是快照给的：多出来的照画，不裁。
    ...Array.from({ length: Math.max(0, slots - positions.length) }, (_, i) => ({
      key: `empty-${i}`,
      label: '空',
      ratio: null,
    })),
  ]
  const used = positions.reduce((a, p) => a + Math.min(1, p.value / per), 0)
  const trim = (n: number) => String(Math.round(n * 100) / 100)

  return (
    <div className="mt-4 flex flex-wrap items-center gap-x-7 gap-y-3 border-t border-border/60 pt-3">
      <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1 text-[10px] leading-4 text-muted">
        <span>
          六格 · 每格 <span className="font-mono tabular-nums text-secondary">{fmtMoney(per)}</span>
          <span className="ml-1">= 权益 ÷ {slots}</span>
        </span>
        <span>
          已用 <span className="font-mono tabular-nums text-secondary">{trim(used)}</span>
          <span className="text-muted/70"> / {slots}</span> 格
        </span>
        <span>
          剩 <span className="font-mono tabular-nums text-secondary">{trim(slots - used)}</span> 格
        </span>
      </div>
      {/* 每格定宽而不是均分整行：6 格摊到 1600px 时，格名与百分比会隔 200px，
          读起来像 6 列细表而不是 6 个槽位。 */}
      <ol aria-label="六格容量" className="flex flex-wrap gap-x-2.5 gap-y-2">
        {cells.map(c => (
          <li key={c.key} className="w-[104px]">
            <div className="flex items-baseline justify-between gap-2">
              <span className={cn('truncate text-[11px]', c.ratio == null ? 'text-muted' : 'text-foreground')}>
                {c.label}
              </span>
              {c.ratio != null && (
                <span className={cn(
                  'shrink-0 font-mono text-[11px] tabular-nums',
                  c.ratio > 1 ? 'text-bull' : 'text-muted',
                )}>
                  {Math.round(c.ratio * 100)}%
                </span>
              )}
            </div>
            {/* 底槽用 muted/30 而不是 elevated：浅色下 elevated 与白底几乎同亮度，
                「6 个格子」的框会整体消失，只剩两根蓝条 —— 而框才是这条要说的「6」。 */}
            <div className="mt-1.5 h-1.5 overflow-hidden rounded-[1px] bg-muted/30">
              {c.ratio != null && (
                <span
                  className="block h-full rounded-[1px] bg-accent"
                  style={{ width: `${Math.min(1, c.ratio) * 100}%` }}
                />
              )}
            </div>
          </li>
        ))}
      </ol>
    </div>
  )
}

type Position = EtfWatchAccount['state']['leg1']['positions'][number]

/**
 * 持仓卡：一张卡 = 一个还没走完 20 日持有期的仓。
 *
 * 上一版是两行文字（名称 + 买入价/现价/浮盈），问题不是不好看，是**答不出这一页最该回答的问题**：
 * 这笔还有几天到期。整页的规则是「固定 20 日」，但到期日在快照里只有真到期后才有值，
 * 于是持仓期在界面上完全不可见。持有期时钟（hold/held/remaining）由引擎给出 ——
 * 前端不自己数交易日：交易日 ≠ 自然日，shift 数行不数天。
 */
function PositionCard({ p, name, onOpenSymbol }: {
  p: Position
  name: string
  onOpenSymbol?: (symbol: string, name: string | null) => void
}) {
  const cost = p.cost != null && p.cost > 0 ? p.cost : null
  const entryPrice = p.entry_price != null && p.entry_price > 0 ? p.entry_price : null
  const lastPrice = p.last_price != null && p.last_price > 0 ? p.last_price : null
  const pnl = cost != null ? p.value - cost : null
  const pnlPct = cost != null && cost > 0 ? (pnl! / cost) * 100 : null
  const clocked = p.hold != null && p.held != null && p.remaining != null && p.hold > 0

  return (
    <li className="rounded-card border border-border bg-surface p-3 transition-colors hover:border-foreground/15">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="truncate text-[13px] font-semibold text-foreground" title={`${p.industry} · ${name}`}>
            {p.industry} · {name}
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5">
            {p.symbol && (
              <SymbolButton
                symbol={p.symbol}
                name={name}
                onClick={onOpenSymbol ? () => onOpenSymbol(p.symbol, name) : undefined}
              />
            )}
            <span className="text-[11px] text-muted">{p.entry.slice(5)} 入场</span>
          </div>
        </div>
        <div className="shrink-0 text-right">
          <div className="font-mono text-[13px] font-semibold tabular-nums text-foreground">{fmtMoney(p.value)}</div>
          <div className="mt-0.5 text-[10px] leading-4 text-muted">市值</div>
        </div>
      </div>

      {clocked && (
        <div className="mt-3">
          <div className="flex items-baseline justify-between gap-2 text-[10px] leading-4">
            <span className="text-muted">
              持有 <span className="font-mono tabular-nums text-secondary">{p.held}</span>
              <span className="text-muted/70"> / {p.hold}</span> 个交易日
            </span>
            <span className={cn('font-mono tabular-nums', p.remaining! <= 3 ? 'text-accent' : 'text-muted')}>
              {p.remaining! > 0 ? `剩 ${p.remaining} 日到期` : '今日收盘到期'}
            </span>
          </div>
          <div
            className="mt-1.5 flex gap-[2px]"
            role="img"
            aria-label={`持有进度：已持有 ${p.held} 个交易日，共 ${p.hold} 个，剩 ${p.remaining} 个到期`}
          >
            {Array.from({ length: p.hold! }, (_, i) => (
              <span
                key={i}
                className={cn(
                  'h-[5px] flex-1 rounded-[1px]',
                  // 走完的格不是「成绩」，用中性墨色；只有临近到期（≤3 日）才交给 accent ——
                  // 那时它才真的要求动作（按规则收盘卖出）。
                  i < p.held!
                    ? (p.remaining! <= 3 ? 'bg-accent' : 'bg-secondary')
                    : 'bg-border',
                )}
              />
            ))}
          </div>
        </div>
      )}

      <div className="mt-3 grid grid-cols-3 gap-x-3">
        <Figure k="买入价" v={entryPrice != null ? entryPrice.toFixed(3) : '—'} />
        <Figure k="现价" v={lastPrice != null ? lastPrice.toFixed(3) : '—'} />
        <Figure
          k="浮盈"
          v={pnl != null ? `${pnl >= 0 ? '+' : '−'}${fmtMoney(Math.abs(pnl))}` : '—'}
          d={pnlPct != null
            ? <span className="font-mono tabular-nums">{pnlPct >= 0 ? '+' : '−'}{Math.abs(pnlPct).toFixed(2)}%</span>
            : undefined}
          tone={pnl == null ? 'muted' : pnl >= 0 ? 'bull' : 'bear'}
        />
      </div>
      {cost == null && (
        <p className="mt-2 text-[10px] leading-4 text-muted">浮盈待账户脚本重跑后显示</p>
      )}
    </li>
  )
}

/**
 * 现金腿卡：短融打底 + 国债锚的下单计划。
 *
 * 份数、金额、佣金全部来自 cash_leg.json —— 页面不做任何取整。
 * 同一笔单在页面、CLI、账户脚本三处各取整一次，就会得到三个答案（整手、佣金下限、
 * 权益取最近收盘还是成交时），这类分歧不会报错，只会在对账时变成几十元的缺口。
 */
export function CashLegCard({ leg, err, onOpenSymbol }: {
  leg: EtfWatchCashLeg | null
  err: string
  onOpenSymbol?: (symbol: string, name: string | null) => void
}) {
  if (!leg) {
    return (
      <Empty
        text={`先跑 python analysis/etf_watch_account.py 生成账户快照（现金腿会顺带产出）${err ? `（${err}）` : ''}。`}
      />
    )
  }
  const stats = [
    { k: '权益', v: fmtMoney(leg.equity), d: `腿 1 ${fmtMoney(leg.leg1)} · 可用 ${fmtMoney(leg.available)}` },
    {
      k: `国债锚 ${(leg.bond_w * 100).toFixed(0)}%`,
      v: fmtMoney(leg.bond_amount),
      d: `目标 ${fmtMoney(leg.bond_target)} · 偏离 ${leg.deviation >= 0 ? '+' : ''}${fmtMoney(leg.deviation)}`,
    },
    { k: '短融底盘', v: fmtMoney(leg.short_amount), d: `留现金 ${fmtMoney(leg.residual)}` },
    { k: '久期暴露', v: `${leg.duration_years} 年`, d: `再平衡阈值 ±${fmtMoney(leg.rebalance_min)}` },
  ]
  return (
    <div>
      <StatGrid items={stats} />
      {leg.orders.length ? (
        <ol className="mt-7 border-t border-border">
          {leg.orders.map(o => (
            <li
              key={o.no}
              className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-border/60 py-2.5 text-[13px]"
            >
              <span className={cn(
                'w-8 shrink-0 text-[11px] font-medium tracking-[0.06em]',
                o.action === 'BUY' ? 'text-bull' : 'text-bear',
              )}>
                {o.action === 'BUY' ? '买入' : '卖出'}
              </span>
              <span className="font-medium text-foreground">{o.name}</span>
              {o.symbol && (
                <SymbolButton symbol={o.symbol} name={o.name} onClick={onOpenSymbol ? () => onOpenSymbol(o.symbol, o.name) : undefined} />
              )}
              <span className="font-mono tabular-nums text-secondary">
                {o.shares.toLocaleString('zh-CN')} 份 × {o.price.toFixed(3)} = ≈{fmtMoney(o.amount)}
              </span>
              <span className="text-[12px] text-muted">佣金 {o.fee.toFixed(2)}</span>
              <span className="text-[12px] text-muted">{o.why}</span>
            </li>
          ))}
        </ol>
      ) : (
        <p className="mt-7 border-t border-border pt-3 text-[13px] text-secondary">
          无下单指令：两档已在目标内。
        </p>
      )}
      <div className="mt-6 grid gap-x-8 gap-y-2 text-[12px] leading-[1.7] text-muted sm:grid-cols-3">
        <div>
          <b className="font-medium text-foreground">R1 国债锚</b>：{leg.meta.rules.R1}
        </div>
        <div>
          <b className="font-medium text-foreground">R2 底盘吸收</b>：{leg.meta.rules.R2}
        </div>
        <div>
          <b className="font-medium text-foreground">R3 缺钱顺序</b>：{leg.meta.rules.R3}
        </div>
      </div>
      <p className="mt-4 max-w-[46em] text-[12px] leading-[1.7] text-muted">
        {leg.meta.asof} 收盘 · 计算只发生在 <span className="font-mono">analysis/etf_watch_cash_leg.py</span>
        一处，页面与 CLI 都读它的产出 · 换标的改脚本顶部的 BOND / SHORT / BOND_W，流程不动 ·
        QDII 类标的先过溢价闸（溢价 &gt; 0.5% 不买）· 详见 docs/structural-edge/account-runbook.md §7
      </p>
    </div>
  )
}

/**
 * 反例登记卡：那条被证伪的仓位规则今天的读数。
 *
 * 它不做指令，只用陈述句写「这条规则会说什么」，并把验收结果压在同一张卡里。
 * 语气必须与扫描器区分开：扫描器说「可下注 / 不可下注」，这里说「它会这样说」。
 */
export function RegisterCard({ art, err }: { art: PositionArtPayload | null; err: string }) {
  const today = art?.today
  const chosen = art?.chosen
  const bench = art?.benchmark
  const passed = (art?.checks ?? []).filter(c => c.pass).length
  const total = (art?.checks ?? []).length

  if (!today) {
    return (
      <Empty
        text={
          err
            ? `反例读数不可用（${err}）。扫描与账户不受影响。`
            : '正在重算十年等权指数与状态序列（首次约 3 秒）…'
        }
      />
    )
  }

  return (
    <div>
      <div className="grid grid-cols-2 gap-x-7 gap-y-6 md:grid-cols-4">
        <div className="border-t border-border pt-3">
          <div className="text-[12px] leading-4 text-muted">市场状态（t−1 判定）</div>
          <div className="mt-2 text-[18px] font-semibold leading-none text-foreground">
            {today.state === 'down' ? '下行' : today.state === 'up' ? '上行' : '横盘'}
          </div>
          <div className="mt-2 text-[12px] leading-[1.65] text-muted">已持续 {today.state_age} 个交易日</div>
        </div>
        <div className="border-t border-border pt-3">
          <div className="text-[12px] leading-4 text-muted">这条规则会说</div>
          <div className="mt-2 text-[18px] font-semibold leading-none text-foreground">{today.advice}</div>
          <div className="mt-2 text-[12px] leading-[1.65] text-muted">
            自 {today.since} 起，第 {today.days_in_stance} 天
          </div>
        </div>
        <div className="border-t border-border pt-3">
          <div className="text-[12px] leading-4 text-muted">它什么时候改口</div>
          <div className="mt-2 text-[13px] leading-[1.6] text-foreground">{today.trigger}</div>
        </div>
        <div className="border-t border-border pt-3">
          <div className="text-[12px] leading-4 text-muted">60 日涨幅（等权）</div>
          <div
            className={cn(
              'mt-2 font-mono text-[22px] font-semibold leading-none tabular-nums',
              today.ret60_pct == null ? 'text-muted' : today.ret60_pct > 0 ? 'text-bull' : 'text-bear',
            )}
          >
            {today.ret60_pct == null ? '—' : `${today.ret60_pct > 0 ? '+' : ''}${today.ret60_pct}%`}
          </div>
          <div className="mt-2 text-[12px] leading-[1.65] text-muted">as_of {art?.as_of}</div>
        </div>
      </div>

      <Note tone="danger" label="反例 · 不构成指令">
        <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
          <Tag tone="danger">未通过验收</Tag>
          <span>
            十年 {chosen?.cagr_pct}% / 回撤 {chosen?.mdd_pct}%，全程持有 {bench?.cagr_pct}% /{' '}
            {bench?.mdd_pct}%；验收 {passed}/{total} 通过。
          </span>
        </div>
        <p className="mt-1.5">
          它今天说「{today.advice}」，理由是一个状态标签。扫描器也可能说「不可下注」，理由是位置 × 形态 × 容量。
          两句话看起来一样，来源不同 —— 不能相加，也不能互相替代。想空仓躲一躲的时候，先看这张卡。
        </p>
      </Note>
    </div>
  )
}

/** 顶部常驻状态。与 ExecutionPanel 共用同一份 payload，不重复取数。 */


// ---------------------------------------------------------------- 03 账本

export function Ledger({ payload, onOpenSymbol }: {
  payload: EtfWatchPayload
  onOpenSymbol?: (symbol: string, name: string | null) => void
}) {
  const settles = payload.ledger.settles
  const pending = new Map((payload.ledger.pending ?? []).map(p => [p.id, p]))
  const events = [...payload.ledger.events].sort((a, b) => (a.date < b.date ? 1 : a.date > b.date ? -1 : a.industry.localeCompare(b.industry)))

  const evCols: Col<Ev>[] = [
    { head: '触发日', render: e => <span className="font-mono text-[11px] tabular-nums">{e.date}</span>, w: '96px' },
    { head: '行业', render: e => e.industry, w: '64px' },
    { head: '回撤', render: e => <span className="font-mono tabular-nums">{pct(e.dd)}</span>, align: 'right', w: '68px' },
    {
      head: '当时 ETF',
      render: e => (
        <span>
          {e.best_symbol && onOpenSymbol ? (
            <button
              type="button"
              onClick={() => onOpenSymbol(e.best_symbol!, e.best_name)}
              aria-label={`查看 ${e.best_symbol}${e.best_name ? ` ${e.best_name}` : ''} 的 K 线`}
              className="text-left hover:text-accent"
            >
              <span className="block text-[12px] text-foreground">{e.best_name ?? '—'}</span>
              <span className="block font-mono text-[11px] tabular-nums text-muted underline-offset-2 group-hover:underline">{e.best_symbol}</span>
            </button>
          ) : (
            <>
              <span className="block text-[12px] text-foreground">{e.best_name ?? '—'}</span>
              <span className="font-mono text-[11px] tabular-nums text-muted">{e.best_symbol ?? ''}</span>
            </>
          )}
        </span>
      ),
      w: '180px',
    },
    {
      head: '账本记录',
      render: e => (
        <Tag tone={e.qualified ? 'ok' : e.signal ? 'warn' : 'muted'}>
          {e.qualified ? '位置 · 四条全过' : e.signal ? '位置 · 高波' : '位置 · 低波'}
        </Tag>
      ),
      w: '120px',
    },
    {
      head: '20 日 · 行业净值',
      render: e => {
        const s = settles.find(x => x.id === e.id)
        if (s) {
          return (
            <span>
              <span className={cn('font-mono tabular-nums', s.rel20 >= 0 ? 'text-bull' : 'text-bear')}>{fmtBp(Math.round(s.rel20 * 1e4))}bp</span>
              <span className="block font-mono text-[11px] tabular-nums text-muted">{s.exit} 结算</span>
            </span>
          )
        }
        const p = pending.get(e.id)
        const state = p?.status === 'WAITING_ENTRY'
          ? <span className="font-mono text-[11px] tabular-nums text-muted">等待 t+1 进场</span>
          : p?.status === 'UNAVAILABLE'
            ? <span className="font-mono text-[11px] tabular-nums text-muted">暂不可结算</span>
            : p?.status === 'PENDING'
              ? <span className="font-mono text-[11px] tabular-nums text-muted">{p.entry?.slice(5)} 进场 · {p.elapsed}/{p.hold} 日</span>
              : <span className="font-mono text-[11px] tabular-nums text-muted">进度待更新</span>
        return <span><span className="text-secondary">未结算</span><span className="block">{state}</span></span>
      },
      w: '150px',
    },
  ]

  const v1 = payload.ledger.v1
  const required = v1.required ?? 3

  return (
    <div>
      {events.length === 0 ? (
        <Empty text="账本还是空的 —— 第一条信号会在触发日写入。" />
      ) : (
        <DataTable
          cols={evCols}
          rows={events}
          rowKey={e => e.id}
          dense
          minWidth={840}
          reason={`${events.length} 条 · 日期均为触发日；账本只记「回撤首次进入区间」，是否买入由账户段首决定（见上方明日待办）。`}
        />
      )}

      <div className="mt-5 text-[12px] leading-[1.7] text-muted">
        V1 已结算 {v1.settled_clusters ?? 0}/{required} 簇 · 按自然月聚簇、不按行业行数，同一波下跌里多个行业只算一次。完整判据见图书馆规则章。
      </div>
    </div>
  )
}

// ---------------------------------------------------------------- 04 四步

const NEXT_STEPS: Array<{ n: string; title: string; desc: ReactNode; to: 'rules' | 'evidence'; anchor: string }> = [
  {
    n: '1',
    title: '确认载体',
    desc: <>同行业成交额最大的一只（F6）；容量不够就换标的，不降级买小只。</>,
    to: 'rules',
    anchor: 'buy',
  },
  {
    n: '2',
    title: '复核不买清单',
    desc: <>六条硬条件逐条过，任一条成立就放弃 —— 不设例外，也不因为「这次不一样」开口子。</>,
    to: 'rules',
    anchor: 'stop',
  },
  {
    n: '3',
    title: '按六格定仓位',
    desc: <>每笔 = 当时权益/6（≈16.7%）；不用 1/vol 权重，六只高相关，不当成六注。</>,
    to: 'rules',
    anchor: 'sizing',
  },
  {
    n: '4',
    title: '记录，不追补',
    desc: <>触发日收盘确认 → 次日开盘限价（信号收盘 +3% 封顶），未成交即放弃；窗口过期不补票。</>,
    to: 'rules',
    anchor: 'exits',
  },
]

export function NextSteps() {
  return (
    <ol className="mt-5 grid gap-x-8 gap-y-7 sm:grid-cols-2">
      {NEXT_STEPS.map(s => (
        <li key={s.n}>
          <Tile
            lead={s.n}
            title={s.title}
            body={s.desc}
            foot={<CrossLink to={s.to} anchor={s.anchor}>对应的规则</CrossLink>}
          />
        </li>
      ))}
    </ol>
  )
}

/** 明日待办行：无指令时逐条写明「不做」的原因，而不是留一个空复选框当装饰。 */
function TodoRow({ label, action, why }: { label: string; action: string; why: string }) {
  return (
    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-border/60 py-2.5 text-[13px]">
      <span className="w-14 shrink-0 text-[11px] font-medium tracking-[0.06em] text-muted">{label}</span>
      <span className="font-medium text-foreground">{action}</span>
      <span className="text-[12px] text-muted">{why}</span>
    </div>
  )
}
