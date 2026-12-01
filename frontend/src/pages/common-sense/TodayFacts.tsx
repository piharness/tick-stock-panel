/**
 * 今日市场事实 —— 把整页的「实时层」提到最上面。
 *
 * 为什么要单独做成一条横带：上一版的问题是「大部分内容固定」，读者滚一遍就再也不会回来。
 * 这一版让页面每次打开都先呈现 9 个**当天才会变**的数字，并且每个数字都能点回它对应的
 * 那条常识——数字与知识互相索引，而不是两个互不相干的区块。
 *
 * 三条纪律：
 *   · 每个数字都带「口径」（N / 列名 / 日期），没口径的数字不许上屏；
 *   · 算不出来就显示「今日数据不足」，绝不显示 0 —— 0 会被读成「没有风险」；
 *   · 不做任何阈值判定（涨停、跌停由后端的 price_limits.py 判定），这里只做描述统计，
 *     免得前端成为「同一规则的第二定义点」。
 */
import { useMemo } from 'react'
import { Activity, ArrowUpRight } from 'lucide-react'
import type { MarketSnapshotRow } from '@/lib/api'
import { cn } from '@/lib/cn'
import { ALL_ANCHORS, computeAnchor, type AnchorId, type AnchorResult } from './anchors'

// 语义色只走 token：danger/warning/accent。原生调色板 (red-600/emerald-600) 在
// 深色主题下对比度会掉到 2:1 以下，且与「涨跌红绿」抢同一套视觉语言。
const TONE_VALUE: Record<AnchorResult['tone'], string> = {
  danger: 'text-danger',
  warn: 'text-warning',
  ok: 'text-accent',
  neutral: 'text-foreground',
}

export function TodayFacts({
  rows, asOf, onPick,
}: {
  rows: MarketSnapshotRow[]
  asOf: string | null
  onPick: (id: AnchorId) => void
}) {
  const anchors = useMemo(
    () => ALL_ANCHORS.map(id => computeAnchor(id, { rows, asOf })),
    [rows, asOf],
  )

  return (
    <section className="rounded-card border border-border bg-surface/70">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1 border-b border-border/60 px-3 py-2">
        <Activity className="h-3.5 w-3.5 text-accent" />
        <h2 className="text-[12px] font-medium text-foreground">今日市场事实</h2>
        <span className="text-[10px] text-muted">
          {asOf ? `${asOf} 全市场横截面 · 点任意数字跳到它对应的那条常识` : '等待全市场快照…'}
        </span>
      </div>

      {/* 发丝线网格, 不再套九个小盒子: 一格一个读数, 线负责分组、留白负责呼吸。 */}
      <div className="grid grid-cols-1 divide-y divide-border/60 sm:grid-cols-2 sm:divide-y-0 lg:grid-cols-3">
        {anchors.map((a, i) => {
          const id = ALL_ANCHORS[i]
          if (!a) {
            return (
              <div
                key={id}
                className="border-b border-border/60 px-3 py-2.5 last:border-b-0 sm:border-b-0 sm:border-r sm:[&:nth-child(2n)]:border-r-0 lg:[&:nth-child(2n)]:border-r lg:[&:nth-child(3n)]:border-r-0"
                title="今日数据不足：缺列或全为空值，不给 0（0 会被读成「没有风险」）"
              >
                <div className="text-[10px] text-muted">{ANCHOR_LABEL[id]}</div>
                <div className="mt-1 font-mono text-[12px] text-muted/60">今日数据不足</div>
              </div>
            )
          }
          return (
            <button
              key={id}
              onClick={() => onPick(id)}
              className="group border-b border-border/60 px-3 py-2.5 text-left transition-colors last:border-b-0 hover:bg-elevated/40 sm:border-b-0 sm:border-r sm:[&:nth-child(2n)]:border-r-0 lg:[&:nth-child(2n)]:border-r lg:[&:nth-child(3n)]:border-r-0"
            >
              <div className="flex items-center gap-1">
                <span className="text-[10px] text-secondary">{a.label}</span>
                <ArrowUpRight className="h-2.5 w-2.5 text-muted/30 transition-colors group-hover:text-accent" />
              </div>
              <div className="mt-0.5 flex items-baseline gap-1">
                <span className={cn('font-mono text-[15px] font-semibold leading-none', TONE_VALUE[a.tone])}>
                  {a.value}
                </span>
                {a.unit && <span className="text-[10px] text-muted">{a.unit}</span>}
              </div>
              <p className="mt-1 line-clamp-2 text-[10px] leading-[1.55] text-muted" title={a.read}>
                {a.read}
              </p>
              <p className="mt-0.5 truncate font-mono text-[9px] text-muted/50" title={a.sample}>
                {a.sample}
              </p>
            </button>
          )
        })}
      </div>
    </section>
  )
}

/** 数据不足时的占位标题（锚点算不出来时仍要显示「这里本该有什么」）。 */
const ANCHOR_LABEL: Record<AnchorId, string> = {
  breadth: '今日涨跌家数',
  friction: '今日摩擦成本',
  'st-move': 'ST 今日最大波动',
  'par-line': '今日收盘 < 1 元',
  'mcap-line': '今日市值低于红线',
  illiquid: '今日成交额 < 1000 万',
  'turnover-tail': '换手率 p50 / p99',
  'limit-up': '今日涨停 / 最高连板',
  concentration: '前 100 只成交额占比',
}
