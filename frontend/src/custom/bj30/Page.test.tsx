// @vitest-environment jsdom
/**
 * 北交所 30cm —— 断言「对照系 + 长尾」的口径不被改坏。
 *
 * 这个页面最容易被改坏的不是样式，是「口径」：
 *   1. 三档对照必须并排（10cm / 20cm / 30cm），不能只剩 30cm 单读；
 *   2. 中位数是照妖镜——均值会被地天板长尾拉高，必须显式区分均值/中位/胜率；
 *   3. 长尾必须点明「地天板拉高均值」与「近一半次日亏钱」；
 *   4. 数据盲区（涨停池北交所样本 = 0）必须显式写明。
 */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { api, type Bj30Data } from '@/lib/api'
import { Bj30 } from './Page'

const fixture: Bj30Data = {
  as_of: '2026-12-04',
  pool_bj_samples: 0,
  compare: {
    cm10: { n: 18945, mean: 1.83, median: 1.07, win: 62.4 },
    cm20: { n: 2441, mean: 2.22, median: 1.26, win: 60.1 },
    cm30: { n: 184, mean: 1.69, median: 0.67, win: 51.1 },
  },
  bj_30cm: {
    n: 184, mean: 1.69, median: 0.67, win: 51.1,
    p10: -7.53, p25: -3.88, p75: 5.88, p90: 10.15,
    tail_gt10pct: 10.3, loss_ratio: 43.5,
  },
  series: [
    { date: '2026-12-03', n: 1, ret: 1.2, win: 100 },
    { date: '2026-12-04', n: 4, ret: 1.69, win: 51.1 },
  ],
  recent_records: [
    { date: '2026-12-04', symbol: '920001.BJ', ret: 3.2 },
    { date: '2026-12-04', symbol: '920002.BJ', ret: -5.1 },
  ],
}

let host: HTMLDivElement
let root: Root
let client: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.spyOn(api, 'bj30').mockResolvedValue(fixture)
  host = document.createElement('div')
  document.body.appendChild(host)
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } })
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => root.unmount())
  client.clear()
  host.remove()
  vi.restoreAllMocks()
})

async function render() {
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/bj30']}>
          <Bj30 />
        </MemoryRouter>
      </QueryClientProvider>,
    )
  })
  await act(async () => { await new Promise(r => setTimeout(r, 20)) })
  return host
}

it('三档对照必须并排，且各有样本/均值/中位/胜率', async () => {
  const el = await render()
  expect(el.textContent).toContain('三档涨停次日开盘溢价')
  for (const v of ['10cm', '20cm', '30cm']) {
    expect(el.textContent).toContain(v)
  }
  // 中位数是照妖镜，必须显式出现
  expect(el.textContent).toContain('中位')
  expect(el.textContent).toContain('胜率')
})

it('首屏判定必须落在「不是洼地」', async () => {
  const el = await render()
  expect(el.textContent).toContain('不是洼地')
})

it('长尾必须点明地天板拉高均值与近一半亏钱', async () => {
  const el = await render()
  expect(el.textContent).toContain('地天板长尾')
  expect(el.textContent).toContain('近一半样本')
  expect(el.textContent).toContain('10.3%')
})

it('数据盲区必须显式写明涨停池北交所样本为 0', async () => {
  const el = await render()
  expect(el.textContent).toContain('涨停池 254 个交易日里北交所样本是')
  expect(el.textContent).toContain('0')
})

it('边界必须写样本稀疏与流动性滑点', async () => {
  const el = await render()
  expect(el.textContent).toContain('样本极度稀疏')
  expect(el.textContent).toContain('流动性更差')
})
