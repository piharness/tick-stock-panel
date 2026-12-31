import { useMemo } from 'react'
import { useQuery } from '@tanstack/react-query'
import { PenLine, X } from 'lucide-react'
import { api } from '@/lib/api'
import { QK } from '@/lib/queryKeys'

/** 展示与过滤可选项 (全部可选, 有默认值) */
interface SignalPickerOptions {
  /** 渲染尺寸: dialog = 策略弹窗紧凑样式; panel = 回测页设置抽屉样式 */
  variant?: 'dialog' | 'panel'
  /** 额外信号选项 (监控页传入盘中信号); 策略/回测不传 — 全部信号来自定义 */
  builtinSignals?: { key: string; label: string }[]
  disabledSignals?: string[]
  disabledSignalHint?: string
  /**
   * 是否按 kind 过滤自定义信号。默认 true (策略/回测: 入场区只显示 entry)。
   * 监控规则页设 false: 报警语义是"命中即报", 不分入场出场, 信号全部显示。
   */
  filterCustomByKind?: boolean
}

interface Props {
  /** 当前选中的信号列名列表 (csg_* / 迁移定义的 signal_*) */
  signals: string[]
  /** 选中变化回调 */
  onChange: (next: string[]) => void
  /** 买点 / 卖点 — 决定信号的过滤与配色主题 */
  kind: 'entry' | 'exit'
  options?: SignalPickerOptions
}

/**
 * 买卖触发器信号选择 — 策略页弹窗 / 回测页共用。
 *
 * - 全部信号来自用户定义 (/api/custom-signals), 按解析列名 (csg_* 或迁移
 *   定义的 signal_*) 作为选中值; 按 kind 过滤 (entry / exit / both),
 *   除非 filterCustomByKind=false
 * - builtinSignals 仅在监控页传入 (盘中信号)
 * - entry 蓝色主题, exit 橙色主题; 右上角 PenLine 角标标识可编辑的定义信号
 */
export function SignalPicker({ signals, onChange, kind, options }: Props) {
  const { variant = 'panel', builtinSignals = [], disabledSignals = [], disabledSignalHint, filterCustomByKind = true } = options ?? {}
  const customSignalsQuery = useQuery({ queryKey: QK.customSignals, queryFn: api.customSignalsList })

  const customOptions = useMemo(() => {
    const all = customSignalsQuery.data?.signals ?? []
    const list = all
      .filter(s => s.enabled && s.timeframe !== 'intraday')
      .filter(s => !filterCustomByKind || s.kind === kind || s.kind === 'both')
    // 列名 = 显式 column (迁移定义沿用 signal_*) 或默认 csg_{id}
    const names: Record<string, string> = {}
    for (const cs of list) names[cs.column ?? `csg_${cs.id}`] = cs.name
    const byColumn = new Map(all.map(cs => [cs.column ?? `csg_${cs.id}`, cs]))
    return { list, names, byColumn }
  }, [customSignalsQuery.data, kind, filterCustomByKind])

  const toggle = (sig: string) => {
    const next = signals.includes(sig) ? signals.filter(x => x !== sig) : [...signals, sig]
    onChange(next)
  }

  // 选中项可能在信号库中被删除、停用或改成不适用当前触发器。若不单独渲染，
  // 它会从选择器消失却仍留在策略 override 里，回测时直接报「策略引用了不存在的信号」。
  const availableIds = new Set([
    ...builtinSignals.map(option => option.key),
    ...customOptions.list.map(cs => cs.column ?? `csg_${cs.id}`),
  ])
  // 查询尚未回填时不要把所有选中项误标成失效。
  const unavailableSelected = customSignalsQuery.data
    ? signals.filter(sig => !availableIds.has(sig))
    : []

  // 配色: entry 蓝色 (accent), exit 橙色 (warning/amber)
  const isEntry = kind === 'entry'
  const active = isEntry
    ? 'border-accent/50 bg-accent/10 text-accent'
    : 'border-warning/50 bg-warning/10 text-warning'
  const idle = variant === 'dialog'
    ? 'border-border bg-base text-muted hover:border-accent/40'
    : 'border-border bg-base text-muted hover:border-accent/40'

  const btnCls = variant === 'dialog'
    ? 'rounded-chip px-1.5 py-0.5 text-label font-medium border transition-colors cursor-pointer'
    : 'rounded-btn border px-2.5 py-1.5 text-meta transition-colors cursor-pointer'

  return (
    <div className="flex flex-wrap gap-1.5">
      {builtinSignals.map(option => {
        const disabled = disabledSignals.includes(option.key) && !signals.includes(option.key)
        return (
          <button
            key={option.key}
            type="button"
            disabled={disabled}
            title={disabled ? disabledSignalHint : undefined}
            onClick={() => toggle(option.key)}
            className={`${btnCls} ${signals.includes(option.key) ? active : idle} disabled:cursor-not-allowed disabled:opacity-40`}
          >
            {option.label}
          </button>
        )
      })}
      {customOptions.list.map(cs => {
        const id = cs.column ?? `csg_${cs.id}`
        return (
          <button
            key={id}
            type="button"
            onClick={() => toggle(id)}
            title="信号库定义, 可在信号库编辑"
            className={`${btnCls} relative ${signals.includes(id) ? active : idle}`}
          >
            {customOptions.names[id]}
            <span className="pointer-events-none absolute -top-1 -right-1 rounded-full border border-border bg-base p-px">
              <PenLine className="h-2 w-2 text-muted" />
            </span>
          </button>
        )
      })}
      {unavailableSelected.map(sig => {
        const def = customOptions.byColumn.get(sig)
        const reason = def
          ? !def.enabled
            ? '已停用'
            : def.timeframe === 'intraday'
              ? '盘中信号不适用于当前触发器'
              : '信号类型与当前触发器不匹配'
          : '信号已删除'
        return (
          <button
            key={sig}
            type="button"
            onClick={() => toggle(sig)}
            title={`${reason}（${sig}），点击移除`}
            className={`${btnCls} inline-flex items-center gap-1 border-danger/40 bg-danger/10 text-danger hover:bg-danger/15`}
          >
            {def?.name ?? sig}
            <X className="h-3 w-3" />
          </button>
        )
      })}
    </div>
  )
}
