// @vitest-environment jsdom
/**
 * 问盘页结构测试。
 *
 * 只钉住三件改版时容易回退的事：
 *   1) 首屏是「问什么」（不是先给一张数据表）—— 这页的提问顺序就是它的设计；
 *   2) 没问过时给的是可点的常用问法 + 回看入口，而不是一块空白；
 *   3) 历史按交易日分组，点一条能回到那天的回答，并且正文里不丢原问题。
 * 数据一律构造，不读 data/ 下的真实留档。
 */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api, type AiQaContext, type AiQaRecord } from '@/lib/api'
import { AiQa, canAppendUpdate } from './AiQa'

function record(over: Partial<AiQaRecord> = {}): AiQaRecord {
  return {
    id: 'aiq_1',
    as_of: '2026-12-08',
    question: '今天股市的走向有什么猫腻',
    content: '涨的是昨天跌的，不是新钱。',
    summary: '上证+0.88% | 涨停86/最高3板',
    model: 'deepseek-v4-pro',
    created_at: '2026-12-08T12:50:00',
    context: {
      reaction: { prev_day: '2026-12-07', spearman: -0.522, total: 5577, groups: [] },
      has_reaction: true,
    },
    ...over,
  }
}

let host: HTMLDivElement
let root: Root

function render(records: AiQaRecord[], dates: string[] = ['2026-12-08', '2026-12-07']) {
  vi.spyOn(api, 'aiQaDates').mockResolvedValue({ dates })
  vi.spyOn(api, 'aiQaRecords').mockResolvedValue({ records })
  vi.spyOn(api, 'aiQaOutcome').mockResolvedValue({
    available: false, reason: '这一天还没有后续数据',
  })
  const saveSpy = vi.spyOn(api, 'aiQaSaveRecord').mockResolvedValue({ ok: true, record: record() })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
  act(() => {
    root.render(
      <QueryClientProvider client={qc}>
        <AiQa />
      </QueryClientProvider>,
    )
  })
  return { saveSpy }
}

async function settle() {
  await act(async () => { await new Promise(r => setTimeout(r, 0)) })
  await act(async () => { await new Promise(r => setTimeout(r, 0)) })
}

beforeEach(() => { vi.restoreAllMocks() })
afterEach(() => {
  act(() => root?.unmount())
  host?.remove()
})

it('首屏是提问区，且给出常用问法与回看入口', async () => {
  render([record()])
  await settle()
  expect(host.textContent).toContain('问什么')
  expect(host.textContent).toContain('还没问过')
  // 常用问法必须可点（冷启动不该是空输入）
  expect(host.textContent).toContain('今天股市的走向有什么猫腻')
  // 已有留档时提供回看入口
  expect(host.textContent).toContain('回看已留档的 1 条')
})

it('没有任何留档时不显示回看入口', async () => {
  render([])
  await settle()
  expect(host.textContent).toContain('还没问过')
  expect(host.textContent).not.toContain('回看已留档')
})

it('历史按交易日分组，点一条回到那天的回答', async () => {
  const { saveSpy } = render([
    record({ id: 'aiq_1', as_of: '2026-12-08' }),
    record({ id: 'aiq_2', as_of: '2026-12-07', question: '高位股怎么样了', content: '5 板全断。' }),
  ])
  await settle()

  const historyTab = [...host.querySelectorAll('button')]
    .find(b => b.textContent?.includes('历史'))
  expect(historyTab).toBeTruthy()
  act(() => { historyTab!.click() })
  await settle()

  expect(host.textContent).toContain('2026-12-08')
  expect(host.textContent).toContain('2026-12-07')
  expect(host.textContent).toContain('高位股怎么样了')
  expect(host.textContent).toContain('2 个交易日')

  const item = [...host.querySelectorAll('button')]
    .find(b => b.textContent?.includes('高位股怎么样了'))
  expect(item).toBeTruthy()
  act(() => { item!.click() })
  await settle()

  // 回到那天的回答：原问题与正文都在，且带「回看」标记
  expect(host.textContent).toContain('5 板全断。')
  expect(host.textContent).toContain('回看')

  // 回看不是重问：打开已留档的记录，绝不能把同一条再存一遍
  //（2026-12-08 修复：openRecord 没置 savedRef，历史里会多出重复副本）
  expect(saveSpy).not.toHaveBeenCalled()
})

it('同一问题问过多次时，历史里标出次数', async () => {
  render([
    record({ id: 'aiq_1', as_of: '2026-12-08' }),
    record({ id: 'aiq_2', as_of: '2026-12-08' }),
  ])
  await settle()
  const historyTab = [...host.querySelectorAll('button')]
    .find(b => b.textContent?.includes('历史'))
  act(() => { historyTab!.click() })
  await settle()
  expect(host.textContent).toContain('问过 2 次')
})


// ================================================================
// 接续更新（收盘复盘）
// ================================================================

describe('canAppendUpdate: 什么时候允许接续', () => {
  const base = {
    recordAsOf: '2026-12-08',
    latestMarket: '2026-12-08',
    recSession: 'morning',
    nowSession: 'close',
    updates: [] as Array<{ session?: string }>,
  }

  it('早盘写的记录，收盘后可以接续', () => {
    expect(canAppendUpdate(base)).toBe(true)
  })

  it('同一时段内不给接续（没有新信息，只会把数字重说一遍）', () => {
    expect(canAppendUpdate({ ...base, recSession: 'close', nowSession: 'close' })).toBe(false)
    expect(canAppendUpdate({ ...base, recSession: 'morning', nowSession: 'morning' })).toBe(false)
  })

  it('不是最新交易日的记录不给改（昨天那条不能被今天的数据改写）', () => {
    expect(canAppendUpdate({ ...base, recordAsOf: '2026-12-07' })).toBe(false)
  })

  it('该时段已经接过续，不再重复追加', () => {
    expect(canAppendUpdate({ ...base, updates: [{ session: 'close' }] })).toBe(false)
    // 但换一个更晚的时段仍然可以（盘中接续过，收盘还能再接一次）
    expect(canAppendUpdate({
      ...base, recSession: 'morning', nowSession: 'close', updates: [{ session: 'afternoon' }],
    })).toBe(true)
  })

  it('缺日期时保守拒绝', () => {
    expect(canAppendUpdate({ ...base, latestMarket: undefined })).toBe(false)
    expect(canAppendUpdate({ ...base, recordAsOf: undefined })).toBe(false)
  })
})

// ================================================================
// 旁证二：历史同类形态（条件优先 C + 今日命中状态）
// ================================================================

function analogCtx(todayStatus?: string) {
  const base: Record<string, unknown> = {
    n_history: 5330,
    // 故意让 A 排在 C 前面：旧留档/后端 summary 就是这个键序
    'A 前日弱势 + 当日普涨': {
      n: 169,
      m1: { n: 169, mean: 0.0053, median: 0.0044, win: 0.61 },
      cum3: { n: 169, mean: 0.0005, median: 0.0066, win: 0.60 },
      cum5: { n: 168, mean: -0.001, median: 0.0026, win: 0.54 },
    },
    'B 涨停≥70 且最高连板≤3': {
      n: 52,
      m1: { n: 52, mean: -0.0026, median: 0.0014, win: 0.52 },
    },
    'C A 与 B 同时成立': {
      n: 10,
      m1: { n: 10, mean: -0.003, median: 0.0083, win: 0.5 },
      cum3: { n: 10, mean: 0.001, median: 0.002, win: 0.6 },
      cum5: { n: 10, mean: 0.002, median: 0.003, win: 0.7 },
    },
    today_as_of: '2026-12-08',
  }
  if (todayStatus) {
    base.today_status = todayStatus
    base.today_a = 1
    base.today_b = 1
    base.today_c = 1
  }
  return base as unknown as NonNullable<AiQaContext['analog']>
}

async function openHistory(records: AiQaRecord[]) {
  render(records)
  await settle()
  const historyTab = [...host.querySelectorAll('button')]
    .find(b => b.textContent?.includes('历史'))
  act(() => { historyTab!.click() })
  await settle()
  const item = [...host.querySelectorAll('button')]
    .find(b => b.textContent?.includes('今天股市的走向有什么猫腻'))
  act(() => { item!.click() })
  await settle()
}

describe('旁证二：历史同类形态', () => {
  it('A 与 C 同时存在时展示 C（不依赖对象键序）', async () => {
    await openHistory([record({
      context: {
        reaction: { prev_day: '2026-12-07', spearman: -0.522, total: 5577, groups: [] },
        analog: analogCtx('hit_c'),
        has_reaction: true,
        has_analog: true,
      },
    })])
    const text = host.textContent ?? ''
    expect(text).toContain('C A 与 B 同时成立')
    expect(text).not.toContain('A 前日弱势 + 当日普涨')
    expect(text).toContain('n=10')
    expect(text).toContain('今日命中 C')
  })

  it('今日未命中时显示明确说明，历史分布仍作参照', async () => {
    await openHistory([record({
      context: {
        reaction: { prev_day: '2026-12-07', spearman: -0.522, total: 5577, groups: [] },
        analog: analogCtx('none'),
        has_reaction: true,
        has_analog: true,
      },
    })])
    const text = host.textContent ?? ''
    expect(text).toContain('今日不满足任何条件（历史分布仅作参照）')
    // 仍展示条件 C 的历史分布
    expect(text).toContain('C A 与 B 同时成立')
  })

  it('旧留档没有 today_status 时照常展示 C 统计，不虚构今日结论', async () => {
    await openHistory([record({
      context: {
        reaction: { prev_day: '2026-12-07', spearman: -0.522, total: 5577, groups: [] },
        analog: analogCtx(),
        has_reaction: true,
        has_analog: true,
      },
    })])
    const text = host.textContent ?? ''
    expect(text).toContain('C A 与 B 同时成立')
    expect(text).toContain('n=10')
    expect(text).not.toContain('今日命中')
    expect(text).not.toContain('今日不满足')
  })

  it('无当日记录时显示无法判定，不假装命中', async () => {
    await openHistory([record({
      context: {
        reaction: { prev_day: '2026-12-07', spearman: -0.522, total: 5577, groups: [] },
        analog: analogCtx('no_record'),
        has_reaction: true,
        has_analog: true,
      },
    })])
    const text = host.textContent ?? ''
    expect(text).toContain('无 regime 当日记录')
    expect(text).toContain('无法判定命中')
    expect(text).not.toContain('今日命中')
  })
})

describe('接续内容不覆盖早盘原文', () => {
  it('早盘正文与收盘接续同时出现，各自带时段标记', async () => {
    render([
      record({
        content: '早盘判断：这是跌深反抽，高度崩塌。',
        updates: [{
          at: '2026-12-08T17:45:00',
          session: 'close',
          content: '收盘接续：最高板从 3 到 4，高度那条被部分证伪。',
          snapshot: { limit: { limit_up: 110, max_boards: 4 } },
        }],
      }),
    ])
    await settle()

    const historyTab = [...host.querySelectorAll('button')]
      .find(b => b.textContent?.includes('历史'))
    act(() => { historyTab!.click() })
    await settle()

    const item = [...host.querySelectorAll('button')]
      .find(b => b.textContent?.includes('今天股市的走向有什么猫腻'))
    act(() => { item!.click() })
    await settle()

    const text = host.textContent ?? ''
    // 两段都在 —— 这就是「不能简单覆盖」的断言
    expect(text).toContain('这是跌深反抽，高度崩塌')
    expect(text).toContain('最高板从 3 到 4，高度那条被部分证伪')
    // 各自可辨认：早盘段标「原始判断」，接续段标「接续」
    expect(text).toContain('原始判断')
    expect(text).toContain('接续')
    expect(text).toContain('接续 1 次')
  })
})

describe('秩相关用非价格语义色（不用 bull/bear 红绿）', () => {
  it('负相关（跌深反抽）用 warning，不涂成 bull 红', async () => {
    await openHistory([record({
      context: {
        reaction: { prev_day: '2026-12-07', spearman: -0.522, total: 5577, groups: [] },
        has_reaction: true,
      },
    })])
    const span = [...host.querySelectorAll('span')].find(s => s.textContent === '-0.522')
    expect(span).toBeTruthy()
    expect(span!.classList.contains('text-warning')).toBe(true)
    expect(span!.classList.contains('text-bull')).toBe(false)
    expect(span!.classList.contains('text-bear')).toBe(false)
  })

  it('正相关（强者恒强）用 accent，不涂成 bear 绿', async () => {
    await openHistory([record({
      context: {
        reaction: { prev_day: '2026-12-07', spearman: 0.522, total: 5577, groups: [] },
        has_reaction: true,
      },
    })])
    const span = [...host.querySelectorAll('span')].find(s => s.textContent === '0.522')
    expect(span).toBeTruthy()
    expect(span!.classList.contains('text-accent')).toBe(true)
    expect(span!.classList.contains('text-bear')).toBe(false)
    expect(span!.classList.contains('text-bull')).toBe(false)
  })
})
