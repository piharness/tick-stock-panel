import { useState, useEffect } from 'react'

/**
 * 时刻编辑器。输入清空/非法时存 null 而不是静默钳到 0 ——
 * Number('') === 0 会把「删掉重输」变成「改成 00:00」并被保存。
 */
export function ScheduleEditor({ value, onSave, loading, hint }: {
  value: { hour: number; minute: number }
  onSave: (hour: number, minute: number) => void
  loading: boolean
  hint?: string
}) {
  const [h, setH] = useState<number | null>(value.hour)
  const [m, setM] = useState<number | null>(value.minute)

  useEffect(() => { setH(value.hour); setM(value.minute) }, [value.hour, value.minute])

  const parse = (raw: string, lo: number, hi: number) => {
    const n = Number(raw)
    return raw.trim() === '' || Number.isNaN(n) ? null : Math.max(lo, Math.min(hi, n))
  }

  const changed = h !== null && m !== null && (h !== value.hour || m !== value.minute)

  const handleSave = () => {
    if (h === null || m === null) return
    if (h === value.hour && m === value.minute) return
    onSave(h, m)
  }

  return (
    <div className="flex items-center gap-2 pt-1.5">
      <span className="text-[10px] text-muted">每日</span>
      <input
        type="number" min={0} max={23} value={h ?? ''}
        onChange={e => setH(parse(e.target.value, 0, 23))}
        className="w-12 px-1.5 py-1 rounded-btn bg-base border border-border text-xs font-mono text-foreground text-center"
      />
      <span className="text-xs text-muted">:</span>
      <input
        type="number" min={0} max={59} value={m ?? ''}
        onChange={e => setM(parse(e.target.value, 0, 59))}
        className="w-12 px-1.5 py-1 rounded-btn bg-base border border-border text-xs font-mono text-foreground text-center"
      />
      <button
        onClick={handleSave}
        disabled={loading || !changed}
        title={h === null || m === null ? '请输入有效的小时与分钟' : undefined}
        className="px-2.5 py-1 rounded-btn bg-accent/15 text-accent text-[11px] font-medium hover:bg-accent/25 disabled:opacity-40 transition-colors"
      >
        {loading ? '保存中…' : '保存'}
      </button>
      <span className="text-[10px] text-muted">工作日自动执行{hint ? ` · ${hint}` : ''}</span>
    </div>
  )
}
