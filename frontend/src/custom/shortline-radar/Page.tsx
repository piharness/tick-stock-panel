/**
 * 短线雷达 —— 今天的钱在哪条题材里打。
 *
 * 第十三版（2026-12-04）：题材的**唯一定义**是「个股自己的涨停原因」。
 *
 * 上一版按同花顺窄概念做互斥切分，名字却和盘面讲的不是一回事：12-03 的第一战场
 * 叫「网络安全 20 只」，可这批票的涨停原因写的是「华为昇腾+算力」「抗量子密码+
 * 网络安全」——概念名是分类，原因才是故事。
 *
 * 这一版把原因做成弱监督：原因 → 词族 → 共提及合并 → 战场。三条纪律：
 *   1. **不传播**。没有涨停原因 = 没有题材。三种把标签扩散到无原因票的方法
 *      （概念 Jaccard 11.8%、严格同概念 5.6%、朴素贝叶斯 top-3 3.1%）都被留出法否掉，
 *      同花顺概念与涨停原因几乎正交（首词字面命中 27.2%）。页面宁可显示「无原因」，
 *      也不把猜测写成事实。
 *   2. **首词优先**。原因串是「主因+次因」（`民爆+机器人+军工` 讲的是民爆）。
 *   3. **计数只认原因**。战场里的「涨停 n 只」全部有原话；仅概念相连的票只作
 *      「疑似扩散」提示，不进任何加总（`Σ 战场 + 孤证 + 无原因 = 可炒涨停`）。
 *
 * 角色（龙头/先锋/中军/后排）是当日盘口的描述，不是预测：全样本首板后买入
 * 20 日超额 −1.85%（t −15.94）。唯一有正期望的动作仍是 LU-3，压缩在页面底部。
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

// ===== 排序键：四个都必须是表里能看见的值 =====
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
  const coverage = s.eligible > 0 ? Math.round((s.reason_stocks / s.eligible) * 100) : 0

  const hero = top ? `今天钱在「${top.name}」` : '今天没有成形的题材'
  const heroSub = top
    ? `${top.n_limit_up} 只有涨停原因 · 最高 ${top.max_boards} 板 · 成交 ${fmtAbs(top.amount)}`
    : `${s.eligible} 只可炒涨停里，只有 ${s.reason_stocks} 只有涨停原因`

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
              {top.mid.via === 'concept' && <span className="text-[10px] text-muted">（仅概念）</span>}
            </span>
          )}
        </div>
      )}

      <p className="mt-1 text-[10px] leading-[1.6] text-muted">
        可炒涨停 {s.eligible} 只里，<span className="font-mono tabular-nums text-secondary">{s.reason_stocks}</span> 只有涨停原因（{coverage}%），
        其中 {s.theme_stocks} 只归入 {s.battlefields} 个题材、{s.singleton_stocks} 只是孤证
        {s.unlabeled > 0 ? (
          <>；另外 <span className="font-mono tabular-nums text-secondary">{s.unlabeled}</span> 只没有原因。<span className="text-warning"> 没有原因就不归属 —— 不猜。</span></>
        ) : (
          <>；没有原因的一只也没有。</>
        )}
      </p>

      <StatStrip
        className="mt-3 pb-3"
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
            sub: `战场 ${s.theme_stocks} · 孤证 ${s.singleton_stocks} · 无原因 ${s.unlabeled}`,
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

      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-border/70 py-2 text-[10px] text-muted">
        <span className="tracking-[0.08em]">龙虎榜 {data.lhb.trade_date ?? '无数据'}</span>
        {lag && <span className="text-warning">滞后于行情日（盘后披露，不是今天的钱）</span>}
        <span aria-hidden className="text-border">·</span>
        <span className="font-mono tabular-nums">
          {s.hm_seats} 席 · 净买 {fmtYi(s.hm_net)} · 毛买 {fmtYi(s.hm_buy)}
        </span>
        <span aria-hidden className="text-border">·</span>
        <span className="font-mono tabular-nums">覆盖 {s.hm_stocks} 只</span>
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
            {stock.seal_amount ? (
              <span className="font-mono tabular-nums">封单 {fmtAbs(stock.seal_amount)}</span>
            ) : null}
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
// 战场行
// ======================================================================
function MemberRow({ m, onOpen }: { m: FieldStock; onOpen: (s: string) => void }) {
  return (
    <div className="flex min-w-0 items-baseline gap-1.5 py-0.5 text-[11px]">
      <span className="w-8 shrink-0 text-[10px] text-muted">{ROLE_LABEL[m.role]}</span>
      <button
        type="button"
        onClick={() => onOpen(m.symbol)}
        className="w-24 shrink-0 truncate text-left text-foreground hover:text-accent"
        title={m.reason ?? undefined}
      >
        {m.name ?? m.symbol}
      </button>
      <span className={cn('w-9 shrink-0 rounded-chip border px-1 text-center font-mono text-[10px] tabular-nums', boardChip(m.boards))}>
        {m.boards}板
      </span>
      {/* 板型列常驻（换手板显示「换手」）——条件渲染会让后面的列左右错位 */}
      <span
        className={cn(
          'w-8 shrink-0 rounded-chip border px-1 text-center font-mono text-[10px]',
          m.limit_type === '一字板'
            ? 'border-danger/35 bg-danger/10 text-danger'
            : m.limit_type === 'T字板'
              ? 'border-warning/35 bg-warning/10 text-warning'
              : 'border-border/60 bg-elevated/40 text-muted',
        )}
        title={m.limit_type ?? '板型未知'}
      >
        {m.limit_type === '一字板' ? '一字' : m.limit_type === 'T字板' ? 'T字' : m.limit_type ? '换手' : '—'}
      </span>
      <span className="w-11 shrink-0 font-mono text-[10px] tabular-nums text-muted">
        {m.first_seal ?? '—'}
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
      <span className="min-w-0 flex-1 truncate text-[10px] text-muted" title={m.reason ?? undefined}>
        {m.reason ?? ''}
      </span>
    </div>
  )
}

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
            {bf.tokens.length > 1 && (
              <span className="shrink-0 truncate font-mono text-[10px] tabular-nums text-muted">
                {bf.tokens.filter(t => t !== bf.name).slice(0, 2).join(' / ')}
              </span>
            )}
          </span>
          <span className="mt-0.5 flex flex-wrap items-center gap-x-2 text-[10px] text-muted">
            <span className="font-mono tabular-nums">{bf.n_limit_up} 只有原因</span>
            {bf.history ? (
              <span className={cn('font-mono tabular-nums', tierTone(bf.history.tier))}>
                {bf.history.tier_label} {bf.history.formed_days}天/{bf.history.segments}段
              </span>
            ) : bf.theme_age != null ? (
              <span className="font-mono tabular-nums">
                本轮 {bf.age_capped ? `≥${bf.theme_age}` : `第 ${bf.theme_age}`} 天
              </span>
            ) : null}
            {bf.n_linked > 0 && (
              <span className="font-mono tabular-nums text-muted">疑似扩散 {bf.n_linked}（仅概念）</span>
            )}
            {bf.related.length > 0 && (
              <span className="truncate">常一起说 {bf.related.map(r => r.name).join(' / ')}</span>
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
        <span className={cn('hidden text-right font-mono text-[11px] tabular-nums sm:block', toneOf(bf.hm_buy))}>
          {bf.hm_buy ? fmtYi(bf.hm_buy, 2) : '—'}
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
          {bf.history && (
            <div className="flex flex-wrap items-baseline gap-x-1.5 gap-y-1 border-t border-border/70 pt-3 text-[10px] text-muted">
              <span className="tracking-[0.08em]">题材历史</span>
              <span className={cn('font-mono tabular-nums', tierTone(bf.history.tier))}>
                {bf.history.tier_label}
              </span>
              <span className="text-border">·</span>
              <span className="font-mono tabular-nums">
                成型 {bf.history.formed_days} 天 / {bf.history.segments} 段
              </span>
              <span className="text-border">·</span>
              <span className="font-mono tabular-nums">最长一段 {bf.history.max_run} 天</span>
              {bf.history.next_day != null && (
                <>
                  <span className="text-border">·</span>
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
          <div className={cn('grid grid-cols-1 gap-3 sm:grid-cols-3', bf.history ? 'mt-3 border-t border-border/70 pt-3' : 'border-t border-border/70 pt-3')}>
            <RoleCell role="龙头" hint={ROLE_HINT.leader} stock={leader} onOpen={onOpenStock} />
            <RoleCell role="先锋" hint={ROLE_HINT.vanguard} stock={vanguard} onOpen={onOpenStock} />
            <RoleCell
              role="中军"
              hint={mid?.via === 'concept' ? '同行业·成交额最大（仅概念）' : ROLE_HINT.mid}
              stock={mid ? midAsStock(mid) : null}
              onOpen={onOpenStock}
              extra={mid?.is_leader ? <span className="text-warning">龙头即中军</span> : null}
            />
          </div>

          <div className="mt-3 border-t border-border/70 pt-2">
            <div className="text-[10px] tracking-[0.08em] text-muted">战场名单（全部有涨停原因）</div>
            {/* 列宽与 MemberRow 共用同一组 w-*，否则表头会飘到右边 */}
            <div className="mt-1 flex items-baseline gap-1.5 border-b border-border/50 pb-0.5 text-[10px] text-muted">
              <span className="w-8 shrink-0">角色</span>
              <span className="w-24 shrink-0">名称</span>
              <span className="w-9 shrink-0 text-center">板</span>
              <span className="w-8 shrink-0">板型</span>
              <span className="w-11 shrink-0">首封</span>
              <span className="w-14 shrink-0 text-right">涨跌</span>
              <span className="hidden w-16 shrink-0 text-right sm:block">成交</span>
              <span className="hidden w-16 shrink-0 text-right sm:block">游资净买</span>
              <span className="min-w-0 flex-1">涨停原因</span>
            </div>
            <div className="mt-1">
              {bf.members.map(m => <MemberRow key={m.symbol} m={m} onOpen={onOpenStock} />)}
            </div>
          </div>

          {bf.n_linked > 0 && (
            <div className="mt-2 border-t border-border/70 pt-2 text-[10px] leading-[1.6] text-muted">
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
    </div>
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
        <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1.5">
          {list.map(item => (
            <button
              key={item.symbol}
              type="button"
              onClick={() => onOpen(item.symbol)}
              className="inline-flex max-w-full items-baseline gap-1.5 text-[11px]"
              title={item.reason ?? undefined}
            >
              <span className="shrink-0 rounded-chip border px-1 font-mono text-[10px] tabular-nums text-muted">
                {item.boards}板
              </span>
              <span className="shrink-0 text-secondary hover:text-foreground">{item.name}</span>
              {'token' in item ? (
                <span className="shrink-0 rounded-chip border border-border/70 bg-elevated/40 px-1 text-[10px] text-secondary">
                  {item.token}
                </span>
              ) : (
                <span className="truncate text-[10px] text-muted">
                  {item.concepts.slice(0, 3).join(' / ')}
                </span>
              )}
            </button>
          ))}
        </div>
      )}
      <p className="mt-2 text-[10px] leading-[1.6] text-muted">
        「未归因」不是「没有故事」，是龙虎榜没披露可用的涨停原因（12-03 全市场上榜 79 只，只有 33 只带原因）。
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
// 明日买点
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
        {LU_STUDY.breach5} 的样本盘中跌破 −5%。唯一有正期望的动作只有这一个；上面的题材与角色是地图，不是买点。
      </p>
    </section>
  )
}

// ======================================================================
// 口径
// ======================================================================
function MethodPanel({ data }: { data: ShortlineFieldData }) {
  const c = data.caliber
  const p = c.propagation_holdout
  const pct = (v: number) => `${(v * 100).toFixed(1)}%`
  return (
    <section>
      <SectionHeading title="口径" lead="题材从哪来、为什么不猜，以及这一页不回答什么。" />
      <div className="mt-2 grid grid-cols-1 gap-x-8 gap-y-4 text-[11px] leading-[1.7] text-secondary sm:grid-cols-2">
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
          <Verdict data={data} onOpen={setPreview} />

          <section>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-baseline gap-2">
                <h3 className="text-[14px] font-semibold text-foreground">题材战场</h3>
                <span className="text-[10px] text-muted">
                  按「{SORTS.find(s => s.key === sortKey)!.label}」排序 · 点行展开名单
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
                <span>题材 / 原因词</span>
                <span className="text-right">最高板</span>
                <span className="text-right">首封中位</span>
                <span className="text-right">成交额</span>
                <span className="text-right">
                  游资买入{data.lhb.trade_date ? ` ${data.lhb.trade_date.slice(5)}` : ''}
                </span>
                <span />
              </div>

              {sorted.length === 0 ? (
                <div className="py-10 text-center text-[12px] text-muted">
                  今天没有「≥2 只有涨停原因」的题材：{data.summary.reason_stocks} 只有原因，全是孤证或散兵。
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
          </section>

          <Unassigned data={data} onOpen={setPreview} />

          <SeatBoard data={data} onOpen={setPreview} />

          <LuStrip lu={luQ.data} asOf={data.as_of} />

          <MethodPanel data={data} />
        </div>
      )}

      <StockPreviewDialog symbol={preview} triggerInfo={null} onClose={() => setPreview(null)} />
    </PageFrame>
  )
}
