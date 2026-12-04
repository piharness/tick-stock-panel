// @vitest-environment jsdom
// 今日自动化作战地图：状态色与「跳过」第三态的核心正确性。
// 关键回归点：record_skipped 落的是 status=failed + stage=skipped，它必须被识别为
// 「跳过」（琥珀），而不是「失败」（红）——否则「名单被 16:40 挡下、18:10 接手」
// 这类预期行为会被误报成故障，用户会为一个不存在的问题去干预。
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it } from 'vitest'
import { TodayOpsTimeline } from './TodayOpsTimeline'
import type { PipelineJobSummary, ScheduleTask } from '@/lib/api'

// 用今天的时间戳，保证 isToday 判定为「今日」。
const now = new Date()
const todayIso = now.toISOString()

function job(partial: Partial<PipelineJobSummary>): PipelineJobSummary {
  return {
    id: 'id-' + Math.random().toString(16).slice(2, 8),
    kind: 'pipeline',
    status: 'succeeded',
    stage: 'done',
    progress: 100,
    stage_pct: 100,
    started_at: todayIso,
    finished_at: todayIso,
    duration_s: 12,
    result: null,
    error: null,
    ...partial,
  }
}

let host: HTMLDivElement
let root: Root

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
})

async function render(jobs: PipelineJobSummary[], schedule?: ScheduleTask[]) {
  await act(async () => {
    root.render(<TodayOpsTimeline jobs={jobs} schedule={schedule} onSelect={() => {}} />)
  })
  return host.textContent ?? ''
}

it('全部成功 → hero「今日已就绪」，成功项不标红', async () => {
  const text = await render([job({}), job({ kind: 'slate' })])
  expect(text).toContain('今日已就绪')
  expect(text).toContain('盘后管道')
  expect(text).toContain('名单定稿')
  // 成功态不得出现「失败」红色结论
  expect(text).not.toContain('失败')
  expect(host.querySelector('.text-danger')).toBeNull()
})

it('failed + stage=skipped → 识别为「跳过」而非「失败」', async () => {
  const text = await render([
    job({ kind: 'slate', status: 'failed', stage: 'skipped', error: '决策域已有任务在运行' }),
  ])
  expect(text).toContain('部分任务被跳过')
  expect(text).toContain('跳过')
  // 跳过不标红（这是关键断言：跳过不是故障）
  expect(host.querySelector('.text-danger')).toBeNull()
  expect(host.querySelector('.text-warning')).not.toBeNull()
})

it('有真失败 → hero 报「N 项失败」并标红', async () => {
  const text = await render([
    job({ kind: 'pipeline', status: 'failed', stage: 'sync_daily', error: '上游超时' }),
  ])
  expect(text).toContain('1 项失败')
  expect(host.querySelector('.text-danger')).not.toBeNull()
})

it('今日无记录 → hero「今日暂无自动任务」', async () => {
  // 用昨天的时间戳，落到「更早的记录」，今日列表为空
  const yesterday = new Date(now.getTime() - 86400_000).toISOString()
  const text = await render([job({ started_at: yesterday })])
  expect(text).toContain('今日暂无自动任务')
  expect(text).toContain('更早的记录')
})

it('schedule 提供时，未跑的任务显示「待运行」，已跑的任务按 source 精确叠加状态色', async () => {
  const schedule: ScheduleTask[] = [
    { job_id: 'daily_pipeline', label: '盘后管道', kind: 'pipeline', at: '15:35' },
    { job_id: 'decision_slate_finalize', label: '名单定稿', kind: 'slate', at: '16:40' },
    { job_id: 'handbook_refresh', label: '投资手册', kind: 'handbook', at: '16:20' },
  ]
  // 只有 daily_pipeline 有对应执行记录（source 精确匹配），其余两个待运行
  const text = await render(
    [job({ kind: 'pipeline', status: 'succeeded', source: 'daily_pipeline' })],
    schedule,
  )
  // schedule 主轴：三个任务都出现
  expect(text).toContain('盘后管道')
  expect(text).toContain('名单定稿')
  expect(text).toContain('投资手册')
  // pipeline 已跑成功，不显示「待运行」；slate/handbook 未跑 → 待运行
  expect(text).toContain('待运行')
  expect(text).toContain('成功')
  // 未跑的任务不含 job 记录，不应有「失败」结论
  expect(host.querySelector('.text-danger')).toBeNull()
})

it('source 区分同 kind 的不同调度任务（主跑 vs 补跑）', async () => {
  const schedule: ScheduleTask[] = [
    { job_id: 'daily_pipeline', label: '盘后管道', kind: 'pipeline', at: '15:35' },
    { job_id: 'daily_pipeline_catchup', label: '管道补跑', kind: 'pipeline', at: '20:40' },
  ]
  // 主跑成功、补跑失败 —— 两者同 kind 但 source 不同，必须分别匹配
  const text = await render([
    job({ kind: 'pipeline', status: 'succeeded', source: 'daily_pipeline' }),
    job({ kind: 'pipeline', status: 'failed', stage: 'sync_daily', error: '超时', source: 'daily_pipeline_catchup' }),
  ], schedule)
  expect(text).toContain('盘后管道')
  expect(text).toContain('管道补跑')
  expect(text).toContain('成功')
  expect(text).toContain('失败')
})

it('同一 source 重跑：叠加的是最新一条，不是最早那条', async () => {
  const schedule: ScheduleTask[] = [
    { job_id: 'daily_pipeline', label: '盘后管道', kind: 'pipeline', at: '15:35' },
  ]
  // 先失败、后成功 —— 升序遍历若保留首条，会把已恢复的任务一直标成失败
  const earlier = new Date(now.getTime() - 60_000).toISOString()
  const text = await render([
    job({ kind: 'pipeline', status: 'failed', stage: 'sync_daily', error: '上游超时', source: 'daily_pipeline', started_at: earlier }),
    job({ kind: 'pipeline', status: 'succeeded', source: 'daily_pipeline' }),
  ], schedule)
  expect(text).toContain('成功')
  expect(text).not.toContain('失败')
})

it('时刻表之外的判据驱动记录必须显示（名单 / 5min / ETF 等没有固定时刻）', async () => {
  const schedule: ScheduleTask[] = [
    { job_id: 'daily_pipeline', label: '盘后管道', kind: 'pipeline', at: '15:35' },
  ]
  const text = await render([
    job({ kind: 'pipeline', status: 'succeeded', source: 'daily_pipeline' }),
    job({ kind: 'five_min', status: 'succeeded', source: 'five_min_fill', started_at: todayIso }),
    job({ kind: 'slate', status: 'succeeded', source: 'daily_slate', started_at: todayIso }),
  ], schedule)
  expect(text).toContain('其他任务')
  expect(text).toContain('5min 补尾')
  expect(text).toContain('名单定稿')
})

it('判据驱动任务的重复记录按来源合并（决策卡一次落 5 条，不能变成 5 行）', async () => {
  const schedule: ScheduleTask[] = [
    { job_id: 'daily_pipeline', label: '盘后管道', kind: 'pipeline', at: '15:35' },
  ]
  const text = await render([
    job({ kind: 'pipeline', status: 'succeeded', source: 'daily_pipeline' }),
    ...Array.from({ length: 5 }, () => job({ kind: 'slate', status: 'succeeded', source: 'pipeline_decision_stage' })),
  ], schedule)
  expect(text.match(/决策卡生成/g)?.length).toBe(1)
})

it('不写执行记录的任务显示「不记录」，不伪装成「待运行」', async () => {
  const schedule: ScheduleTask[] = [
    { job_id: 'depth_finalize', label: '盘口定稿', kind: 'depth_finalize', at: '15:02', tracked: false },
    { job_id: 'daily_pipeline', label: '盘后管道', kind: 'pipeline', at: '15:35', tracked: true },
  ]
  const text = await render([], schedule)
  expect(text).toContain('不记录')
  expect(text).toContain('待运行')
})
