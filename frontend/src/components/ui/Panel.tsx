/**
 * Panel / SectionHeading —— 页面的两种"分区"。
 *
 * 规则只有一条: **一页里最多一层带边框的容器**。
 * 上一版新页面在卡片里再套卡片 (border 里再 border), 三层之后读者分不清
 * 哪一层才是"这一块的边界"; 密度上升, 信息层级反而消失。
 *
 * 所以:
 *   Panel          一个可独立命名、可单独操作的对象 (一块看板、一张表、一个结论)。
 *   SectionHeading 一篇文章/报告的一节。只有 hairline, 没有盒子。
 *   SubHeading     卡片内部的小分组 (见 primitives)。
 */
import type { ReactNode } from 'react'
import type { LucideIcon } from 'lucide-react'
import { ChevronDown } from 'lucide-react'
import { cn } from '@/lib/cn'

export function Panel({
  title, icon: Icon, hint, actions, children, className, bodyClassName, flush, dense, id, tone,
}: {
  title?: ReactNode
  icon?: LucideIcon
  /** 标题右侧的读数/口径, 等宽小字。 */
  hint?: ReactNode
  actions?: ReactNode
  children: ReactNode
  className?: string
  bodyClassName?: string
  /** 表格类内容: 去掉内边距, 让表头贴住边框。 */
  flush?: boolean
  dense?: boolean
  id?: string
  /** 卡片左侧色条: 只给"这张卡整体是一个状态"用 (例如门禁 STOP)。 */
  tone?: 'accent' | 'warn' | 'danger'
}) {
  const bar = tone === 'warn' ? 'before:bg-warning' : tone === 'danger' ? 'before:bg-danger' : tone === 'accent' ? 'before:bg-accent' : ''
  return (
    <section
      id={id}
      className={cn(
        'relative overflow-hidden rounded-card border border-border bg-surface/70',
        tone && 'before:absolute before:inset-y-0 before:left-0 before:w-[2px] before:content-[""]',
        bar,
        className,
      )}
    >
      {title != null && (
        <header className={cn(
          'flex min-h-[32px] items-center justify-between gap-3 border-b border-border/60 px-3',
          flush ? '' : '',
        )}>
          <div className="flex min-w-0 items-center gap-1.5">
            <span aria-hidden className="h-3 w-[2px] shrink-0 rounded-full bg-gradient-to-b from-accent to-accent/20" />
            {Icon && <Icon className="h-3.5 w-3.5 shrink-0 text-accent" strokeWidth={2} />}
            <h2 className="truncate text-body font-semibold leading-4 text-foreground">{title}</h2>
            {hint != null && <span className="truncate font-mono text-label leading-4 text-muted">{hint}</span>}
          </div>
          {actions && <div className="flex shrink-0 items-center gap-1.5">{actions}</div>}
        </header>
      )}
      <div className={cn(flush ? '' : dense ? 'p-2.5' : 'p-3', bodyClassName)}>{children}</div>
    </section>
  )
}

/**
 * 页内一级节标题 —— 无边框, 只有一条 hairline。
 * no 是"本视图内"的序号, 不承担跨视图引用职责 (引用请用带语义的名字)。
 */
export function SectionHeading({
  id, no, title, lead, right, className, children,
  collapsible = false, defaultOpen = false, hint, onToggle,
}: {
  id?: string
  no?: string
  title: ReactNode
  lead?: ReactNode
  right?: ReactNode
  className?: string
  children?: ReactNode
  /** 参考材料默认折叠（原生 `<details>`，内容仍在 DOM 里可搜）；摘要行常显。 */
  collapsible?: boolean
  defaultOpen?: boolean
  /** 折叠摘要行里紧挨标题的一句话读数（常显）。 */
  hint?: ReactNode
  /** 折叠状态变化：懒加载内容时用（关闭则卸掉 children，避免隐藏区域仍发请求）。 */
  onToggle?: (open: boolean) => void
}) {
  if (collapsible) {
    return (
      <section id={id} className={cn('scroll-mt-24', className)}>
        <details
          className="group"
          open={defaultOpen ? true : undefined}
          onToggle={onToggle ? e => onToggle(e.currentTarget.open) : undefined}
        >
          <summary className="flex cursor-pointer list-none flex-wrap items-baseline justify-between gap-x-4 gap-y-1 border-b border-border pb-2 [&::-webkit-details-marker]:hidden">
            <div className="flex min-w-0 flex-wrap items-baseline gap-x-2.5 gap-y-1">
              <h2 className="flex min-w-0 items-baseline gap-2.5 text-title font-semibold leading-[1.45] tracking-[-0.01em] text-foreground">
                {no && <span className="shrink-0 font-mono text-label font-medium tabular-nums text-muted">{no}</span>}
                <span className="min-w-0">{title}</span>
              </h2>
              {hint && <span className="text-label text-muted">{hint}</span>}
            </div>
            <div className="flex shrink-0 items-center gap-2 text-label text-muted">
              {right}
              <ChevronDown aria-hidden strokeWidth={2} className="h-3.5 w-3.5 shrink-0 text-muted transition-transform group-open:rotate-180" />
            </div>
          </summary>
          {lead && <div className="mt-2 max-w-[76ch] text-body leading-[1.75] text-secondary">{lead}</div>}
          {children}
        </details>
      </section>
    )
  }
  return (
    <section id={id} className={cn('scroll-mt-24', className)}>
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 border-b border-border pb-2">
        <h2 className="flex min-w-0 items-baseline gap-2.5 text-title font-semibold leading-[1.45] tracking-[-0.01em] text-foreground">
          {no && <span className="shrink-0 font-mono text-label font-medium tabular-nums text-muted">{no}</span>}
          <span className="min-w-0">{title}</span>
        </h2>
        {right && <div className="shrink-0 text-label text-muted">{right}</div>}
      </div>
      {lead && <div className="mt-2 max-w-[76ch] text-body leading-[1.75] text-secondary">{lead}</div>}
      {children}
    </section>
  )
}
