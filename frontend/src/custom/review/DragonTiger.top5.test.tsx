// @vitest-environment jsdom
// 回归: 龙虎榜同一标的可同时出现在 1日榜/3日榜, Top5 不得同股重复/跨榜期混排。
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { DragonTigerCard } from './Page'
import type { DragonTigerStockItem } from '@/lib/api'

const _items: DragonTigerStockItem[] = [
  { thscode: '600410.SH', ticker: '600410', name: '华胜天成', change: 0.1, net_value: 258_762_681.81, range_days: 1 },
  { thscode: '600410.SH', ticker: '600410', name: '华胜天成', change: 0.1, net_value: 607_129_131.53, range_days: 3 },
  { thscode: '000001.SZ', ticker: '000001', name: '平安银行', change: 0.02, net_value: 100_000_000, range_days: 1 },
  { thscode: '600839.SH', ticker: '600839', name: '四川长虹', change: 0.05, net_value: 999_000_000, range_days: 3 },
]

const _payload = {
  state: 'ok' as const,
  trade_date: '2026-12-15',
  all: { trade_date: '2026-12-15', stock_count: 3, count: 4, stock_items: _items },
  org: { trade_date: '2026-12-15', stock_count: 1, count: 1, stock_items: [_items[2]] },
  hot_money: { trade_date: '2026-12-15', count: 0, hot_money_items: [] },
}

vi.mock('@/lib/api', () => ({
  api: { dragonTiger: vi.fn(async () => _payload) },
}))

let host: HTMLDivElement
let root: Root
let client: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})

afterEach(async () => {
  await act(async () => root.unmount())
  client.clear()
  host.remove()
  vi.restoreAllMocks()
})

async function renderCard() {
  await act(async () => root.render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <DragonTigerCard date="2026-12-15" onOpenStock={vi.fn()} />
      </QueryClientProvider>
    </MemoryRouter>,
  ))
  await act(async () => { await new Promise(r => setTimeout(r, 80)) })
}

async function expand() {
  const btn = [...host.querySelectorAll('button')].find(b => b.textContent?.includes('查看三榜明细'))
  expect(btn).toBeDefined()
  await act(async () => { btn!.click() })
  await act(async () => { await new Promise(r => setTimeout(r, 60)) })
}

it('收起态 Top5 同股只出现一次，并标明 1日榜口径', async () => {
  await renderCard()
  const pills = [...host.querySelectorAll('button')].filter(b => b.textContent?.includes('华胜天成'))
  expect(pills).toHaveLength(1)
  // 只有 3日行的四川长虹不进入 1日榜 Top5，也不因 3日金额更大而排到前面
  expect(pills[0].textContent).toContain('2.59亿')
  expect(pills[0].textContent).not.toContain('6.07亿')
  expect(host.textContent).toContain('排名口径：1日榜')
  expect(pills[0].getAttribute('title')).toContain('1日榜')
  // 头部计数按代码去重，且与展示的 1日榜只数一致
  expect(host.textContent).toContain('去重 3 只上榜')
  expect(host.textContent).toContain('1日榜 2 只')
})

it('展开态保留 1日/3日两行但用榜期标记区分，说明口径不矛盾', async () => {
  await renderCard()
  await expand()
  const rows = [...host.querySelectorAll('button')].filter(b => b.textContent?.includes('华胜天成'))
  expect(rows).toHaveLength(2)
  const texts = rows.map(b => b.textContent ?? '')
  expect(texts.some(t => t.includes('1日榜'))).toBe(true)
  expect(texts.some(t => t.includes('3日榜'))).toBe(true)
  expect(host.textContent).toContain('明细 4 条：1日榜 2 只 / 3日榜 2 只')
  expect(host.textContent).toContain('榜期列标明口径')
})
