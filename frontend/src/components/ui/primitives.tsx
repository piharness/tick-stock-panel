/**
 * 设计语言 v2 —— 基础原语 (tone / badge / callout / label)。
 *
 * 这一层的存在理由: 新增页面此前各自发明「描边药丸 + 半透明底色 + 9px 字号」,
 * 九个页面出现九种状态色与五种圆角, 读者无法从视觉判断「哪个是结论、哪个是注释」。
 * 现在状态只有五种语义 (neutral / accent / ok / warn / danger), 分类才用 cat1–6,
 * 涨跌色 (bull/bear) 永久保留给价格, 不许用来表示 UI 状态。
 *
 * 判据: 如果一段文字去掉颜色就失去意义, 那它需要的是 Badge; 如果只是分组,
 * 用 hairline + Label, 不要上色。
 */
import type { ReactNode } from 'react'
import type { LucideIcon } from 'lucide-react'
import { cn } from '@/lib/cn'

/** 语义色调。与 index.css 的 --accent/--warning/--danger 一一对应。 */
export type Tone = 'neutral' | 'accent' | 'ok' | 'warn' | 'danger'

/** 分类色调。只在「类别互斥」时使用 (主场 / 标签 / 口径组)。 */
export type CatTone = 1 | 2 | 3 | 4 | 5 | 6

const TONE_TEXT: Record<Tone, string> = {
  neutral: 'text-secondary',
  accent: 'text-accent',
  ok: 'text-accent',
  warn: 'text-warning',
  danger: 'text-danger',
}

const TONE_SOFT: Record<Tone, string> = {
  neutral: 'border-border bg-elevated text-secondary',
  accent: 'border-accent/25 bg-accent/10 text-accent',
  ok: 'border-accent/25 bg-accent/10 text-accent',
  warn: 'border-warning/25 bg-warning/10 text-warning',
  danger: 'border-danger/25 bg-danger/10 text-danger',
}

const TONE_DOT: Record<Tone, string> = {
  neutral: 'bg-muted/55',
  accent: 'bg-accent',
  ok: 'bg-accent',
  warn: 'bg-warning',
  danger: 'bg-danger',
}

const CAT_SOFT: Record<CatTone, string> = {
  1: 'border-cat1/25 bg-cat1/10 text-cat1',
  2: 'border-cat2/25 bg-cat2/10 text-cat2',
  3: 'border-cat3/25 bg-cat3/10 text-cat3',
  4: 'border-cat4/25 bg-cat4/10 text-cat4',
  5: 'border-cat5/25 bg-cat5/10 text-cat5',
  6: 'border-cat6/25 bg-cat6/10 text-cat6',
}

const CAT_DOT: Record<CatTone, string> = {
  1: 'bg-cat1',
  2: 'bg-cat2',
  3: 'bg-cat3',
  4: 'bg-cat4',
  5: 'bg-cat5',
  6: 'bg-cat6',
}

/**
 * 状态徽标。
 * soft = 带底色药丸 (表格行内、卡片角标); dot = 点 + 文字 (密集列表、判定列)。
 * 密集区域优先 dot: 整列色块会把表格变成马赛克。
 */
export function Badge({
  tone = 'neutral', variant = 'soft', mono, icon: Icon, className, children, title,
}: {
  tone?: Tone
  variant?: 'soft' | 'dot'
  /** 数字/代码类徽标用等宽, 避免与正文比例字混排跳动 */
  mono?: boolean
  icon?: LucideIcon
  className?: string
  children: ReactNode
  title?: string
}) {
  if (variant === 'dot') {
    return (
      <span title={title} className={cn('inline-flex items-center gap-1.5 whitespace-nowrap text-meta leading-4', TONE_TEXT[tone], className)}>
        <span aria-hidden className={cn('h-[5px] w-[5px] shrink-0 rounded-full', TONE_DOT[tone])} />
        <span className={mono ? 'font-mono tabular-nums' : undefined}>{children}</span>
      </span>
    )
  }
  return (
    <span
      title={title}
      className={cn(
        'inline-flex items-center gap-1 whitespace-nowrap rounded-chip border px-1.5 py-[1px] text-meta font-medium leading-4',
        TONE_SOFT[tone],
        mono && 'font-mono tabular-nums',
        className,
      )}
    >
      {Icon && <Icon className="h-3 w-3 shrink-0" strokeWidth={2} />}
      {children}
    </span>
  )
}

/** 分类徽标 —— 与 Badge 同一套尺寸, 只是颜色来自分类色板。 */
export function CatBadge({
  tone, variant = 'soft', mono, className, children,
}: {
  tone: CatTone
  variant?: 'soft' | 'dot'
  mono?: boolean
  className?: string
  children: ReactNode
}) {
  if (variant === 'dot') {
    return (
      <span className={cn('inline-flex items-center gap-1.5 whitespace-nowrap text-meta leading-4 text-secondary', className)}>
        <span aria-hidden className={cn('h-[5px] w-[5px] shrink-0 rounded-full', CAT_DOT[tone])} />
        <span className={mono ? 'font-mono tabular-nums' : undefined}>{children}</span>
      </span>
    )
  }
  return (
    <span className={cn(
      'inline-flex items-center gap-1 whitespace-nowrap rounded-chip border px-1.5 py-[1px] text-meta font-medium leading-4',
      CAT_SOFT[tone],
      mono && 'font-mono tabular-nums',
      className,
    )}>
      {children}
    </span>
  )
}

/** 纯色点 (不带文字), 用于图例与状态灯。 */
export function Dot({ tone = 'neutral', className }: { tone?: Tone | `cat${CatTone}`; className?: string }) {
  const cls = typeof tone === 'string' && tone.startsWith('cat')
    ? CAT_DOT[Number(tone.slice(3)) as CatTone]
    : TONE_DOT[tone as Tone]
  return <span aria-hidden className={cn('h-[6px] w-[6px] shrink-0 rounded-full', cls, className)} />
}

/**
 * 提示块。用左侧 2px 竖线而不是整框描边: 一页里出现三四个框, 视线就没有落点。
 * tone 只表达「这句是警告还是备注」, 不表达品牌色。
 */
export function Callout({
  tone = 'neutral', title, icon: Icon, className, children,
}: {
  tone?: Tone
  title?: ReactNode
  icon?: LucideIcon
  className?: string
  children: ReactNode
}) {
  const bar = tone === 'warn' ? 'border-warning/60' : tone === 'danger' ? 'border-danger/60' : tone === 'accent' || tone === 'ok' ? 'border-accent/50' : 'border-border'
  return (
    <div className={cn('max-w-[100ch] break-words border-l-2 py-0.5 pl-2.5 text-meta leading-[1.7] text-secondary', bar, className)}>
      {(title || Icon) && (
        <div className={cn('mb-0.5 flex items-center gap-1.5 text-meta font-medium', TONE_TEXT[tone])}>
          {Icon && <Icon className="h-3.5 w-3.5 shrink-0" strokeWidth={2} />}
          {title}
        </div>
      )}
      {children}
    </div>
  )
}

/** 元信息标签: 10px + 字距。只给栏目标签用, 正文不要用它。 */
export function Label({ className, children }: { className?: string; children: ReactNode }) {
  return <div className={cn('text-label font-medium leading-4 tracking-[0.12em] text-muted', className)}>{children}</div>
}

/**
 * 区块小标题 —— 卡片**内部**的二级分组。
 * 页面级用 Panel / SectionHeading; 这里不含图标与色条, 避免层层加装饰。
 */
export function SubHeading({ right, className, children }: { right?: ReactNode; className?: string; children: ReactNode }) {
  return (
    <div className={cn('flex items-baseline justify-between gap-3', className)}>
      <h3 className="text-meta font-medium text-foreground">{children}</h3>
      {right && <div className="shrink-0 text-label text-muted">{right}</div>}
    </div>
  )
}
