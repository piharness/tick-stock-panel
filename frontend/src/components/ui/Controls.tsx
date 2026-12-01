/**
 * 控件 —— 工具条上的三种基本操作。
 *
 * 判据 (与 Tabs 的分工):
 *   换视图        → Tabs (下划线, 与内容共用 hairline)
 *   过滤/排序同层  → Segmented (实心药丸组, 2–5 项)
 *   单次动作      → Button / IconButton
 *
 * 上一版把这些混在一起: 一个页面上同时出现描边药丸 tab、实心药丸筛选、
 * 无边框文字按钮, 三者视觉权重相同, 于是"哪个点了会换页"只能靠试。
 */
import type { ReactNode } from 'react'
import type { LucideIcon } from 'lucide-react'
import { Search, X } from 'lucide-react'
import { cn } from '@/lib/cn'

export function Button({
  icon: Icon, children, onClick, variant = 'ghost', size = 'md', disabled, title, className,
}: {
  icon?: LucideIcon
  children?: ReactNode
  onClick?: () => void
  variant?: 'ghost' | 'solid' | 'outline'
  size?: 'sm' | 'md'
  disabled?: boolean
  title?: string
  className?: string
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      title={title}
      className={cn(
        'inline-flex items-center gap-1.5 whitespace-nowrap rounded-btn border font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40 disabled:cursor-not-allowed disabled:opacity-50',
        size === 'sm' ? 'h-6 px-2 text-[10px]' : 'h-7 px-2.5 text-[11px]',
        variant === 'solid' && 'border-accent/40 bg-accent/10 text-accent hover:bg-accent/15',
        variant === 'outline' && 'border-border bg-surface text-secondary hover:bg-elevated hover:text-foreground',
        variant === 'ghost' && 'border-transparent text-secondary hover:bg-elevated hover:text-foreground',
        className,
      )}
    >
      {Icon && <Icon className="h-3.5 w-3.5 shrink-0" strokeWidth={2} />}
      {children}
    </button>
  )
}

export function IconButton({
  icon: Icon, onClick, title, active, size = 'md', className,
}: {
  icon: LucideIcon
  onClick?: () => void
  title: string
  active?: boolean
  size?: 'sm' | 'md'
  className?: string
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={title}
      aria-label={title}
      aria-pressed={active}
      className={cn(
        'grid place-items-center rounded-btn border border-transparent text-muted transition-colors hover:bg-elevated hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40',
        size === 'sm' ? 'h-5 w-5' : 'h-6 w-6',
        active && 'border-accent/25 bg-accent/10 text-accent',
        className,
      )}
    >
      <Icon className={size === 'sm' ? 'h-3 w-3' : 'h-3.5 w-3.5'} strokeWidth={2} />
    </button>
  )
}

/** 互斥筛选 (2–5 项)。超过 5 项请用 Tabs 或下拉。 */
export function Segmented<K extends string>({
  items, value, onChange, className, size = 'md',
}: {
  items: Array<{ key: K; label: ReactNode; count?: ReactNode }>
  value: K
  onChange: (k: K) => void
  className?: string
  size?: 'sm' | 'md'
}) {
  return (
    <div role="group" className={cn('inline-flex items-center gap-0.5 rounded-btn border border-border bg-elevated/60 p-0.5', className)}>
      {items.map(it => {
        const on = it.key === value
        return (
          <button
            key={it.key}
            type="button"
            onClick={() => onChange(it.key)}
            aria-pressed={on}
            className={cn(
              'inline-flex items-center gap-1 whitespace-nowrap rounded-[4px] font-medium transition-colors',
              size === 'sm' ? 'h-5 px-1.5 text-[10px]' : 'h-6 px-2 text-[11px]',
              on ? 'bg-surface text-foreground shadow-sm' : 'text-muted hover:text-secondary',
            )}
          >
            {it.label}
            {it.count != null && <span className="font-mono text-[9px] tabular-nums opacity-70">{it.count}</span>}
          </button>
        )
      })}
    </div>
  )
}

export function SearchField({
  value, onChange, placeholder, className, width = 'w-44',
}: {
  value: string
  onChange: (v: string) => void
  placeholder?: string
  className?: string
  width?: string
}) {
  return (
    <div className={cn(
      'flex h-7 items-center gap-1.5 rounded-btn border border-border bg-base/50 px-2 transition-colors focus-within:border-accent/40 focus-within:bg-surface',
      width,
      className,
    )}>
      <Search className="h-3 w-3 shrink-0 text-muted" />
      <input
        value={value}
        onChange={e => onChange(e.target.value)}
        placeholder={placeholder}
        className="min-w-0 flex-1 bg-transparent text-[11px] text-foreground outline-none placeholder:text-muted/60"
      />
      {value && (
        <button type="button" onClick={() => onChange('')} className="text-muted hover:text-foreground" aria-label="清除">
          <X className="h-3 w-3" />
        </button>
      )}
    </div>
  )
}

/** 工具条: 左筛选右操作。所有列表页共用同一高度节奏 (28px)。 */
export function Toolbar({ left, right, className }: { left?: ReactNode; right?: ReactNode; className?: string }) {
  return (
    <div className={cn('flex flex-wrap items-center justify-between gap-2', className)}>
      <div className="flex min-w-0 flex-wrap items-center gap-1.5">{left}</div>
      <div className="flex shrink-0 items-center gap-1.5">{right}</div>
    </div>
  )
}
