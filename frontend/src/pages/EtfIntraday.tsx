/**
 * 行业 ETF 决策台 —— 决策面：今天能不能动手、开几格、挂什么价、什么时候走。
 *
 * 2026-12-04 二版（卡片化）。上一版把结论摊成了六张同权的表（统计条 → 口径提示 →
 * 市场门 → 意向 → 可下注 → 门槛 → 扫描矩阵）：信息是全的，但**视线没有落点**——
 * 20 个行业全在表里，判定靠一列重复的徽标，读者要先读 40 行才知道今天该做什么。
 *
 * 二版只做一件事：把「一个行业」变成一个可独立判断的对象（卡），把「今天」变成
 * 一条总判定（决策条）。页面顺序按提问的顺序排：
 *   1) 决策条：开不开、开几格、几格被冻结 —— 首屏一眼；
 *   2) 市场门：为什么是现在（五档 EV 梯），当前档高亮；
 *   3) 候选卡：档 / 深度 / 门槛 / 波动 / 载体 / 挂单或跳过 —— 一卡一行业，
 *      主张（意向）并进卡里：同一天同一个行业只出现一次，不另开一张表；
 *   4) 全行业阶梯：其余 14 个为什么不行 —— 深度尺 + 门槛刻度，替代重复文案；
 *   5) 场外主张：今日候选之外还活着的主张（已结案/失效/超期）才出现。
 *
 * 三条口径没变（也不在页面重算）：
 *   1) 位置门槛按「趋势 × 周期」象限分，不是全行业一条线；
 *   2) 仓位由六格预算给，档位只表达期望持有期；
 *   3) 不做日内 T：开仓在早盘，按限价挂单，持有到第 20 个交易日（核心档 200 日只是期望）。
 *
 * 2026-12-05 三版（口径诚实化）。二版把「一个行业一个可判断对象」做对了，但它把
 * 引擎给的三份读数当成互不相干的事实并列展示，于是首屏同时出现三句互相矛盾的话：
 *   「不开新格」+「已用 0 / 6」且「空余 0 格」+「6 个可下注 · 市场门出手」。
 * 三句都是真的，矛盾在**账本没核销**：12 条腿挂在 12-04 开盘，既没成交到账、也没作废。
 * 本版不再新增视觉语言，只做三件事：
 *   1) 格位说「占用 / 待核销」而不是「空 + 斜线」——错误状态不能长得像正常状态；
 *   2) 决策条下面加一条「账本待核销」：卡在哪 / 为什么读数不可信 / 怎么解；
 *   3) 把预注册实验升格为一等公民（今天页一行 + 规则页一张表），
 *      并把写死的证据数字改成从产出物读——写死的数字会随重跑悄悄变成假话。
 */
import { useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { AlertTriangle, Clock, Loader2, RefreshCw } from 'lucide-react'
import {
  api,
  type EtfAccountPerf,
  type EtfIntentRow,
  type EtfIntradayLayerRule,
  type EtfIntradayMapRow,
  type EtfIntradayPayload,
  type EtfIntradayPrereg,
  type EtfIntradayTodayRow,
  type EtfIvVol,
  type EtfMarketGate,
  type EtfMarketGateState,
  type EtfStrategyOrder,
  type EtfStrategyPosition,
  type EtfWatchAccount,
} from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import {
  Badge, Button, Callout, Dot, Label, PageFrame, Panel, SectionHeading, Stat, StatStrip, Tabs,
} from '@/components/ui'
import { cn } from '@/lib/cn'
import { StockPreviewDialog } from '@/components/StockPreviewDialog'

const TABS = [
  { key: 'today', label: '今天', note: '能开几格' },
  { key: 'rules', label: '规则', note: '条件与执行' },
  { key: 'map', label: '行业地图', note: '趋势 × 周期' },
  { key: 'data', label: '数据', note: '来源与局限' },
] as const
type TabKey = (typeof TABS)[number]['key']

// 深链 → 视图。旧 /handbook、/library 书签与已删除的 strategy/timing/shape
// 都落到「规则」；口径页改名「数据」。
const TAB_HASHES: Record<string, TabKey> = {
  today: 'today',
  rules: 'rules',
  strategy: 'rules',
  timing: 'rules',
  shape: 'rules',
  map: 'map',
  data: 'data',
  notes: 'data',
}

function tabFromHash(): TabKey {
  const h = window.location.hash.replace(/^#/, '')
  return TAB_HASHES[h] ?? (h ? 'data' : 'today')
}

/** 深度尺量程：0 → −55%。今天最深的行业 −49.9%，门槛最低 −45%，两端都留了余量。 */
const DD_MAX = 55

// ---------- 格式化 ----------
function bp(v: number | null | undefined, digits = 1) {
  if (v == null || Number.isNaN(v)) return '--'
  return `${v > 0 ? '+' : ''}${v.toFixed(digits)}`
}
function pct(v: number | null | undefined, digits = 1) {
  if (v == null || Number.isNaN(v)) return '--'
  return `${v.toFixed(digits)}%`
}
function money(v: number | null | undefined) {
  if (v == null || Number.isNaN(v)) return '--'
  return `${(v / 1e4).toFixed(1)} 万`
}
/** 成本类 bp：负 = 比基准便宜（有利），正 = 贵（不利）。不用红绿——红绿只给价格涨跌。 */
function CostBp({ v, digits = 1 }: { v: number | null | undefined; digits?: number }) {
  if (v == null || Number.isNaN(v)) return <span className="text-muted">--</span>
  const tone = v < 0 ? 'text-accent' : v > 0 ? 'text-warning' : 'text-muted'
  return <span className={cn(tone, 'tabular-nums')}>{bp(v, digits)}</span>
}
function Signed({ v, digits = 1 }: { v: number | null | undefined; digits?: number }) {
  if (v == null || Number.isNaN(v)) return <span className="text-muted">--</span>
  return (
    <span className={cn(
      'tabular-nums',
      v > 0 ? 'text-bull' : v < 0 ? 'text-bear' : 'text-muted',
    )}>
      {bp(v, digits)}
    </span>
  )
}

const BUCKET_TONE: Record<string, 'accent' | 'warn' | 'danger' | undefined> = {
  核心: 'accent', 卫星: undefined, 观察: 'warn', 禁入: 'danger',
}
/** 判定 → 点色。表格与阶梯用点：整列色块会把密集区变成马赛克。 */
const VERDICT_DOT: Record<string, 'accent' | 'neutral' | 'warn' | 'danger'> = {
  核心: 'accent', 卫星: 'neutral', 位置不够: 'neutral', 形态不够: 'warn', 容量不够: 'warn', 禁入: 'danger',
}
const isActionable = (r: EtfIntradayTodayRow) => r.verdict === '核心' || r.verdict === '卫星'
const verdictRank = (r: EtfIntradayTodayRow) => (r.verdict === '核心' ? 0 : 1)

/** 象限的位置门槛（绝对值，单位 %）。规则里 dd_hi = −0.30 表示「dd ≤ −30%」。 */
function thresholdOf(rule: EtfIntradayLayerRule | undefined): number | null {
  return rule?.dd_hi == null ? null : Math.abs(Math.round(rule.dd_hi * 100))
}

// ---------- 表格外壳（只给「场外主张」这一张台账用） ----------
function Th({ children, align = 'right' }: { children?: React.ReactNode; align?: 'left' | 'right' }) {
  return (
    <th className={cn(
      'px-2 py-2 text-[10px] font-medium uppercase tracking-wide text-muted border-b border-border',
      align === 'left' ? 'text-left' : 'text-right',
    )}>
      {children}
    </th>
  )
}
function Td({ children, align = 'right', className = '' }: { children?: React.ReactNode; align?: 'left' | 'right'; className?: string }) {
  return (
    <td className={cn(
      'px-2 py-[7px] text-[12px] border-b border-border/60',
      align === 'left' ? 'text-left' : 'text-right', className,
    )}>
      {children}
    </td>
  )
}

// ---------- 深度尺 ----------
/**
 * 位置深度尺：0 → −55%，一根刻度标出该象限的入场门槛。
 *
 * 填充分两段，这是这张图上唯一「有想法」的编码：
 *   门槛之前 = 中性灰（还在路上），门槛之后 = 蓝（真正达标的那一截）。
 * 蓝的长度就是「富余几个点」，灰的长度是「离门槛还差多少」——
 * 一根条同时回答「过没过」和「过多少」，不用再回去读数字。
 */
function DepthBar({
  dd, threshold, passed, size = 'md', label, className,
}: {
  dd: number
  threshold: number | null
  passed: boolean
  size?: 'sm' | 'md'
  label?: string
  className?: string
}) {
  const span = Math.min(1, Math.abs(dd) / DD_MAX)
  const tick = threshold == null ? null : Math.min(1, Math.abs(threshold) / DD_MAX)
  return (
    <div
      className={cn('relative w-full shrink-0', className)}
      role={label ? 'img' : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
    >
      <div className={cn('relative w-full overflow-hidden rounded-[1px] bg-muted/15', size === 'sm' ? 'h-1.5' : 'h-2')}>
        <div
          className="absolute inset-y-0 left-0 bg-muted/55"
          style={{ width: `${(passed && tick != null ? tick : span) * 100}%` }}
        />
        {passed && tick != null && (
          <div
            className="absolute inset-y-0 bg-accent"
            style={{ left: `${tick * 100}%`, width: `${Math.max(0, (span - tick) * 100)}%` }}
          />
        )}
      </div>
      {tick != null && (
        <span
          className={cn('absolute w-px bg-foreground/60', size === 'sm' ? '-top-[2px] -bottom-[2px]' : '-top-[3px] -bottom-[3px]')}
          style={{ left: `${tick * 100}%` }}
        />
      )}
    </div>
  )
}

// ---------- 决策条 ----------
type Decision = { label: string; tone: 'accent' | 'warn' | 'danger' | 'neutral'; why: string }
type PendingFills = NonNullable<EtfWatchAccount['meta']['pending_fills']>

/**
 * 今日结论。顺序即优先级：**账本没核销 > 冻结 > 有单可开 > 空着 > 满格**。
 *
 * `pending` 必须排在 `frozen` 前面：两者会同时成立（frozen 就是 pending 造成的那一句），
 * 但 frozen 的文案（「事实账待回写，先不开新格」）只说了结果，没说「哪几格、几块钱、
 * 有多大概率其实已经买了」。运营死锁要靠后一组信息来解，不是靠「不开新格」四个字。
 */
function decisionOf(d: EtfIntradayPayload, pending?: PendingFills): Decision {
  const plan = d.strategy
  const bud = plan?.budget
  const planned = plan?.counts?.planned ?? 0
  if (pending) {
    const legs = pending.legs ?? pending.industries.length * 2
    return {
      label: '格位被锁',
      tone: 'danger',
      why: `${legs} 条腿待核销 · ${pending.industries.length} 格占用 · 今天计划 0 单 —— 卡在账本，不在策略。`,
    }
  }
  if (!bud) {
    return { label: '账户读数缺失', tone: 'warn', why: '预算计划没有生成，今天不给格位建议；候选表仍然可读。' }
  }
  if (bud.frozen) return { label: '不开新格', tone: 'warn', why: bud.frozen }
  if (planned > 0) {
    return { label: `开 ${planned} 格`, tone: 'accent', why: `还剩 ${bud.free_slots} 格 · 每格 ${money(bud.slot_amount)}` }
  }
  if (bud.free_slots > 0) {
    return { label: '今天不下单', tone: 'neutral', why: `还有 ${bud.free_slots} 格空着，但没有新的可执行候选。` }
  }
  return { label: '格位已满', tone: 'neutral', why: `${bud.used_slots} / ${bud.slots} 格已用，等持有期到期。` }
}

const DECISION_TEXT: Record<Decision['tone'], string> = {
  accent: 'text-accent', warn: 'text-warning', danger: 'text-danger', neutral: 'text-foreground',
}

/**
 * 六格容量：一列一格，按「已持有 → 已挂单 → 待核销 → 空」填。
 *
 * 三种非空状态必须长得不一样，因为它们对「能不能开新格」的答案不同：
 *   持有 = 钱在标的里；已挂单 = 钱在委托里；待核销 = 钱**可能已经出去了，只是没记账**。
 * 前一版把后两种都画成空格的斜线，于是「已用 0 / 6 但空余 0 格」自相矛盾。
 * 冻结时剩下的格子画斜线而不是留空：空 = 还能开，冻结 = 不能开，两者不是一回事。
 */
function SlotCells({
  slots, positions, orders, frozen, pending,
}: {
  slots: number
  positions: EtfStrategyPosition[]
  orders: EtfStrategyOrder[]
  frozen?: string
  /** 待核销的行业名，一格一个；超出格数的部分不再画（决策条文案里有总数）。 */
  pending?: string[]
}) {
  const cells = Array.from({ length: slots }, (_, i) => {
    if (i < positions.length) return { key: `p${i}`, kind: 'used' as const, label: positions[i].industry }
    const o = orders[i - positions.length]
    if (o) return { key: `o${i}`, kind: 'pending' as const, label: o.industry }
    const unsettled = pending?.[i]
    if (unsettled) return { key: `u${i}`, kind: 'unsettled' as const, label: unsettled }
    return { key: `e${i}`, kind: frozen ? 'frozen' as const : 'empty' as const, label: '' }
  })
  return (
    <div className="mt-2 grid gap-1" style={{ gridTemplateColumns: `repeat(${slots}, minmax(0, 1fr))` }}>
      {cells.map(c => (
        <div key={c.key} className="min-w-0">
          <div
            className={cn(
              'h-2.5 rounded-[1px] border',
              c.kind === 'used' && 'border-accent/30 bg-accent',
              c.kind === 'pending' && 'border-accent/25 bg-accent/35',
              c.kind === 'unsettled' && 'border-warning/45 bg-warning/10',
              c.kind === 'empty' && 'border-border/70 bg-muted/15',
              c.kind === 'frozen' && 'border-border/70 bg-muted/10',
            )}
            style={c.kind === 'unsettled'
              ? { backgroundImage: 'repeating-linear-gradient(135deg, hsl(var(--warning) / 0.55) 0 1px, transparent 1px 3px)' }
              : c.kind === 'frozen'
                ? { backgroundImage: 'repeating-linear-gradient(135deg, hsl(var(--fg-muted) / 0.55) 0 1px, transparent 1px 3px)' }
                : undefined}
          />
          <div className={cn(
            'mt-1 truncate text-[10px] leading-none',
            c.kind === 'unsettled' ? 'text-warning' : c.label ? 'text-secondary' : 'text-muted/60',
          )}>
            {c.label || (c.kind === 'frozen' ? '' : '空')}
          </div>
        </div>
      ))}
    </div>
  )
}

function DecisionBar({ d, acct }: { d: EtfIntradayPayload; acct?: EtfWatchAccount }) {
  const plan = d.strategy
  const bud = plan?.budget
  const gate = d.market_gate
  const pending = acct?.meta?.pending_fills
  const v = decisionOf(d, pending)
  const slots = bud?.slots ?? plan?.rules?.slots ?? 6
  const core = d.today.counts['核心'] ?? 0
  const sat = d.today.counts['卫星'] ?? 0
  const free = bud?.free_slots ?? 0
  const planned = plan?.counts?.planned ?? 0
  // 满仓且无新单：候选与持仓是同一批行业，「可下注」是错的说法（它们已经在账上）。
  const allHeld = !pending && free === 0 && planned === 0
  // 「可下注」必须是计划可执行数 planned，而不是候选数 core+sat：
  // 候选 6 个但 planned=0、空余格还在时，显示「6 个可下注」会与「今天不下单」直接矛盾。
  const hasPlan = plan?.counts != null
  const bet = allHeld || !hasPlan ? core + sat : planned
  // 待核销的行业按「一格一个行业」占位，与引擎 committed 的口径一致（不按笔数）。
  const occupied = pending ? Math.min(slots, pending.industries.length) : (bud?.used_slots ?? 0)
  const gateTone = gate?.verdict === '空仓' ? 'danger' : gate?.verdict === '降仓观察' ? 'warn' : 'accent'

  return (
    <Panel bodyClassName="p-0" tone={v.tone === 'neutral' ? undefined : v.tone}>
      <div className="grid divide-y divide-border/60 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)_minmax(0,0.95fr)] lg:divide-x lg:divide-y-0">
        <div className="px-4 py-3.5">
          <Label>今日结论</Label>
          <div className={cn('mt-1.5 text-[22px] font-semibold leading-none tracking-[-0.02em]', DECISION_TEXT[v.tone])}>
            {v.label}
          </div>
          <p className="mt-2 text-[11px] leading-[1.6] text-secondary">{v.why}</p>
        </div>

        <div className="px-4 py-3.5">
          <div className="flex items-baseline justify-between gap-3">
            <Label>六格容量</Label>
            <span className="flex items-baseline gap-2">
              {pending
                ? <Badge tone="warn">待核销</Badge>
                : bud?.frozen && <Badge tone="warn">冻结</Badge>}
              <span className="font-mono text-[10px] leading-4 tabular-nums text-muted">
                {pending ? '占用' : '已用'} {occupied}
                <span className="text-muted/60"> / {slots}</span>
              </span>
            </span>
          </div>
          <SlotCells
            slots={slots}
            positions={plan?.positions ?? []}
            orders={plan?.orders ?? []}
            frozen={bud?.frozen}
            pending={pending?.industries}
          />
          <div className="mt-2 flex flex-wrap items-baseline gap-x-3 gap-y-0.5 text-[10px] leading-4 text-muted">
            <span>每格 <span className="font-mono tabular-nums text-secondary">{money(bud?.slot_amount)}</span> = 权益 ÷ {slots}</span>
            {pending
              ? <span className="text-warning">0 格可用 · {pending.legs ?? occupied * 2} 条腿待核销</span>
              : <span>空余 <span className="font-mono tabular-nums text-secondary">{free}</span> 格</span>}
          </div>
        </div>

        <div className="px-4 py-3.5">
          <Label>候选与市场</Label>
          <div className="mt-1.5 flex items-baseline gap-3">
            <span className="font-mono text-[18px] font-semibold leading-none tabular-nums text-foreground">
              {bet}
            </span>
            <span className="text-[11px] text-muted">
              {allHeld ? '个候选 · 已在账上' : hasPlan ? '个可下注' : '个候选'}
            </span>
            <span className="ml-auto flex items-baseline gap-2 text-[10px] text-muted">
              <span>候选</span>
              核心 <b className="font-mono font-medium tabular-nums text-accent">{core}</b>
              卫星 <b className="font-mono font-medium tabular-nums text-secondary">{sat}</b>
            </span>
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px]">
            {gate?.state ? (
              <>
                <Dot tone={gateTone} />
                <span className="text-foreground">{gate.state}</span>
                <Badge tone={gateTone}>{gate.verdict}</Badge>
                <span className="ml-auto font-mono text-[10px] tabular-nums text-muted">
                  低位买 EV <Signed v={gate.ev?.ev_bp} />
                </span>
              </>
            ) : (
              <span className="text-muted">市场门缺失 —— 只按行业判定</span>
            )}
          </div>
          {pending && (
            <p className="mt-2 border-t border-border/60 pt-2 text-[10px] leading-[1.6] text-warning">
              市场门给的是「许可」，格位给的是「容量」—— 今天两者相反：许可在，容量不在。
            </p>
          )}
          {allHeld && (
            <p className="mt-2 border-t border-border/60 pt-2 text-[10px] leading-[1.6] text-muted">
              六格全在用 —— 这 {core + sat} 个候选都在账上，不重配、不追加。
            </p>
          )}
        </div>
      </div>
    </Panel>
  )
}

// ---------- 账户绩效（账面表现，不是今日判定） ----------
/**
 * 为什么单列一条、不并进「六格容量」：格位回答「今天还能不能开」，绩效回答
 * 「这套规则跑到今天值不值」。混在一张读数带里，读者会用当日开格数解释累计收益。
 *
 * 四个数字都不在前端算 —— `analysis/etf_watch_account.py` 写进 account.json，
 * `etf_strategy.plan` 透传。缺样本一律显「—」：补 0 会被读成"平盘"，与"没有样本"
 * 是两句话。回撤必须带窗口（nav_from）：2026-12-04 清空事实账时更早的净值没留存，
 * 那段补不回来，只能标出「从哪天起」。
 */
function PerfBand({ perf }: { perf?: EtfAccountPerf | null }) {
  if (!perf) return null
  const total = perf.total_return_pct
  const ann = perf.annual_pct
  const win = perf.win_rate_pct
  const tone = (v: number | null, neutral: 'muted' | 'warn' = 'muted') =>
    v == null ? neutral : v > 0 ? 'bull' : v < 0 ? 'bear' : 'neutral'
  return (
    <div className="grid gap-x-5 gap-y-3 border-t border-border pt-3 sm:grid-cols-2 xl:grid-cols-4">
      <Stat
        label="账户累计"
        size="sm"
        value={total == null ? '—' : `${total > 0 ? '+' : ''}${total.toFixed(2)}%`}
        tone={tone(total)}
        sub={perf.since ? `自 ${perf.since} · ${perf.sessions ?? '—'} 个交易日` : '缺启用日'}
      />
      <Stat
        label="年化"
        size="sm"
        value={ann == null ? '—' : `${ann > 0 ? '+' : ''}${ann.toFixed(2)}%`}
        tone={tone(ann)}
        // 年化缺席时把依据说出来（样本几天），而不是留一个空白让人以为是 0
        sub={ann == null ? perf.annual_note ?? '样本不足' : '几何年化 · 按交易日折算'}
      />
      <Stat
        label="最大回撤"
        size="sm"
        value={perf.max_drawdown_pct == null ? '—' : `−${perf.max_drawdown_pct.toFixed(2)}%`}
        tone={perf.max_drawdown_pct == null ? 'muted' : 'warn'}
        sub={perf.nav_from ? `净值 ${perf.nav_from} 起 · ${perf.nav_points} 个点` : '无净值序列'}
      />
      <Stat
        label="已平仓回合"
        size="sm"
        value={perf.rounds}
        sub={
          win == null
            ? '尚无平仓回合'
            : `胜率 ${win.toFixed(1)}%${perf.profit_loss_ratio == null ? '' : ` · 盈亏比 ${perf.profit_loss_ratio.toFixed(2)}`}`
        }
      />
    </div>
  )
}

// ---------- 账本待核销（三方对账） ----------
/**
 * 为什么这一条必须在首屏，而且排在市场门前面：
 * 它是唯一「今天不解决就会漏单」的事。预算说 0 格可用、账户说 100% 国债、意向表说 6 个
 * 行业 open —— 三个读数各自都合理，只有并排才看得出它们指的是同一批钱。
 *
 * 页面不提供「核销」按钮。写账的唯一入口是 `analysis/etf_watch_account.py`：
 * 页面再开一个写入点，就会出现「页面记的和脚本记的不一样」（本仓母题 #1）。
 * 这里给的是判据和路径，不是操作。
 */
function LedgerBand({ acct }: { acct?: EtfWatchAccount }) {
  const pf = acct?.meta?.pending_fills
  if (!pf) return null
  const legs = pf.legs ?? pf.industries.length * 2
  const perSlot = pf.industries.length ? Math.round(legs / pf.industries.length) : 1
  const st = acct?.state
  const cleared = acct?.meta?.cleared_at
  const entry = acct?.meta?.entry

  return (
    <Panel
      tone="danger"
      title="账本待核销"
      hint={`asof ${pf.asof} · ${legs} 条腿 · 账户 ${acct?.asof ?? '--'}`}
    >
      <div className="grid gap-4 lg:grid-cols-3 lg:gap-6">
        <div className="min-w-0">
          <Label>卡在哪</Label>
          <p className="mt-1.5 text-[11px] leading-[1.65] text-secondary">
            {legs} 条腿（{pf.industries.length} 个行业 × {perSlot} 只载体）在 {pf.asof} 开盘挂出后，
            既没有成交到账、也没有作废。系统按「钱可能已经出去了」处理：锁住 {Math.min(pf.industries.length, acct?.meta?.slots ?? 6)} 格，
            今天计划 0 单，候选全部跳过。
          </p>
          <div className="mt-2 flex flex-wrap gap-1">
            {pf.industries.map(ind => (
              <span key={ind} className="rounded-chip border border-warning/40 px-1.5 text-[10px] leading-4 text-warning">
                {ind}
              </span>
            ))}
          </div>
          {pf.note && <div className="mt-2 text-[10px] leading-4 text-muted">账本原话：{pf.note}</div>}
        </div>

        <div className="min-w-0 border-t border-border/60 pt-3 lg:border-l lg:border-t-0 lg:pl-6 lg:pt-0">
          <Label>为什么账户读数不可信</Label>
          <p className="mt-1.5 text-[11px] leading-[1.65] text-secondary">
            {cleared
              ? <>买入记录在 <span className="font-mono tabular-nums">{cleared.replace('T', ' ')}</span> 被清空、现金全额转国债，
                所以「国债占权益 100%」不是仓位，是清空后的残值。</>
              : <>持仓表还是空的，但这批腿可能已经成交 —— 空仓只是「没记账」的另一种说法。</>}
            核销前，腿 1 <span className="font-mono tabular-nums text-foreground">{money(st?.leg1?.value)}</span>、
            现金 <span className="font-mono tabular-nums text-foreground">{money(st?.cash)}</span>、
            国债 <span className="font-mono tabular-nums text-foreground">{money(st?.defensive?.value)}</span>
            这三项只能当占位读数，不能当仓位读数。
          </p>
          <p className="mt-1.5 text-[10px] leading-[1.6] text-muted">
            判据：限价 = 信号日收盘 × {(entry?.cap_pct ?? 3).toFixed(0)}%（{entry?.mode ?? 'next_open_limit'}），
            当日开盘价 ≤ 限价即成交、按开盘价记。12-04 的 12 条腿要用 12-03 收盘价去比 12-04 开盘价 ——
            页面没有这两个数，所以页面不替你判。
          </p>
        </div>

        <div className="min-w-0 border-t border-border/60 pt-3 lg:border-l lg:border-t-0 lg:pl-6 lg:pt-0">
          <Label>怎么解（三步，缺一步就还会再锁）</Label>
          <ol className="mt-1.5 list-inside list-decimal space-y-1 text-[11px] leading-[1.65] text-secondary">
            <li>按上面的判据逐腿判成交，得到 symbol / shares / price。</li>
            <li>回写 <code className="text-[10px]">state.leg1.positions</code>，删掉 <code className="text-[10px]">meta.pending_fills</code> —— 格位立刻释放。</li>
            <li>未成交的腿把对应意向置 <code className="text-[10px]">invalidated</code>：意向还是 <code className="text-[10px]">open</code> 的话，
              该行业会一直显示「已挂单未成交」，直到 60 日自然过期。</li>
          </ol>
          <div className="mt-2 text-[10px] leading-4 text-muted">
            写账走 <code className="text-[10px]">analysis/etf_watch_account.py</code>；页面不提供回写按钮。
          </div>
        </div>
      </div>
    </Panel>
  )
}

// ---------- 市场门 + 五档 EV 梯 ----------
/**
 * EV 梯：把「哪个市场状态适合低位买」排成一根根偏离 0 的条。
 * 沿着 0 轴看长短，比读五行「+252.9 / +147.0 / …」快得多；当前状态只加粗，
 * 不上色块——上色块会让「今天的档」看起来像「最好的档」（这一次恰好重合，下一次不会）。
 */
function EvLadder({ states, current }: { states: EtfMarketGateState[]; current: string | null }) {
  const rows = useMemo(
    () => [...states].sort((a, b) => (b.ev_bp ?? -1e9) - (a.ev_bp ?? -1e9)),
    [states],
  )
  const vals = rows.map(r => r.ev_bp ?? 0)
  const lo = Math.min(0, ...vals)
  const hi = Math.max(0, ...vals)
  const span = hi - lo || 1
  const zero = (-lo / span) * 100
  const pos = (v: number) => ((v - lo) / span) * 100

  return (
    <div>
      <div className="flex items-baseline justify-between text-[10px] leading-4 text-muted">
        <span>五档 regime · 低位买 20 日 EV</span>
        <span>0 线左侧为负</span>
      </div>
      {/* 列宽固定：状态名 / 条 / EV / p_neg / 胜率。窄屏藏掉后两列，条自己让位。 */}
      <div className="mt-1.5 grid grid-cols-[76px_minmax(0,1fr)_62px] items-baseline gap-x-2 border-b border-border/60 pb-1 text-[10px] leading-4 text-muted sm:grid-cols-[92px_minmax(0,1fr)_68px_56px_48px]">
        <span>状态</span>
        <span>条长 = |EV|</span>
        <span className="text-right">EV</span>
        <span className="hidden text-right sm:block">p_neg</span>
        <span className="hidden text-right sm:block">胜率</span>
      </div>
      <div className="grid grid-cols-[76px_minmax(0,1fr)_62px] items-center gap-x-2 sm:grid-cols-[92px_minmax(0,1fr)_68px_56px_48px]">
        {rows.map(r => {
          const v = r.ev_bp
          const cur = r.state === current
          const left = v == null ? zero : Math.min(zero, pos(v))
          const width = v == null ? 0 : Math.abs(pos(v) - zero)
          return (
            <div key={r.state} className="contents">
              <div className={cn('truncate py-1 text-[11px] leading-5', cur ? 'font-medium text-foreground' : 'text-muted')}>
                {r.state}
              </div>
              <div
                className="relative h-7"
                style={{
                  backgroundImage: 'linear-gradient(hsl(var(--border)), hsl(var(--border)))',
                  backgroundRepeat: 'no-repeat',
                  backgroundSize: '1px 100%',
                  backgroundPosition: `${zero}% 0`,
                }}
              >
                <span
                  className={cn(
                    'absolute top-1/2 h-2 -translate-y-1/2 rounded-[1px]',
                    v == null ? 'bg-muted/30' : v >= 0 ? 'bg-bull' : 'bg-bear',
                    cur ? '' : 'opacity-40',
                  )}
                  style={{ left: `${left}%`, width: `${Math.max(width, v == null ? 0 : 0.8)}%` }}
                />
              </div>
              <div className={cn('text-right font-mono text-[11px] leading-5 tabular-nums', cur ? '' : 'opacity-60')}>
                <Signed v={v} />
              </div>
              <div className={cn('hidden text-right font-mono text-[10px] leading-5 tabular-nums text-muted sm:block', cur ? '' : 'opacity-60')}>
                {r.p_neg == null ? '--' : `${r.p_neg}%`}
              </div>
              <div className={cn('hidden text-right font-mono text-[10px] leading-5 tabular-nums text-muted sm:block', cur ? '' : 'opacity-60')}>
                {r.win == null ? '--' : `${r.win}%`}
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}

function MarketGate({ g, prereg }: { g: EtfMarketGate | null | undefined; prereg?: EtfIntradayPrereg }) {
  if (!g || !g.state) return null
  const tone = g.verdict === '空仓' ? 'danger' : g.verdict === '降仓观察' ? 'warn' : 'accent'
  const gap = g.hs300 != null && g.ma60 != null ? (g.hs300 / g.ma60 - 1) * 100 : null
  const fwd = g.forward

  return (
    <Panel title="市场状态门" hint={`asof ${g.asof ?? '--'} · 五档 regime`}>
      <div className="grid gap-4 lg:grid-cols-[minmax(0,0.9fr)_minmax(0,1fr)] lg:gap-6">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
            <Label>今日市场</Label>
            <span className="text-[14px] font-semibold leading-5 text-foreground">{g.state}</span>
            <Badge tone={tone}>{g.verdict}</Badge>
            {g.f3_active && <Badge tone="warn">F3 拦截中</Badge>}
          </div>

          {/* 三个读数各占一列：指标名在上、数字在下，和下方五档的列宽无关，读起来是一块仪表 */}
          <div className="mt-3 grid grid-cols-3 gap-x-3">
            <div className="min-w-0 border-t border-border/60 pt-2">
              <div className="truncate text-[10px] leading-4 text-muted">沪深300</div>
              <div className="mt-1 font-mono text-[13px] font-semibold leading-none tabular-nums text-foreground">
                {g.hs300?.toFixed(2) ?? '--'}
              </div>
            </div>
            <div className="min-w-0 border-t border-border/60 pt-2">
              <div className="truncate text-[10px] leading-4 text-muted">MA60</div>
              <div className="mt-1 flex items-baseline gap-1.5">
                <span className="font-mono text-[13px] font-semibold leading-none tabular-nums text-foreground">
                  {g.ma60?.toFixed(2) ?? '--'}
                </span>
                {gap != null && (
                  <span className={cn('font-mono text-[10px] tabular-nums', gap < 0 ? 'text-bear' : 'text-bull')}>
                    {bp(gap, 1)}%
                  </span>
                )}
              </div>
            </div>
            <div className="min-w-0 border-t border-border/60 pt-2">
              <div className="truncate text-[10px] leading-4 text-muted">波动分位</div>
              <div className={cn(
                'mt-1 font-mono text-[13px] font-semibold leading-none tabular-nums',
                (g.vol_pct ?? 0) > 0.8 ? 'text-warning' : 'text-foreground',
              )}>
                {g.vol_pct == null ? '--' : `${(g.vol_pct * 100).toFixed(0)}%`}
              </div>
            </div>
          </div>

          <p className="mt-3 max-w-[46ch] text-[11px] leading-[1.7] text-secondary">
            {g.reason}。
            {g.ev?.ev_bp != null && (
              <>
                {' '}该状态下历史「低位买 20 日」EV <Signed v={g.ev.ev_bp} />
                <span className="text-muted">
                  （p_neg {g.ev.p_neg}% · 胜率 {g.ev.win}% · {g.ev.months} 月 · n {g.ev.n}）
                </span>
                。
              </>
            )}
          </p>

          {/* 两条验证线放在读数下面并排：都在回答「这个结论靠不靠得住」，不是「今天买不买」。
              前一条管市场门（五档 regime），后一条管仓位配置（20 日 vs 3+3）。 */}
          {(fwd || prereg) && (
            <div className="mt-3 space-y-1 border-t border-border/60 pt-2 text-[10px] leading-4 text-muted">
              {fwd && (
                <div title={fwd.read_policy}>
                  <span className="text-secondary">前瞻影子账</span>
                  {' '}· {fwd.status === 'COLLECTING' ? '采集中' : fwd.status === 'DECIDED' ? '已裁决' : '异常'}
                  {' '}· 目标组 {fwd.target.progress} 月 · 对照组 {fwd.control.progress} 月
                </div>
              )}
              {prereg && (
                <div>
                  <span className="text-secondary">前向预注册</span>
                  {' '}· 全 20 日 vs 3+3 · {prereg.forward?.status === 'DECIDED' ? '已裁决' : '采集中'}
                  {' '}· <span className="font-mono tabular-nums">{prereg.forward?.progress ?? prereg.forward_progress ?? '--'}</span> 簇
                  {' '}· 最早 {prereg.forward?.evaluation_after ?? prereg.evaluation_after}
                  {' '}<a href="#rules" className="text-accent hover:underline">对照表 →</a>
                </div>
              )}
            </div>
          )}
        </div>

        <div className="min-w-0 border-t border-border/60 pt-3 lg:border-l lg:border-t-0 lg:pl-6 lg:pt-0">
          <EvLadder states={g.states} current={g.state} />
        </div>
      </div>
    </Panel>
  )
}

// ---------- 持有期时钟 ----------
function HoldClock({ held, hold }: { held: number; hold: number }) {
  const done = Math.max(0, Math.min(held, hold))
  const left = Math.max(0, hold - done)
  const urgent = left <= 3
  const segmented = hold <= 30
  return (
    <div className="mt-2">
      <div className="flex items-baseline justify-between gap-2 text-[10px] leading-4">
        <span className="text-muted">
          已持有 <span className="font-mono tabular-nums text-secondary">{held}</span>
          <span className="text-muted/70"> / {hold}</span> 个交易日
        </span>
        <span className={cn('font-mono tabular-nums', urgent ? 'text-accent' : 'text-muted')}>
          {left > 0 ? `剩 ${left} 日到期` : '今日收盘到期'}
        </span>
      </div>
      {segmented ? (
        <div className="mt-1.5 flex gap-[2px]">
          {Array.from({ length: hold }, (_, i) => (
            <span
              key={i}
              className={cn('h-[5px] flex-1 rounded-[1px]', i < done ? (urgent ? 'bg-accent' : 'bg-secondary') : 'bg-border')}
            />
          ))}
        </div>
      ) : (
        <div className="mt-1.5 h-[5px] overflow-hidden rounded-[1px] bg-border">
          <div className={cn('h-full', urgent ? 'bg-accent' : 'bg-secondary')} style={{ width: `${(done / hold) * 100}%` }} />
        </div>
      )}
    </div>
  )
}

// ---------- 候选卡 ----------
function Metric({ k, v, tone }: { k: string; v: React.ReactNode; tone?: 'accent' | 'muted' }) {
  return (
    <div className="min-w-0 border-t border-border/60 pt-2">
      <div className="truncate text-[10px] leading-4 text-muted">{k}</div>
      <div className={cn(
        'mt-1 truncate font-mono text-[13px] font-semibold leading-none tabular-nums',
        tone === 'accent' ? 'text-accent' : tone === 'muted' ? 'text-muted' : 'text-foreground',
      )}>
        {v}
      </div>
    </div>
  )
}

/**
 * 一张卡 = 一个今天可以被判断的行业。
 *
 * 卡内信息位固定（判定 → 行业/载体 → 深度 → 三个读数 → 动作），跨卡可比：
 * 六张卡并排时，同一个数字永远在同一行，扫描成本才降得下来。
 * 主张（意向）不再单开一张表 —— 它就是同一行业的另一个事实，放在动作行下面一行。
 */
function CandidateCard({
  row, rule, order, position, intent, skipWhy, onPreview, holdings,
}: {
  row: EtfIntradayTodayRow
  rule?: EtfIntradayLayerRule
  order?: EtfStrategyOrder
  position?: EtfStrategyPosition
  intent?: EtfIntentRow
  /** 引擎给的「今天为什么没下单」；缺省时退回候选自身的理由。 */
  skipWhy?: string
  holdings?: { codes: string[]; names: string[] }
  onPreview: (symbol: string, name?: string) => void
}) {
  const [openHoldings, setOpenHoldings] = useState(false)
  const threshold = thresholdOf(rule)
  const passed = threshold != null && Math.abs(row.dd) >= threshold
  const margin = threshold == null ? null : Math.abs(row.dd) - threshold
  const hold = Number.parseInt(row.hold, 10)
  const tone = row.verdict === '核心' ? 'accent' : undefined

  return (
    <article className="flex flex-col overflow-hidden rounded-card border border-border bg-surface/70 transition-colors hover:border-foreground/20">
      <div className="px-3 pt-3">
        <div className="flex items-center gap-1.5">
          <Badge tone={tone} variant="dot">{row.verdict}</Badge>
          <span className="truncate text-[10px] leading-4 text-muted">{row.quad}</span>
        </div>
        <div className="mt-1.5 flex items-start justify-between gap-3">
          <div className="min-w-0">
            <h3 className="flex items-baseline gap-2 text-[14px] font-semibold leading-5 text-foreground">
              {row.industry}
              <span className="text-[10px] font-normal leading-4 text-muted">期望持有 {row.hold}</span>
            </h3>
            <div className="mt-0.5 flex min-w-0 items-baseline gap-1.5 text-[11px]">
              {row.carrier_name && (
                <button
                  type="button"
                  onClick={() => onPreview(row.carrier!, row.carrier_name ?? undefined)}
                  className="truncate text-left text-secondary transition-colors hover:text-accent hover:underline"
                  title="打开个券详情"
                >
                  {row.carrier_name}
                </button>
              )}
              <span className="shrink-0 font-mono text-[10px] text-muted">{row.carrier ?? '--'}</span>
            </div>
          </div>
          <div className="shrink-0 text-right">
            <div className="font-mono text-[18px] font-semibold leading-5 tabular-nums text-foreground">
              {row.dd.toFixed(1)}%
            </div>
            <div className="text-[10px] leading-4 text-muted">位置深度</div>
          </div>
        </div>

        <div className="mt-2.5">
          <DepthBar
            dd={row.dd}
            threshold={threshold}
            passed={passed}
            label={`${row.industry} 位置深度 ${row.dd.toFixed(1)}%，门槛 ${threshold == null ? '不适用' : `−${threshold}%`}`}
          />
          <div className="mt-1.5 flex items-baseline justify-between gap-2 text-[10px] leading-4">
            <span className="text-muted">0</span>
            <span className={cn('tabular-nums', passed ? 'text-accent' : 'text-muted')}>
              {threshold == null
                ? '该象限不做'
                : `门槛 −${threshold}% · ${passed ? `富余 ${margin!.toFixed(1)}pp` : `差 ${Math.abs(margin!).toFixed(1)}pp`}`}
            </span>
            <span className="text-muted">−{DD_MAX}%</span>
          </div>
        </div>

        <div className="mt-3 grid grid-cols-3 gap-x-3">
          <Metric k="波动分位" v={row.vol_pct == null ? '--' : `${row.vol_pct}%`} />
          <Metric k="20 日均额" v={`${row.amt_yi.toFixed(1)} 亿`} />
          <Metric k="现价" v={row.close == null ? '--' : row.close.toFixed(3)} />
        </div>
      </div>

      <div className="mt-3 flex flex-1 flex-col justify-end border-t border-border/60 px-3 py-2.5">
        {order ? (
          <div className="space-y-1">
            {order.legs.map(l => (
              <div key={l.symbol} className="flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5 text-[11px]">
                <span className="text-muted">限价</span>
                <span className="font-mono text-[13px] font-semibold tabular-nums text-accent">{l.limit.toFixed(3)}</span>
                <span className="font-mono tabular-nums text-secondary">× {l.shares.toLocaleString('zh-CN')}</span>
                <span className="text-muted">股</span>
                <span className="truncate text-[10px] text-muted">{l.name}</span>
              </div>
            ))}
            <div className="text-[10px] leading-4 text-muted">次日开盘挂，未成交即放弃</div>
          </div>
        ) : position ? (
          <HoldClock held={position.held ?? 0} hold={Number.isFinite(hold) ? hold : 20} />
        ) : (
          <div className="flex items-start gap-1.5 text-[11px] leading-[1.5] text-muted">
            <span aria-hidden className="mt-[5px] h-1 w-1 shrink-0 rounded-full bg-muted/60" />
            <span className="line-clamp-2">{skipWhy ?? row.reason}</span>
          </div>
        )}

        <div className="mt-2 flex items-end justify-between gap-2">
          <div className="min-w-0 text-[10px] leading-4 text-muted">
            {intent ? (
              <>
                主张 · {intent.state === 'open' ? '未入场' : intent.state === 'filled' ? '已成交' : '已结案'}
                <span className="mx-1 text-border">·</span>
                已挂 {intent.seen_days} 日
                <span className="mx-1 text-border">·</span>
                确认 {intent.scan_count}/{intent.seen_days}
                {intent.seen_days - intent.scan_count > 0 && (
                  <span className="ml-1 text-warning">漏 {intent.seen_days - intent.scan_count}</span>
                )}
              </>
            ) : (
              <span className="text-muted/70">无主张记录</span>
            )}
          </div>
          <button
            type="button"
            onClick={() => setOpenHoldings(o => !o)}
            className={cn(
              'shrink-0 rounded-chip border px-1.5 py-[1px] text-[10px] leading-4 transition-colors',
              openHoldings ? 'border-accent/40 text-accent' : 'border-border text-muted hover:text-foreground',
            )}
            title="前十大重仓股"
          >
            重仓 {openHoldings ? '▴' : '▾'}
          </button>
        </div>
      </div>

      {openHoldings && (
        <div className="border-t border-border/60 bg-elevated/30 px-3 py-2">
          {holdings && holdings.codes.length > 0 ? (
            <>
              <div className="text-[10px] leading-4 text-muted">前十大重仓 · 天天基金（无权重，按占比降序）</div>
              <div className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1">
                {holdings.codes.map((c, i) => (
                  <button
                    key={c}
                    type="button"
                    onClick={() => onPreview(c, holdings.names[i])}
                    className="text-left text-[11px] text-secondary transition-colors hover:text-accent"
                  >
                    {holdings.names[i]}
                    <span className="ml-1 font-mono text-[10px] text-muted">{c}</span>
                  </button>
                ))}
              </div>
            </>
          ) : (
            <div className="text-[11px] text-muted">没有持仓数据（新基金建仓期，或前十大重仓尚未抓取）。</div>
          )}
        </div>
      )}
    </article>
  )
}

// ---------- 视图 1：今天 ----------
/**
 * 波动定价：ATM 隐含波动率的历史分位，以及它相对 20 日跟踪波动的比价。
 *
 * 两列必须并排：它们回答的是两个不同的问题，而且**经常互相打架**。
 * 分位高只说明「IV 相对它自己的历史贵」，不代表盖得住眼前的波动；
 * 2026-12 就是个例子——500/科创的分位 84~88%，但 IV÷RV 只有 0.68~0.72。
 * 只说半句会让人以为「该卖了」。
 */
function VolPanel({ v }: { v?: EtfIvVol }) {
  if (!v || !v.rows?.length) return null
  return (
    <Panel title="波动定价" hint={`asof ${v.as_of} · ATM 隐含波动率 vs 20 日跟踪波动`}>
      <div className="space-y-1.5">
        <div className="flex items-center gap-2.5 px-1 pb-1 text-[10px] leading-none text-muted">
          <span className="w-[104px] shrink-0">标的</span>
          <span className="w-12 shrink-0 text-right">ATM IV</span>
          <span className="w-20 shrink-0">历史分位</span>
          <span className="w-12 shrink-0 text-right">RV20</span>
          <span className="w-12 shrink-0 text-right">IV÷RV</span>
          <span className="w-10 shrink-0" />
        </div>
        {v.rows.map(r => {
          const pct = Math.max(0, Math.min(1, r.iv_pct))
          const tone = pct >= 0.66 ? 'warn' : pct <= 0.34 ? 'accent' : undefined
          const word = pct >= 0.66 ? '高位' : pct <= 0.34 ? '低位' : '中位'
          const cheap = r.ratio != null && r.ratio < 1
          return (
            <div key={r.underlying} className="flex flex-wrap items-center gap-2.5 px-1 py-[3px]">
              <span className="w-[104px] shrink-0 truncate text-[11px] text-foreground" title={r.underlying}>
                {r.name}
              </span>
              <span className="w-12 shrink-0 text-right font-mono text-[11px] tabular-nums text-foreground">
                {(r.atm_iv * 100).toFixed(1)}%
              </span>
              <span className="flex w-20 shrink-0 items-center gap-1.5" title={`${(pct * 100).toFixed(0)}% · ${r.n_hist} 个历史快照`}>
                <span className="relative h-1.5 w-11 shrink-0 overflow-hidden rounded-[1px] bg-muted/25">
                  <span
                    className={cn('absolute inset-y-0 left-0',
                      pct >= 0.66 ? 'bg-warning/70' : pct <= 0.34 ? 'bg-accent/70' : 'bg-secondary')}
                    style={{ width: `${pct * 100}%` }}
                  />
                </span>
                <span className="font-mono text-[10px] tabular-nums text-muted">{(pct * 100).toFixed(0)}</span>
              </span>
              <span className="w-12 shrink-0 text-right font-mono text-[11px] tabular-nums text-secondary">
                {r.rv20 != null ? `${(r.rv20 * 100).toFixed(1)}%` : '--'}
              </span>
              <span className={cn('w-12 shrink-0 text-right font-mono text-[11px] tabular-nums',
                cheap ? 'text-accent' : 'text-secondary')}>
                {r.ratio != null ? r.ratio.toFixed(2) : '--'}
              </span>
              <span className="w-10 shrink-0">
                <Badge tone={tone} variant="dot">{word}</Badge>
              </span>
              <span className="w-full pl-[104px] text-[10px] leading-snug text-muted">
                {r.path
                  ? `同位置 n=${r.path.n} · 之后 IV÷RV 中位 ${r.path.fwd_ratio_med.toFixed(2)}`
                    + ` · 当时 IV 赢 ${Math.round(r.path.iv_wins * 100)}%`
                    + (r.path.episodes.length ? ` · ${r.path.episodes.slice(-3).join(' / ')}` : '')
                  : r.proxy
                    ? `自身快照不足 · 同类高波池化 n=${r.proxy.n}：之后 RV 降到 ${r.proxy.rv_ratio_med.toFixed(2)} 倍`
                      + ` · ${Math.round(r.proxy.fell * 100)}% 回落`
                    : '同位置样本不足，池化样本也不够 —— 不给结论'}
              </span>
            </div>
          )
        })}
      </div>
      <div className="mt-2 border-t border-border pt-2 text-[10px] leading-[1.6] text-muted">
        {v.hist_note}　<b className="text-secondary">分位</b>答「相对自己的历史贵不贵」，
        <b className="text-secondary">IV÷RV</b>答「期权盖不盖得住眼前的真实波动」，两者会打架，不要合并读。
        {v.state_ref && (
          <>
            {' '}同类高波状态下市场普遍只给 <b className="text-secondary">IV÷RV {v.state_ref.median.toFixed(2)}</b>
            （{v.state_ref.p25.toFixed(2)}~{v.state_ref.p75.toFixed(2)}，n={v.state_ref.n}）——
            高波时 IV 低于 RV 是常态，不是错价。
          </>
        )}
        这一栏是读数不是信号：三个结构（裸卖/铁鹰/买宽跨）的回测期望都在 ±0 附近。
      </div>
    </Panel>
  )
}

function TodayView({ d, acct, prereg, vol, holdings, onPreview }: {
  d: EtfIntradayPayload
  acct?: EtfWatchAccount
  prereg?: EtfIntradayPrereg
  vol?: EtfIvVol
  holdings: Record<string, { codes: string[]; names: string[] }> | undefined
  onPreview: (symbol: string, name?: string) => void
}) {
  const t = d.today
  const plan = d.strategy
  const bud = plan?.budget
  const pending = acct?.meta?.pending_fills

  const actionable = useMemo(
    () => t.rows.filter(isActionable).sort((a, b) => verdictRank(a) - verdictRank(b) || a.dd - b.dd),
    [t.rows],
  )
  const ruleOf = useMemo(() => new Map(t.rules.map(r => [r.quad, r])), [t.rules])
  const posByInd = useMemo(() => new Map((plan?.positions ?? []).map(p => [p.industry, p])), [plan])
  const orderByInd = useMemo(() => new Map((plan?.orders ?? []).map(o => [o.industry, o])), [plan])
  const intentByInd = useMemo(() => {
    const m = new Map<string, EtfIntentRow>()
    for (const r of d.intents.rows) {
      const prev = m.get(r.industry)
      // 同一行业可能有多条历史主张：优先用还活着的，其次用最新的
      if (!prev || (prev.state !== 'open' && prev.state !== 'filled')) m.set(r.industry, r)
    }
    return m
  }, [d.intents.rows])
  const strayIntents = useMemo(
    () => d.intents.rows.filter(r => !actionable.some(a => a.industry === r.industry)),
    [d.intents.rows, actionable],
  )
  const skipOf = useMemo(() => new Map((plan?.skipped ?? []).map(s => [s.industry, s.why])), [plan])

  return (
    <div className="space-y-6">
      <DecisionBar d={d} acct={acct} />
      <PerfBand perf={plan?.account_perf} />
      <LedgerBand acct={acct} />

      {bud?.frozen && !pending && (
        <Callout tone="warn" icon={AlertTriangle} className="max-w-[100ch]">
          <b>冻结只锁仓位，不锁判断。</b>
          候选照常扫描、主张照常建档，只是不开新格 —— 今天下面的卡片仍然要读，明天解冻后它们就是第一批可执行的对象。
        </Callout>
      )}

      <MarketGate g={d.market_gate} prereg={prereg} />

      <VolPanel v={vol} />

      <SectionHeading
        no="01"
        title="今日候选"
        right={`${actionable.length} 个 · 核心 ${t.counts['核心'] ?? 0} · 卫星 ${t.counts['卫星'] ?? 0} · 按档位 → 位置排`}
      />

      {actionable.length === 0 ? (
        <div className="border-t border-border pt-4 text-[12px] leading-[1.7] text-secondary">
          今天没有达标的行业 —— 这是常态，不是异常。
          <span className="ml-2 text-[11px] text-muted">
            位置不够 {t.counts['位置不够'] ?? 0} · 禁入 {t.counts['禁入'] ?? 0} · 容量不够 {t.counts['容量不够'] ?? 0}
          </span>
        </div>
      ) : (
        <div className="mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {actionable.map(r => (
            <CandidateCard
              key={r.industry}
              row={r}
              rule={ruleOf.get(r.quad)}
              order={orderByInd.get(r.industry)}
              position={posByInd.get(r.industry)}
              intent={intentByInd.get(r.industry)}
              skipWhy={skipOf.get(r.industry)}
              holdings={r.carrier ? holdings?.[r.carrier] : undefined}
              onPreview={onPreview}
            />
          ))}
        </div>
      )}

      <SectionHeading
        no="02"
        title="全行业阶梯"
        right={`${t.rows.length} 个行业 · 按位置深度排 · 竖线 = 该象限的门槛`}
        lead="深度尺回答「离门槛还差几个点」。判定只看两件事：位置够不够、象限做不做 —— 其余理由写在悬浮提示里。"
      />

      <Panel className="mt-3" flush>
        {/* 两列用多栏流（不是 grid）：深度是有序的，grid 会横着填，把「越往下越深」打断 */}
        <ol className="xl:columns-2 xl:gap-x-6">
          {t.rows
            .slice()
            .sort((a, b) => a.dd - b.dd)
            .map(r => {
              const rule = ruleOf.get(r.quad)
              const th = thresholdOf(rule)
              const hit = th != null && Math.abs(r.dd) >= th
              const margin = th == null ? null : Math.abs(r.dd) - th
              const active = isActionable(r)
              return (
                <li
                  key={r.industry}
                  className="flex items-center gap-2.5 break-inside-avoid border-b border-border/50 px-3 py-[5px] transition-colors hover:bg-elevated/40"
                  title={`${r.quad} · ${r.reason}`}
                >
                  <span className={cn('w-12 shrink-0 truncate text-[11px]', active ? 'text-foreground' : 'text-muted')}>
                    {r.industry}
                  </span>
                  <DepthBar dd={r.dd} threshold={th} passed={hit} size="sm" className="min-w-0 flex-1" />
                  <span className={cn('w-11 shrink-0 text-right font-mono text-[11px] tabular-nums', active ? 'text-foreground' : 'text-muted')}>
                    {r.dd.toFixed(1)}%
                  </span>
                  <span className={cn(
                    'w-[54px] shrink-0 text-right font-mono text-[10px] tabular-nums',
                    hit ? 'text-accent' : 'text-muted/70',
                  )}>
                    {margin == null ? '—' : `${margin >= 0 ? '+' : '−'}${Math.abs(margin).toFixed(1)}`}
                  </span>
                  <span className="w-16 shrink-0">
                    <Badge tone={VERDICT_DOT[r.verdict] === 'neutral' ? undefined : VERDICT_DOT[r.verdict]} variant="dot">
                      {r.verdict}
                    </Badge>
                  </span>
                </li>
              )
            })}
        </ol>
        <div className="border-t border-border px-3 py-2 text-[10px] leading-4 text-muted">
          竖线 = 该象限的门槛，右侧 +/− 是超出或不足门槛的点数（pp）。门槛按象限分：核心 ≤ −30%、卫星 ≤ −35%（且 &gt; −50%）、观察 ≤ −45%；趋势↓·周期大不做。
          这些是临时阈值（F2 通过后 200 日中位反推），不是独立样本验证出来的。
        </div>
      </Panel>

      {strayIntents.length > 0 && (
        <>
          <SectionHeading
            no="03"
            title="场外主张"
            right={`${strayIntents.length} 条 · 不在今日候选里`}
            lead="主张跨日累积：行业掉出候选、或已结案，但持有期还没走完的，仍然记在这里。"
          />
          <Panel className="mt-3" flush>
            <div className="overflow-x-auto">
              <table className="w-full">
                <thead>
                  <tr>
                    <Th align="left">行业</Th>
                    <Th align="left">状态</Th>
                    <Th>档</Th>
                    <Th>已挂</Th>
                    <Th>确认</Th>
                    <Th>计划</Th>
                    <Th>成交日</Th>
                    <Th>浮盈</Th>
                  </tr>
                </thead>
                <tbody>
                  {strayIntents.map(r => {
                    const gap = r.seen_days - r.scan_count
                    return (
                      <tr key={r.id}>
                        <Td align="left">{r.industry}</Td>
                        <Td align="left">
                          <Badge
                            tone={r.state === 'open' || r.state === 'filled' ? 'accent' : r.state === 'closed' ? undefined : 'warn'}
                            variant="dot"
                          >
                            {r.state === 'open' ? '未入场' : r.state === 'filled' ? '已成交' : r.state === 'closed' ? '已结案' : r.state === 'invalidated' ? '已失效' : '已过期'}
                          </Badge>
                          {r.paper_still_held && <Badge tone="warn" className="ml-1">超期未平</Badge>}
                        </Td>
                        <Td className="text-muted">{r.tier}</Td>
                        <Td className="tabular-nums">{r.seen_days} 日</Td>
                        <Td className="tabular-nums">
                          {r.scan_count}
                          {gap > 0 && <span className="ml-1 text-warning">(漏 {gap})</span>}
                        </Td>
                        <Td className="tabular-nums text-muted">{r.hold_days ? `${r.hold_days} 日` : '--'}</Td>
                        <Td className="tabular-nums text-muted">{r.fill_date ?? '--'}</Td>
                        <Td>{r.ret_pct == null ? <span className="text-muted">--</span> : <Signed v={r.ret_pct} />}</Td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </Panel>
        </>
      )}

      {d.intents.orphans.length > 0 && (
        <div className="border-t border-border pt-2 text-[11px] leading-[1.6] text-warning">
          模拟盘有 ETF 持仓、但决策台没有对应主张：{d.intents.orphans.map(o => o.symbol).join('、')}
          （人工下单或 auto_rules 建仓，未计入主张）。
        </div>
      )}
    </div>
  )
}

/** 小数 → 百分数（预注册基线一律以小数存：0.0739 = 7.39%）。 */
function pct1(v: number | null | undefined, digits = 1) {
  if (v == null || Number.isNaN(v)) return '--'
  return `${(v * 100).toFixed(digits)}%`
}

/** OOS 干跑只作基线、不作证据 —— 这一行必须写清楚，否则它会被当成「3+3 输过」的证据。 */
function oosLine(p: EtfIntradayPrereg): string | null {
  const e = p.oos_dry_run?.early
  const l = p.oos_dry_run?.late
  const ea = e?.all20
  const e3 = e?.['3+3']
  const la = l?.all20
  const l3 = l?.['3+3']
  if (!ea || !e3 || !la || !l3) return null
  const lateCost = (la.ann - l3.ann) * 100
  return `OOS 干跑（按簇 ${p.oos_split_cluster ?? '--'} 切前后半）：早期 3+3 的回撤反而更深（${pct1(e3.mdd)} vs ${pct1(ea.mdd)}），`
    + `晚期更好（${pct1(l3.mdd)} vs ${pct1(la.mdd)}）但年化代价 ${lateCost.toFixed(2)}pp 超预算 —— `
    + '干跑只作基线，不作证据；证据是前向 ≥3 簇。'
}

// ---------- 视图 2：规则 ----------
const LEVEL_TONE: Record<string, 'accent' | 'warn' | 'danger' | undefined> = {
  已采纳: 'accent', 已验证: undefined, 待验证: 'warn', 禁止: 'danger',
}

function RulesView({ d, acct, prereg }: { d: EtfIntradayPayload; acct?: EtfWatchAccount; prereg?: EtfIntradayPrereg }) {
  const plan = d.strategy
  const res = d.research.strategy?.data
  const bud = plan?.budget
  const holdDays = plan?.rules?.hold_days ?? 20
  const pending = acct?.meta?.pending_fills
  const idle = plan?.idle
  // 闲置资金的去处是 GC001：T 日卖出、T+1 回笼，账本上没有持仓，所以这里没有
  // 「国债市值」，只有「今天有多少钱该出借、多少手」。实盘由条件单执行（14:50）。
  const idleReady = (idle?.lots ?? 0) > 0
  // 收益数字一律从预注册基线读：写死的那种「依据」会随重跑悄悄变成假话。
  const base20 = prereg?.baseline?.all20
  const base33 = prereg?.baseline?.['3+3']
  const costBudget = prereg?.cost_budget_pct ?? 1.5

  if (!plan && !res) {
    return (
      <div className="py-12 text-center text-[12px] text-muted">
        还没有策略读数：重跑 <code className="text-[11px]">analysis/etf_intraday.py</code> 生成预算块，
        <code className="text-[11px] ml-1">analysis/etf_strategy_research.py</code> 生成证据快照。
      </div>
    )
  }

  // 证据数字一律来自 res（研究快照），不在页面里写死 —— 写死的那种「依据」会随着
  // 重跑悄悄变成假话。
  const carrier = res?.carrier
  const exit = res?.exit
  const tsp = res?.t_spread
  const rules: { rule: string; now: string; why: string; level: '已采纳' | '已验证' | '待验证' | '禁止' }[] = [
    {
      rule: '入场',
      now: '候选段首日收盘确认 → 次日开盘挂限价 = 信号收盘 × 1.03；未成交就放弃',
      why: '34 事件 / 14 月：开盘中位 +49bp，收盘 +1.5bp（t=2.47，in-sample）',
      level: '已采纳',
    },
    {
      rule: '仓位',
      now: '权益 / 6 一格，最多 6 格，剩余做 GC001 逆回购（万 0.1/天）',
      why: base20
        ? `JB0 回放（按日盯市、含未平仓）年化 ${pct1(base20.ann)} / MDD ${pct1(base20.mdd)} / 最差 20 日 ${pct1(base20.worst20)}`
          + `；档位仓位在 6 个候选时合计 240%，装不下`
        : 'JB0 回放：收益读数以预注册基线为准（协议未落盘时读不到）；档位仓位在 6 个候选时合计 240%，装不下',
      level: '已采纳',
    },
    {
      rule: '载体',
      now: '同行业拆 2 只等权（20 日均额前 2，均需 ≥5,000 万；只有一只达标就不拆）',
      why: carrier
        ? `行业内 20 日收益 sd 中位 ${carrier.sd_med_bp.toFixed(0)}bp、极差 ${carrier.range_med_bp.toFixed(0)}bp；载体 IC 都在 ±0.04 内 ⇒ 降方差，不选 alpha`
        : '行业内载体离散大、无可观测变量可预测 ⇒ 拆 2 只降方差',
      level: '已验证',
    },
    {
      rule: '出场',
      now: '第 20 个交易日收盘卖出；不设价格止损、不摊平、不加杠杆',
      why: exit
        ? `20 日 EV ${exit.holding.find(x => x.days === 20)?.ev_bp ?? '--'}bp、p10 ${exit.holding.find(x => x.days === 20)?.p10_bp ?? '--'}bp；−3% 止损触发 47%、EV 砍到 +755bp；−8% 止损触发 18%、EV 不变`
        : '价格止损在跳空面前无效；风险由 p10 定仓',
      level: '已验证',
    },
    {
      rule: '日内 T',
      now: '不做；开仓只在 09:30–10:00，10:00 之后不追价',
      why: tsp
        ? `d 与当日收益 corr ${tsp.corr_day_ret}：上涨日 ${bp(tsp.up.mean_bp)}bp、下跌日 +${tsp.down.mean_bp}bp；毛 ${tsp.d_mean_bp}bp < 双边成本 ${tsp.round_trip_cost_bp}bp`
        : '与当日方向强负相关，胜率是样本期方向的产物',
      level: '禁止',
    },
    {
      rule: '格位分配',
      now: '格位不够时：位置深的先上，同深度按波动分位',
      why: '14 个排序变量里 13 个月度 CI 含 0；唯一排除 0 的关注度变量过不了多重检验 ⇒ 只当分配规则，不当 alpha',
      level: '待验证',
    },
    {
      rule: '分仓',
      now: '不做 3 核心 + 3 卫星；维持全 20 日',
      why: base33 && base20
        ? `3+3 年化 ${pct1(base33.ann)}（比全 20 日少 ${((base20.ann - base33.ann) * 100).toFixed(1)}pp）`
          + `换回撤 ${pct1(base33.mdd)}（改善 ${((base33.mdd - base20.mdd) * 100).toFixed(1)}pp）；`
          + `但账户层配置排序在去一簇/半样本下只有 42–62% 支持 ⇒ 不可识别，等前向 ${prereg?.required_clusters ?? 3} 簇`
        : `3+3 的尾部优势在去一簇检验里 42–62%，接近随机 ⇒ 不切换，等前向 ${prereg?.required_clusters ?? 3} 簇`,
      level: '待验证',
    },
  ]

  return (
    <div className="space-y-6">
      <Callout tone="accent" icon={Clock}>
        <b>只有一个策略：JB0。六格等权、固定 20 个交易日、剩余资金做 GC001 逆回购。</b>
        它和账户（<code className="text-[11px]">data/etf_watch/account.json</code>）跑同一套规则；
        页面的「档位」只表达期望持有期，仓位由「还剩几格」决定。
        <span className="mt-1 block text-muted">
          参数已冻结（2026-12-05）：账户层的配置排序在 8 个簇下去一簇/半样本只有 42–62% 支持，
          <b className="text-foreground">不可识别</b> —— 继续切回测是在拟合噪声，所以规则不再调，只等预注册实验。
        </span>
      </Callout>

      {plan?.error && (
        <Callout tone="warn" icon={AlertTriangle}>
          预算计划生成失败：{plan.error}。候选表仍然可读，但今天没有可执行的格位建议。
        </Callout>
      )}

      {bud && (
        <StatStrip
          divider
          items={[
            { label: '账户权益', value: money(bud.equity), sub: `账户读数 ${plan?.identity?.account_asof ?? '--'}` },
            { label: '一格', value: money(bud.slot_amount), tone: 'accent', sub: `权益 / ${bud.slots}` },
            {
              label: '已用 / 剩余格',
              value: `${bud.used_slots} / ${bud.free_slots}`,
              tone: bud.frozen && bud.free_slots === 0 ? 'warn' : undefined,
              // 腿 1 用账户事实的市值（positions 求和），不用 `bud.leg1_value`：
              // 后者是「格数 × 每格」，等于把零钱也算成持仓，6 格时直接等于权益。
              sub: bud.frozen ?? `腿 1 市值 ${money(acct?.state?.leg1?.value ?? bud.leg1_value)}`,
            },
            {
              label: '闲置资金 · GC001',
              value: money(idle?.target ?? 0),
              sub: pending
                ? `待核销 ${pending.legs ?? '?'} 条腿 · 读数失真`
                : idleReady
                  ? `${(idle?.lots ?? 0).toLocaleString()} 手 · 万 ${idle?.fee_bp ?? 0.1}/天 · 14:50 条件单出借`
                  : (idle?.target ?? 0) > 0
                    ? `不足 ${money(idle?.min ?? 1000)} 一手，留在现金`
                    : '满格，没有闲置资金',
            },
          ]}
        />
      )}

      <SectionHeading
        no="01"
        title="位置门槛：按象限分三条线"
        right="档位只决定期望持有期，不决定仓位"
        lead="同样是跌，趋势向上的低波行业跌 30% 就能做，趋势向下的要跌 45%。门槛写在深度尺上，读卡时不用回来查表。"
      />
      <div className="mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {d.today.rules.map(r => {
          const lo = r.dd_lo == null ? null : Math.abs(Math.round(r.dd_lo * 100))
          const hi = r.dd_hi == null ? null : Math.abs(Math.round(r.dd_hi * 100))
          const open = lo == null || hi == null
          return (
            <div key={r.quad} className="rounded-card border border-border bg-surface/70 p-3">
              <div className="flex items-center justify-between gap-2">
                <span className="truncate text-[11px] text-secondary">{r.quad}</span>
                <Badge tone={BUCKET_TONE[r.bucket]}>{r.bucket}</Badge>
              </div>
              <div className="mt-2 font-mono text-[18px] font-semibold leading-none tabular-nums text-foreground">
                {open ? '不做' : `−${hi}%`}
              </div>
              <div className="mt-1 text-[10px] leading-4 text-muted">
                {open ? '样本不足，不构成规则' : lo === 100 ? '位置够深就买，不设下界' : `且需 > −${lo}%`}
                <span className="mx-1 text-border">·</span>
                期望持有 {r.hold}
              </div>
              <div className="mt-2 border-t border-border/60 pt-2 text-[10px] leading-[1.55] text-muted">{r.note}</div>
            </div>
          )
        })}
      </div>

      <SectionHeading no="02" title="规则与证据等级" right="已采纳 = 账户在执行；禁止 = 不要加回来" />
      <div className="mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {rules.map(r => (
          <div key={r.rule} className="flex flex-col rounded-card border border-border bg-surface/70 p-3">
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-[13px] font-semibold leading-5 text-foreground">{r.rule}</h3>
              <Badge tone={LEVEL_TONE[r.level]}>{r.level}</Badge>
            </div>
            <p className="mt-1.5 text-[11px] leading-[1.65] text-secondary">{r.now}</p>
            <p className="mt-auto border-t border-border/60 pt-2 text-[10px] leading-[1.6] text-muted">{r.why}</p>
          </div>
        ))}
      </div>

      <SectionHeading
        no="03"
        title="前向预注册：全 20 日 vs 3 核心 + 3 卫星"
        right={prereg ? `协议 ${prereg.protocol_sha256.slice(0, 8)} · 封签 ${prereg.registered_at}` : '协议未落盘'}
        lead="这一节回答「这套配置该不该换」，不回答「今天做什么」。规则先写死、样本后进来，收集期不输出收益 —— 否则「边看边改口径」会让两年白等。"
      />
      <div className="mt-3">
        <PreregPanel p={prereg} costBudget={costBudget} />
      </div>

      <SectionHeading no="04" title="执行卡" right="开仓用早盘，不做日内 T" />
      <Panel className="mt-3" flush>
        <table className="w-full">
          <thead>
            <tr><Th align="left">时间</Th><Th align="left">动作</Th><Th align="left">判据</Th></tr>
          </thead>
          <tbody>
            {[
              ['前一晚', '按「今天」页的下单行设条件单：限价 = 信号收盘 ×1.03', '未成交则第二天放弃，不追'],
              ['09:30–10:00', '成交窗口（占全天成交约 30%）', '流动性约为均匀时段的 3 倍，冲击最小'],
              ['10:00 之后', '不再限价追；若已错过，等下一次事件', '价格偏移的时点优势不稳定'],
              ['持有期内', '不操作：不补仓、不摊平、不设价格止损', '−8% 止损触发率 18%，EV 不变'],
              [`第 ${holdDays} 个交易日`, '收盘卖出', '到期无条件了结，不因候选失效提前'],
            ].map(([a, b, c]) => (
              <tr key={a}>
                <Td align="left" className="whitespace-nowrap font-mono tabular-nums">{a}</Td>
                <Td align="left">{b}</Td>
                <Td align="left" className="text-[11px] text-muted">{c}</Td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>

      <SectionHeading no="05" title="挂单：低吸阶梯" right="maker · 以开盘价向下挂" />
      <Panel className="mt-3" flush>
        <div className="overflow-x-auto">
          <table className="w-full">
            <thead>
              <tr>
                <Th align="left">挂单价</Th>
                <Th>成交率</Th>
                <Th>成交价相对 VWAP</Th>
                <Th>成交后 → 收盘（中位）</Th>
                <Th>合计</Th>
              </tr>
            </thead>
            <tbody>
              {d.limit_buy.map(r => (
                <tr key={r.x}>
                  <Td align="left" className="whitespace-nowrap font-mono tabular-nums">
                    {r.x === 0 ? '开盘价' : `−${r.x}bp`}
                  </Td>
                  <Td>
                    <div className="flex items-center justify-end gap-2">
                      <div className="h-1 w-16 overflow-hidden rounded-[1px] bg-muted/20">
                        <div className="h-full bg-secondary" style={{ width: `${Math.min(100, r.hit)}%` }} />
                      </div>
                      <span className="w-10 font-mono tabular-nums">{pct(r.hit)}</span>
                    </div>
                  </Td>
                  <Td><CostBp v={r.imp_filled != null ? -r.imp_filled : null} /></Td>
                  <Td><Signed v={r.post_med_bp} /></Td>
                  <Td><Signed v={r.net_bp} /></Td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="border-t border-border px-3 py-2 text-[11px] leading-[1.65] text-muted">
          挂得越低，接到的是越弱的标的：−30bp 档成交率 86%，但成交后中位还要再跌。
          挂单的优势在成本，不在选时；高抛侧没有对应优势，不设卖单。
        </div>
      </Panel>
    </div>
  )
}

// ---------- 前向预注册 ----------
/**
 * 预注册实验「全 20 日 vs 3 核心 + 3 卫星」。
 *
 * 页面在这里只做两件事，都不许省：
 *   1) 把「判据」写在「结果」旁边 —— MDD 与最差 20 日同日期配对，年化代价 ≤ 1.5pp；
 *      只写基线数字不写判据，读者会拿年化高低当唯一标准，从而得出「3+3 更差」的反向结论；
 *   2) 写明「收集期不输出收益」—— 这是这一整套东西唯一防住「边看边改口径」的机制。
 */
function PreregPanel({ p, costBudget }: { p?: EtfIntradayPrereg; costBudget: number }) {
  if (!p) {
    return (
      <Panel flush>
        <div className="px-3 py-6 text-center text-[11px] leading-relaxed text-muted">
          还没有预注册协议：先跑 <code className="text-[10px]">analysis/etf_prereg_20_vs_3x3.py</code> 封签，
          再由盘后任务 <code className="text-[10px]">etf_prereg_forward.py</code> 收账。
          协议不在，就不要拿回测结论当「已验证」。
        </div>
      </Panel>
    )
  }
  const fwd = p.forward
  const status = fwd?.status ?? p.status
  const decided = status === 'DECIDED'
  const progress = fwd?.progress ?? p.forward_progress ?? '--'
  const [doneRaw, totalRaw] = progress.split('/')
  const done = Number.parseInt(doneRaw, 10) || 0
  const total = Number.parseInt(totalRaw, 10) || fwd?.required_clusters || p.required_clusters
  const all20 = p.baseline?.all20
  const sat33 = p.baseline?.['3+3']
  const vd = p.verdict
  const oos = oosLine(p)

  // 差列：三个指标都是「越大越好」（回撤是负数，越接近 0 越好），所以正 = 改善、负 = 代价。
  const delta = (a?: number, b?: number, opt?: { digits?: number; scale?: number; unit?: string }) => {
    if (a == null || b == null) return null
    const digits = opt?.digits ?? 1
    const unit = opt?.unit ?? 'pp'
    const d = (b - a) * (opt?.scale ?? 100)
    const tone = d > 0 ? 'text-accent' : d < 0 ? 'text-warning' : 'text-muted'
    return <span className={cn('font-mono tabular-nums', tone)}>{d > 0 ? '+' : ''}{d.toFixed(digits)}{unit}</span>
  }

  return (
    <Panel title="实验账本" hint={`asof ${fwd?.asof ?? p.forward_start} · 7 年全样本基线 · 前向 ${status}`}>
      <div className="grid gap-4 lg:grid-cols-[minmax(0,0.85fr)_minmax(0,1.15fr)] lg:gap-6">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <Badge tone={decided ? 'accent' : 'warn'} variant="dot">{decided ? '已裁决' : 'COLLECTING'}</Badge>
            <span className="text-[10px] leading-4 text-muted">收集期不输出收益 —— 防「边看边改口径」</span>
          </div>
          <div className="mt-2 flex items-baseline gap-2">
            <span className="font-mono text-[22px] font-semibold leading-none tabular-nums text-foreground">{progress}</span>
            <span className="text-[11px] leading-4 text-muted">簇 · 需 {total} 个新簇全部结算到 200 日</span>
          </div>
          <div className="mt-2 flex gap-1" aria-hidden>
            {Array.from({ length: total }, (_, i) => (
              <span key={i} className={cn('h-2 flex-1 rounded-[1px]', i < done ? 'bg-accent' : 'bg-border')} />
            ))}
          </div>

          <dl className="mt-3 space-y-1 text-[10px] leading-4">
            <div className="flex gap-2">
              <dt className="w-[52px] shrink-0 text-muted">起始</dt>
              <dd className="font-mono tabular-nums text-secondary">{fwd?.forward_start ?? p.forward_start}</dd>
            </div>
            <div className="flex gap-2">
              <dt className="w-[52px] shrink-0 text-muted">最早评估</dt>
              <dd className="text-secondary">{fwd?.evaluation_after ?? p.evaluation_after}</dd>
            </div>
            <div className="flex gap-2">
              <dt className="w-[52px] shrink-0 text-muted">暂停线</dt>
              <dd className="text-secondary">任一配置单簇回撤 &gt; 15% → 暂停等复核</dd>
            </div>
            <div className="flex gap-2">
              <dt className="w-[52px] shrink-0 text-muted">协议</dt>
              <dd className="break-all font-mono text-muted">{p.protocol_sha256}</dd>
            </div>
          </dl>

          <div className="mt-2 border-t border-border/60 pt-2 text-[10px] leading-[1.65] text-muted">
            判决条件：3+3 的 <b className="text-foreground">MDD 与最差 20 日</b>（同日期配对）都优于全 20 日，
            且年化 ≥ 全 20 日 − {costBudget}pp。
            {vd && (
              <>
                {' '}封签时的裁决{' '}
                <span className="font-mono">
                  tail {vd.tail_ok ? '✓' : '✗'} · cost {vd.cost_ok ? '✓' : '✗'} · switch {vd.switch ? '✓' : '✗'}
                </span>
                {' → '}
                <b className="text-foreground">{p.decision === 'keep_all20' ? '维持全 20 日' : (p.decision ?? '--')}</b>
              </>
            )}
          </div>
        </div>

        <div className="min-w-0 border-t border-border/60 pt-3 lg:border-l lg:border-t-0 lg:pl-6 lg:pt-0">
          <table className="w-full">
            <thead>
              <tr>
                <Th align="left">指标</Th>
                <Th>全 20 日 · 现行</Th>
                <Th>3 核心 + 3 卫星</Th>
                <Th>差</Th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <Td align="left">年化</Td>
                <Td>{pct1(all20?.ann)}</Td>
                <Td>{pct1(sat33?.ann)}</Td>
                <Td>{delta(all20?.ann, sat33?.ann)}</Td>
              </tr>
              <tr>
                <Td align="left">最大回撤</Td>
                <Td>{pct1(all20?.mdd)}</Td>
                <Td>{pct1(sat33?.mdd)}</Td>
                <Td>{delta(all20?.mdd, sat33?.mdd)}</Td>
              </tr>
              <tr>
                <Td align="left">最差 20 日</Td>
                <Td>{pct1(all20?.worst20)}</Td>
                <Td>{pct1(sat33?.worst20)}</Td>
                <Td>{delta(all20?.worst20, sat33?.worst20)}</Td>
              </tr>
              <tr>
                <Td align="left">年化 / |MDD|</Td>
                <Td>{all20?.ratio?.toFixed(3) ?? '--'}</Td>
                <Td>{sat33?.ratio?.toFixed(3) ?? '--'}</Td>
                <Td>{delta(all20?.ratio, sat33?.ratio, { digits: 3, scale: 1, unit: '' })}</Td>
              </tr>
            </tbody>
          </table>
          <div className="mt-2 space-y-1 text-[10px] leading-[1.65] text-muted">
            <div>
              全样本基线才 {all20?.years?.toFixed(1) ?? '--'} 年：<b className="text-foreground">差列的正负不是显著性</b>，
              是「要收益还是要尾部」的代价表。3+3 买到的是尾部，不是收益。
            </div>
            {oos && <div>{oos}</div>}
            <div>
              两种口径别混：本节每事件 1 载体（预注册口径），账户 live 是每行业拆 2 载体 —— 所以这里的年化
              不会等于账户实际收益。
            </div>
          </div>
        </div>
      </div>
    </Panel>
  )
}

// ---------- 视图 3：行业地图 ----------
/** 轴刻度：按量程取整步长，避免「一屏只有一个 0」或刻度糊成一片。 */
function ticks(lo: number, hi: number) {
  const span = hi - lo
  const step = span > 40 ? 10 : span > 20 ? 5 : span > 8 ? 2 : 1
  const out: number[] = []
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) out.push(v)
  return out
}

function Scatter({ rows, candidates }: { rows: EtfIntradayMapRow[]; candidates: Set<string> }) {
  // 右侧留 64px：标签画在点的右上方，18px 会被容器裁掉。
  const W = 760, H = 360, L = 56, R = 64, T = 18, B = 46
  if (!rows.length) return <div className="py-8 text-center text-[12px] text-muted">没有行业数据</div>
  const xs = rows.map(r => r.trend_ann)
  const ys = rows.map(r => r.cyc)
  const xlo = Math.floor(Math.min(...xs) - 1), xhi = Math.ceil(Math.max(...xs) + 1)
  const ylo = Math.floor(Math.min(...ys) - 2), yhi = Math.ceil(Math.max(...ys) + 2)
  const x = (v: number) => L + ((v - xlo) / (xhi - xlo)) * (W - L - R)
  const y = (v: number) => T + (H - T - B) * (1 - (v - ylo) / (yhi - ylo))
  const color = (q: string) => q.startsWith('趋势↑')
    ? (q.endsWith('周期大') ? 'hsl(var(--cat-1))' : 'hsl(var(--cat-3))')
    : (q.endsWith('周期大') ? 'hsl(var(--cat-5))' : 'hsl(var(--cat-4))')

  const zones = [
    { q: '趋势↑·周期大', x0: x(0), x1: x(xhi), y0: y(yhi), y1: y(20) },
    { q: '趋势↓·周期大', x0: x(xlo), x1: x(0), y0: y(yhi), y1: y(20) },
    { q: '趋势↑·周期小', x0: x(0), x1: x(xhi), y0: y(20), y1: y(ylo) },
    { q: '趋势↓·周期小', x0: x(xlo), x1: x(0), y0: y(20), y1: y(ylo) },
  ]
  // 标签描边用页面底色：20 个行业的名字必然有重叠，描边让每个名字在别人的名字上仍然读得出来
  const halo = { stroke: 'hsl(var(--base))', strokeWidth: 3, paintOrder: 'stroke' as const }

  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full" role="img" aria-label="行业趋势与周期分布">
      {/* 四象限底色：只到 5% 不透明度，用来分区，不用来分类 */}
      {zones.map(z => (
        <g key={z.q}>
          <rect
            x={Math.min(z.x0, z.x1)} y={Math.min(z.y0, z.y1)}
            width={Math.abs(z.x1 - z.x0)} height={Math.abs(z.y1 - z.y0)}
            fill={color(z.q)} opacity={0.05}
          />
          <text
            x={z.q.startsWith('趋势↑') ? z.x1 - 6 : z.x0 + 6}
            y={z.q.endsWith('周期大') ? z.y0 + 12 : z.y1 - 6}
            textAnchor={z.q.startsWith('趋势↑') ? 'end' : 'start'}
            fontSize={10}
            fill="hsl(var(--fg-muted))"
            opacity={0.75}
          >
            {z.q}
          </text>
        </g>
      ))}
      {ticks(ylo, yhi).map(v => (
        <g key={`y${v}`}>
          <line x1={L} y1={y(v)} x2={W - R} y2={y(v)} stroke="hsl(var(--border))" strokeWidth={0.6} opacity={0.5} />
          <text x={L - 6} y={y(v) + 3} textAnchor="end" fontSize={10} fill="hsl(var(--fg-muted))">{v}</text>
        </g>
      ))}
      {ticks(xlo, xhi).map(v => (
        <g key={`x${v}`}>
          <line x1={x(v)} y1={H - B} x2={x(v)} y2={H - B + 4} stroke="hsl(var(--border))" strokeWidth={0.6} />
          <text x={x(v)} y={H - B + 15} textAnchor="middle" fontSize={10} fill="hsl(var(--fg-muted))">{v}</text>
        </g>
      ))}
      <line x1={x(0)} y1={T} x2={x(0)} y2={H - B} stroke="hsl(var(--border))" strokeWidth={1.2} strokeDasharray="4 3" />
      <line x1={L} y1={y(20)} x2={W - R} y2={y(20)} stroke="hsl(var(--border))" strokeWidth={1.2} strokeDasharray="4 3" />
      {rows.map(r => {
        const hot = candidates.has(r.ind)
        return (
          <g key={r.ind}>
            <title>{`${r.ind} · ${r.quad} · 趋势 ${r.trend_ann.toFixed(1)}% / 周期 ${r.cyc.toFixed(1)} · 距 10 年高点 ${r.dd10.toFixed(1)}%`}</title>
            {hot && <circle cx={x(r.trend_ann)} cy={y(r.cyc)} r={9} fill="hsl(var(--base))" fillOpacity={0.6} stroke="hsl(var(--accent))" strokeWidth={1} />}
            <circle cx={x(r.trend_ann)} cy={y(r.cyc)} r={hot ? 4.5 : 3.5} fill={color(r.quad)} opacity={hot ? 1 : 0.75} />
            <text
              x={x(r.trend_ann) + 7}
              y={y(r.cyc) + (hot ? -7 : 3.5)}
              fontSize={10}
              fill={hot ? 'hsl(var(--fg-primary))' : 'hsl(var(--fg-secondary))'}
              opacity={hot ? 1 : 0.8}
              {...halo}
            >
              {r.ind}
            </text>
          </g>
        )
      })}
      <text x={(L + W - R) / 2} y={H - 8} textAnchor="middle" fontSize={10} fill="hsl(var(--fg-muted))">
        10 年对数趋势年化（%）→
      </text>
      <text x={14} y={H - B - 6} fontSize={10} fill="hsl(var(--fg-muted))" transform={`rotate(-90 14 ${H - B - 6})`} textAnchor="start">
        周期波动（残差标准差）
      </text>
    </svg>
  )
}

function MapView({ d }: { d: EtfIntradayPayload }) {
  const q = d.today.quadrants ?? []
  const candidates = useMemo(
    () => new Set(d.today.rows.filter(isActionable).map(r => r.industry)),
    [d.today.rows],
  )
  const bucketOf = useMemo(() => new Map(d.today.rules.map(r => [r.quad, r.bucket])), [d.today.rules])

  return (
    <div className="space-y-6">
      <Panel title="趋势 × 周期：行业的两个基因" hint="10 年对数趋势 vs 围绕趋势的残差波动">
        <div className="px-1 pt-1">
          <Scatter rows={d.today.map} candidates={candidates} />
        </div>
        <div className="border-t border-border px-3 py-2 text-[11px] leading-[1.65] text-muted">
          虚线在 0 与 20 处切出四格。蓝圈 = 今天的候选。右上：高波成长（电子/计算机/通信）；
          左上：低波稳态（银行/煤炭/化工）；左下：趋势向下的低波（地产/交运）。
        </div>
      </Panel>

      <SectionHeading no="01" title="四象限：跌 35% 之后 200 日" right="行业指数 · 1996–2026 · 胜率以 50% 为中线" />
      <div className="mt-3 grid gap-3 sm:grid-cols-2">
        {q.map(r => {
          const bucket = bucketOf.get(r.quad)
          return (
            <div key={r.quad} className="rounded-card border border-border bg-surface/70 p-3">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[13px] font-semibold leading-5 text-foreground">{r.quad}</span>
                <Badge tone={BUCKET_TONE[bucket ?? '']}>{bucket ?? '—'}</Badge>
              </div>
              <div className="mt-2 flex items-baseline gap-2">
                <span className="font-mono text-[18px] font-semibold leading-none tabular-nums">
                  <Signed v={r.f2_med} />
                </span>
                <span className="text-[10px] leading-4 text-muted">F2 通过后 200 日中位 · {r.n_ind} 个行业</span>
              </div>
              <div className="mt-2.5">
                <div className="flex items-baseline justify-between text-[10px] leading-4 text-muted">
                  <span>200 日胜率</span>
                  <span className="font-mono tabular-nums text-secondary">{pct(r.win)}</span>
                </div>
                <div className="relative mt-1 h-1.5 rounded-[1px] bg-muted/20">
                  <div className="h-full rounded-[1px] bg-accent/70" style={{ width: `${Math.min(100, r.win)}%` }} />
                  <span aria-hidden className="absolute -top-[2px] -bottom-[2px] left-1/2 w-px bg-foreground/40" />
                </div>
              </div>
              <div className="mt-2 flex items-baseline gap-2 text-[10px] leading-4">
                <span className="text-muted">全体中位</span>
                <span className="font-mono tabular-nums text-secondary"><Signed v={r.med} /></span>
              </div>
              <div className="mt-2 border-t border-border/60 pt-2 text-[11px] leading-[1.6] text-muted">
                {r.industries.join('、')}
              </div>
            </div>
          )
        })}
      </div>
      <div className="border-t border-border pt-2 text-[11px] leading-[1.7] text-muted">
        四个象限里只有「趋势↑ · 周期小」为正（F2 通过后 +6.7%），「趋势↑ · 周期大」是 −4.2%。
        但这个 +6.7% 是 6 个行业「先各自取中位数、再取中位数」得来的 —— 去掉银行、煤炭、军工里的任意一个就翻负（−1.1%）。
        它支撑「哪些象限能做」，<b className="text-foreground">不支撑</b>「分散了就更安全」：6 个行业涨跌同源，一次下注而已。
        低波行业的高波是流动性冲击、会修复；高波行业的高波是产业周期，不会在 20 日内修复。
        <span className="ml-1 text-muted/80">（研究快照，不随行情更新）</span>
      </div>
    </div>
  )
}

// ---------- 视图 4：数据 ----------
function DataView({ d }: { d: EtfIntradayPayload }) {
  return (
    <div className="max-w-[780px] space-y-4">
      <Panel title="数据来源">
        <div className="space-y-3 px-1 py-1 text-[12px] leading-relaxed text-muted">
          <p>
            <b className="text-foreground">产出者</b>：<code className="text-[11px]">analysis/etf_intraday.py</code>
            （行情就绪后自动运行）。页面只读 <code className="text-[11px]">/api/etf-intraday</code>，不重算任何口径。
            今日候选来自 <code className="text-[11px]">data/etf_watch/latest.json</code>，本页只加「象限 → 门槛」判定。
          </p>
          <p>
            <b className="text-foreground">样本</b>：{d.meta.n_sym} 只行业 ETF、{d.meta.n_days} 个交易日、
            {d.meta.n_unit} 个「ETF×日」，窗口 {d.meta.start} ~ {d.meta.end}。
          </p>
          <p>
            <b className="text-foreground">两套数据日</b>：决策更新到最近应收盘交易日（{d.today.asof ?? '--'}）；
            研究样本是固定窗口 {d.data_date}，不随行情每天变。{d.daily_last} 之后若 5min 未覆盖，
            只影响研究数字，不影响当天候选。
          </p>
        </div>
      </Panel>

      <Panel title="局限" hint="读结论前先看这六条">
        <ol className="list-inside list-decimal space-y-2 px-1 py-1 text-[12px] leading-relaxed text-muted">
          <li>
            <b className="text-foreground">5min 样本短。</b>2026-08 之前每只每天只有 10–19 根 bar；
            真正 48 根 bar 的交易日只有 32 个（2026-09-21 ~ 11-20），只覆盖一个市场状态。
          </li>
          <li>
            <b className="text-foreground">策略证据只有 17 个事件 / 10 个自然月。</b>月度 bootstrap 只有 10 个簇，
            持有期与止损只能读方向，不能读显著性。
          </li>
          <li>
            <b className="text-foreground">账户口径 ≠ 回放口径。</b>7.39% / −18.05% 是按日盯市、含未平仓的
            7 年回放；账本上的数只在事实账核销后才对得上。回撤正在发生：峰值 2026-08-18，谷底 11-26，
            跌了 66 个交易日，12-04 仍距峰值 −5.36%。
          </li>
          <li>
            <b className="text-foreground">「不止损更好」是分母错误。</b>按每笔算不止损多赚 27%，按
            <b className="text-foreground">槽位日</b>算只多 1% —— 账户稀缺的是格位天数，不是单笔期望。
          </li>
          <li>
            <b className="text-foreground">研究数字是快照。</b>四象限、载体、持有期来自
            <code className="text-[11px]"> _diag_*.py</code>，不随行情更新；要更新得重跑对应脚本。
          </li>
          <li>
            <b className="text-foreground">幸存者偏差。</b>ETF 池只含当前在市标的，已清盘的缺失 ⇒ 真实的「不回来」比例更高
            （200 日档全池测试：中位 −208bp、胜率 37.8%、43.5% 跌下去再没回来）。
          </li>
        </ol>
      </Panel>

      <Panel title="自动更新">
        <div className="space-y-2 px-1 py-1 font-mono text-[11px] leading-relaxed text-muted">
          <div>收盘落盘后：扫描（etf_watch）→ 决策台出表（etf_intraday）→ 推进意向表。</div>
          <div>状态见「数据 → 同步历史」：ETF 扫描 / ETF 决策台。</div>
        </div>
      </Panel>

      <div className="border-t border-border pt-3 text-[11px] leading-relaxed text-muted">
        <b>免责声明</b>：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。
        任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。
      </div>
    </div>
  )
}

// ---------- 页面 ----------
export function EtfIntraday() {
  const [tab, setTab] = useState<TabKey>(tabFromHash)
  const { data, isLoading, error, refetch, isFetching } = useQuery({
    queryKey: QK.etfIntraday,
    queryFn: api.etfIntraday,
    staleTime: 5 * 60_000,
    // 打开本页时每 5 分钟静默刷新一次：盘后自动产出会覆盖文件，页面无需手动刷新。
    // 低负载（每次只读一个 100KB 出头、带 ETag 缓存的 JSON）。
    refetchInterval: 5 * 60_000,
  })

  // 深链：旧 /handbook、/library 书签带 hash 重定向进来，跟着 hash 切视图、支持回退。
  useEffect(() => {
    const apply = () => setTab(tabFromHash())
    window.addEventListener('hashchange', apply)
    return () => window.removeEventListener('hashchange', apply)
  }, [])
  const { data: holdings } = useQuery({
    queryKey: QK.etfIntradayHoldings,
    queryFn: api.etfIntradayHoldings,
    staleTime: 30 * 60_000,
    retry: false,
  })
  // 账户快照：只为一个字段而读 —— `meta.pending_fills`。它在与不在，决定首屏是
  // 「今天开几格」还是「格位被 12 条腿锁着」。读失败不影响其余视图（候选与规则仍可读）。
  const { data: acct } = useQuery({
    queryKey: QK.etfWatchAccount,
    queryFn: () => api.etfWatchAccount(),
    staleTime: 5 * 60_000,
    retry: false,
  })
  // 前向预注册：协议 + 基线 + 进度。404 = 还没封签，页面降级为一句提示，不报错。
  const { data: prereg } = useQuery({
    queryKey: QK.etfIntradayPrereg,
    queryFn: () => api.etfIntradayPrereg(),
    staleTime: 30 * 60_000,
    retry: false,
  })
  // 期权定价位置。404 = 还没跑 `analysis/etf_opt_vol.py`，页面整块不出现，不报错。
  const { data: vol } = useQuery({
    queryKey: QK.etfIntradayVol,
    queryFn: () => api.etfIntradayVol(),
    staleTime: 30 * 60_000,
    retry: false,
  })
  const [preview, setPreview] = useState<{ symbol: string; name?: string } | null>(null)
  const today = useMemo(() => data?.today, [data])

  return (
    <PageFrame
      title="行业 ETF 决策台"
      eyebrow="EXECUTION · INTRADAY"
      subtitle="今天能开几格、挂什么价、什么时候走 —— 规则是 JB0 六格，档位只表达期望持有期。"
      meta={
        data ? (
          <span className="flex items-center gap-2">
            <span>决策 {today?.asof ?? '--'}</span>
            <span className="text-border">·</span>
            <span>样本 {data.data_date}</span>
            <span className="text-border">·</span>
            <span>{data.meta.n_unit} 个 ETF×日</span>
            <span className="text-border">·</span>
            <span>产出 {data.built_at?.slice(5, 16) ?? '--'}</span>
            {data.lag_sessions > 0 && (
              <>
                <span className="text-border">·</span>
                <span
                  className="text-warning"
                  title="5min 面板落后日线的交易日数：只影响研究数字（形状、时点、挂单阶梯），不影响今天的候选与下单价"
                >
                  5min 样本落后 {data.lag_sessions} 日
                </span>
              </>
            )}
          </span>
        ) : null
      }
      actions={
        <Button variant="outline" size="sm" icon={RefreshCw} onClick={() => refetch()} disabled={isFetching}>
          {isFetching ? '读取中' : '刷新'}
        </Button>
      }
      tabs={<Tabs items={TABS.map(t => ({ key: t.key, label: t.label, note: t.note }))} value={tab} onChange={setTab} />}
      sticky
    >
      {isLoading && (
        <div className="flex items-center justify-center gap-2 py-16 text-[13px] text-muted">
          <Loader2 size={16} className="animate-spin" />
          正在读取盘后读数…
        </div>
      )}
      {error && !data && !isLoading && (
        <div className="py-16 text-center">
          <div className="mb-2 text-[13px] text-warning">还没有行业 ETF 读数</div>
          <div className="text-[11px] text-muted">
            行情收盘并落盘后会自动扫描并出表，稍等片刻刷新即可，无需手动执行脚本。
          </div>
        </div>
      )}
      {data && error && (
        <Callout tone="warn" icon={AlertTriangle}>
          刷新失败，当前显示的是上次读数（数据日 {today?.asof ?? '--'}）。稍后会按新数据自动更新。
        </Callout>
      )}
      {data && !isLoading && (
        <>
          {tab === 'today' && (
            <TodayView
              d={data}
              acct={acct}
              prereg={prereg}
              vol={vol}
              holdings={holdings?.items}
              onPreview={(s, n) => setPreview({ symbol: s, name: n })}
            />
          )}
          {tab === 'rules' && <RulesView d={data} acct={acct} prereg={prereg} />}
          {tab === 'map' && <MapView d={data} />}
          {tab === 'data' && <DataView d={data} />}
        </>
      )}

      <StockPreviewDialog
        symbol={preview?.symbol ?? null}
        name={preview?.name}
        onClose={() => setPreview(null)}
      />
    </PageFrame>
  )
}
