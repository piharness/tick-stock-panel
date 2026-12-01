/**
 * Stat / StatStrip —— 截面读数。
 *
 * 刻意不用"圆角卡片": 四个并列的数字如果各套一个盒子, 盒子之间会比数字先被看到。
 * 这里用等分列 + 顶部 hairline, 四个读数连成一把尺子, 横向比较才成立。
 *
 * 所有数字走等宽 (font-mono) + tabular-nums: 换行/刷新时不抖动。
 * 颜色只允许 bull/bear (价格) 与语义 tone, 不接任意色。
 */
import type { ReactNode } from 'react'
import { cn } from '@/lib/cn'

export type StatTone = 'neutral' | 'bull' | 'bear' | 'accent' | 'warn' | 'danger' | 'muted'

const STAT_TONE: Record<StatTone, string> = {
  neutral: 'text-foreground',
  bull: 'text-bull',
  bear: 'text-bear',
  accent: 'text-accent',
  warn: 'text-warning',
  danger: 'text-danger',
  muted: 'text-muted',
}

export function Stat({
  label, value, sub, tone = 'neutral', size = 'md', className, title,
}: {
  label: ReactNode
  value: ReactNode
  /** 口径/对照。必须写清分母或样本, 否则这个数字没有信息量。 */
  sub?: ReactNode
  tone?: StatTone
  size?: 'sm' | 'md' | 'lg'
  className?: string
  title?: string
}) {
  const vs = size === 'lg' ? 'text-[22px]' : size === 'sm' ? 'text-[14px]' : 'text-[18px]'
  return (
    <div className={cn('min-w-0', className)} title={title}>
      <div className="text-[10px] font-medium leading-4 tracking-[0.08em] text-muted">{label}</div>
      <div className={cn('mt-1 truncate font-mono font-semibold leading-none tabular-nums tracking-[-0.01em]', vs, STAT_TONE[tone])}>
        {value}
      </div>
      {sub && <div className="mt-1 text-[10px] leading-[1.5] text-muted">{sub}</div>}
    </div>
  )
}

/**
 * 一排读数。列数固定为 2/3/4/5 —— 再多就不是"一排"了, 应该分组。
 * divider: 列之间画竖线 (适合数字等权时); 不给则只靠留白 (适合读数带副标题时)。
 */
export function StatStrip({
  items, cols = 4, divider, className, dense,
}: {
  items: Array<{ label: ReactNode; value: ReactNode; sub?: ReactNode; tone?: StatTone; size?: 'sm' | 'md' | 'lg'; title?: string }>
  cols?: 2 | 3 | 4 | 5
  divider?: boolean
  className?: string
  dense?: boolean
}) {
  const grid = {
    2: 'grid-cols-2',
    3: 'grid-cols-2 sm:grid-cols-3',
    4: 'grid-cols-2 sm:grid-cols-4',
    5: 'grid-cols-2 sm:grid-cols-5',
  }[cols]
  return (
    <div className={cn('grid gap-x-5 gap-y-3', grid, className)}>
      {items.map((it, i) => (
        <div
          key={i}
          className={cn(
            'min-w-0',
            divider && cols > 2 && 'sm:border-l sm:border-border/70 sm:pl-4 sm:first:border-l-0 sm:first:pl-0',
            dense && 'py-0',
          )}
        >
          <Stat {...it} />
        </div>
      ))}
    </div>
  )
}

/**
 * 行内指标 (label: value) —— 用于页头 meta 与紧凑列表, 不参与网格。
 */
export function InlineStat({ label, value, tone = 'neutral' }: { label: ReactNode; value: ReactNode; tone?: StatTone }) {
  return (
    <span className="inline-flex items-baseline gap-1 whitespace-nowrap">
      <span className="text-[10px] text-muted">{label}</span>
      <span className={cn('font-mono text-[11px] font-medium tabular-nums', STAT_TONE[tone])}>{value}</span>
    </span>
  )
}
