/**
 * 短线雷达 —— 今天的钱在哪条题材里打。
 *
 * 定位（2026-12-04 之后）：**一张战场地图 + 一份可执行动作**。
 * 旧版的「全市场 / 蓝筹 / 白马 / 龙头 / 妖股」是给 5,500 只票逐个贴属性标签：
 * 标签可叠加（307 只同时带 2 个），既不能表达个股之间的关联，也不能表达资金方向。
 * 新版换成「题材战场」这一个对象，因为短线资金从来是按题材结阵的：
 *
 *   战场 = 当日涨停票按窄概念聚类后的互斥切分（贪心覆盖，Σ 战场 + 未归属 = 可炒涨停）
 *   梯队 = 龙头（板数）/ 先锋（首封最早）/ 中军（板块成交额最大）/ 后排（其余）
 *   席位 = 龙虎榜上游资昵称买了谁（谁在场，不是买点）
 *   买点 = 唯一有正期望的动作，仍然是 LU-3（涨停次日砸盘反转）
 *
 * 三条纪律：
 *   1. 角色是**当日盘口的描述**，不是预测：全样本首板后买入 20 日超额 −1.85%（t −15.94）。
 *   2. 排序键必须可见（涨停 / 最高板 / 成交额 / 游资净买），不做黑盒综合分。
 *   3. 龙虎榜日期与行情日期不同时，必须把两个日期都写出来 —— 游资榜盘后披露，
 *      把它读成「今天的钱」是这一页最容易犯的错。
 *
 * 归属：扩展域官方页面，经 custom/shortline-radar/extension.tsx 注册路由与导航；
 * 对核心能力均为只读 import（api/QK/组件/格式化），不承载核心域语义。
 */
import { useMemo, useState, type ReactNode } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ChevronDown, RefreshCw } from 'lucide-react'
import {
  api,
  type DecisionLuCandidates,
  type FieldBattlefield,
  type FieldStock,
  type ShortlineFieldData,
} from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { cn } from '@/lib/cn'
import { fmtPct } from '@/lib/format'
import {
  Button, Callout, PageFrame, SectionHeading, Segmented, StatStrip,
} from '@/components/ui'
import { DateInput } from '@/components/DateInput'
import { StockPreviewDialog } from '@/components/StockPreviewDialog'
import { SHORTLINE_RADAR_PAGE_SUBTITLE, SHORTLINE_RADAR_PAGE_TITLE } from './meta'
import { LU_STUDY } from './luBuyPoint'

// ===== 排序键：四个都必须是表里能看见的值，否则用户无法核对顺序 =====
type SortKey = 'n' | 'boards' | 'amount' | 'hm'

const SORTS: { key: SortKey; label: string }[] = [
  { key: 'n', label: '涨停家数' },
  { key: 'boards', label: '最高板' },
  { key: 'amount', label: '成交额' },
  { key: 'hm', label: '游资净买' },
]

function sortValue(b: FieldBattlefield, k: SortKey): number {
  if (k === 'boards') return b.max_boards
  if (k === 'amount') return b.amount
  if (k === 'hm') return b.hm_net ?? Number.NEGATIVE_INFINITY
  return b.n_limit_up
}

function fmtYi(v: number | null | undefined, digits = 1): string {
  if (v == null || Number.isNaN(v)) return '—'
  const sign = v > 0 ? '+' : v < 0 ? '−' : ''
  const abs = Math.abs(v)
  if (abs >= 1e12) return `${sign}${(abs / 1e12).toFixed(2)}万亿`
  if (abs >= 1e8) return `${sign}${(abs / 1e8).toFixed(digits)}亿`
  if (abs >= 1e4) return `${sign}${(abs / 1e4).toFixed(0)}万`
  return `${sign}${abs.toFixed(0)}`
}

/** 规模（成交额/市值）不带正负号：方向只对「净买/涨跌」有意义。 */
function fmtAbs(v: number | null | undefined, digits = 1): string {
  if (v == null || Number.isNaN(v)) return '—'
  const abs = Math.abs(v)
  if (abs >= 1e12) return `${(abs / 1e12).toFixed(2)}万亿`
  if (abs >= 1e8) return `${(abs / 1e8).toFixed(digits)}亿`
  if (abs >= 1e4) return `${(abs / 1e4).toFixed(0)}万`
  return abs.toFixed(0)
}

/** 涨红跌绿只给价格；游资净买沿用同一套（红=净买）。 */
function toneOf(v: number | null | undefined): string {
  if (v == null || v === 0) return 'text-secondary'
  return v > 0 ? 'text-bull' : 'text-bear'
}

function boardChip(boards: number): string {
  if (boards >= 4) return 'border-danger/35 bg-danger/10 text-danger'
  if (boards >= 2) return 'border-warning/35 bg-warning/10 text-warning'
  return 'border-border bg-elevated/60 text-secondary'
}

const ROLE_HINT = {
  leader: '板数最高',
  vanguard: '首封最早',
  mid: '成交额最大',
}

// ======================================================================
// 首屏判定
// ======================================================================
function Verdict({ data, onOpen }: { data: ShortlineFieldData; onOpen: (s: string) => void }) {
  const s = data.summary
  const top = data.battlefields[0] ?? null
  const lag = Boolean(data.lhb.trade_date && data.as_of && data.lhb.trade_date !== data.as_of)

  // 「游资最多的战场」用毛买（只加正的席位净额）：净额会被买卖对冲，
  // 一条题材里有人砸 1 亿、有人接 1 亿，净额是 0，但游资显然在这儿。
  const hmTop = [...data.battlefields]
    .filter(b => b.hm_buy != null && b.hm_buy > 0)
    .sort((a, b) => (b.hm_buy ?? 0) - (a.hm_buy ?? 0))[0] ?? null

  const hero = top ? `今天钱在「${top.name}」` : '今天没有成形的战场'
  const heroSub = top
    ? `${top.n_limit_up} 只涨停 · 最高 ${top.max_boards} 板 · 板块成交 ${fmtAbs(top.amount)}`
    : `${s.eligible} 只可炒涨停里，${s.unassigned} 只找不到第二只同题材的伴`

  return (
    <section className="border-y border-border">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 pt-3">
        <h2 className="text-[22px] font-semibold leading-tight tracking-[-0.01em] text-foreground">
          {hero}
        </h2>
        <span className="font-mono text-[11px] tabular-nums text-muted">{heroSub}</span>
      </div>

      {top && (
        <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-secondary">
          {top.leader && (
            <button
              type="button"
              onClick={() => onOpen(top.leader!.symbol)}
              className="inline-flex items-baseline gap-1.5 hover:text-foreground"
            >
              <span className="text-[10px] tracking-[0.08em] text-muted">龙头</span>
              <span className="font-medium text-foreground">{top.leader.name}</span>
              <span className={cn('rounded-chip border px-1 font-mono text-[10px] tabular-nums', boardChip(top.leader.boards))}>
                {top.leader.boards}板
              </span>
              {top.leader.first_seal && (
                <span className="font-mono tabular-nums text-muted">{top.leader.first_seal} 封</span>
              )}
            </button>
          )}
          {top.vanguard && top.vanguard.symbol !== top.leader?.symbol && (
            <span className="inline-flex items-baseline gap-1.5">
              <span className="text-[10px] tracking-[0.08em] text-muted">先锋</span>
              <span className="text-foreground">{top.vanguard.name}</span>
              {top.vanguard.first_seal && (
                <span className="font-mono tabular-nums text-muted">{top.vanguard.first_seal}</span>
              )}
            </span>
          )}
          {top.mid && (
            <span className="inline-flex items-baseline gap-1.5">
              <span className="text-[10px] tracking-[0.08em] text-muted">中军</span>
              <span className="text-foreground">{top.mid.name}</span>
              <span className={cn('font-mono tabular-nums', toneOf(top.mid.change_pct))}>
                {fmtPct(top.mid.change_pct)}
              </span>
            </span>
          )}
        </div>
      )}

      {hmTop && (
        <div className="mt-1 text-[10px] text-muted">
          游资买入最集中：
          <span className="ml-1 text-secondary">{hmTop.name}</span>
          <span className="ml-1 font-mono tabular-nums text-bull">{fmtYi(hmTop.hm_buy, 2)}</span>
          <span className="ml-1 font-mono tabular-nums">
            （{hmTop.hm_seats.length} 席 / {hmTop.hm_stocks} 只）
          </span>
          {hmTop.key !== top?.key && top && (
            <span className="ml-2">与涨停最拥挤的战场不是同一条 —— 人多不等于钱多。</span>
          )}
        </div>
      )}

      <StatStrip
        className="mt-3 pb-3"
        divider
        items={[
          {
            label: '涨停 / 可炒',
            value: `${s.limit_up} / ${s.eligible}`,
            sub: `封板率 ${s.seal_rate == null ? '—' : `${s.seal_rate}%`}（炸板 ${s.broken}）`,
          },
          { label: '最高连板', value: `${s.max_boards} 板`, sub: `2 板以上 ${s.ge2} 只` },
          { label: '首封中位', value: s.first_seal_median ?? '—', sub: '可炒涨停的首次封板时刻' },
          {
            label: '战场覆盖',
            value: `${s.assigned} / ${s.eligible}`,
            sub: `${s.battlefields} 个战场 · 未归属 ${s.unassigned}`,
          },
        ]}
      />

      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-border/70 py-2 text-[10px] text-muted">
        <span className="tracking-[0.08em]">龙虎榜 {data.lhb.trade_date ?? '无数据'}</span>
        {lag && <span className="text-warning">滞后于行情日（盘后披露，不是今天的钱）</span>}
        <span aria-hidden className="text-border">·</span>
        <span className="font-mono tabular-nums">{s.hm_seats} 席 · 净买 {fmtYi(s.hm_net)}</span>
        <span aria-hidden className="text-border">·</span>
        <span className="font-mono tabular-nums">
          覆盖 {s.hm_stocks} 只 · 有原因 {data.lhb.reason_stocks} 只
        </span>
      </div>
    </section>
  )
}

// ======================================================================
// 角色格
// ======================================================================
function RoleCell({
  role, hint, stock, onOpen, extra,
}: {
  role: string
  hint: string
  stock: FieldStock | null
  onOpen: (s: string) => void
  extra?: ReactNode
}) {
  return (
    <div className="min-w-0 border-l border-border/70 pl-3 first:border-l-0 first:pl-0">
      <div className="flex items-baseline gap-1.5">
        <span className="shrink-0 text-[10px] font-medium tracking-[0.08em] text-muted">{role}</span>
        <span className="truncate text-[10px] text-muted">{hint}</span>
      </div>
      {stock ? (
        <div className="mt-1 min-w-0">
          <button
            type="button"
            onClick={() => onOpen(stock.symbol)}
            className="flex max-w-full items-baseline gap-1.5 text-left"
          >
            <span className="truncate text-[13px] font-medium text-foreground hover:text-accent">
              {stock.name ?? stock.symbol}
            </span>
            <span className={cn('shrink-0 rounded-chip border px-1 font-mono text-[10px] tabular-nums', boardChip(stock.boards))}>
              {stock.boards}板
            </span>
            <span className={cn('shrink-0 font-mono text-[11px] tabular-nums', toneOf(stock.change_pct))}>
              {fmtPct(stock.change_pct)}
            </span>
          </button>
          <div className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[10px] text-muted">
            {stock.first_seal && (
              <span className="font-mono tabular-nums">
                {stock.first_seal} 封{stock.opens > 0 ? ` · 开 ${stock.opens} 次` : ' · 未开板'}
              </span>
            )}
            <span className="font-mono tabular-nums">成交 {fmtAbs(stock.amount)}</span>
            {stock.hm_net != null && (
              <span className={cn('font-mono tabular-nums', toneOf(stock.hm_net))}>
                游资 {fmtYi(stock.hm_net, 2)}
              </span>
            )}
            {extra}
          </div>
        </div>
      ) : (
        <div className="mt-1 text-[11px] text-muted">—</div>
      )}
    </div>
  )
}

/** 中军不是涨停票：复用同一张角色格，但只填它有的字段。 */
function midAsStock(mid: NonNullable<FieldBattlefield['mid']>): FieldStock {
  return {
    symbol: mid.symbol, name: mid.name, boards: mid.boards,
    change_pct: mid.change_pct, amount: mid.amount, turnover_rate: null,
    mcap: mid.mcap, first_seal: null, opens: 0, first_lu_date: null,
    hm_net: null, hm_buy: null, hm_seats: [], reason: null,
  }
}

// ======================================================================
// 战场行
// ======================================================================
function BattlefieldRow({
  bf, rank, open, onToggle, onOpenStock,
}: {
  bf: FieldBattlefield
  rank: number
  open: boolean
  onToggle: () => void
  onOpenStock: (s: string) => void
}) {
  const leader = bf.leader
  const vanguard = bf.vanguard && bf.vanguard.symbol !== leader?.symbol ? bf.vanguard : null
  const mid = bf.mid

  return (
    <div className="border-b border-border/70 last:border-b-0">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={open}
        className={cn(
          'grid w-full grid-cols-[24px_minmax(0,1fr)_auto] items-center gap-x-3 px-1 py-2.5 text-left transition-colors',
          'hover:bg-elevated/40 sm:grid-cols-[24px_minmax(0,1.2fr)_repeat(4,minmax(0,0.7fr))_16px]',
        )}
      >
        <span className="font-mono text-[10px] tabular-nums text-muted">
          {String(rank).padStart(2, '0')}
        </span>

        <span className="min-w-0">
          <span className="flex items-baseline gap-1.5">
            <span className="truncate text-[14px] font-medium text-foreground">{bf.name}</span>
            {bf.n_fresh < bf.n_limit_up && (
              <span className="shrink-0 font-mono text-[10px] tabular-nums text-muted">
                新增 {bf.n_fresh}
              </span>
            )}
          </span>
          <span className="mt-0.5 flex flex-wrap items-center gap-x-2 text-[10px] text-muted">
            <span className="font-mono tabular-nums">{bf.n_limit_up} 只涨停</span>
            {bf.theme_age != null && (
              <span className={cn('font-mono tabular-nums', bf.theme_age <= 1 && 'text-warning')}>
                第 {bf.age_capped ? `≥${bf.theme_age}` : bf.theme_age} 天
              </span>
            )}
            {bf.ge2 > 0 && <span className="font-mono tabular-nums">2 板+ {bf.ge2}</span>}
            {bf.aliases.length > 0 && (
              <span className="truncate">别名 {bf.aliases.map(a => a.name).join(' / ')}</span>
            )}
          </span>
        </span>

        <span className="hidden text-right sm:block">
          <span className={cn('rounded-chip border px-1.5 font-mono text-[11px] tabular-nums', boardChip(bf.max_boards))}>
            {bf.max_boards} 板
          </span>
        </span>
        <span className="hidden text-right font-mono text-[11px] tabular-nums text-secondary sm:block">
          {bf.first_seal_median ?? '—'}
        </span>
        <span className="hidden text-right font-mono text-[11px] tabular-nums text-secondary sm:block">
          {fmtAbs(bf.amount)}
        </span>
        <span className={cn('hidden text-right font-mono text-[11px] tabular-nums sm:block', toneOf(bf.hm_net))}>
          {bf.hm_net == null ? '—' : fmtYi(bf.hm_net, 2)}
        </span>

        <span className="flex items-center justify-end gap-2">
          <span className="font-mono text-[10px] tabular-nums text-muted sm:hidden">
            {bf.max_boards}板 · {fmtAbs(bf.amount)}
          </span>
          <ChevronDown size={14} className={cn('shrink-0 text-muted transition-transform', open && 'rotate-180')} />
        </span>
      </button>

      {open && (
        <div className="pb-4 pl-1 pr-1">
          <div className="grid grid-cols-1 gap-3 border-t border-border/70 pt-3 sm:grid-cols-3">
            <RoleCell role="龙头" hint={ROLE_HINT.leader} stock={leader} onOpen={onOpenStock} />
            <RoleCell role="先锋" hint={ROLE_HINT.vanguard} stock={vanguard} onOpen={onOpenStock} />
            <RoleCell
              role="中军"
              hint={ROLE_HINT.mid}
              stock={mid ? midAsStock(mid) : null}
              onOpen={onOpenStock}
              extra={mid?.is_leader ? <span className="text-warning">龙头即中军</span> : null}
            />
          </div>

          {bf.rear.length > 0 && (
            <div className="mt-3 border-t border-border/70 pt-2">
              <div className="text-[10px] tracking-[0.08em] text-muted">
                后排 {bf.rear.length + bf.rear_more} 只
                {bf.rear_more > 0 && `（列 ${bf.rear.length}，其余 ${bf.rear_more}）`}
              </div>
              <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1">
                {bf.rear.map(s => (
                  <button
                    key={s.symbol}
                    type="button"
                    onClick={() => onOpenStock(s.symbol)}
                    className="inline-flex items-baseline gap-1 text-[11px]"
                  >
                    <span className="text-secondary hover:text-foreground">{s.name}</span>
                    <span className="font-mono tabular-nums text-muted">{s.boards}板</span>
                    {s.first_seal && <span className="font-mono tabular-nums text-muted">{s.first_seal}</span>}
                    <span className={cn('font-mono tabular-nums', toneOf(s.change_pct))}>{fmtPct(s.change_pct)}</span>
                  </button>
                ))}
              </div>
            </div>
          )}

          {bf.reasons.length > 0 && (
            <div className="mt-2 flex flex-wrap items-baseline gap-x-2 gap-y-1 border-t border-border/70 pt-2 text-[10px]">
              <span className="shrink-0 tracking-[0.08em] text-muted">涨停原因</span>
              {bf.reasons.map((r, i) => (
                <span key={i} className="rounded-chip border border-border/70 bg-elevated/40 px-1.5 py-0.5 text-secondary">
                  {r}
                </span>
              ))}
            </div>
          )}

          <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-muted">
            <span className="font-mono tabular-nums">概念成分 {bf.n_concept} 只</span>
            {bf.hm_seats.length > 0 && (
              <span>
                游资 {bf.hm_seats.slice(0, 6).join(' / ')}
                {bf.hm_seats.length > 6 ? ' …' : ''}
              </span>
            )}
            {bf.hm_net == null && bf.hm_stocks === 0 && <span className="text-warning">该战场无游资榜数据</span>}
          </div>
        </div>
      )}
    </div>
  )
}

// ======================================================================
// 游资席位
// ======================================================================
function SeatBoard({ data, onOpen }: { data: ShortlineFieldData; onOpen: (s: string) => void }) {
  if (data.seats.length === 0) return null
  return (
    <section>
      <SectionHeading
        title="游资席位"
        lead={`龙虎榜 ${data.lhb.trade_date ?? '—'} 的席位净买。上榜本身是短期过热的标记（20 日 −400~−500bp），这一栏回答「谁在场」，不回答「跟不跟」。`}
      />
      <div className="mt-2 grid grid-cols-1 gap-x-8 sm:grid-cols-2">
        {data.seats.map(s => (
          <div key={s.name} className="flex items-baseline gap-2 border-b border-border/50 py-1.5">
            <span className="w-20 shrink-0 truncate text-[12px] font-medium text-foreground">{s.name}</span>
            <span className={cn('w-20 shrink-0 text-right font-mono text-[11px] tabular-nums', toneOf(s.net))}>
              {fmtYi(s.net, 2)}
            </span>
            <span className="min-w-0 flex-1 truncate text-[10px] text-muted">
              {s.rows.map(r => (
                <button
                  key={r.symbol}
                  type="button"
                  onClick={() => onOpen(r.symbol)}
                  className="mr-2 hover:text-foreground"
                >
                  {r.name ?? r.symbol}
                  <span className={cn('ml-0.5 font-mono tabular-nums', toneOf(r.net))}>{fmtYi(r.net, 2)}</span>
                </button>
              ))}
            </span>
          </div>
        ))}
      </div>
    </section>
  )
}

// ======================================================================
// 明日买点（压缩成一条，细节仍指向账本）
// ======================================================================
function LuStrip({ lu, asOf }: { lu: DecisionLuCandidates | undefined; asOf: string | null }) {
  const ready = lu?.status === 'ready'
  const names = (lu?.rows ?? []).map(r => r.name).filter(Boolean)
  return (
    <section className="border border-border bg-surface/40 px-4 py-3" data-testid="lu-buy-point">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="text-[10px] font-medium tracking-[0.08em] text-muted">明日买点</span>
        <span className="text-[14px] font-medium text-foreground">涨停次日砸盘反转（LU-3）</span>
        <span className="font-mono text-[10px] tabular-nums text-muted">
          日超额 {LU_STUDY.excessPct} · t {LU_STUDY.t} · {LU_STUDY.window} {LU_STUDY.years} 年正
        </span>
      </div>
      <div className="mt-1.5 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-[11px] text-secondary">
        {ready ? (
          <>
            <span className="font-mono tabular-nums text-foreground">{lu!.n_rows} 只</span>
            <span className="text-muted">次一交易日 {lu!.entry_date ?? '开盘'}</span>
            <span className="text-muted">开盘 ≤ 挂单限价才成交</span>
            <span className="min-w-0 truncate">{names.join(' / ') || '—'}</span>
          </>
        ) : (
          <span className="text-muted">
            {lu == null
              ? '清单未取到'
              : lu.status === 'skipped_not_closed'
                ? `今日（${asOf ?? '—'}）尚未收盘，清单在收盘后生成`
                : '今日无信号：T+1 没有出现日内 ≤ −5% 的换手板'}
          </span>
        )}
      </div>
      <p className="mt-1.5 text-[10px] leading-[1.6] text-muted">
        代价：T+2 开盘后日内最低点中位 {LU_STUDY.mddMedian}、p10 {LU_STUDY.mddP10}，
        {LU_STUDY.breach5} 的样本盘中跌破 −5%。唯一有正期望的动作只有这一个；上面的战场与角色是地图，不是买点。
      </p>
    </section>
  )
}

// ======================================================================
// 口径
// ======================================================================
function MethodPanel({ data }: { data: ShortlineFieldData }) {
  const c = data.caliber
  return (
    <section>
      <SectionHeading title="口径" lead="这些数字凭什么可信，以及它们不回答什么。" />
      <div className="mt-2 grid grid-cols-1 gap-x-8 gap-y-4 text-[11px] leading-[1.7] text-secondary sm:grid-cols-2">
        <div>
          <div className="text-[10px] tracking-[0.08em] text-muted">战场怎么切</div>
          <ol className="mt-1 list-decimal space-y-1 pl-4">
            <li>
              概念先窄化：成员数 {c.concept_min_members}–{c.concept_max_members} 只，剔除{' '}
              {c.broad_concepts.length} 个非题材标签（融资融券 / 沪深股通 / 预增 / 摘帽…）。
              全市场 390 个概念、每股中位 11 个标签，不窄化必得「融资融券是第一战场」。
            </li>
            <li>
              按（涨停家数, 最高板, 成交额）降序做贪心覆盖：每条题材只「吃掉」尚未归属的票，
              显示的新增覆盖就是它的边际信息；同一只票不会出现在两个战场。
            </li>
            <li>
              可炒池 = 剔除 ST 与北交所后的涨停（ST 是 5% 板的状态桶，北交所是 30% 的另一套生态）。
              Σ 战场 + 未归属 = 可炒池，页面上三个数可以互相核对。
            </li>
          </ol>
        </div>
        <div>
          <div className="text-[10px] tracking-[0.08em] text-muted">角色怎么定</div>
          <ul className="mt-1 space-y-1">
            <li><span className="text-foreground">龙头</span>：{c.role_rules.leader}</li>
            <li><span className="text-foreground">先锋</span>：{c.role_rules.vanguard}（首封时间来自 1 分钟数据）</li>
            <li><span className="text-foreground">中军</span>：{c.role_rules.mid}</li>
            <li><span className="text-foreground">后排</span>：{c.role_rules.rear}</li>
          </ul>
        </div>
        <div>
          <div className="text-[10px] tracking-[0.08em] text-muted">数据边界</div>
          <ul className="mt-1 space-y-1">
            <li>连板数由近 {c.window_days} 个交易日重算，不读日分区里的存储列（当日快照路径会丢前一日状态）。</li>
            <li>概念成分是当前快照、无历史版本：回看旧日期存在归属漂移，越近越准。</li>
            <li>龙虎榜盘后披露：行情日与榜单日不同时，页头与战场卡片两处都写出日期。</li>
            <li>涨停原因只覆盖上榜股的一部分，缺的显示为空，不做推断。</li>
          </ul>
        </div>
        <div>
          <div className="text-[10px] tracking-[0.08em] text-muted">它不回答什么</div>
          <p className="mt-1">
            角色是<strong className="font-medium text-foreground">当日盘口的描述</strong>，不是预测。
            全样本「首板后开盘买入」20 日超额 −1.85%（t −15.94），见顶确认时买入 −26.9%；
            龙虎榜上榜后 20 日 −400~−500bp。所以这一页只回答「今天谁在打、打到第几回合」，
            不回答「明天买哪只」。
          </p>
        </div>
      </div>
    </section>
  )
}

// ======================================================================
// 页面
// ======================================================================
export function ShortlineRadar() {
  const [params, setParams] = useSearchParams()
  const asOf = params.get('as_of') ?? ''
  const rawSort = params.get('sort') ?? 'n'
  const sortKey: SortKey = (SORTS.some(s => s.key === rawSort) ? rawSort : 'n') as SortKey

  const [open, setOpen] = useState<Record<string, boolean>>({})
  const [preview, setPreview] = useState<string | null>(null)
  const [unassignedOpen, setUnassignedOpen] = useState(false)

  const q = useQuery<ShortlineFieldData>({
    queryKey: QK.shortlineField(asOf || undefined),
    queryFn: () => api.shortlineField(asOf || undefined),
    staleTime: 60_000,
  })
  const data = q.data

  const resolvedAsOf = data?.as_of ?? null
  const luQ = useQuery<DecisionLuCandidates>({
    queryKey: ['decision', 'lu-rebound', resolvedAsOf ?? 'pending'],
    queryFn: () => api.decisionLuCandidates(resolvedAsOf ?? undefined),
    staleTime: 60_000,
    retry: false,
    enabled: resolvedAsOf != null,
  })

  const patch = (next: Record<string, string | null>) => {
    const p = new URLSearchParams(params)
    for (const [k, v] of Object.entries(next)) {
      if (v == null || v === '') p.delete(k)
      else p.set(k, v)
    }
    setParams(p, { replace: true })
  }

  const sorted = useMemo(() => {
    const list = [...(data?.battlefields ?? [])]
    list.sort((a, b) => {
      const d = sortValue(b, sortKey) - sortValue(a, sortKey)
      return d !== 0 ? d : b.n_limit_up - a.n_limit_up
    })
    return list
  }, [data, sortKey])

  const isOpen = (key: string) => open[key] ?? key === sorted[0]?.key
  const unassignedTop = data?.unassigned ?? []

  return (
    <PageFrame
      width="full"
      title={SHORTLINE_RADAR_PAGE_TITLE}
      eyebrow="短线雷达 · 今日战场 · 谁在打 · 打到第几回合"
      subtitle={SHORTLINE_RADAR_PAGE_SUBTITLE}
      meta={(
        <>
          <span className="font-mono tabular-nums">数据截至 {data?.as_of ?? '—'}</span>
          <span aria-hidden className="text-border">·</span>
          <span className="font-mono tabular-nums">龙虎榜 {data?.lhb.trade_date ?? '—'}</span>
          {asOf && (
            <>
              <span aria-hidden className="text-border">·</span>
              <span className="text-warning">历史回看</span>
            </>
          )}
        </>
      )}
      actions={(
        <>
          {asOf && (
            <Button size="sm" variant="ghost" onClick={() => patch({ as_of: null })} title="回到最新交易日">
              回到最新
            </Button>
          )}
          <DateInput value={asOf} onChange={v => patch({ as_of: v || null })} ariaLabel="选择交易日" />
          <Button
            size="sm"
            variant="outline"
            icon={RefreshCw}
            onClick={() => q.refetch()}
            disabled={q.isFetching}
            title="刷新（服务端有 60 秒缓存）"
          />
        </>
      )}
    >
      {q.isLoading ? (
        <div className="py-16 text-center text-[12px] text-muted">正在读取今日战场…</div>
      ) : q.isError ? (
        <Callout tone="danger" title="接口读取失败">
          后端未响应或数据目录不可读。先点「刷新」重试；持续失败请检查后端日志。
        </Callout>
      ) : !data || data.state !== 'ok' ? (
        <Callout tone="warn" title="当日没有可用的行情分区">
          选一个交易日再试，或先在「数据」页同步日 K。
        </Callout>
      ) : (
        <div className="space-y-6">
          <Verdict data={data} onOpen={setPreview} />

          <section>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-baseline gap-2">
                <h3 className="text-[14px] font-semibold text-foreground">战场榜</h3>
                <span className="text-[10px] text-muted">
                  按「{SORTS.find(s => s.key === sortKey)!.label}」排序 · 点行展开梯队
                </span>
              </div>
              <Segmented
                size="sm"
                items={SORTS.map(s => ({ key: s.key, label: s.label }))}
                value={sortKey}
                onChange={k => patch({ sort: k === 'n' ? null : k })}
              />
            </div>

            <div className="mt-2 rounded-card border border-border bg-surface/40 px-3">
              <div className="hidden grid-cols-[24px_minmax(0,1.2fr)_repeat(4,minmax(0,0.7fr))_16px] gap-x-3 border-b border-border/70 py-1.5 text-[10px] tracking-[0.08em] text-muted sm:grid">
                <span>#</span>
                <span>战场 / 别名</span>
                <span className="text-right">最高板</span>
                <span className="text-right">首封中位</span>
                <span className="text-right">成交额</span>
                <span className="text-right">游资净买{data.lhb.trade_date ? ` ${data.lhb.trade_date.slice(5)}` : ''}</span>
                <span />
              </div>

              {sorted.length === 0 ? (
                <div className="py-10 text-center text-[12px] text-muted">
                  今天没有满足「同题材 ≥ 2 只涨停」的战场：{data.summary.eligible} 只可炒涨停全是散兵。
                </div>
              ) : (
                sorted.map((bf, i) => (
                  <BattlefieldRow
                    key={bf.key}
                    bf={bf}
                    rank={i + 1}
                    open={isOpen(bf.key)}
                    onToggle={() => setOpen(o => ({ ...o, [bf.key]: !isOpen(bf.key) }))}
                    onOpenStock={setPreview}
                  />
                ))
              )}
            </div>

            {unassignedTop.length > 0 && (
              <div className="mt-2">
                <button
                  type="button"
                  onClick={() => setUnassignedOpen(v => !v)}
                  className="flex items-center gap-1.5 text-[10px] text-muted hover:text-secondary"
                >
                  <ChevronDown size={12} className={cn('transition-transform', unassignedOpen && 'rotate-180')} />
                  未归属 {data.summary.unassigned} 只（没有第二只同题材涨停的散兵）
                  {unassignedTop[0] && (
                    <span className="text-secondary">
                      · 最高 {unassignedTop[0].boards} 板 {unassignedTop[0].name}
                    </span>
                  )}
                </button>
                {unassignedOpen && (
                  <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1 rounded-card border border-border/70 bg-elevated/20 px-3 py-2">
                    {unassignedTop.map(s => (
                      <button
                        key={s.symbol}
                        type="button"
                        onClick={() => setPreview(s.symbol)}
                        className="inline-flex items-baseline gap-1 text-[11px]"
                      >
                        <span className="text-secondary hover:text-foreground">{s.name}</span>
                        <span className="font-mono tabular-nums text-muted">{s.boards}板</span>
                        <span className={cn('font-mono tabular-nums', toneOf(s.change_pct))}>
                          {fmtPct(s.change_pct)}
                        </span>
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}
          </section>

          <SeatBoard data={data} onOpen={setPreview} />

          <LuStrip lu={luQ.data} asOf={data.as_of} />

          <MethodPanel data={data} />
        </div>
      )}

      <StockPreviewDialog symbol={preview} triggerInfo={null} onClose={() => setPreview(null)} />
    </PageFrame>
  )
}
