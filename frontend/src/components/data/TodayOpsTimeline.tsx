import { useMemo } from 'react'
import {
  AlertTriangle, CalendarClock, CheckCircle2, CircleSlash, Clock,
  Loader2, MinusCircle, RotateCw, XCircle,
} from 'lucide-react'
import { formatDuration } from '@/lib/format'
import type { TodayRow, TodayRowState } from '@/lib/api'

/**
 * 今日自动化执行总览 —— **只渲染后端合成的读模型**（`/api/pipeline/today`）。
 *
 * 这里曾经是页面最复杂的一段：拿「时刻表」和「最近任务」在浏览器里按 source join，
 * 再自己维护 kind/source → 中文名的映射、按来源去重、给没有 started_at 的任务猜时间。
 * 三条都是「页面在反推只有后端知道的事实」，于是必然出错：
 *   - 判据驱动的产出物（名单 / 5min / 分钟完整性 / ETF / 涨停池 / 雷达体检 / Lab）
 *     没有固定时刻，被时刻表整段吞掉；
 *   - 任务列表一超限，已成功的管道被挤出窗口，时刻表匹配不到 source，显示成「待运行」；
 *   - 盘口定稿 / 龙虎榜从不写任务记录，于是永远「待运行」。
 *
 * 现在这些事实由 `app/jobs/today_view.py` 一处合成：每行自带 state / reason /
 * job_id / summary，页面只决定怎么画。要加一项自动化，改后端注册表即可，这里不用动。
 */

const META: Record<TodayRowState, {
  icon: typeof CheckCircle2
  cls: string
  label: string
  spin?: boolean
}> = {
  done: { icon: CheckCircle2, cls: 'text-bear', label: '完成' },
  running: { icon: Loader2, cls: 'text-accent', label: '进行中', spin: true },
  waiting: { icon: Clock, cls: 'text-muted', label: '待条件' },
  retrying: { icon: RotateCw, cls: 'text-warning', label: '退避重试', spin: true },
  failed: { icon: XCircle, cls: 'text-danger', label: '失败' },
  skipped: { icon: CircleSlash, cls: 'text-warning', label: '跳过' },
  missing: { icon: AlertTriangle, cls: 'text-warning', label: '无记录' },
  unrecorded: { icon: MinusCircle, cls: 'text-muted', label: '不记录' },
  closed: { icon: CalendarClock, cls: 'text-muted', label: '休市' },
}

const TONE_CLS = {
  ok: 'text-bear',
  bad: 'text-danger',
  busy: 'text-accent',
  warn: 'text-warning',
  idle: 'text-muted',
} as const

type Counts = Record<TodayRowState, number>

function countStates(rows: TodayRow[]): Counts {
  const c: Counts = {
    done: 0, running: 0, waiting: 0, retrying: 0,
    failed: 0, skipped: 0, missing: 0, unrecorded: 0, closed: 0,
  }
  for (const r of rows) {
    // 未知状态按「待条件」计数：否则 hero 的 N 项会漏掉它，chip 也对不上
    if (r.state in c) c[r.state]++
    else c.waiting++
  }
  return c
}

/** hero：一屏回答「今天要不要我管」。严重度从高到低。 */
function verdict(c: Counts, reconcilerReady: boolean, carried = 0) {
  if (c.running > 0) {
    return { tone: 'busy' as const, label: '进行中', icon: Loader2, spin: true,
      detail: `${c.running} 项进行中 · ${c.done} 项已完成` }
  }
  if (c.failed > 0) {
    return { tone: 'bad' as const, label: `${c.failed} 项失败`, icon: XCircle, spin: false,
      detail: '点击红色任务查看原因' }
  }
  if (c.missing > 0) {
    return { tone: 'warn' as const, label: `${c.missing} 项无记录`, icon: AlertTriangle, spin: false,
      detail: '交易日已过点却没有执行记录，点开看是哪一步' }
  }
  if (c.retrying > 0) {
    return { tone: 'warn' as const, label: `${c.retrying} 项重试中`, icon: RotateCw, spin: true,
      detail: '失败后按 5→10→30 分钟退避，无需手动干预' }
  }
  if (!reconcilerReady) {
    return { tone: 'warn' as const, label: '判据巡检未启动', icon: AlertTriangle, spin: false,
      detail: '调度器未运行，名单 / 5min / 分钟完整性 / ETF / 涨停池的状态无法判断' }
  }
  if (c.skipped > 0 && c.done === 0) {
    return { tone: 'warn' as const, label: '部分任务被跳过', icon: CircleSlash, spin: false,
      detail: '通常因前序任务仍在跑，后续时点会自动接手' }
  }
  if (c.done > 0) {
    // 「已完成」里可能有一半是**上一交易日**的成品（盘前那一刻按应覆盖交易日验收）。
    // 不把这层说破，08:00 打开页面的人会以为今天的活已经干完了。
    const carriedNote = carried > 0 ? `（其中 ${carried} 项承接上一交易日）` : ''
    return { tone: 'ok' as const, label: '今日已就绪', icon: CheckCircle2, spin: false,
      detail: c.waiting > 0
        ? `${c.done} 项已产出${carriedNote} · ${c.waiting} 项待条件`
        : `${c.done} 项自动化任务全部完成${carriedNote}` }
  }
  if (c.waiting > 0) {
    return { tone: 'idle' as const, label: '等待上游就绪', icon: Clock, spin: false,
      detail: `${c.waiting} 项还没到条件，点开看各自在等什么` }
  }
  if (c.closed > 0) {
    return { tone: 'idle' as const, label: '今日休市', icon: CalendarClock, spin: false,
      detail: '非交易日不产生盘后数据' }
  }
  return { tone: 'idle' as const, label: '今日暂无自动任务', icon: CalendarClock, spin: false,
    detail: '尚未到盘后时点，或尚未触发任何同步' }
}

const hm = (iso?: string | null) => iso
  ? new Date(iso).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
  : ''

function rowReason(row: TodayRow): string | null {
  const parts: string[] = []
  // 读模型对失败行会同时给 reason/error；只给 error 的旧数据也要能显示原因
  const why = row.reason ?? (row.state === 'failed' ? row.error : null)
  if (why) parts.push(why)
  if (row.state === 'retrying' && row.retry_in_s != null) {
    parts.push(`${Math.max(1, Math.round(row.retry_in_s / 60))} 分钟后重试`)
  }
  return parts.length ? parts.join(' · ') : null
}

function Row({ row, onSelect }: { row: TodayRow; onSelect: (id: string) => void }) {
  // 后端新增状态时不能让整页崩：未知状态按「待条件」画，同时保留原始文字。
  const m = META[row.state] ?? META.waiting
  const Icon = m.icon
  const reason = rowReason(row)
  // hm 对空值返回 ''，这里必须用 || 逐级回退（?? 会被空串截断）
  const time = row.at || hm(row.produced_at) || hm(row.started_at) || '—'
  const clickable = !!row.job_id
  const className = `w-full px-5 py-3 text-left flex items-center gap-3 transition-colors duration-150 ease-smooth ${
    clickable ? 'hover:bg-elevated/50' : ''
  } ${row.state === 'unrecorded' || row.state === 'closed' ? 'opacity-60' : ''}`
  const body = (
    <>
      <span className="font-mono text-[11px] text-muted w-10 shrink-0 tabular-nums">{time}</span>
      <Icon className={`h-4 w-4 shrink-0 ${m.cls} ${m.spin ? 'animate-spin' : ''}`} />
      <span className="text-[13px] text-foreground shrink-0">{row.label}</span>
      <span className="min-w-0 flex-1 flex items-center gap-2">
        {row.summary && (
          <span className="text-[11px] text-secondary font-mono truncate">{row.summary}</span>
        )}
        {reason && (
          <span className={`text-[11px] truncate ${row.state === 'failed' ? 'text-danger' : 'text-muted'}`}>
            {reason}
          </span>
        )}
      </span>
      <span className="shrink-0 flex items-center gap-2">
        <span className="text-[11px] text-muted font-mono tabular-nums">
          {row.duration_s != null ? formatDuration(row.duration_s) : ''}
        </span>
        <span className={`text-[10px] font-medium ${m.cls}`}>{m.label}</span>
      </span>
    </>
  )
  return clickable
    ? <button onClick={() => onSelect(row.job_id!)} className={className}>{body}</button>
    : <div className={className}>{body}</div>
}

function GroupHeader({ title, note, warn = false }: {
  title: string
  note?: string | null
  /** 巡检已经很久没更新：说明调度器/巡检线程可能停了，不能只显示一个旧时刻。 */
  warn?: boolean
}) {
  return (
    <div className="flex items-center justify-between px-5 pt-3 pb-1 border-t border-border">
      <span className="text-[10px] tracking-wide text-muted">{title}</span>
      {note && (
        <span className={`text-[10px] font-mono ${warn ? 'text-warning' : 'text-muted/80'}`}>{note}</span>
      )}
    </div>
  )
}

export function TodayOpsTimeline({ rows, tickAt, reconcilerReady = true, onSelect }: {
  /** 后端合成的今日清单：时刻表 + 判据驱动 + 手动，已按组排好。 */
  rows: TodayRow[]
  /** 最近一轮判据巡检的时刻（ISO），只做说明。 */
  tickAt?: string | null
  /** false = 调度器没起来，判据驱动整组无法判断（不是「今天没有」）。 */
  reconcilerReady?: boolean
  onSelect: (id: string) => void
}) {
  const counts = useMemo(() => countStates(rows), [rows])
  const carried = useMemo(() => rows.filter(r => r.carried_from).length, [rows])
  const v = verdict(counts, reconcilerReady, carried)
  const VIcon = v.icon

  const groups = useMemo(() => ({
    clock: rows.filter(r => r.origin === 'clock'),
    criterion: rows.filter(r => r.origin === 'criterion'),
    manual: rows.filter(r => r.origin === 'manual'),
  }), [rows])

  const chips: TodayRowState[] = ['done', 'running', 'failed', 'retrying', 'missing', 'skipped', 'waiting']
  const tickAgeMin = tickAt
    ? Math.floor((Date.now() - new Date(tickAt).getTime()) / 60_000)
    : null
  const tickStale = tickAgeMin != null && tickAgeMin >= 5
  const tickNote = !reconcilerReady
    ? '判据巡检未启动'
    : tickStale ? `巡检已 ${tickAgeMin} 分钟未更新`
      : tickAt ? `巡检于 ${hm(tickAt)}` : '等待首轮巡检'

  return (
    <div className="rounded-card border border-border overflow-hidden">
      {/* hero 判定条：一屏回答「今天要不要我管」 */}
      <div className="px-5 py-4 border-b border-border flex items-center justify-between gap-4">
        <div className="flex items-center gap-3 min-w-0">
          <VIcon className={`h-5 w-5 shrink-0 ${TONE_CLS[v.tone]} ${v.spin ? 'animate-spin' : ''}`} />
          <div className="min-w-0">
            <div className={`text-sm font-medium ${TONE_CLS[v.tone]}`}>{v.label}</div>
            <div className="text-[11px] text-muted truncate">{v.detail}</div>
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-2 text-[10px]">
          {chips.filter(k => counts[k] > 0).map(k => {
            const m = META[k]
            return (
              <span
                key={k}
                className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 font-medium ${m.cls} bg-elevated`}
              >
                <span className={`inline-block h-1.5 w-1.5 rounded-full ${m.cls.replace('text-', 'bg-')}`} />
                {m.label} {counts[k]}
              </span>
            )
          })}
        </div>
      </div>

      {rows.length === 0 && reconcilerReady ? (
        <div className="px-5 py-8 text-center text-sm text-muted">
          今日暂无自动化任务记录 —— 点右上角「立即同步」开始。
        </div>
      ) : (
        <>
          {groups.clock.length > 0 && (
            <div className="divide-y divide-border/60">
              {groups.clock.map(r => <Row key={`${r.origin}:${r.id}`} row={r} onSelect={onSelect} />)}
            </div>
          )}
          {(groups.criterion.length > 0 || !tickAt || !reconcilerReady) && (
            <>
              <GroupHeader
                title={`判据驱动 · 按产出收敛（${groups.criterion.length}）`}
                note={tickNote}
                warn={tickStale || !reconcilerReady}
              />
              {groups.criterion.length > 0 ? (
                <div className="divide-y divide-border/60">
                  {groups.criterion.map(r => <Row key={`${r.origin}:${r.id}`} row={r} onSelect={onSelect} />)}
                </div>
              ) : (
                <div className="px-5 py-3 text-[11px] text-muted">
                  {reconcilerReady
                    ? '首轮巡检尚未完成（每 60 秒一轮）—— 名单 / 5min / 分钟完整性 / ETF / 涨停池会在这里出现。'
                    : '判据巡检未启动（调度器未运行）—— 名单 / 5min / 分钟完整性 / ETF / 涨停池的状态无法判断。'}
                </div>
              )}
            </>
          )}
          {groups.manual.length > 0 && (
            <>
              <GroupHeader title={`手动与其他（${groups.manual.length}）`} />
              <div className="divide-y divide-border/60">
                {groups.manual.map(r => <Row key={`${r.origin}:${r.id}`} row={r} onSelect={onSelect} />)}
              </div>
            </>
          )}
        </>
      )}
    </div>
  )
}
