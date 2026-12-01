/**
 * PageFrame —— 页面外壳 (v2)。
 *
 * 它只做三件事, 但这三件事此前九个页面各写了一遍、写法互不相同:
 *   1) 页头位置与高度 (PageHeader, 固定 18px 标题 + eyebrow + meta);
 *   2) 视图切换条的位置 (紧贴页头, 与内容同宽, 共用一条 hairline);
 *   3) 内容区宽度与左右留白 (全站同一容器, 换页不横跳)。
 *
 * 三种宽度不是"随便给三个":
 *   full     看板类, 信息密度优先 (博弈链路、决策账本)
 *   wide     默认, 卡片网格与表格 (市场常识、操盘档案、机会雷达)
 *   reading  长文, 68ch 正文 + 侧栏 (策略图书馆、筹码、叙事)
 *
 * 注意: 外壳不提供内边距以外的东西 —— 页面自己决定分区与滚动锚点。
 */
import type { ReactNode } from 'react'
import { cn } from '@/lib/cn'
import { PageHeader } from '@/components/PageHeader'

const WIDTH: Record<NonNullable<Props['width']>, string> = {
  full: 'max-w-none',
  wide: 'max-w-[1640px]',
  reading: 'max-w-[1120px]',
}

interface Props {
  title: string
  subtitle?: ReactNode
  eyebrow?: ReactNode
  meta?: ReactNode
  titleExtra?: ReactNode
  /** 页头右侧: 数据日、操作按钮。 */
  actions?: ReactNode
  /** 视图切换条 (统一用 components/ui 的 Tabs)。 */
  tabs?: ReactNode
  /** tabs 下方、内容上方的一行工具条 (筛选、搜索、口径)。 */
  toolbar?: ReactNode
  width?: 'full' | 'wide' | 'reading'
  /** 页头+tab 吸顶。长页与多视图页建议开启。 */
  sticky?: boolean
  /** 长文页允许副标题换行（密集页不要开：页头高度必须稳定）。 */
  wrapSubtitle?: boolean
  children: ReactNode
  className?: string
  bodyClassName?: string
}

export function PageFrame({
  title, subtitle, eyebrow, meta, titleExtra, actions, tabs, toolbar, width = 'wide', sticky, wrapSubtitle, children, className, bodyClassName,
}: Props) {
  return (
    <div className={cn('min-h-full bg-base', className)}>
      <div className={cn(sticky && 'sticky top-0 z-30 bg-base/[0.92] backdrop-blur-md')}>
        <div className={cn('mx-auto', WIDTH[width])}>
          <PageHeader
            title={title}
            subtitle={subtitle}
            eyebrow={eyebrow}
            meta={meta}
            titleExtra={titleExtra}
            wrapSubtitle={wrapSubtitle}
            inset="sm"
            right={actions}
          />
          {tabs}
        </div>
      </div>
      {toolbar && (
        <div className={cn('mx-auto', WIDTH[width])}>
          <div className="border-b border-border/70 px-4 py-1.5">{toolbar}</div>
        </div>
      )}
      <div className={cn('mx-auto px-4 py-4', WIDTH[width], bodyClassName)}>{children}</div>
    </div>
  )
}
