import { cn } from '@/lib/cn'

interface Props {
  title: string
  subtitle?: React.ReactNode
  /** 标题右侧、subtitle 之前的额外节点(如状态徽标) */
  titleExtra?: React.ReactNode
  right?: React.ReactNode
  /** 标题上方的一行小字: 归属 / 更新频率 / 口径。10px + 字距, 全站统一。 */
  eyebrow?: React.ReactNode
  /** 标题下方的元信息行 (数据日 / 样本 / 口径)。比 subtitle 更"机器", 用等宽。 */
  meta?: React.ReactNode
  /** 允许副标题换行。默认单行截断 —— 密集页面的页头高度必须稳定。 */
  wrapSubtitle?: boolean
  /** 左右内边距。旧页面内容用 px-5，保持 20px；PageFrame 统一用 16px。 */
  inset?: 'sm' | 'md'
  className?: string
}

/**
 * 页面头部 —— 全站唯一入口。
 *
 * 三种尺寸曾经并存 (20px 渐变标题 / 30px 无渐变标题 / 34px 大标题),
 * 后果不是"不好看", 而是**换页时眼睛要重新对焦**: 侧栏没动, 标题却从 20 跳到 34,
 * 读者会以为自己离开了这个应用。现在固定 18px; 层级靠 eyebrow / subtitle / meta 三行区分。
 *
 * 页头高度默认稳定 (副标题单行截断): 下方是密集表格时, 标题换行会让整页跳动。
 * 长文页要完整副标题时传 wrapSubtitle。
 */
export function PageHeader({ title, subtitle, titleExtra, right, eyebrow, meta, wrapSubtitle, inset = 'md', className }: Props) {
  return (
    <header
      className={cn(
        'flex flex-wrap items-start justify-between gap-x-4 gap-y-1.5 border-b border-border pb-2 pt-2.5',
        // 移动端左上角有一枚 fixed 菜单按钮（Layout: left-3 top-3 p-2），页头必须让开它；
        // ≥768px 时该按钮移到左缘中部，不再压住标题。
        inset === 'md' ? 'px-5' : 'pl-12 pr-4 md:px-4',
        className,
      )}
    >
      <div className="flex min-w-[15rem] flex-1 flex-col justify-center gap-0.5">
        {eyebrow && (
          <div className="flex items-center gap-1.5 text-[10px] font-medium leading-4 tracking-[0.12em] text-muted">
            {eyebrow}
          </div>
        )}
        <div className="flex min-w-0 items-center gap-2">
          <h1 className="truncate bg-gradient-to-b from-foreground via-foreground to-accent/80 bg-clip-text text-[18px] font-semibold leading-6 tracking-[-0.01em] text-transparent">
            {title}
          </h1>
          {titleExtra}
        </div>
        {subtitle && (
          <span className={cn(
            'text-[10px] leading-[1.6] text-muted',
            wrapSubtitle ? 'max-w-[92ch]' : 'max-w-[120ch] truncate whitespace-nowrap',
          )}>
            {subtitle}
          </span>
        )}
        {meta && (
          <div className="mt-0.5 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-[10px] leading-4 text-muted">{meta}</div>
        )}
      </div>
      {right && <div className="flex shrink-0 items-center gap-1.5 pt-0.5">{right}</div>}
    </header>
  )
}
