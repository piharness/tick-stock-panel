// @vitest-environment jsdom
// 今日自动化总览：只渲染后端读模型（/api/pipeline/today）的行。
//
// 这组测试守的是「页面不再自己推断」：状态、原因、可点击性全部来自 row 字段。
// 以前页面拿时刻表 + 任务记录 join，判据驱动的产出物被整段吞掉、任务记录一超限
// 已成功的管道就显示「待运行」——那些都不该再回到组件里。
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { TodayOpsTimeline } from './TodayOpsTimeline'
import type { TodayRow, TodaySwitches } from '@/lib/api'

function row(partial: Partial<TodayRow>): TodayRow {
  return {
    id: 'row-' + Math.random().toString(16).slice(2, 8),
    label: '盘后管道',
    origin: 'clock',
    at: '15:35',
    state: 'done',
    reason: null,
    job_id: 'job-1',
    started_at: '2026-12-04T07:35:00Z',
    finished_at: '2026-12-04T08:09:00Z',
    duration_s: 2040,
    summary: '日K 1 日 · 指标 16493 行',
    error: null,
    produced_at: null,
    retry_in_s: null,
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

async function render(
  rows: TodayRow[],
  tickAt: string | null = new Date().toISOString(),
  switches?: TodaySwitches,
) {
  await act(async () => {
    root.render(
      <TodayOpsTimeline rows={rows} tickAt={tickAt} switches={switches} onSelect={() => {}} />,
    )
  })
  return host.textContent ?? ''
}

it('生效开关：把后端 effective config 拼成可读摘要', async () => {
  const text = await render([row({})], new Date().toISOString(), {
    realtime_quotes_enabled: false,
    minute_refresh_enabled: false,
    minute_sync_enabled: true,
    limit_ladder_monitor_enabled: true,
    financial_auto_sync: false,
    analysis_memory_limit_gib: 8,
    review_schedule: { enabled: false },
    mining_schedule: { mining_schedule_enabled: false },
    alpha_search_schedule: { enabled: true },
    guardian_schedule: { enabled: false },
  })
  expect(text).toContain('生效开关')
  expect(text).toContain('实时行情 关')
  expect(text).toContain('盘中分钟 关')
  expect(text).toContain('Alpha 开')
  expect(text).toContain('财务自动同步 关')
  expect(text).toContain('分析内存上限 8 GiB')
})

it('承接上一交易日的成品 → hero 说破，不让人以为今天的活干完了', async () => {
  const text = await render([
    row({
      id: 'pool', label: '涨停池', origin: 'criterion', at: null,
      produced_at: '2026-12-03T16:05:00+08:00', carried_from: '2026-12-03',
      reason: '承接 2026-12-03 的产出（今日尚未产生新的）',
    }),
  ])
  expect(text).toContain('今日已就绪')
  expect(text).toContain('承接上一交易日')
  expect(text).toContain('承接 2026-12-03 的产出')
})

it('全部完成 → hero「今日已就绪」，成功项不标红', async () => {
  const text = await render([
    row({}),
    row({ id: 'slate', label: '每日名单', origin: 'criterion', at: null, summary: null }),
  ])
  expect(text).toContain('今日已就绪')
  expect(text).toContain('盘后管道')
  expect(text).toContain('每日名单')
  expect(host.querySelector('.text-danger')).toBeNull()
})

it('失败行 → hero 报「N 项失败」并标红', async () => {
  const text = await render([
    row({ id: 'm', label: '分钟数据完整性', origin: 'criterion', at: null, state: 'failed', error: '上游超时' }),  ])
  expect(text).toContain('1 项失败')
  expect(text).toContain('上游超时')
  expect(host.querySelector('.text-danger')).not.toBeNull()
})

it('退避中 → 显示原因与「N 分钟后重试」，不误报成失败', async () => {
  const text = await render([
    row({ id: 'l', label: '涨停池', origin: 'criterion', at: null, state: 'retrying',
      reason: '质量未达标', retry_in_s: 300 }),
  ])
  expect(text).toContain('退避重试')
  expect(text).toContain('质量未达标')
  expect(text).toContain('5 分钟后重试')
  expect(host.querySelector('.text-danger')).toBeNull()
})

it('交易日已过点却没有记录 → 「无记录」，不是「待运行」', async () => {
  const text = await render([
    row({ id: 'depth_finalize', label: '盘口定稿', at: '15:02', state: 'missing',
      reason: '已过点，无执行记录', job_id: null }),
  ])
  expect(text).toContain('无记录')
  expect(text).not.toContain('待运行')
})

it('不写记录的任务 → 「不记录」，并说明原因', async () => {
  const text = await render([
    row({ id: 'dragon', label: '龙虎榜', at: '19:10', state: 'unrecorded',
      reason: '该任务不写执行记录', job_id: null }),
  ])
  expect(text).toContain('不记录')
  expect(text).toContain('该任务不写执行记录')
})

it('休市 → hero「今日休市」', async () => {
  const text = await render([
    row({ id: 'p', state: 'closed', reason: '休市', job_id: null }),
  ])
  expect(text).toContain('今日休市')
})

it('三组（定时 / 判据驱动 / 手动）各自成段，并给出巡检时刻', async () => {
  const text = await render([
    row({}),
    row({ id: 'slate', label: '每日名单', origin: 'criterion', at: null, summary: null }),
    row({ id: 'manual-1', label: '盘后管道', origin: 'manual', at: null }),
  ])
  expect(text).toContain('判据驱动')
  expect(text).toContain('手动与其他')
  expect(text).toContain('巡检于')
})

it('只有带 job_id 的行可点，点击回传任务 id', async () => {
  const onSelect = vi.fn()
  await act(async () => {
    root.render(
      <TodayOpsTimeline
        rows={[
          row({ id: 'a', job_id: 'job-9' }),
          row({ id: 'b', label: '盘口定稿', job_id: null, state: 'missing' }),
        ]}
        onSelect={onSelect}
      />,
    )
  })
  // chips 也是 button，所以按行按钮自己的标记定位，而不是数全部 button
  const rows = [...host.querySelectorAll<HTMLElement>('[data-job-id]')]
  expect(rows).toHaveLength(1)
  await act(async () => rows[0].click())
  expect(onSelect).toHaveBeenCalledWith('job-9')
})

// ── 状态筛选 chip ─────────────────────────────────────────────────────

function chipOf(label: string): HTMLElement {
  const chip = [...host.querySelectorAll<HTMLElement>('button[aria-pressed]')]
    .find(b => (b.textContent ?? '').includes(label))
  if (!chip) throw new Error(`找不到 chip: ${label}`)
  return chip
}

const FILTER_ROWS = () => [
  row({ id: 'ok', label: '盘后管道' }),
  row({ id: 'bad', label: '每日名单', origin: 'criterion', at: null, state: 'failed', error: '上游超时' }),
]

it('点状态 chip → 只看该状态的行，并说明筛掉了多少；再点恢复全部', async () => {
  await act(async () => {
    root.render(<TodayOpsTimeline rows={FILTER_ROWS()} onSelect={() => {}} />)
  })
  await act(async () => chipOf('失败').click())

  let text = host.textContent ?? ''
  expect(text).toContain('每日名单')
  expect(text).not.toContain('盘后管道')
  expect(text).toContain('1 / 2 项')
  expect(chipOf('失败').getAttribute('aria-pressed')).toBe('true')

  await act(async () => chipOf('失败').click())
  text = host.textContent ?? ''
  expect(text).toContain('盘后管道')
  expect(text).not.toContain('只显示')
  expect(chipOf('失败').getAttribute('aria-pressed')).toBe('false')
})

it('筛选条上的「显示全部」清除筛选', async () => {
  await act(async () => {
    root.render(<TodayOpsTimeline rows={FILTER_ROWS()} onSelect={() => {}} />)
  })
  await act(async () => chipOf('失败').click())
  const clear = [...host.querySelectorAll<HTMLElement>('button')]
    .find(b => (b.textContent ?? '').trim() === '显示全部')
  expect(clear).toBeTruthy()
  await act(async () => clear!.click())

  expect(host.textContent).toContain('盘后管道')
  expect(host.textContent).not.toContain('只显示')
})

it('筛选后 hero 仍报全量失败数（筛选只作用于列表，不改变判定）', async () => {
  await act(async () => {
    root.render(<TodayOpsTimeline rows={FILTER_ROWS()} onSelect={() => {}} />)
  })
  await act(async () => chipOf('失败').click())

  // 判定说的是「今天要不要我管」，不随列表筛选漂移
  expect(host.textContent).toContain('1 项失败')
})


it('今日无记录 → 空态提示', async () => {
  const text = await render([])
  expect(text).toContain('今日暂无自动化任务记录')
})

it('只有跳过 → hero「部分任务被跳过」，不标红', async () => {
  const text = await render([
    row({ id: 's', label: '每日名单', origin: 'criterion', at: null, state: 'skipped',
      error: '决策域已有任务在运行' }),
  ])
  expect(text).toContain('部分任务被跳过')
  expect(host.querySelector('.text-danger')).toBeNull()
})

it('只有等待 → hero 说明「等待上游就绪」，而不是「暂无任务」', async () => {
  const text = await render([
    row({ id: 'w', label: '每日名单', origin: 'criterion', at: null, state: 'waiting',
      reason: '今日 enriched 未落盘' }),
  ])
  expect(text).toContain('等待上游就绪')
  expect(text).toContain('今日 enriched 未落盘')
})

it('后端新增未知状态 → 按「待条件」兜底，不整页崩', async () => {
  const text = await render([
    row({ id: 'x', state: 'brand_new' as unknown as TodayRow['state'], reason: '新状态' }),
  ])
  expect(text).toContain('待条件')
  expect(text).toContain('新状态')
})

it('调度器未运行 → 判据驱动段说「巡检未启动」，而不是「等待首轮」', async () => {
  await act(async () => {
    root.render(
      <TodayOpsTimeline rows={[]} tickAt={null} reconcilerReady={false} onSelect={() => {}} />,
    )
  })
  expect(host.textContent).toContain('判据巡检未启动')
  expect(host.textContent).toContain('状态无法判断')
})

it('巡检超过 5 分钟没更新 → 标黄提示，而不是显示一个旧时刻', async () => {
  const stale = new Date(Date.now() - 12 * 60_000).toISOString()
  const text = await render([
    row({ id: 's', label: '每日名单', origin: 'criterion', at: null, state: 'waiting' }),
  ], stale)
  expect(text).toContain('巡检已 12 分钟未更新')
  expect(host.querySelector('.text-warning')).not.toBeNull()
})

// ── 时间列口径（2026-12-11）: 不许把上一交易日的时刻冒充今天 ──────────

it('「今天只写时刻」按北京日期判断: UTC 16:30 已是北京次日 00:30', async () => {
  vi.useFakeTimers({ toFake: ['Date'] })
  try {
    vi.setSystemTime(new Date('2026-12-15T16:30:00Z')) // 北京 2026-12-16 00:30
    const text = await render([
      // 北京 12-16 00:20 = 今天 → 只写时刻
      row({ id: 'today', at: null, state: 'done', produced_at: '2026-12-15T16:20:00Z' }),
      // 北京 12-15 23:50 = 昨天 → 写月日
      row({ id: 'yesterday', at: null, state: 'done', produced_at: '2026-12-15T15:50:00Z' }),
    ])
    expect(text).toContain('00:20')
    expect(text).toContain('12-15')
    expect(text).not.toContain('23:50')
  } finally {
    vi.useRealTimers()
  }
})

it('带 +08:00 偏移的 ISO 按北京时间显示时刻', async () => {
  const text = await render([
    row({ id: 'cn', at: null, state: 'done', produced_at: '2026-12-10T20:24:00+08:00' }),
  ])
  // 历史日期降级为月日；时间列不得被时区偏移改成别的日期
  expect(text).toContain('12-10')
  expect(text).not.toContain('20:24')
})

it('承接行的时间列是月日，不是上一交易日的 15:52', async () => {
  // 现场：判据行盘前成立的是上一交易日的成品，只显示 15:52 会让人以为今天跑过。
  const text = await render([
    row({
      id: 'pool', label: '涨停池', origin: 'criterion', at: null,
      produced_at: '2026-12-10T15:52:00+08:00', carried_from: '2026-12-10',
      reason: '承接 2026-12-10 的产出（今日尚未产生新的）',
    }),
  ])
  expect(text).toContain('12-10')
  expect(text).not.toContain('15:52')
})

it('待条件的判据行不显示上一次产出的时刻', async () => {
  // produced_at 是「上次看到成品」，属于历史日期。塞进时间列等于说今天 20:24 跑过。
  const text = await render([
    row({
      id: 'slate', label: '每日名单', origin: 'criterion', at: null, state: 'waiting',
      produced_at: '2026-12-10T20:24:00+08:00', reason: '未到收盘定稿',
    }),
  ])
  expect(text).not.toContain('20:24')
  expect(text).toContain('未到收盘定稿')
})

// ── 进行中：只表明「在动」，不编造完成度 ──────────────────────────────

it('进行中 → 有不确定进度条与已用时，不出现百分比', async () => {
  const text = await render([
    row({
      id: 'minute', label: '分钟数据完整性', origin: 'criterion', at: null, state: 'running',
      started_at: new Date(Date.now() - 65_000).toISOString(), duration_s: null,
      summary: null, reason: null,
    }),
  ])
  expect(text).toContain('进行中')
  expect(text).toContain('已用')
  expect(host.querySelector('.tf-running-bar')).not.toBeNull()
  // 后端没有分阶段进度，页面不许编一个百分数出来
  expect(text).not.toContain('%')
})

it('首轮巡检未完成 → 合并成一条说明，不逐行重复同一句原因', async () => {
  await act(async () => {
    root.render(
      <TodayOpsTimeline
        rows={[
          row({ id: 'a', label: '涨停池', origin: 'criterion', at: null, state: 'waiting',
            reason: '等待首轮巡检' }),
          row({ id: 'b', label: '每日名单', origin: 'criterion', at: null, state: 'waiting',
            reason: '等待首轮巡检' }),
        ]}
        tickAt={null}
        onSelect={() => {}}
      />,
    )
  })
  const text = host.textContent ?? ''
  expect(text).toContain('首轮巡检尚未完成')
  // 只在分组标题旁出现一次；行内不再各重复一句
  expect(text.split('等待首轮巡检').length - 1).toBeLessThanOrEqual(1)
})
