import { useEffect, useMemo, useState } from 'react'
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
 *
 * ## 视觉约定（2026-12-11）
 *
 * - **完成不用绿色**。`bear` 在本项目里只给「跌」（`ui-design-language.md` §2.2），
 *   拿它表示成功会让状态色与涨跌色抢同一套语言；达标走 `accent`。
 * - **时间列说清是哪天**。判据行盘前成立的是**上一交易日**的成品，只显示 `15:40`
 *   会让人把它读成今天的；承接行改显 `MM-DD`。
 * - **进行中只表明「在动」**。没有分阶段进度就不画百分比（见 `tf-running-bar`）。
 */

const META: Record<TodayRowState, {
  icon: typeof CheckCircle2
  cls: string
  /** 行内状态徽标：底色 + 文字色。分状态写死，不做类名字符串替换。 */
  pill: string
  /** chips 里的小圆点。 */
  dot: string
  label: string
  spin?: boolean
}> = {
  done: {
    icon: CheckCircle2, cls: 'text-accent',
    pill: 'bg-accent/10 text-accent', dot: 'bg-accent', label: '完成',
  },
  running: {
    icon: Loader2, cls: 'text-accent',
    pill: 'bg-accent/15 text-accent', dot: 'bg-accent', label: '进行中', spin: true,
  },
  waiting: {
    icon: Clock, cls: 'text-muted',
    pill: 'bg-elevated text-muted', dot: 'bg-muted', label: '待条件',
  },
  retrying: {
    icon: RotateCw, cls: 'text-warning',
    pill: 'bg-warning/10 text-warning', dot: 'bg-warning', label: '退避重试', spin: true,
  },
  failed: {
    icon: XCircle, cls: 'text-danger',
    pill: 'bg-danger/10 text-danger', dot: 'bg-danger', label: '失败',
  },
  skipped: {
    icon: CircleSlash, cls: 'text-warning',
    pill: 'bg-warning/10 text-warning', dot: 'bg-warning', label: '跳过',
  },
  missing: {
    icon: AlertTriangle, cls: 'text-warning',
    pill: 'bg-warning/10 text-warning', dot: 'bg-warning', label: '无记录',
  },
  unrecorded: {
    icon: MinusCircle, cls: 'text-muted',
    pill: 'bg-elevated text-muted/80', dot: 'bg-muted', label: '不记录',
  },
  closed: {
    icon: CalendarClock, cls: 'text-muted',
    pill: 'bg-elevated text-muted', dot: 'bg-muted', label: '休市',
  },
}

const TONE_CLS = {
  ok: 'text-accent',
  bad: 'text-danger',
  busy: 'text-accent',
  warn: 'text-warning',
  idle: 'text-muted',
} as const

type Counts = Record<TodayRowState, number>

/** 未知状态归到「待条件」。计数、筛选、渲染共用这一套映射，否则点进去数量对不上。 */
const stateOf = (row: TodayRow): TodayRowState =>
  (row.state in META ? row.state : 'waiting')

function countStates(rows: TodayRow[]): Counts {
  const c: Counts = {
    done: 0, running: 0, waiting: 0, retrying: 0,
    failed: 0, skipped: 0, missing: 0, unrecorded: 0, closed: 0,
  }
  for (const r of rows) c[stateOf(r)]++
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
    // 已完成少于待条件时说「部分就绪」：一半没跑还叫「已就绪」是过誉。
    const partly = c.waiting > c.done
    return {
      tone: 'ok' as const,
      label: partly ? '部分就绪' : '今日已就绪',
      icon: CheckCircle2,
      spin: false,
      detail: c.waiting > 0
        ? `${c.done} 项已产出${carriedNote} · ${c.waiting} 项待条件`
        : `${c.done} 项自动化任务全部完成${carriedNote}`,
    }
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

/** `MM-DD`：只到月日。直接切字符串，避免纯日期被 `new Date()` 按 UTC 解析后跨日漂移。 */
const md = (iso?: string | null) => {
  if (!iso) return ''
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso)
  return m ? `${m[2]}-${m[3]}` : ''
}

const isToday = (d: Date) => {
  const n = new Date()
  return d.getFullYear() === n.getFullYear()
    && d.getMonth() === n.getMonth()
    && d.getDate() === n.getDate()
}

/**
 * 产出口径的时间戳：**今天只写时刻，不是今天一律写月日**。
 *
 * `produced_at` 是「上一次看到成品的时刻」，可能属于任意历史交易日 —— 待条件行
 * 尤其常见（今天还没产出，这个字段仍是昨天那份的）。只显示 `20:24` 会让读者把它
 * 当成今天 20:24 的执行时间，而它其实是昨天的成品时刻。
 */
const stamp = (iso?: string | null) => {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return isToday(d) ? hm(iso) : md(iso)
}

/**
 * 时间列：计划时刻 → 承接日期 → 产出/开始时刻（历史日期自动降级为月日）。
 *
 * 待条件/休市行一律 `—`：它今天没有任何时刻可讲，`due()` 的原因已经说明在等什么。
 * 把上一次成品的时刻塞进这一列，等于让读者以为「今天 20:24 跑过」。
 */
function rowTime(row: TodayRow): string {
  if (row.at) return row.at
  if (row.carried_from) return md(row.carried_from)
  if (row.state === 'waiting' || row.state === 'closed') return '—'
  return stamp(row.produced_at) || stamp(row.started_at) || '—'
}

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

/** 进行中行的「已用」——每秒走一次，让「在动」不只是图标在转。 */
function RunningElapsed({ startedAt }: { startedAt: string }) {
  const start = useMemo(() => new Date(startedAt).getTime(), [startedAt])
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [])
  if (!Number.isFinite(start)) return null
  const elapsed = Math.max(0, Math.floor((now - start) / 1000))
  return (
    <span className="font-mono text-[11px] tabular-nums text-accent">
      已用 {formatDuration(elapsed)}
    </span>
  )
}

function Row({ row, onSelect, suppressDetail = false }: {
  row: TodayRow
  onSelect: (id: string) => void
  /** 首轮巡检未完成时压掉第二行：那十几行会重复同一句「等待首轮巡检」。 */
  suppressDetail?: boolean
}) {
  // 后端新增状态时不能让整页崩：未知状态按「待条件」画，同时保留原始文字。
  const m = META[row.state] ?? META.waiting
  const Icon = m.icon
  const reason = rowReason(row)
  // 第二行只留一条：原因比产出量重要（「为什么没出来」是这一行存在的意义）。
  const detail = suppressDetail ? null : (reason ?? row.summary ?? null)
  const time = rowTime(row)
  const clickable = !!row.job_id
  const dim = row.state === 'unrecorded' || row.state === 'closed'
  const className = `relative w-full px-5 py-2.5 text-left flex items-start gap-3 transition-colors duration-150 ease-smooth ${
    clickable ? 'hover:bg-elevated/50' : ''
  } ${dim ? 'opacity-60' : ''}`

  const body = (
    <>
      {row.state === 'running' && (
        <span className="tf-running-bar" aria-hidden="true" />
      )}
      <span className="w-12 shrink-0 pt-0.5 font-mono text-[11px] tabular-nums text-muted">
        {time}
      </span>
      <Icon
        className={`mt-0.5 h-4 w-4 shrink-0 ${m.cls} ${m.spin ? 'animate-spin' : ''}`}
        aria-hidden="true"
      />
      <span className="min-w-0 flex-1">
        <span className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
          <span className="text-[13px] text-foreground">{row.label}</span>
          <span className={`rounded-chip px-1.5 py-px text-[10px] font-medium ${m.pill}`}>
            {m.label}
          </span>
        </span>
        {detail && (
          <span
            className={`mt-0.5 line-clamp-2 text-[11px] md:line-clamp-1 ${
              row.state === 'failed' ? 'text-danger' : 'text-muted'
            }`}
            title={detail}
          >
            {detail}
          </span>
        )}
      </span>
      <span className="shrink-0 pt-0.5 text-right">
        {row.state === 'running' && row.started_at ? (
          <RunningElapsed startedAt={row.started_at} />
        ) : row.duration_s != null ? (
          <span className="font-mono text-[11px] tabular-nums text-muted">
            {formatDuration(row.duration_s)}
          </span>
        ) : null}
      </span>
    </>
  )
  return clickable
    ? (
      <button
        onClick={() => onSelect(row.job_id!)}
        data-job-id={row.job_id}
        className={className}
      >
        {body}
      </button>
    )
    : <div className={className}>{body}</div>
}

function GroupHeader({ title, note, warn = false }: {
  title: string
  note?: string | null
  /** 巡检已经很久没更新：说明调度器/巡检线程可能停了，不能只显示一个旧时刻。 */
  warn?: boolean
}) {
  return (
    <div className="flex items-center justify-between gap-3 border-t border-border px-5 pt-3 pb-1">
      <span className="shrink-0 text-[10px] tracking-wide text-muted">{title}</span>
      {note && (
        <span className={`truncate text-[10px] font-mono ${warn ? 'text-warning' : 'text-muted/80'}`}>
          {note}
        </span>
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

  // 状态筛选：点 chip 只看该状态，再点同一个恢复全部。
  const [filter, setFilter] = useState<TodayRowState | null>(null)
  // 数据刷新后某状态可能归零（例如重试成功）：此时筛选自动失效，
  // 否则会停在一个永远空着的列表上，且没有任何东西提示可以取消。
  const activeFilter = filter && counts[filter] > 0 ? filter : null
  const shown = useMemo(
    () => (activeFilter ? rows.filter(r => stateOf(r) === activeFilter) : rows),
    [rows, activeFilter],
  )

  const groups = useMemo(() => ({
    clock: shown.filter(r => r.origin === 'clock'),
    criterion: shown.filter(r => r.origin === 'criterion'),
    manual: shown.filter(r => r.origin === 'manual'),
  }), [shown])

  const chips: TodayRowState[] = ['done', 'running', 'failed', 'retrying', 'missing', 'skipped', 'waiting']
  const tickAgeMin = tickAt
    ? Math.floor((Date.now() - new Date(tickAt).getTime()) / 60_000)
    : null
  const tickStale = tickAgeMin != null && tickAgeMin >= 5
  const tickNote = !reconcilerReady
    ? '判据巡检未启动'
    : tickStale ? `巡检已 ${tickAgeMin} 分钟未更新`
      : tickAt ? `巡检于 ${hm(tickAt)}` : '等待首轮巡检'
  // 刚启动的那一分钟：判据行全是「等待首轮巡检」，逐行重复只会把首屏刷满。
  const firstTick = !tickAt && reconcilerReady

  return (
    <div className="rounded-card border border-border overflow-hidden">
      {/* hero 判定条：一屏回答「今天要不要我管」 */}
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-3 border-b border-border px-5 py-4">
        <div className="flex min-w-0 items-center gap-3">
          <VIcon
            className={`h-5 w-5 shrink-0 ${TONE_CLS[v.tone]} ${v.spin ? 'animate-spin' : ''}`}
            aria-hidden="true"
          />
          <div className="min-w-0">
            <div className={`text-sm font-medium ${TONE_CLS[v.tone]}`}>{v.label}</div>
            <div className="text-[11px] text-muted line-clamp-2">{v.detail}</div>
          </div>
        </div>
        <div className="flex min-w-0 basis-full flex-wrap items-center justify-start gap-2 text-[10px] md:basis-auto md:flex-1 md:justify-end">
          {chips.filter(k => counts[k] > 0).map(k => {
            const m = META[k]
            const on = activeFilter === k
            return (
              <button
                key={k}
                type="button"
                onClick={() => setFilter(prev => (prev === k ? null : k))}
                aria-pressed={on}
                title={on ? `取消筛选「${m.label}」` : `只看「${m.label}」`}
                className={`inline-flex min-h-[24px] items-center gap-1 rounded-chip px-2 py-1 font-medium text-muted transition-colors duration-150 ease-smooth ${
                  on ? 'bg-elevated ring-1 ring-muted/50' : 'bg-elevated hover:bg-elevated/70'
                }`}
              >
                <span className={`inline-block h-1.5 w-1.5 rounded-full ${m.dot}`} aria-hidden="true" />
                <span className={m.cls}>{m.label}</span>
                <span className="font-mono tabular-nums">{counts[k]}</span>
              </button>
            )
          })}
        </div>
      </div>

      {activeFilter && (
        <div
          className="flex items-center justify-between gap-3 border-b border-border bg-elevated/40 px-5 py-2"
          aria-live="polite"
        >
          <span className="min-w-0 truncate text-[11px] text-muted">
            只显示「{META[activeFilter].label}」 · {shown.length} / {rows.length} 项
          </span>
          <button
            type="button"
            onClick={() => setFilter(null)}
            className="shrink-0 text-[11px] text-accent hover:underline"
          >
            显示全部
          </button>
        </div>
      )}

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
          {(groups.criterion.length > 0
            || (!activeFilter && (!tickAt || !reconcilerReady))) && (
            <>
              <GroupHeader
                title={`判据驱动 · 按产出收敛（${groups.criterion.length}）`}
                note={tickNote}
                warn={tickStale || !reconcilerReady}
              />
              {firstTick && (
                <div className="px-5 py-2 text-[11px] text-muted">
                  {'首轮巡检尚未完成（每 60 秒一轮）—— 下面这些行的「待条件」还不代表今天的结论，巡检跑完会各自更新。'}
                </div>
              )}
              {groups.criterion.length > 0 ? (
                <div className="divide-y divide-border/60">
                  {groups.criterion.map(r => (
                    <Row
                      key={`${r.origin}:${r.id}`}
                      row={r}
                      onSelect={onSelect}
                      suppressDetail={firstTick}
                    />
                  ))}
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
