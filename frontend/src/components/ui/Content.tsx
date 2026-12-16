/**
 * 内容原语 —— 卡片 / 指标 / 表格 / 脚注 / 带符号数字。
 *
 * 设计语言（2026-12-16 基础设施）：
 *   - 页面不再自己写 `<article className="rounded-card border...">`、`<table>` 样式、
 *     以及每个页面一份的 `Signed` / `bp` / `pct`；
 *   - 卡片只有一层边框，内部用 hairline 分组；
 *   - 指标、表格、脚注的字号走语义字阶（text-label / text-meta / text-body …）；
 *   - 数字一律等宽 tabular-nums；涨跌色只给价格/收益率。
 */
import type { ElementType, ReactNode } from 'react'
import { cn } from '@/lib/cn'
import { fmtBp } from '@/lib/format'

export function Card({
  as: Tag = 'div', tone, interactive = false, className, children,
}: {
  as?: ElementType
  /** 左侧 2px 色条：只给「整体是一个状态」的卡（如降级/警告）。 */
  tone?: 'accent' | 'warn' | 'danger'
  interactive?: boolean
  className?: string
  children: ReactNode
}) {
  const bar = tone === 'warn' ? 'before:bg-warning' : tone === 'danger' ? 'before:bg-danger' : tone === 'accent' ? 'before:bg-accent' : ''
  return (
    <Tag
      className={cn(
        'relative overflow-hidden rounded-card border border-border bg-surface/70',
        tone && 'before:absolute before:inset-y-0 before:left-0 before:w-[2px] before:content-[""]',
        bar,
        interactive && 'transition-colors hover:border-foreground/20',
        className,
      )}
    >
      {children}
    </Tag>
  )
}

export function Metric({
  label, value, tone = 'neutral', size = 'md', className, title,
}: {
  label: ReactNode
  value: ReactNode
  tone?: 'neutral' | 'accent' | 'muted' | 'warn'
  size?: 'sm' | 'md' | 'lg'
  className?: string
  title?: string
}) {
  const valueSize = size === 'lg' ? 'text-heading' : size === 'sm' ? 'text-meta' : 'text-body'
  const valueTone = tone === 'accent' ? 'text-accent' : tone === 'muted' ? 'text-muted' : tone === 'warn' ? 'text-warning' : 'text-foreground'
  return (
    <div className={cn('min-w-0', className)} title={title}>
      <div className="truncate text-label leading-4 text-muted">{label}</div>
      <div className={cn('mt-1 font-mono font-semibold leading-none tabular-nums', valueSize, valueTone)}>
        {value}
      </div>
    </div>
  )
}

export function MetricGrid({
  cols = 3, divided = false, className, children,
}: {
  cols?: 2 | 3 | 4
  /** 顶部 hairline：卡片里一排指标的标准分隔。 */
  divided?: boolean
  className?: string
  children: ReactNode
}) {
  const grid = cols === 2 ? 'grid-cols-2' : cols === 3 ? 'grid-cols-3' : 'grid-cols-2 sm:grid-cols-4'
  return (
    <div className={cn('grid gap-x-3 gap-y-3', grid, divided && 'border-t border-border/60 pt-2', className)}>
      {children}
    </div>
  )
}

export function Table({ className, children }: { className?: string; children: ReactNode }) {
  return (
    <div className={cn('overflow-x-auto', className)}>
      <table className="w-full border-collapse">{children}</table>
    </div>
  )
}

export function TableRow({ className, children }: { className?: string; children: ReactNode }) {
  return <tr className={cn('border-b border-border/50', className)}>{children}</tr>
}

export function TableHeaderCell({
  align = 'left', className, children,
}: {
  align?: 'left' | 'right'
  className?: string
  children: ReactNode
}) {
  return (
    <th
      className={cn(
        'border-b border-border px-2 py-1.5 text-label font-medium tracking-[0.08em] text-muted',
        align === 'right' ? 'text-right' : 'text-left',
        className,
      )}
    >
      {children}
    </th>
  )
}

export function TableCell({
  align = 'left', numeric = false, muted = false, className, children,
}: {
  align?: 'left' | 'right'
  /** 数字列：等宽 + tabular-nums；与正文分离，避免列宽跳动。 */
  numeric?: boolean
  muted?: boolean
  className?: string
  children: ReactNode
}) {
  return (
    <td
      className={cn(
        'border-b border-border/60 px-2 py-1.5 text-meta',
        align === 'right' ? 'text-right' : 'text-left',
        numeric && 'font-mono tabular-nums',
        muted && 'text-muted',
        className,
      )}
    >
      {children}
    </td>
  )
}

export function Footnote({ className, children }: { className?: string; children: ReactNode }) {
  return <div className={cn('max-w-[100ch] break-words text-meta leading-[1.7] text-muted', className)}>{children}</div>
}

/** 带符号数字：涨跌色只表达正负，空值不补 0。 */
export function SignedNumber({
  value, digits = 1, className, title,
}: {
  value: number | null | undefined
  digits?: number
  className?: string
  title?: string
}) {
  if (value == null || Number.isNaN(value)) {
    return <span className={cn('text-muted', className)} title={title}>—</span>
  }
  const tone = value > 0 ? 'text-bull' : value < 0 ? 'text-bear' : 'text-muted'
  return (
    <span className={cn('font-mono tabular-nums', tone, className)} title={title}>
      {fmtBp(value, digits)}
    </span>
  )
}
