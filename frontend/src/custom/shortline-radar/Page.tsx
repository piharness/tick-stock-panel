/**
 * 短线雷达 —— 今天的钱在哪条题材里打。
 *
 * 口径（第十三/十四版）不变：题材只由个股自己的涨停原因定义，不传播、不猜。
 * 第十七版（2026-12-04）只改「看不看得懂」：
 *
 *   1. **一屏两个问题**：左边「今天钱在哪」，右边「候选项有没有过证据闸门」。
 *      买点卡此前在页面最底部；地图与候选分开摆，但都在首屏。卡上的「能不能
 *      动手」必须读决策凭证，不能由 `status=ready` 推出来。
 *   2. **战场从表格行改成卡片**：每张卡自带两个数据形状 —— 板高分布（几只是 1 板、
 *      几只 4 板以上）与首封时间带（09:25–15:00，午休不占宽度）。它们回答
 *      「这条题材是广度扩散还是独苗高标」「是竞价一字还是尾盘偷袭」，这两件事
 *      在原来的 10px 表格行里读不出来。
 *   3. **一个闭口条**：可炒涨停 = 战场 + 孤证 + 无原因，画成 3px 堆叠条，
 *      比一句话更容易核对。
 *   4. 口径折进 <details>：参考材料不占首屏，但仍留在 DOM 里可搜。
 *
 * 视觉只表达已有字段，不新造指标：板高来自 members[].boards，首封来自
 * members[].first_seal（缺失就不画点），闭口三个数来自 summary。
 *
 * 角色（龙头/先锋/中军/后排）是当日盘口的描述，不是预测：全样本首板后买入
 * 20 日超额 −1.85%（t −15.94）。历史研究里 LU-3 是唯一有正期望的候选；
 * 实盘凭证未过闸门前，它只作观察，不叫「买点」。
 */
import { useMemo, useState, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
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
  Badge, Button, Callout, PageFrame, SectionHeading, Segmented, StatStrip,
} from '@/components/ui'
import { DateInput } from '@/components/DateInput'
import { StockPreviewDialog } from '@/components/StockPreviewDialog'
import { SHORTLINE_RADAR_PAGE_SUBTITLE, SHORTLINE_RADAR_PAGE_TITLE } from './meta'
import { LU_STUDY } from './luBuyPoint'
import { SEAL_TIMING } from './sealTiming'

// ===== 排序键：四个都必须是卡里能看见的值 =====
type SortKey = 'n' | 'boards' | 'amount' | 'hm'

const SORTS: { key: SortKey; label: string }[] = [
  { key: 'n', label: '原因只数' },
  { key: 'boards', label: '最高板' },
  { key: 'amount', label: '成交额' },
  { key: 'hm', label: '游资买入' },
]

function sortValue(b: FieldBattlefield, k: SortKey): number {
  if (k === 'boards') return b.max_boards
  if (k === 'amount') return b.amount
  if (k === 'hm') return b.hm_buy ?? Number.NEGATIVE_INFINITY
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

/** 连板越高风险越递增：1 板中性、2/3 板琥珀、4 板以上红。与 boardChip 同源。 */
function boardBar(boards: number): string {
  if (boards >= 4) return 'bg-danger'
  if (boards === 3) return 'bg-warning'
  if (boards === 2) return 'bg-warning/60'
  return 'bg-secondary/40'
}

function sealDot(boards: number): string {
  if (boards >= 4) return 'bg-danger'
  if (boards === 3) return 'bg-warning'
  if (boards === 2) return 'bg-warning/70'
  return 'bg-secondary/50'
}

/** 题材分层的语气：常青用正文色（最稳），中期次要，事件用警示色（次日存活 14.5%）。 */
function tierTone(tier: 'evergreen' | 'mid' | 'event'): string {
  if (tier === 'evergreen') return 'text-foreground'
  if (tier === 'mid') return 'text-secondary'
  return 'text-warning'
}

const ROLE_LABEL: Record<FieldStock['role'], string> = {
  leader: '龙头',
  vanguard: '先锋',
  rear: '后排',
}

const LIMIT_TYPE: Record<string, string> = { 一字板: '一字', T字板: 'T字', 换手板: '换手' }

// ======================================================================
// 首封时间带：09:25 → 15:00，午休（11:30–13:00）不占宽度
// ======================================================================
const SEAL_OPEN = 9 * 60 + 25
const SEAL_CLOSE = 15 * 60 - 90 // 剔除 90 分钟午休后的「交易分钟」

/**
 * 把 "HH:MM" 映射到 0–1。用**交易分钟**而不是墙上时钟：
 * 否则 11:30 与 13:00 之间会凭空多出 90 分钟空白，把「午后第一波」画成「下午很晚」。
 */
function sealRatio(t: string | null | undefined): number | null {
  if (!t) return null
  const m = /^(\d{1,2}):(\d{2})$/.exec(t.trim())
  if (!m) return null
  let mins = Number(m[1]) * 60 + Number(m[2])
  if (mins > 11 * 60 + 30) mins -= 90
  const ratio = (mins - SEAL_OPEN) / (SEAL_CLOSE - SEAL_OPEN)
  return Math.min(1, Math.max(0, ratio))
}

function SealBand({ bf }: { bf: FieldBattlefield }) {
  const pts = bf.members
    .map(m => ({ m, r: sealRatio(m.first_seal) }))
    .filter((p): p is { m: FieldStock; r: number } => p.r != null)
    .sort((a, b) => a.r - b.r)
  const medianX = sealRatio(bf.first_seal_median)
  const first = pts[0]?.m.first_seal ?? null
  const last = pts[pts.length - 1]?.m.first_seal ?? null

  if (pts.length === 0) {
    return <div className="mt-1 text-[10px] text-muted">首封时间缺失（当日分钟分区未落盘）</div>
  }

  return (
    <div data-testid={`seal-band-${bf.key}`}>
      <div className="flex items-baseline justify-between gap-2">
        <span className="text-[10px] tracking-[0.08em] text-muted">首封中位</span>
        <span className="truncate font-mono text-[10px] tabular-nums text-secondary">
          {bf.first_seal_median ?? '—'}
          <span className="ml-1.5 text-muted">范围 {first === last ? first : `${first}–${last}`}</span>
        </span>
      </div>
      <div className="relative mt-1 h-[22px] rounded-[2px] bg-elevated/40">
        <span className="absolute inset-x-0 bottom-0 h-px bg-border" />
        {/* 早封 / 尾盘是次日溢价的断点，用全高分界线；午休仍是短刻度 */}
        {[sealRatio('10:00'), sealRatio('14:00')].map((r, i) => (
          <span
            key={i}
            aria-hidden
            className="absolute bottom-0 top-0 w-px bg-border"
            style={{ left: `${(r ?? 0) * 100}%` }}
          />
        ))}
        <span
          aria-hidden
          className="absolute bottom-0 h-[3px] w-px bg-border"
          style={{ left: `${(sealRatio('11:30') ?? 0) * 100}%` }}
        />
        {medianX != null && (
          <span
            aria-hidden
            className="absolute bottom-0 top-0 w-px bg-accent/50"
            style={{ left: `${medianX * 100}%` }}
            title={`首封中位 ${bf.first_seal_median}`}
          />
        )}
        {pts.map((p, i) => (
          <span
            key={p.m.symbol}
            data-seal-dot
            className={cn(
              'absolute h-[5px] w-[5px] -translate-x-1/2 rounded-full ring-2 ring-surface',
              sealDot(p.m.boards),
            )}
            style={{ left: `${p.r * 100}%`, bottom: `${2 + (i % 3) * 6}px` }}
            title={`${p.m.name ?? p.m.symbol} · ${p.m.first_seal} 封 · ${p.m.boards} 板`}
          />
        ))}
      </div>
      {/* 三段次日溢价：首封是唯一带溢价梯度的结构量（毛读数，含容量锁见口径） */}
      <div className="mt-0.5 flex justify-between font-mono text-[10px] tabular-nums">
        <span className="text-secondary">早封 {SEAL_TIMING.early.ret}</span>
        <span className="text-secondary">午盘 {SEAL_TIMING.midday.ret}</span>
        <span className="text-muted">尾盘 {SEAL_TIMING.late.ret}</span>
      </div>
      <div className="mt-0 flex justify-between font-mono text-[10px] tabular-nums text-muted">
        <span>09:25</span>
        <span>10:00</span>
        <span>14:00</span>
        <span>15:00</span>
      </div>
      <span className="sr-only">
        首封时间 {first} 到 {last}，中位 {bf.first_seal_median ?? '未知'}
      </span>
    </div>
  )
}

// ======================================================================
// 板高分布：四根柱，回答「广度扩散还是独苗高标」
// ======================================================================
const LADDER = [
  { label: '1板', tone: boardBar(1) },
  { label: '2板', tone: boardBar(2) },
  { label: '3板', tone: boardBar(3) },
  { label: '4+', tone: boardBar(4) },
]

function BoardLadder({ bf }: { bf: FieldBattlefield }) {
  const counts = [0, 0, 0, 0]
  for (const m of bf.members) {
    counts[Math.min(3, Math.max(0, m.boards - 1))] += 1
  }
  const max = Math.max(1, ...counts)
  return (
    <div className="mt-1 flex items-end gap-1.5" data-testid={`ladder-${bf.key}`}>
      {counts.map((c, i) => (
        <div
          key={LADDER[i].label}
          className="flex w-6 flex-col items-center gap-[3px]"
          title={`${LADDER[i].label} ${c} 只`}
        >
          <span className={cn('font-mono text-[10px] leading-none tabular-nums', c === 0 ? 'text-muted/40' : 'text-secondary')}>
            {c}
          </span>
          <span className="relative block h-[20px] w-3.5">
            <span
              className={cn('absolute inset-x-0 bottom-0 rounded-[1px]', LADDER[i].tone, c === 0 && 'opacity-0')}
              style={{ height: `${Math.max(2, Math.round((c / max) * 20))}px` }}
            />
          </span>
          <span className="text-[10px] leading-none text-muted">{LADDER[i].label}</span>
        </div>
      ))}
    </div>
  )
}

// ======================================================================
// 角色：与下方名单共用同一组列宽，三行排开 —— 比三列并排更省横向空间，
// 也让「龙头 → 先锋 → 中军」天然带一点先后顺序。
// ======================================================================
function RoleLine({
  role, hint, stock, extra, onOpen,
}: {
  role: string
  hint: string
  stock: FieldStock | null
  extra?: ReactNode
  onOpen: (s: string) => void
}) {
  return (
    <div className="flex min-w-0 flex-wrap items-baseline gap-x-1.5 gap-y-0.5 border-b border-border/40 py-1 last:border-b-0">
      <span className="w-7 shrink-0 text-[10px] text-muted">{role}</span>
      <span className="w-[4.25rem] shrink-0 truncate text-[10px] text-muted/80">{hint}</span>
      {stock ? (
        <>
          <button
            type="button"
            onClick={() => onOpen(stock.symbol)}
            title={stock.reason ?? stock.name ?? stock.symbol}
            className="w-24 shrink-0 truncate text-left text-[13px] font-medium leading-[1.4] text-foreground hover:text-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
          >
            {stock.name ?? stock.symbol}
          </button>
          <span className={cn('w-9 shrink-0 rounded-chip border px-1 text-center font-mono text-[10px] tabular-nums', boardChip(stock.boards))}>
            {stock.boards}板
          </span>
          <span className="w-14 shrink-0 font-mono text-[10px] tabular-nums text-muted">
            {stock.first_seal ? `${stock.first_seal} 封` : '—'}
          </span>
          <span className={cn('w-14 shrink-0 text-right font-mono text-[10px] tabular-nums', toneOf(stock.change_pct))}>
            {fmtPct(stock.change_pct)}
          </span>
          <span className="hidden w-20 shrink-0 text-right font-mono text-[10px] tabular-nums text-secondary sm:block">
            成交 {fmtAbs(stock.amount)}
          </span>
          {extra}
        </>
      ) : (
        <span className="text-[11px] text-muted">—</span>
      )}
    </div>
  )
}

function midAsStock(mid: NonNullable<FieldBattlefield['mid']>): FieldStock {
  return {
    symbol: mid.symbol, name: mid.name, boards: mid.boards,
    change_pct: mid.change_pct, amount: mid.amount, turnover_rate: null,
    mcap: mid.mcap, first_seal: null, opens: 0, first_lu_date: null,
    hm_net: null, hm_buy: null, hm_seats: [], reason: null, limit_type: null,
    seal_amount: null, token: null, role: 'rear',
  }
}

// ======================================================================
// 名单行
// ======================================================================
function MemberRow({ m, onOpen }: { m: FieldStock; onOpen: (s: string) => void }) {
  return (
    <div className="border-b border-border/40 py-1 last:border-b-0">
      <div className="flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5">
        <span className="w-7 shrink-0 text-[10px] text-muted">{ROLE_LABEL[m.role]}</span>
        <button
          type="button"
          onClick={() => onOpen(m.symbol)}
          className="w-20 shrink-0 truncate text-left text-[11px] text-foreground hover:text-accent"
          title={m.reason ?? undefined}
        >
          {m.name ?? m.symbol}
        </button>
        <span className={cn('w-9 shrink-0 rounded-chip border px-1 text-center font-mono text-[10px] tabular-nums', boardChip(m.boards))}>
          {m.boards}板
        </span>
        {/* 板型常驻 sm+：条件渲染会让后面的列左右错位 */}
        <span
          className={cn(
            'hidden w-9 shrink-0 rounded-chip border px-1 text-center font-mono text-[10px] sm:block',
            m.limit_type === '一字板'
              ? 'border-danger/35 bg-danger/10 text-danger'
              : m.limit_type === 'T字板'
                ? 'border-warning/35 bg-warning/10 text-warning'
                : 'border-border/60 bg-elevated/40 text-muted',
          )}
          title={m.limit_type ?? '板型未知'}
        >
          {m.limit_type ? LIMIT_TYPE[m.limit_type] ?? m.limit_type : '—'}
        </span>
        <span className="w-14 shrink-0 font-mono text-[10px] tabular-nums text-muted">
          {m.first_seal ? `${m.first_seal} 封` : '—'}
        </span>
        <span className={cn('w-14 shrink-0 text-right font-mono text-[10px] tabular-nums', toneOf(m.change_pct))}>
          {fmtPct(m.change_pct)}
        </span>
        <span className="hidden w-16 shrink-0 text-right font-mono text-[10px] tabular-nums text-secondary sm:block">
          {fmtAbs(m.amount)}
        </span>
        <span className={cn('hidden w-16 shrink-0 text-right font-mono text-[10px] tabular-nums sm:block', toneOf(m.hm_net))}>
          {m.hm_net == null ? '—' : fmtYi(m.hm_net, 2)}
        </span>
      </div>
      {/* 原因单独占一行：挤在列里只能显示 3 个字，等于没写 */}
      {m.reason && (
        <div className="mt-0.5 truncate pl-7 text-[10px] leading-[1.5] text-muted" title={m.reason}>
          <span className="mr-1 text-muted/60">原因</span>
          {m.reason}
        </div>
      )}
    </div>
  )
}

// ======================================================================
// 战场卡
// ======================================================================
function BattlefieldCard({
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
    <article
      data-testid={`battlefield-${bf.key}`}
      className={cn(
        'group overflow-hidden rounded-card border bg-surface/60 transition-colors',
        open ? 'border-border' : 'border-border/80 hover:border-accent/30',
      )}
    >
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={open}
        className="block w-full px-3 pb-2 pt-2.5 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent/40"
      >
        <span className="flex items-start gap-2.5">
          <span className="mt-px shrink-0 font-mono text-[14px] leading-[1.4] tabular-nums text-muted">
            {String(rank).padStart(2, '0')}
          </span>
          <span className="min-w-0 flex-1">
            <span className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
              <span className="text-[14px] font-semibold leading-[1.4] text-foreground">{bf.name}</span>
              {bf.tokens.length > 1 && (
                <span className="truncate font-mono text-[10px] tabular-nums text-muted">
                  {bf.tokens.filter(t => t !== bf.name).slice(0, 3).join(' / ')}
                </span>
              )}
              {bf.history ? (
                <span className={cn('text-[10px]', tierTone(bf.history.tier))}>
                  {bf.history.tier_label} {bf.history.formed_days}天/{bf.history.segments}段
                </span>
              ) : bf.theme_age != null ? (
                <span className="text-[10px] text-muted">
                  本轮 {bf.age_capped ? `≥${bf.theme_age}` : `第 ${bf.theme_age}`} 天
                </span>
              ) : null}
            </span>
            <span className="mt-1 flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-[10px] text-muted">
              <span className="font-mono tabular-nums">{bf.n_limit_up} 只有原因</span>
              {bf.ge2 > 0 && (
                <>
                  <span aria-hidden className="text-border">·</span>
                  <span className="font-mono tabular-nums">{bf.ge2} 只 2 板以上</span>
                </>
              )}
              {bf.n_linked > 0 && (
                <>
                  <span aria-hidden className="text-border">·</span>
                  <span className="font-mono tabular-nums text-warning">疑似扩散 {bf.n_linked}（仅概念）</span>
                </>
              )}
              {bf.related.length > 0 && (
                <>
                  <span aria-hidden className="text-border">·</span>
                  <span className="truncate">常一起说 {bf.related.map(r => r.name).join(' / ')}</span>
                </>
              )}
            </span>
          </span>
          <span className={cn('shrink-0 rounded-chip border px-1.5 font-mono text-[11px] tabular-nums', boardChip(bf.max_boards))}>
            最高 {bf.max_boards} 板
          </span>
          <ChevronDown
            size={14}
            className={cn('mt-0.5 shrink-0 text-muted transition-transform duration-200', open && 'rotate-180')}
          />
        </span>
      </button>

      <div className="px-3 pb-2.5">
        <div className="grid grid-cols-1 gap-x-5 gap-y-2 border-t border-border/60 pt-2 sm:grid-cols-[112px_minmax(0,1fr)]">
          <div>
            <div className="text-[10px] tracking-[0.08em] text-muted">板高分布</div>
            <BoardLadder bf={bf} />
          </div>
          <div className="min-w-0">
            <SealBand bf={bf} />
          </div>
        </div>

        <div className="mt-2 border-t border-border/60 pt-1">
          <RoleLine role="龙头" hint="板数最高" stock={leader} onOpen={onOpenStock} />
          <RoleLine role="先锋" hint="首封最早" stock={vanguard} onOpen={onOpenStock} />
          <RoleLine
            role="中军"
            hint="成交额最大"
            stock={mid ? midAsStock(mid) : null}
            onOpen={onOpenStock}
            extra={mid?.via === 'concept' ? <span className="text-[10px] text-warning">（仅概念）</span> : null}
          />
        </div>

        <div className="mt-2 flex flex-wrap items-baseline gap-x-3 gap-y-1 border-t border-border/60 pt-1.5 text-[10px] text-muted">
          <span>
            成交额 <span className="font-mono tabular-nums text-secondary">{fmtAbs(bf.amount)}</span>
          </span>
          <span>
            游资买入{' '}
            <span className={cn('font-mono tabular-nums', toneOf(bf.hm_buy))}>
              {bf.hm_buy ? fmtYi(bf.hm_buy, 2) : '—'}
            </span>
            {bf.hm_stocks > 0 && <span className="ml-1 text-muted/80">（{bf.hm_stocks} 只上榜）</span>}
          </span>
          <span>
            净买{' '}
            <span className={cn('font-mono tabular-nums', toneOf(bf.hm_net))}>
              {bf.hm_net != null ? fmtYi(bf.hm_net, 2) : '—'}
            </span>
          </span>
        </div>
      </div>

      {open && (
        <div className="border-t border-border/60 px-3 pb-3 pt-2">
          {bf.history && (
            <div className="flex flex-wrap items-baseline gap-x-1.5 gap-y-1 text-[10px] text-muted">
              <span className="tracking-[0.08em]">题材历史</span>
              <span className={cn('font-mono tabular-nums', tierTone(bf.history.tier))}>
                {bf.history.tier_label}
              </span>
              <span aria-hidden className="text-border">·</span>
              <span className="font-mono tabular-nums">
                成型 {bf.history.formed_days} 天 / {bf.history.segments} 段
              </span>
              <span aria-hidden className="text-border">·</span>
              <span className="font-mono tabular-nums">最长一段 {bf.history.max_run} 天</span>
              {bf.history.next_day != null && (
                <>
                  <span aria-hidden className="text-border">·</span>
                  <span>
                    同类次日仍成型{' '}
                    <span className="font-mono tabular-nums text-foreground">
                      {(bf.history.next_day * 100).toFixed(1)}%
                    </span>
                  </span>
                </>
              )}
              <span className="text-muted/80">
                （walk-forward 样本外 · 全类均值
                {bf.history.window_days ? ` · 窗口 ${bf.history.window_days} 天` : ''}）
              </span>
            </div>
          )}

          <div className="mt-2">
            <div className="flex items-baseline justify-between gap-2">
              <span className="text-[10px] tracking-[0.08em] text-muted">战场名单（全部有涨停原因）</span>
              <span className="font-mono text-[10px] tabular-nums text-muted">{bf.members.length} 只</span>
            </div>
            {/* 列宽与 MemberRow 共用同一组 w-*，否则表头会飘到右边 */}
            <div className="mt-1 hidden items-baseline gap-x-1.5 border-b border-border/50 pb-0.5 text-[10px] text-muted sm:flex">
              <span className="w-7 shrink-0">角色</span>
              <span className="w-20 shrink-0">名称</span>
              <span className="w-9 shrink-0 text-center">板</span>
              <span className="w-9 shrink-0">板型</span>
              <span className="w-14 shrink-0">首封</span>
              <span className="w-14 shrink-0 text-right">涨跌</span>
              <span className="w-16 shrink-0 text-right">成交</span>
              <span className="w-16 shrink-0 text-right">游资净买</span>
            </div>
            <div className="mt-0.5">
              {bf.members.map(m => <MemberRow key={m.symbol} m={m} onOpen={onOpenStock} />)}
            </div>
          </div>

          {bf.n_linked > 0 && (
            <div className="mt-2 border-t border-border/60 pt-2 text-[10px] leading-[1.6] text-muted">
              <span className="text-warning">疑似扩散 {bf.n_linked} 只</span>
              ：与战场里 ≥2 只票共享窄概念、但
              <strong className="font-medium text-secondary">没有</strong>
              涨停原因，不计入上面的任何数字。
            </div>
          )}

          {bf.aliases.length > 0 && (
            <div className="mt-1.5 flex flex-wrap items-baseline gap-x-2 gap-y-1 text-[10px] text-muted">
              <span className="shrink-0 tracking-[0.08em]">同花顺概念</span>
              {bf.aliases.map(a => (
                <span key={a.name} className="rounded-chip border border-border/70 bg-elevated/40 px-1.5 py-0.5 text-secondary">
                  {a.name}
                  <span className="ml-1 font-mono tabular-nums text-muted">{a.overlap}</span>
                </span>
              ))}
            </div>
          )}
        </div>
      )}
    </article>
  )
}

// ======================================================================
// 今日判定
// ======================================================================
function Verdict({ data }: { data: ShortlineFieldData }) {
  const s = data.summary
  const top = data.battlefields[0] ?? null
  const lag = Boolean(data.lhb.trade_date && data.as_of && data.lhb.trade_date !== data.as_of)
  const coverage = s.eligible > 0 ? Math.round((s.reason_stocks / s.eligible) * 100) : 0

  const hero = top ? `今天钱在「${top.name}」` : '今天没有成形的题材'
  const leader = top?.leader
  const heroSub = top
    ? [
        `${top.n_limit_up} 只有涨停原因`,
        `最高 ${top.max_boards} 板`,
        `成交 ${fmtAbs(top.amount)}`,
        leader ? `龙头 ${leader.name ?? leader.symbol}${leader.first_seal ? ` ${leader.first_seal} 封` : ''}` : null,
      ].filter(Boolean).join(' · ')
    : `${s.eligible} 只可炒涨停里，只有 ${s.reason_stocks} 只有涨停原因`

  const closure = [
    { key: '战场', v: s.theme_stocks, cls: 'bg-foreground/65' },
    { key: '孤证', v: s.singleton_stocks, cls: 'bg-secondary/30' },
    { key: '无原因', v: s.unlabeled, cls: 'bg-warning/70' },
  ]
  const total = Math.max(1, s.eligible)

  return (
    <div className="min-w-0">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1 text-[10px] text-muted">
        <span className="tracking-[0.08em]">今日判定</span>
        <span className="font-mono tabular-nums">{data.as_of ?? '—'}</span>
        {data.prev_as_of && (
          <>
            <span aria-hidden className="text-border">·</span>
            <span className="font-mono tabular-nums">上一日 {data.prev_as_of}</span>
          </>
        )}
      </div>

      <div className="mt-1 flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h2 className="text-[22px] font-semibold leading-tight tracking-[-0.01em] text-foreground">
          {hero}
        </h2>
        <span className="font-mono text-[11px] tabular-nums text-muted">{heroSub}</span>
      </div>

      <StatStrip
        className="mt-3"
        divider
        items={[
          {
            label: '涨停 / 可炒',
            value: `${s.limit_up} / ${s.eligible}`,
            sub: `封板率 ${s.seal_rate == null ? '—' : `${s.seal_rate}%`}（炸板 ${s.broken}）`,
          },
          {
            label: '有涨停原因',
            value: `${s.reason_stocks}`,
            sub: (
              <>
                <span className="flex flex-wrap items-baseline gap-x-2">
                  {closure.map(c => (
                    <span key={c.key}>
                      {c.key}{' '}
                      <span className="font-mono tabular-nums text-secondary">{c.v}</span>
                    </span>
                  ))}
                </span>
                <span
                  className="mt-1 flex h-[3px] gap-px overflow-hidden rounded-full bg-elevated"
                  title={`可炒涨停 ${s.eligible} = 战场 ${s.theme_stocks} + 孤证 ${s.singleton_stocks} + 无原因 ${s.unlabeled}`}
                >
                  {closure.map(c => (
                    c.v > 0 ? <span key={c.key} className={c.cls} style={{ width: `${(c.v / total) * 100}%` }} /> : null
                  ))}
                </span>
              </>
            ),
          },
          {
            label: '最高连板',
            value: `${s.max_boards} 板`,
            sub: `2 板以上 ${s.ge2} 只`,
          },
          {
            label: '首封中位',
            value: s.first_seal_median ?? '—',
            sub: '全部可炒涨停的首次封板时刻',
          },
        ]}
      />

      <p className="mt-2 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-[10px] text-muted">
        <span className="font-mono tabular-nums">
          有原因 {coverage}%（{s.reason_stocks}/{s.eligible} 只可炒）
        </span>
        <span className="text-warning">没有原因就不归属 —— 不猜。</span>
      </p>

      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-border/60 pt-1.5 text-[10px] text-muted">
        <span className="tracking-[0.08em]">龙虎榜 {data.lhb.trade_date ?? '无数据'}</span>
        {lag && <span className="text-warning">滞后于行情日（盘后披露，不是今天的钱）</span>}
        <span aria-hidden className="text-border">·</span>
        <span className="font-mono tabular-nums">
          {s.hm_seats} 席 · 净买 {fmtYi(s.hm_net)} · 毛买 {fmtYi(s.hm_buy)}
        </span>
        <span aria-hidden className="text-border">·</span>
        <span className="font-mono tabular-nums">覆盖 {s.hm_stocks} 只</span>
      </div>
    </div>
  )
}

// ======================================================================
// 首屏右侧：候选清单 + 决策凭证。「买点」只在凭证三轴通过时出现。
// ======================================================================
function LuCard({ lu, asOf, browsing }: {
  lu: DecisionLuCandidates | undefined
  asOf: string | null
  browsing: boolean
}) {
  const ready = lu?.status === 'ready'
  const names = (lu?.rows ?? []).map(r => r.name).filter(Boolean)
  const cert = lu?.certificate
  const actionable = !browsing && cert?.actionable === true
  const title = actionable ? '明日买点' : browsing ? 'LU 历史清单' : 'LU 观察清单'
  const bar = actionable ? 'before:bg-accent'
    : cert?.evidence.status === 'KILL' ? 'before:bg-danger' : 'before:bg-warning'
  return (
    <aside
      data-testid="lu-buy-point"
      className={cn(
        'relative overflow-hidden rounded-card border border-border bg-surface/70 px-3 py-2.5 before:absolute before:inset-y-0 before:left-0 before:w-[2px] before:content-[\'\']',
        bar,
      )}
    >
      <div className="flex items-baseline justify-between gap-2">
        <span className="text-label font-medium tracking-[0.08em] text-muted">{title}</span>
        <span className="font-mono text-[10px] tabular-nums text-muted">LU-3 · 涨停次日砸盘反转</span>
      </div>

      {cert ? (
        <div className="mt-1.5">
          <Badge tone={actionable ? 'ok'
            : cert.evidence.status === 'KILL' ? 'danger' : 'warn'} variant="dot">
            {actionable ? '三轴通过' : '未通过闸门'}
          </Badge>
          <p className="mt-1 text-label leading-[1.6] text-muted">{cert.reason}</p>
        </div>
      ) : (
        <p className="mt-1 text-label leading-[1.6] text-warning">
          凭证未生成：按未验证处理，不构成可执行动作。
        </p>
      )}

      <div className="mt-1.5 flex flex-wrap items-baseline gap-x-2 gap-y-1">
        {ready ? (
          <>
            <span className="font-mono text-[14px] font-semibold tabular-nums text-accent">
              {actionable ? lu!.n_rows : `观察 ${lu!.n_rows}`} 只
            </span>
            <span className="text-[11px] text-secondary">
              次一交易日 <span className="font-mono tabular-nums text-foreground">{lu!.entry_date ?? '开盘'}</span>
            </span>
          </>
        ) : (
          <span className="text-[11px] leading-[1.5] text-secondary">
            {lu == null
              ? '清单未取到'
              : lu.status === 'skipped_not_closed'
                ? `今日（${asOf ?? '—'}）尚未收盘，清单在收盘后生成`
                : '今日无信号：T+1 没有出现日内 ≤ −5% 的换手板'}
          </span>
        )}
      </div>

      {ready && (
        <>
          <div className="mt-1 text-[10px] leading-[1.6] text-muted">
            开盘 ≤ 挂单限价才成交（封板买不到，一字板已排除）
          </div>
          <div className="mt-1.5 flex flex-wrap gap-1">
            {names.length === 0
              ? <span className="text-[10px] text-muted">—</span>
              : names.slice(0, 8).map(n => (
                  <span key={n} className="rounded-chip border border-border/70 bg-elevated/50 px-1.5 py-0.5 text-[10px] text-secondary">
                    {n}
                  </span>
                ))}
            {names.length > 8 && (
              <Link
                to="/decisions"
                className="px-1 py-0.5 text-[10px] text-accent hover:underline"
                title={names.slice(8).join(' / ')}
              >
                还有 {names.length - 8} 只 → 决策账本
              </Link>
            )}
          </div>
        </>
      )}

      <div className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1 border-t border-border/60 pt-2 text-[10px] text-muted">
        <span>日超额 <span className="font-mono tabular-nums text-secondary">{LU_STUDY.excessPct}</span></span>
        <span>t <span className="font-mono tabular-nums text-secondary">{LU_STUDY.t}</span></span>
        <span>代价 p10 <span className="font-mono tabular-nums text-warning">{LU_STUDY.mddP10}</span></span>
        <span><span className="font-mono tabular-nums text-secondary">{LU_STUDY.window}</span> {LU_STUDY.years} 年正</span>
      </div>

      <p className="mt-1.5 text-[10px] leading-[1.6] text-muted">
        毛读数，不含冲击成本；题材与角色是地图，不是买点。
      </p>
    </aside>
  )
}

// ======================================================================
// 未归队：孤证 + 无原因
// ======================================================================
function Unassigned({ data, onOpen }: { data: ShortlineFieldData; onOpen: (s: string) => void }) {
  // 默认落在有内容的那一单：涨停池覆盖全天时「未归因」是 0，默认停在空列表很怪
  const [picked, setPicked] = useState<'none' | 'single' | null>(null)
  const none = data.unlabeled
  const single = data.singletons
  const tab = picked ?? (none.length > 0 ? 'none' : 'single')
  const list = tab === 'none' ? none : single

  return (
    <section>
      <SectionHeading
        title="未归队"
        lead="没有可用的涨停原因（未披露，或全是财报/回购这类噪声词）就不归属；有原因但同族只有一只，是孤证。两张单子都不进战场统计。"
        right={(
          <Segmented
            size="sm"
            items={[
              { key: 'none', label: '未归因', count: none.length },
              { key: 'single', label: '孤证', count: single.length },
            ]}
            value={tab}
            onChange={k => setPicked(k as 'none' | 'single')}
          />
        )}
      />
      {list.length === 0 ? (
        <div className="py-6 text-center text-[11px] text-muted">这一类为空。</div>
      ) : (
        <div className="mt-1 grid grid-cols-1 gap-x-6 sm:grid-cols-2 xl:grid-cols-3">
          {list.map(item => (
            <button
              key={item.symbol}
              type="button"
              onClick={() => onOpen(item.symbol)}
              className="flex min-w-0 items-baseline gap-1.5 border-b border-border/40 py-1 text-left transition-colors hover:bg-elevated/30"
              title={item.reason ?? undefined}
            >
              <span className="w-9 shrink-0 rounded-chip border border-border/70 bg-elevated/40 px-1 text-center font-mono text-[10px] tabular-nums text-muted">
                {item.boards}板
              </span>
              <span className="shrink-0 text-[11px] text-secondary hover:text-foreground">{item.name}</span>
              {'token' in item ? (
                <span className="shrink-0 rounded-chip border border-border/70 bg-elevated/40 px-1 text-[10px] text-secondary">
                  {item.token}
                </span>
              ) : (
                <span className="min-w-0 flex-1 truncate text-[10px] text-muted">
                  {item.concepts.slice(0, 3).join(' / ')}
                </span>
              )}
            </button>
          ))}
        </div>
      )}
      <p className="mt-2 text-[10px] leading-[1.6] text-muted">
        「未归因」不是「没有故事」，是这一天没有披露可用的涨停原因（涨停池缺该日、龙虎榜只覆盖上榜股）。
        把它归到某个题材需要猜——三种猜法都在留出法上失败（见口径）。
      </p>
    </section>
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
      <div className="mt-1 grid grid-cols-1 gap-x-8 sm:grid-cols-2">
        {data.seats.map(s => (
          <div key={s.name} className="border-b border-border/50 py-1.5">
            <div className="flex items-baseline gap-2">
              <span className="min-w-0 flex-1 truncate text-[13px] font-medium text-foreground">{s.name}</span>
              <span className="shrink-0 font-mono text-[10px] tabular-nums text-muted">{s.n} 只</span>
              <span className={cn('w-20 shrink-0 text-right font-mono text-[13px] font-medium tabular-nums', toneOf(s.net))}>
                {fmtYi(s.net, 2)}
              </span>
            </div>
            <div className="mt-0.5 flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-[10px] text-muted">
              {s.rows.map(r => (
                <button
                  key={r.symbol}
                  type="button"
                  onClick={() => onOpen(r.symbol)}
                  className="hover:text-foreground"
                >
                  {r.name ?? r.symbol}
                  <span className={cn('ml-1 font-mono tabular-nums', toneOf(r.net))}>{fmtYi(r.net, 2)}</span>
                </button>
              ))}
            </div>
          </div>
        ))}
      </div>
    </section>
  )
}

// ======================================================================
// 口径（折叠：参考材料不占首屏，但留在 DOM 里可搜）
// ======================================================================
function MethodPanel({ data }: { data: ShortlineFieldData }) {
  const c = data.caliber
  const p = c.propagation_holdout
  const pct = (v: number) => `${(v * 100).toFixed(1)}%`
  return (
    <details className="group border-t border-border pt-3">
      <summary className="flex cursor-pointer list-none items-baseline justify-between gap-3 [&::-webkit-details-marker]:hidden">
        <span className="flex min-w-0 flex-wrap items-baseline gap-x-2.5 gap-y-1">
          <span className="text-[14px] font-semibold text-foreground">口径</span>
          <span className="text-[10px] text-muted">题材从哪来、为什么不猜、这一页不回答什么</span>
        </span>
        <ChevronDown size={14} className="shrink-0 text-muted transition-transform group-open:rotate-180" />
      </summary>

      <div className="mt-3 grid grid-cols-1 gap-x-8 gap-y-4 text-[11px] leading-[1.7] text-secondary sm:grid-cols-2">
        <div>
          <div className="text-[10px] tracking-[0.08em] text-muted">题材怎么定</div>
          <ol className="mt-1 list-decimal space-y-1 pl-4">
            <li>
              取每只涨停股的<strong className="font-medium text-foreground">涨停原因</strong>（同花顺涨停池，缺的用龙虎榜兜底；如
              <span className="font-mono"> 华为昇腾+算力+词元工厂</span>），按「主因+次因」取第一个非噪声词；
              噪声词（财报/回购/增持/定增/国资…）共 {c.stop_token_count} 个。
            </li>
            <li>
              同族归并：词里包含的<strong className="font-medium text-foreground">最长伞形词根</strong>
              （{c.theme_roots.slice(0, 8).join('、')}…）
              决定家族；等价说法（{Object.keys(c.synonyms).slice(0, 4).join('、')}…）走同义词表。
            </li>
            <li>
              共提及合并：同一批票会在原因里同时说 A 和 B（≥3 只、且小族 60% 认可），
              就把 A、B 并成一个题材，名字取首词成员最多的那个。
            </li>
            <li>
              一个题材至少 {c.min_theme_members} 只有原因才算战场。Σ 战场 + 孤证 + 未归因 = 可炒涨停，
              页面上三个数可以互相核对。
            </li>
          </ol>
        </div>
        <div>
          <div className="text-[10px] tracking-[0.08em] text-muted">为什么不把无原因的票也归进去</div>
          <p className="mt-1">
            试过三种传播，全部用「隐藏 30% 原因再预测」检验：
            概念最近邻 {pct(p.concept_jaccard)}、严格同概念 {pct(p.strict_shared_concept)}、
            概念→题材朴素贝叶斯 top-3 {pct(p.concept_nb_top3)}。
            原因是同花顺概念与涨停原因几乎正交（首词字面命中 27.2%）。
          </p>
          <p className="mt-1 text-warning">{p.note}</p>
        </div>
        <div>
          <div className="text-[10px] tracking-[0.08em] text-muted">题材历史怎么算</div>
          <p className="mt-1 leading-[1.6]">
            取最近 {c.theme_history.window_days} 个交易日的涨停池，当日该题材 ≥{c.theme_history.min_members} 只涨停算「成型」，
            相邻成型日间隔 ≤{c.theme_history.segment_gap} 个交易日算同一段。
            按窗口内成型天数分三档：常青 ≥{c.theme_history.tiers.evergreen} 天、
            中期 {c.theme_history.tiers.mid}–{c.theme_history.tiers.evergreen - 1} 天、事件 ≤{c.theme_history.tiers.mid - 1} 天。
          </p>
          <p className="mt-1 leading-[1.6]">
            三档的次日仍成型概率（walk-forward 样本外）：
            常青 <span className="font-mono tabular-nums text-foreground">{pct(c.theme_history.next_day_survival.evergreen)}</span>、
            中期 <span className="font-mono tabular-nums">{pct(c.theme_history.next_day_survival.mid)}</span>、
            事件 <span className="font-mono tabular-nums text-warning">{pct(c.theme_history.next_day_survival.event)}</span>，
            全池 {pct(c.theme_history.next_day_survival.all)}。
            <span className="text-warning"> 这是全类均值，不是某条题材的个体概率。</span>
          </p>
          <p className="mt-1 text-muted">
            「本轮第 N 天」没有样本外分辨力：机器人已成型 169 天、最长一段 92 天，
            而消息题材第 2 天就会死 —— 问「第几天」对两者给同一个答案。
            见 <span className="font-mono">docs/theme-persistence.md</span>。
          </p>
        </div>
        <div>
          <div className="text-[10px] tracking-[0.08em] text-muted">角色怎么定</div>
          <ul className="mt-1 space-y-1">
            <li><span className="text-foreground">龙头</span>：{c.role_rules.leader}</li>
            <li><span className="text-foreground">先锋</span>：{c.role_rules.vanguard}（首封时间来自 1 分钟数据）</li>
            <li><span className="text-foreground">中军</span>：{c.role_rules.mid}</li>
            <li><span className="text-foreground">后排</span>：{c.role_rules.rear}</li>
          </ul>
          <p className="mt-2 text-[10px] leading-[1.6] text-muted">
            卡片上的「板高分布」由成员自己的连板数聚合，「首封时间」由成员的首封时刻定位（缺失不画点）；
            两者都只是已有字段的另一种读法，不参与任何筛选或排序。
          </p>
          <p className="mt-1 text-[10px] leading-[1.6] text-muted">
            但两个形状的信息量不同：首封时间是全样本里唯一带次日溢价梯度的结构量——
            早封（≤10:00）<span className="font-mono tabular-nums text-secondary">{SEAL_TIMING.early.ret}</span>、
            午盘 <span className="font-mono tabular-nums text-secondary">{SEAL_TIMING.midday.ret}</span>、
            尾盘（≥14:00）<span className="font-mono tabular-nums text-muted">{SEAL_TIMING.late.ret}</span>
            （毛，封住票剔一字、T+1 开盘卖）；板高则几乎无区分度（1 板 +1.58% ~ 4 板+ +1.62%）。
          </p>
          <p className="mt-1 text-[10px] leading-[1.6] text-warning">
            即便首封带是「最值得看」的那个形状，它仍是地图不是买点：早封里最好的一档是秒板
            （{SEAL_TIMING.capacity.sealedOneShot.ret}，opens=0）——散户买不进；买得进的早封板只剩{' '}
            {SEAL_TIMING.capacity.earlyFillable.ret}。这正是容量锁，不是公式能绕过的。
          </p>
        </div>
        <div>
          <div className="text-[10px] tracking-[0.08em] text-muted">数据边界</div>
          <ul className="mt-1 space-y-1">
            <li>连板数由近 {c.window_days} 个交易日重算，不读日分区里的存储列（当日快照路径会丢前一日状态）。</li>
            <li>原因语料取近 {c.reason_corpus_days} 个交易日的涨停池 + 龙虎榜缓存；家族词典每天重算，不做跨日持久化。</li>
            <li>涨停池与龙虎榜都只保留近一年，窗口外永久不可补 —— 每天必须落盘。今天可炒 {data.summary.eligible} 只，有原因 {data.summary.reason_stocks} 只。</li>
            <li>概念只用于「同花顺概念」别名、中军候选与「疑似扩散」提示，不参与战场计数。</li>
            <li>「游资买入」是毛买：只加正的席位净额。净买会被买卖对冲，0 不代表没人买。</li>
          </ul>
        </div>
        <div className="sm:col-span-2">
          <div className="text-[10px] tracking-[0.08em] text-muted">它不回答什么</div>
          <p className="mt-1">
            角色是<strong className="font-medium text-foreground">当日盘口的描述</strong>，不是预测。
            全样本「首板后开盘买入」20 日超额 −1.85%（t −15.94），见顶确认时买入 −26.9%；
            龙虎榜上榜后 20 日 −400~−500bp。这一页只回答「今天谁在打、打到第几回合」，
            不回答「明天买哪只」。
          </p>
        </div>
      </div>
    </details>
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
  const sortLabel = SORTS.find(s => s.key === sortKey)!.label

  return (
    <PageFrame
      width="full"
      title={SHORTLINE_RADAR_PAGE_TITLE}
      eyebrow="短线雷达 · 今日题材 · 涨停原因 · 谁在打"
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
        <div className="py-16 text-center text-[12px] text-muted">正在读涨停原因…</div>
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
          {/* 首屏：左边「今天钱在哪」，右边「明天能不能动手」 */}
          <section className="grid grid-cols-1 gap-4 border-b border-border pb-4 xl:grid-cols-[minmax(0,1fr)_320px]">
            <Verdict data={data} />
            <LuCard lu={luQ.data} asOf={data.as_of} browsing={asOf !== ''} />
          </section>

          <section>
            <SectionHeading
              title="题材战场"
              lead={<>一条题材 = 同一批票自己写的涨停原因。卡上的两个形状是<strong className="font-medium text-foreground">分布</strong>，不是评分：板高看广度，首封看谁先到。</>}
              right={(
                <Segmented
                  size="sm"
                  items={SORTS.map(s => ({ key: s.key, label: s.label }))}
                  value={sortKey}
                  onChange={k => patch({ sort: k === 'n' ? null : k })}
                />
              )}
            />

            {sorted.length === 0 ? (
              <div className="mt-3 rounded-card border border-border bg-surface/60 px-4 py-8 text-center">
                <p className="text-[13px] text-secondary">
                  今天没有「≥2 只有涨停原因」的题材：{data.summary.reason_stocks} 只有原因，全是孤证或散兵。
                </p>
                <p className="mt-1 text-[10px] text-muted">
                  这不是没有故事，是没有第二只说同一句话 —— 孤证在下面单独列出，不并入任何题材。
                </p>
              </div>
            ) : (
              <>
                <p className="mt-1.5 text-[10px] text-muted">
                  按「{sortLabel}」排序 · 01 是当前排序第一 · 点卡片看全部成员
                </p>
                <div className="mt-2 grid grid-cols-1 items-start gap-3 xl:grid-cols-2 2xl:grid-cols-3">
                  {sorted.map((bf, i) => (
                    <BattlefieldCard
                      key={bf.key}
                      bf={bf}
                      rank={i + 1}
                      open={isOpen(bf.key)}
                      onToggle={() => setOpen(o => ({ ...o, [bf.key]: !isOpen(bf.key) }))}
                      onOpenStock={setPreview}
                    />
                  ))}
                </div>
              </>
            )}
          </section>

          <Unassigned data={data} onOpen={setPreview} />

          <SeatBoard data={data} onOpen={setPreview} />

          <MethodPanel data={data} />
        </div>
      )}

      <StockPreviewDialog symbol={preview} triggerInfo={null} onClose={() => setPreview(null)} />
    </PageFrame>
  )
}
