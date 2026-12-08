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
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api, type AiQaRecord } from '@/lib/api'
import { AiQa } from './AiQa'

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
