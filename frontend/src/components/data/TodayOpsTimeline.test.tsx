// @vitest-environment jsdom
// 今日自动化作战地图：状态色与「跳过」第三态的核心正确性。
// 关键回归点：record_skipped 落的是 status=failed + stage=skipped，它必须被识别为
// 「跳过」（琥珀），而不是「失败」（红）——否则「名单被 16:40 挡下、18:10 接手」
// 这类预期行为会被误报成故障，用户会为一个不存在的问题去干预。
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it } from 'vitest'
import { TodayOpsTimeline } from './TodayOpsTimeline'
import type { PipelineJobSummary } from '@/lib/api'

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

async function render(jobs: PipelineJobSummary[]) {
  await act(async () => {
    root.render(<TodayOpsTimeline jobs={jobs} onSelect={() => {}} />)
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
