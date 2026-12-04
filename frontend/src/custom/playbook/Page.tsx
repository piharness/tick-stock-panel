/**
 * 套路裁决 —— 当前流行的一招鲜，用数据逐个裁决还剩多少 edge。
 *
 * 这是 /shortline-radar 的姊妹页：那边回答「今天钱在哪条题材里打」（地图），
 * 这边回答「被传颂的套路还剩多少 edge」（裁决）。同一套哲学：
 *
 *   1. 判定是**裁决不是推荐**：每个套路先给 verdict（有 edge / 无预测力 / 抛硬币），
 *      再用数据撑住这个判定，而不是反过来用数据造一个"能赚钱"的结论。
 *   2. 数字唯一产地 `study.ts`（脚本 `analysis/_playbook_verdict.py`），不硬编码。
 *   3. 边界必须比结论更醒目：散户吃不到、数据盲区，这些比"套路是什么"更重要。
 *
 * 三个套路不是并列的三张卡，而是一条弧线：
 *   情绪温度计 → 无预测力（数据证伪了择时开关）
 *   量化首板平铺 → 有 edge 但信息时间差吃不到（容量 + 反身性）
 *   北交所 30cm → 抛硬币 + 数据盲区（你的基础设施根本没覆盖）
 * 落到同一句：负和、反身性、容量——三把锁没变，只是换了一副更快的面孔。
 */
import { PageFrame, Callout, SectionHeading } from '@/components/ui'
import { cn } from '@/lib/cn'
import { PLAYBOOK_PAGE_SUBTITLE, PLAYBOOK_PAGE_TITLE } from './meta'
import { PLAYBOOK_STUDY as S } from './study'

const VERDICT_TONE: Record<string, string> = {
  danger: 'border-danger/60',
  warn: 'border-warning/60',
  accent: 'border-accent/50',
}

const VERDICT_TEXT: Record<string, string> = {
  danger: 'text-danger',
  warn: 'text-warning',
  accent: 'text-accent',
}

interface VerdictCard {
  label: string
  tagline: string
  verdict: string
  tone: 'danger' | 'warn' | 'accent'
  readings: Array<{ label: string; value: string; sub?: string }>
  note: string
  boundary: string
}

function r2pct(r: number): string {
  const pct = Math.round(Math.abs(r) * 100)
  return `${r < 0 ? '−' : '+'}${pct}%`
}

function buildCards(): VerdictCard[] {
  return [
    {
      label: S.thermometer.label,
      tagline: S.thermometer.tagline,
      verdict: S.thermometer.verdict,
      tone: S.thermometer.verdictTone,
      readings: S.thermometer.rs.map(x => ({
        label: x.name,
        value: `r ${x.r.toFixed(3)}`,
        sub: `${r2pct(x.r)} 对次日收益`,
      })),
      note: S.thermometer.note,
      boundary: S.thermometer.boundary,
    },
    {
      label: S.quantSeat.label,
      tagline: S.quantSeat.tagline,
      verdict: S.quantSeat.verdict,
      tone: S.quantSeat.verdictTone,
      readings: [
        { label: '买入次日开盘', value: S.quantSeat.retNextOpen, sub: '毛读数，不含冲击成本' },
        { label: '胜率', value: S.quantSeat.win, sub: `n = ${S.quantSeat.n}` },
      ],
      note: S.quantSeat.note,
      boundary: S.quantSeat.boundary,
    },
    {
      label: S.bj30cm.label,
      tagline: S.bj30cm.tagline,
      verdict: S.bj30cm.verdict,
      tone: S.bj30cm.verdictTone,
      readings: [
        { label: '次日开盘', value: S.bj30cm.retNextOpen, sub: '均值正、中位 ≈ 0' },
        { label: '胜率', value: S.bj30cm.win, sub: `n = ${S.bj30cm.n}` },
      ],
      note: S.bj30cm.note,
      boundary: S.bj30cm.boundary,
    },
  ]
}

function VerdictCard({ card }: { card: VerdictCard }) {
  return (
    <article className="flex flex-col rounded-card border border-border bg-surface/60 p-4">
      <div className="flex items-baseline justify-between gap-2">
        <h3 className="text-[14px] font-semibold tracking-[-0.01em] text-foreground">{card.label}</h3>
        <span className={cn('shrink-0 rounded-chip border px-1.5 py-0.5 text-[10px] font-medium', VERDICT_TONE[card.tone], VERDICT_TEXT[card.tone])}>
          {card.verdict}
        </span>
      </div>
      <p className="mt-1 text-[11px] leading-[1.6] text-secondary">{card.tagline}</p>

      <div className={cn('mt-3 grid gap-x-4 gap-y-2', card.readings.length > 2 ? 'grid-cols-2 sm:grid-cols-4' : 'grid-cols-2')}>
        {card.readings.map(r => (
          <div key={r.label} className="min-w-0">
            <div className="text-[10px] tracking-[0.08em] text-muted">{r.label}</div>
            <div className="mt-0.5 truncate font-mono text-[18px] font-semibold leading-none tabular-nums text-foreground">
              {r.value}
            </div>
            {r.sub && <div className="mt-0.5 text-[10px] leading-[1.5] text-muted">{r.sub}</div>}
          </div>
        ))}
      </div>

      <p className="mt-3 text-[12px] leading-[1.75] text-secondary">{card.note}</p>
      <div className="mt-auto pt-3">
        <Callout tone="warn" title="边界">
          {card.boundary}
        </Callout>
      </div>
    </article>
  )
}

export function Playbook() {
  const cards = buildCards()
  return (
    <PageFrame
      width="wide"
      title={PLAYBOOK_PAGE_TITLE}
      eyebrow="套路裁决 · 当前流行的一招鲜 · 数据说话"
      subtitle={PLAYBOOK_PAGE_SUBTITLE}
      meta={(
        <>
          <span className="font-mono tabular-nums">数据截至 {S.asOf}</span>
          <span aria-hidden className="text-border">·</span>
          <span className="font-mono tabular-nums">口径同短线雷达（涨停池 + 日K + 龙虎榜）</span>
        </>
      )}
    >
      <section className="border-b border-border pb-4">
        <p className="text-[12px] leading-[1.75] text-secondary">
          这是<strong className="font-medium text-foreground">短线雷达</strong>的姊妹页：那边画「钱在哪条题材里打」的地图，
          这边裁决「被传颂的套路还剩多少 edge」。裁决不是推荐——每张卡先给判定，再用数据撑住判定，
          边界（散户吃不到、数据盲区）永远比套路本身更醒目。
        </p>
      </section>

      <section className="mt-5">
        <SectionHeading
          title="三个当前套路"
          lead={<>三个套路不是并列的三张卡，而是一条弧线：情绪温度计被数据证伪（无预测力）→ 量化首板平铺有 edge 但散户吃不到（信息时间差）→ 北交所 30cm 接近抛硬币且数据未覆盖。落到同一句：<strong className="font-medium text-foreground">负和、反身性、容量——三把锁没变，只是换了一副更快的面孔。</strong></>}
        />
        <div className="mt-3 grid grid-cols-1 items-start gap-3 lg:grid-cols-3">
          {cards.map(c => <VerdictCard key={c.label} card={c} />)}
        </div>
      </section>

      <section className="mt-6">
        <SectionHeading title="它们为什么都逃不掉" />
        <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-3">
          <div className="rounded-card border border-border bg-surface/60 p-4">
            <div className="text-[10px] tracking-[0.08em] text-muted">负和</div>
            <p className="mt-1 text-[12px] leading-[1.7] text-secondary">
              打板赚钱必须有次日接盘者亏钱，再扣税佣冲击成本。对手是毫秒级抢板的量化盘口，
              散户在信息、速度、资金三端都排末位——情绪温度计四个量的 r≈0 就是负和里「优化选股/择时」无效的实盘证据。
            </p>
          </div>
          <div className="rounded-card border border-border bg-surface/60 p-4">
            <div className="text-[10px] tracking-[0.08em] text-muted">反身性</div>
            <p className="mt-1 text-[12px] leading-[1.7] text-secondary">
              能被「吃遍天」的规则，必然能被复制；能被复制的规则，必然自我毁灭。量化首板平铺正是这样：
              「首板介入→次日顶一字」一旦被市场识别，顶一字那一段就被抢跑，edge 压缩到只剩信息时间差。
            </p>
          </div>
          <div className="rounded-card border border-border bg-surface/60 p-4">
            <div className="text-[10px] tracking-[0.08em] text-muted">容量</div>
            <p className="mt-1 text-[12px] leading-[1.7] text-secondary">
              打板容量≈0，这正是它「机构进不来、散户和游资同台」的原因，也是它「无法规模化」的锁。
              北交所 30cm 更极端——你的涨停池 254 天样本为 0，这套打法在数据基础设施里就是盲区，
              谈不上验证，更谈不上「吃遍天」。
            </p>
          </div>
        </div>
      </section>

      <section className="mt-6">
        <SectionHeading title="一句话收束" />
        <p className="mt-3 max-w-[76ch] text-[13px] leading-[1.8] text-secondary">
          真正能跨题材、跨年份复用的，不是任何一个被传颂的「一招鲜」，而是那条
          <strong className="font-medium text-foreground">「知道这是负和游戏 + 极小仓位 + 硬止损 + 把主战场放在你有信息/资金/速度优势的正和市场」</strong>。
          它不性感，但它不是燃料。
        </p>
      </section>
    </PageFrame>
  )
}
