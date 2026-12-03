import { useMemo } from 'react'
import { CheckCircle2, XCircle, Loader2, CircleSlash, CalendarClock } from 'lucide-react'
import { formatDuration, isToday } from '@/lib/format'
import type { PipelineJobSummary, ScheduleTask } from '@/lib/api'

/**
 * 今日自动化执行总览（数据页「同步历史」区块的升级版）。
 *
 * 为什么从「平铺 job 列表」改成「作战地图」：用户真正要回答的问题是「今天的自动
 * 维护跑到哪了、成没成、要不要我管」，而不是「最近有哪些 job 记录」。而
 * `api.pipelineJobs` 的每条 job 已经带了 kind（任务类型）+ status + stage +
 * started_at —— 这就是「今日任务全景」的现成数据源，无需后端新端点，也不会在前端
 * 复制 LADDER_OFFSETS（任务清单从实际落盘的记录反推，天然与后端真相一致）。
 *
 * 第三态「跳过」：`record_skipped`（被单飞挡下的调度触发）落的是
 * `status=failed + stage=skipped` —— 这不是失败，不能标红，否则会把「名单被 16:40
 * 那级挡下、18:10 自然接手」这种预期行为误报成故障。
 */

const KIND_LABEL: Record<string, string> = {
  pipeline: '盘后管道',
  slate: '名单定稿',
  handbook: '旧手册（已归档）',
  adj_factor: '除权因子',
  minute: '分钟 K',
  rebuild: 'Enriched 重算',
  repair: '数据修补',
  integrity: '数据自检',
  extend: '历史扩展',
  instruments: '个股维表',
  clear: '清库',
  etf_watch: 'ETF 扫描',
  etf_intraday: 'ETF 决策台',
}

type EffStatus = 'succeeded' | 'failed' | 'running' | 'pending' | 'skipped'

function effStatus(j: PipelineJobSummary): EffStatus {
  if (j.status === 'failed' && j.stage === 'skipped') return 'skipped'
  return j.status as EffStatus
}

// 语义色只走 token（accent=可交互/进行中，bear=达标，danger=阻断，warning=陈旧/未证伪）。
// 与 StatCard 的 done、ActiveJobCard 的 succeeded/failed 保持同一套状态色，换页不重新对焦。
const META: Record<EffStatus, { icon: typeof CheckCircle2; cls: string; label: string; spin?: boolean }> = {
  succeeded: { icon: CheckCircle2, cls: 'text-bear', label: '成功' },
  failed: { icon: XCircle, cls: 'text-danger', label: '失败' },
  running: { icon: Loader2, cls: 'text-accent', label: '运行中', spin: true },
  pending: { icon: Loader2, cls: 'text-muted', label: '排队中', spin: true },
  skipped: { icon: CircleSlash, cls: 'text-warning', label: '跳过' },
}

/** 一条 job 的摘要（日K 天数 / enriched 行 / 分钟K 行 / 除权因子只数），复用同步历史的口径。 */
function summarize(j: PipelineJobSummary): string | null {
  const r = j.result as Record<string, any> | null
  if (!r) return null
  const parts: string[] = []
  if (r.daily_days != null) parts.push(`日K ${r.daily_days} 日`)
  if (r.adj_factor_symbols != null && r.daily_days == null) parts.push(`除权因子 ${r.adj_factor_symbols} 只`)
  if (r.enriched_days != null) parts.push(`指标 ${r.enriched_days} 行`)
  if (r.minute_rows != null) parts.push(`分钟K ${r.minute_rows} 行`)
  return parts.length > 0 ? parts.join(' · ') : null
}

/** 今日 hero 判定：按严重度取一个「一句话结论」。 */
function verdict(counts: Record<EffStatus, number>) {
  if (counts.running > 0 || counts.pending > 0) {
    return {
      tone: 'busy' as const,
      label: '进行中',
      detail: `${counts.running + counts.pending} 项进行中 · ${counts.succeeded} 项已完成`,
      icon: Loader2,
      spin: true,
    }
  }
  if (counts.failed > 0) {
    return {
      tone: 'bad' as const,
      label: `${counts.failed} 项失败`,
      detail: '点击下方红色任务查看原因',
      icon: XCircle,
      spin: false,
    }
  }
  if (counts.skipped > 0) {
    return {
      tone: 'warn' as const,
      label: '部分任务被跳过',
      detail: '通常因前序任务仍在跑，后续时点会自动接手',
      icon: CircleSlash,
      spin: false,
    }
  }
  if (counts.succeeded > 0) {
    return {
      tone: 'ok' as const,
      label: '今日已就绪',
      detail: `${counts.succeeded} 项自动化任务全部完成`,
      icon: CheckCircle2,
      spin: false,
    }
  }
  return {
    tone: 'idle' as const,
    label: '今日暂无自动任务',
    detail: '尚未到盘后时点，或尚未触发任何同步',
    icon: CalendarClock,
    spin: false,
  }
}

const TONE_CLS = {
  ok: 'text-bear',
  bad: 'text-danger',
  busy: 'text-accent',
  warn: 'text-warning',
  idle: 'text-muted',
} as const

export function TodayOpsTimeline({ jobs, schedule, onSelect }: {
  jobs: PipelineJobSummary[]
  /** 今日自动化时刻表（可选）：提供时时间轴以「应有任务」为主轴，补齐还没到点的任务。 */
  schedule?: ScheduleTask[]
  onSelect: (id: string) => void
}) {
  // 今日（按本地时区判断，与 isToday 对 last_pipeline_run 的用法一致）
  const today = useMemo(
    () => jobs
      .filter(j => j.started_at && isToday(j.started_at))
      .sort((a, b) => (a.started_at! < b.started_at! ? -1 : 1)),
    [jobs],
  )
  const earlier = useMemo(
    () => jobs.filter(j => !j.started_at || !isToday(j.started_at)),
    [jobs],
  )

  // 今日 job 记录按「触发来源」取最新一条（用于把执行状态叠加到时刻表上）。
  // source 是「时刻表任务 ↔ 执行记录」的精确关联键：调度任务的 source 就是
  // APScheduler job_id，与 schedule 的 job_id 一一对应；手动/旧记录无 source，
  // 退回 `manual:<kind>` 不参与调度任务的匹配。
  const jobBySource = useMemo(() => {
    const m = new Map<string, PipelineJobSummary>()
    for (const j of today) {
      const key = j.source ?? `manual:${j.kind}`
      if (!m.has(key)) m.set(key, j)
    }
    return m
  }, [today])

  const counts = useMemo<Record<EffStatus, number>>(() => {
    const c: Record<EffStatus, number> = { succeeded: 0, failed: 0, running: 0, pending: 0, skipped: 0 }
    for (const j of today) c[effStatus(j)]++
    return c
  }, [today])

  const v = verdict(counts)
  const VIcon = v.icon

  // 时间轴的行：schedule 提供时以「应有任务」为主轴（含还没到点的），否则回退到
  // 纯 job 记录（降级/测试路径，行为与旧版一致）。
  const scheduledRows = useMemo(
    () => schedule?.map(t => ({ task: t, job: jobBySource.get(t.job_id) ?? null })) ?? null,
    [schedule, jobBySource],
  )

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
          {(['succeeded', 'running', 'failed', 'skipped'] as const)
            .filter(k => counts[k] > 0)
            .map(k => {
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

      {/* 今日任务时间轴：schedule 提供时以「应有任务」为主轴（含还没到点的），否则回退纯 job 记录 */}
      {scheduledRows ? (
        <div className="divide-y divide-border/60">
          {scheduledRows.map(({ task, job }) => {
            if (job) {
              const s = effStatus(job)
              const m = META[s]
              const Icon = m.icon
              const summary = summarize(job)
              return (
                <button
                  key={task.job_id}
                  onClick={() => onSelect(job.id)}
                  className="w-full px-5 py-3 hover:bg-elevated/50 transition-colors duration-150 ease-smooth text-left flex items-center gap-3"
                >
                  <span className="font-mono text-[11px] text-muted w-10 shrink-0 tabular-nums">{task.at}</span>
                  <Icon className={`h-4 w-4 shrink-0 ${m.cls} ${m.spin ? 'animate-spin' : ''}`} />
                  <span className="text-[13px] text-foreground shrink-0">{task.label}</span>
                  <span className="min-w-0 flex-1 flex items-center gap-2">
                    {summary && (
                      <span className="text-[11px] text-secondary font-mono truncate">{summary}</span>
                    )}
                    {s === 'failed' && job.error && (
                      <span className="text-[11px] text-danger truncate">{job.error}</span>
                    )}
                    {s === 'skipped' && job.error && (
                      <span className="text-[11px] text-muted truncate">{job.error}</span>
                    )}
                  </span>
                  <span className="shrink-0 flex items-center gap-2">
                    <span className="text-[11px] text-muted font-mono tabular-nums">
                      {job.duration_s != null ? formatDuration(job.duration_s) : ''}
                    </span>
                    <span className={`text-[10px] font-medium ${m.cls}`}>{m.label}</span>
                  </span>
                </button>
              )
            }
            // 还没到点（或到点但无记录）的任务：灰「待运行」
            return (
              <div
                key={task.job_id}
                className="w-full px-5 py-3 text-left flex items-center gap-3 opacity-60"
              >
                <span className="font-mono text-[11px] text-muted w-10 shrink-0 tabular-nums">{task.at}</span>
                <CalendarClock className="h-4 w-4 shrink-0 text-muted" />
                <span className="text-[13px] text-muted shrink-0">{task.label}</span>
                <span className="flex-1" />
                <span className="text-[10px] font-medium text-muted">待运行</span>
              </div>
            )
          })}
        </div>
      ) : today.length > 0 ? (
        <div className="divide-y divide-border/60">
          {today.map(j => {
            const s = effStatus(j)
            const m = META[s]
            const Icon = m.icon
            const summary = summarize(j)
            const time = j.started_at
              ? new Date(j.started_at).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
              : '—'
            return (
              <button
                key={j.id}
                onClick={() => onSelect(j.id)}
                className="w-full px-5 py-3 hover:bg-elevated/50 transition-colors duration-150 ease-smooth text-left flex items-center gap-3"
              >
                <span className="font-mono text-[11px] text-muted w-10 shrink-0 tabular-nums">{time}</span>
                <Icon className={`h-4 w-4 shrink-0 ${m.cls} ${m.spin ? 'animate-spin' : ''}`} />
                <span className="text-[13px] text-foreground shrink-0">
                  {KIND_LABEL[j.kind] ?? j.kind}
                </span>
                <span className="min-w-0 flex-1 flex items-center gap-2">
                  {summary && (
                    <span className="text-[11px] text-secondary font-mono truncate">{summary}</span>
                  )}
                  {s === 'failed' && j.error && (
                    <span className="text-[11px] text-danger truncate">{j.error}</span>
                  )}
                  {s === 'skipped' && j.error && (
                    <span className="text-[11px] text-muted truncate">{j.error}</span>
                  )}
                </span>
                <span className="shrink-0 flex items-center gap-2">
                  <span className="text-[11px] text-muted font-mono tabular-nums">
                    {j.duration_s != null ? formatDuration(j.duration_s) : ''}
                  </span>
                  <span className={`text-[10px] font-medium ${m.cls}`}>{m.label}</span>
                </span>
              </button>
            )
          })}
        </div>
      ) : (
        <div className="px-5 py-8 text-center text-sm text-muted">
          今日暂无自动化任务记录 —— 点右上角「立即同步」开始。
        </div>
      )}

      {/* 更早的记录：折叠，保留回溯能力 */}
      {earlier.length > 0 && (
        <details className="border-t border-border">
          <summary className="cursor-pointer px-5 py-2.5 text-[11px] text-secondary hover:text-foreground transition-colors select-none">
            更早的记录（{earlier.length} 条）
          </summary>
          <div className="divide-y divide-border/60 border-t border-border/60">
            {earlier.map(j => {
              const s = effStatus(j)
              const m = META[s]
              const Icon = m.icon
              return (
                <button
                  key={j.id}
                  onClick={() => onSelect(j.id)}
                  className="w-full px-5 py-2.5 hover:bg-elevated/50 transition-colors text-left flex items-center gap-3"
                >
                  <Icon className={`h-3.5 w-3.5 shrink-0 ${m.cls} ${m.spin ? 'animate-spin' : ''}`} />
                  <span className="text-[11px] text-foreground">{KIND_LABEL[j.kind] ?? j.kind}</span>
                  <span className="text-[11px] text-muted font-mono">
                    {j.started_at
                      ? new Date(j.started_at).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
                      : '—'}
                  </span>
                  <span className="flex-1" />
                  <span className={`text-[10px] font-medium ${m.cls}`}>{m.label}</span>
                </button>
              )
            })}
          </div>
        </details>
      )}
    </div>
  )
}
