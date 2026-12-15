import type { K3Cell, K3Week } from '@/lib/api'
import { cn } from '@/lib/cn'
import { fmtExc } from './model'

function validSeries(cell: K3Cell): { ys: number[]; maxAbs: number } {
  const ys = cell.wm.map(v => (v == null || Number.isNaN(v) ? 0 : v))
  const maxAbs = Math.max(0.002, ...ys.map(v => Math.abs(v)))
  return { ys, maxAbs }
}

/** 表格内小趋势：每周一个点（点大小=当周事件数），零轴虚线；无已成熟周只画灰线。 */
export function TrendSparkline({
  cell, weeks, width = 100, height = 28,
}: { cell: K3Cell; weeks: K3Week[]; width?: number; height?: number }) {
  const has = cell.wm.some(v => v != null)
  if (!has) return <span className="text-[10px] text-muted">无成熟信号</span>
  const { maxAbs } = validSeries(cell)
  const W = weeks.length
  const pad = 4
  const xAt = (i: number) => pad + (W <= 1 ? 0 : (i * (width - 2 * pad)) / (W - 1))
  const yAt = (v: number) => height / 2 - (v / maxAbs) * (height / 2 - 3)
  return (
    <svg
      width={width} height={height} viewBox={`0 0 ${width} ${height}`}
      role="img" aria-label="近 3 个月周度超额趋势"
      className="overflow-visible"
    >
      <line x1={pad} y1={height / 2} x2={width - pad} y2={height / 2}
        strokeWidth={0.8} strokeDasharray="2 2" className="stroke-border" stroke="currentColor" />
      {cell.wm.map((v, i) => {
        if (v == null || i === 0 || cell.wm[i - 1] == null) return null
        return (
          <line key={`s${i}`} x1={xAt(i - 1)} y1={yAt(cell.wm[i - 1] as number)}
            x2={xAt(i)} y2={yAt(v)} strokeWidth={1.2} stroke="currentColor" className="text-muted/70" />
        )
      })}
      {cell.wm.map((v, i) => {
        if (v == null) return null
        const r = 1.7 + Math.min(2.1, Math.sqrt(Math.max(1, cell.wn[i] ?? 0)) * 0.26)
        return (
          <circle key={`p${i}`} cx={xAt(i)} cy={yAt(v)} r={r}
            fill="currentColor" className={v >= 0 ? 'text-bull' : 'text-bear'}>
            <title>{`${weeks[i]?.label ?? ''} ${fmtExc(v)} · n=${cell.wn[i] ?? 0}`}</title>
          </circle>
        )
      })}
    </svg>
  )
}

/** 详情里的周度柱：zero 轴上下分向，柱高=当周日均超额；底部标周起点。 */
export function TrendBars({
  cell, weeks, height = 178,
}: { cell: K3Cell; weeks: K3Week[]; height?: number }) {
  const has = cell.wm.some(v => v != null)
  if (!has) {
    return (
      <div className="grid h-[150px] place-items-center text-[11px] text-muted">
        近 3 个月没有已成熟的信号（未走完 H 日的不计入）
      </div>
    )
  }
  const VB_W = 388
  const VB_H = 174
  const left = 6, right = 334, top = 14, bottom = 136
  const plotH = bottom - top
  const zero = top + plotH / 2
  const { maxAbs } = validSeries(cell)
  const W = weeks.length
  const slot = (right - left) / Math.max(1, W)
  const bw = Math.max(4, Math.min(18, slot * 0.58))
  return (
    <svg viewBox={`0 0 ${VB_W} ${VB_H}`} width="100%" height={height}
      role="img" aria-label="近 3 个月逐周超额柱状图" preserveAspectRatio="xMidYMid meet">
      {[top, zero, bottom].map((y, i) => (
        <line key={i} x1={left} y1={y} x2={right} y2={y} stroke="currentColor"
          strokeWidth={i === 1 ? 1 : 0.7} strokeDasharray={i === 1 ? '3 3' : undefined}
          className={i === 1 ? 'text-muted/60' : 'text-border'} />
      ))}
      <text x={right + 8} y={top + 4} fontSize={10} fill="currentColor" className="text-muted font-mono">
        {fmtExc(maxAbs, 1)}
      </text>
      <text x={right + 8} y={zero + 3} fontSize={10} fill="currentColor" className="text-muted font-mono">
        0
      </text>
      <text x={right + 8} y={bottom + 2} fontSize={10} fill="currentColor" className="text-muted font-mono">
        {fmtExc(-maxAbs, 1)}
      </text>
      {cell.wm.map((v, i) => {
        const cx = left + slot * (i + 0.5)
        const label = i % 2 === 0 || i === W - 1
        return (
          <g key={i}>
            {label && (
              <text x={cx} y={bottom + 18} fontSize={10} textAnchor="middle" fill="currentColor"
                className="text-muted font-mono">
                {weeks[i]?.label ?? ''}
              </text>
            )}
            {v != null && (
              <rect
                x={cx - bw / 2}
                y={v >= 0 ? zero - (v / maxAbs) * (plotH / 2) : zero}
                width={bw}
                height={Math.max(1.2, Math.abs(v) / maxAbs * (plotH / 2))}
                fill="currentColor"
                rx={1}
                className={v >= 0 ? 'text-bull' : 'text-bear'}
              >
                <title>{`${weeks[i]?.label ?? ''} ${fmtExc(v)} · n=${cell.wn[i] ?? 0}`}</title>
              </rect>
            )}
          </g>
        )
      })}
    </svg>
  )
}

export function TrendLegend({ className }: { className?: string }) {
  return (
    <div className={cn('flex items-center gap-3 text-[10px] leading-4 text-muted', className)}>
      <span className="inline-flex items-center gap-1">
        <span aria-hidden className="h-[5px] w-[5px] rounded-full bg-bull" />周超额为正
      </span>
      <span className="inline-flex items-center gap-1">
        <span aria-hidden className="h-[5px] w-[5px] rounded-full bg-bear" />周超额为负
      </span>
      <span>点/柱大小 = 当周事件数；空周无柱</span>
    </div>
  )
}
