/**
 * 长文排版容器 —— /library /chip /narrative 共用。
 *
 * 这三页是"读"的页面, 不是"扫"的页面: 正文 14px / 1.75 行高 / 68ch 行宽,
 * 由 index.css 的 .tf-prose 提供 (那里是唯一刻度来源, 组件只负责套用)。
 *
 * ReaderLayout 给的是"文章 + 右侧读数栏"的两列, 而不是把整页缩成中间一条:
 * 侧栏在宽屏上承载数据日、样本、当前判定, 让正文不必为了放元信息而加宽。
 */
import type { ReactNode } from 'react'
import { cn } from '@/lib/cn'

export function Prose({ children, className, wide }: { children: ReactNode; className?: string; wide?: boolean }) {
  return <div className={cn('tf-prose', wide && 'max-w-none', className)}>{children}</div>
}

export function ReaderLayout({
  children, rail, className,
}: {
  children: ReactNode
  /** 右侧读数栏。不给则单列 (正文仍限 68ch, 居左而不是居中)。 */
  rail?: ReactNode
  className?: string
}) {
  return (
    <div className={cn('flex flex-col gap-8 xl:flex-row xl:items-start xl:gap-10', className)}>
      <div className="min-w-0 flex-1">{children}</div>
      {rail && (
        <aside
          style={{ top: 'calc(var(--tf-header-h, 96px) + 16px)' }}
          className="w-full shrink-0 border-t border-border pt-4 xl:sticky xl:w-[248px] xl:border-l xl:border-t-0 xl:pl-5 xl:pt-0"
        >
          {rail}
        </aside>
      )}
    </div>
  )
}

/** 侧栏里的一个读数块: 标签 + 大字 + 说明, 与正文层次分开但不加框。 */
export function RailBlock({ label, children, className }: { label: ReactNode; children: ReactNode; className?: string }) {
  return (
    <div className={cn('border-b border-border/60 py-3 first:pt-0 last:border-b-0', className)}>
      <div className="text-[10px] font-medium leading-4 tracking-[0.1em] text-muted">{label}</div>
      <div className="mt-1.5 text-[11px] leading-[1.65] text-secondary">{children}</div>
    </div>
  )
}
