/**
 * Tabs —— 全站唯一的视图切换条 (v2)。
 *
 * 上一版九个页面有五种 tab: 描边药丸、实心药丸、下划线、两行下划线、卷/节双层。
 * 判据不是"好不好看", 而是**读者要能分辨"换视图"和"点按钮"**: 药丸按钮混在
 * 筛选按钮里时, 一次点击是换页还是过滤, 只能靠试。现在统一为下划线 tab:
 * 与内容共用一条 hairline, 切换的是"同一页的另一面", 筛选则留在 Segmented。
 *
 * 键盘行为 (←/→/Home/End) 是 WAI-ARIA tablist 的默认契约, 不是附加功能。
 */
import { useEffect, useRef, type KeyboardEvent as ReactKeyboardEvent, type ReactNode } from 'react'
import type { LucideIcon } from 'lucide-react'
import { cn } from '@/lib/cn'

export interface TabItem<K extends string = string> {
  key: K
  label: ReactNode
  icon?: LucideIcon
  /** 条数/计数。等宽小字, 不参与主标签的字重。 */
  count?: ReactNode
  /** 第二行说明 (频率、口径)。stacked 变体常显, 其余变体只在 title 里出现。 */
  note?: ReactNode
  /** 悬停提示。默认取 note。 */
  hint?: string
}

interface Props<K extends string> {
  items: TabItem<K>[]
  value: K
  onChange: (key: K) => void
  /** 两行变体: 标签 + 常显的说明行 (图书馆的"章名 / 更新频率")。 */
  variant?: 'underline' | 'stacked'
  /** 吸顶。滚动容器是 Layout 的 <main>, 所以用 top-0。 */
  sticky?: boolean
  /** tab 条右侧的补充信息 (当前视图的口径说明)。 */
  aside?: ReactNode
  className?: string
  listClassName?: string
  ariaLabel?: string
  /** id 前缀: 生成 `${idPrefix}-tab-${key}` / `${idPrefix}-panel-${key}` 供面板 aria 关联。 */
  idPrefix?: string
}

export function Tabs<K extends string>({
  items, value, onChange, variant = 'underline', sticky, aside, className, listClassName, ariaLabel, idPrefix,
}: Props<K>) {
  const btns = useRef<Array<HTMLButtonElement | null>>([])
  const listRef = useRef<HTMLDivElement>(null)

  // 窄屏横向滚动: 让当前 tab 始终可见 (深链进来时尤其需要)。
  useEffect(() => {
    const i = items.findIndex(t => t.key === value)
    const btn = btns.current[i]
    const list = listRef.current
    if (!btn || !list || list.scrollWidth <= list.clientWidth) return
    const lr = list.getBoundingClientRect()
    const br = btn.getBoundingClientRect()
    const target = list.scrollLeft + br.left - lr.left - (lr.width - br.width) / 2
    if (typeof list.scrollTo === 'function') list.scrollTo({ left: Math.max(0, target), behavior: 'smooth' })
  }, [value, items])

  const onKeyDown = (e: ReactKeyboardEvent<HTMLButtonElement>, i: number) => {
    let next = -1
    if (e.key === 'ArrowRight') next = (i + 1) % items.length
    else if (e.key === 'ArrowLeft') next = (i - 1 + items.length) % items.length
    else if (e.key === 'Home') next = 0
    else if (e.key === 'End') next = items.length - 1
    if (next < 0) return
    e.preventDefault()
    btns.current[next]?.focus()
    onChange(items[next].key)
  }

  const stacked = variant === 'stacked'

  return (
    <div
      className={cn(
        'border-b border-border bg-base/85 backdrop-blur-md',
        sticky && 'sticky top-0 z-20',
        className,
      )}
    >
      <div className="flex items-end gap-3 px-4">
        <div
          ref={listRef}
          role="tablist"
          aria-label={ariaLabel}
          className={cn(
            'flex min-w-0 flex-1 items-stretch gap-0.5 overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden',
            listClassName,
          )}
        >
          {items.map((t, i) => {
            const on = t.key === value
            const Icon = t.icon
            return (
              <button
                key={t.key}
                ref={el => { btns.current[i] = el }}
                id={idPrefix ? `${idPrefix}-tab-${t.key}` : undefined}
                type="button"
                role="tab"
                aria-selected={on}
                aria-controls={idPrefix ? `${idPrefix}-panel-${t.key}` : undefined}
                tabIndex={on ? 0 : -1}
                title={t.hint ?? (typeof t.note === 'string' ? t.note : undefined)}
                onClick={() => onChange(t.key)}
                onKeyDown={e => onKeyDown(e, i)}
                className={cn(
                  'group relative flex shrink-0 items-center gap-1.5 whitespace-nowrap border-b-2 px-2.5 text-[12px] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent/40',
                  stacked ? 'flex-col items-start gap-0 pb-1.5 pt-2' : 'py-[7px]',
                  on
                    ? 'border-accent text-foreground'
                    : 'border-transparent text-muted hover:border-border hover:text-secondary',
                )}
              >
                <span className="flex items-center gap-1.5">
                  {Icon && <Icon className={cn('h-3.5 w-3.5 shrink-0', on ? 'text-accent' : 'text-muted/80')} />}
                  <span className={on ? 'font-medium' : undefined}>{t.label}</span>
                  {t.count != null && (
                    <span className={cn(
                      'rounded-[3px] px-1 font-mono text-[10px] leading-4 tabular-nums',
                      on ? 'bg-accent/[0.12] text-accent' : 'bg-elevated text-muted',
                    )}>
                      {t.count}
                    </span>
                  )}
                </span>
                {stacked && t.note && (
                  <span className="text-[10px] leading-4 text-muted/85">{t.note}</span>
                )}
              </button>
            )
          })}
        </div>
        {aside && <div className="hidden shrink-0 pb-1.5 text-[10px] leading-4 text-muted lg:block">{aside}</div>}
      </div>
    </div>
  )
}
