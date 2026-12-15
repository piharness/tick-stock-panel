// @vitest-environment jsdom
/**
 * 套路裁决 —— 断言「裁决不是推荐」的口径不被改坏。
 *
 * 这个页面最容易被改坏的不是样式，是「口径」：
 *   1. verdict 从后端读数动态推导（无预测力 / 有 edge 但散户吃不到 / 数据盲区）；
 *   2. 边界必须比结论更醒目（席位榜滞后 lhb_lag、涨停池北交所样本为 0）；
 *   3. 三把锁（负和 / 反身性 / 容量）必须都在，不能只留一张卡。
 *
 * 这些断言只看 DOM，不看样式。
 */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { api, type PlaybookData } from '@/lib/api'
import { Playbook } from './Page'

const fixture: PlaybookData = {
  as_of: '2026-12-04',
  thermometer: {
    n_days: 251,
    corr: { seal_rate: -0.025, prom_1to2: -0.056, premium_today: -0.062, max_board: -0.023 },
    latest: { date: '2026-12-04', seal_rate: 32.4, max_board: 4, prom_1to2: 7.8 },
    series: [
      { date: '2026-12-03', seal_rate: 63.2, max_board: 7, prom_1to2: 16.3, premium_next: -3.04 },
      { date: '2026-12-04', seal_rate: 32.4, max_board: 4, prom_1to2: 7.8, premium_next: null },
    ],
  },
  quant_seat: {
    n: 581, ret_next_open: 1.07, win: 48.7, lhb_lag: 11, latest_seat_date: '2026-11-19',
    series: [{ date: '2026-11-19', ret: 1.07, win: 48.7, n: 10 }],
  },
}

let host: HTMLDivElement
let root: Root
let client: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.spyOn(api, 'playbook').mockResolvedValue(fixture)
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
        <MemoryRouter initialEntries={['/playbook']}>
          <Playbook />
        </MemoryRouter>
      </QueryClientProvider>,
    )
  })
  await act(async () => { await new Promise(r => setTimeout(r, 20)) })
  return host
}

it('两个套路各带一个从数据推导的判定，北交所指向独立页', async () => {
  const el = await render()
  for (const v of ['无预测力', '有 edge，但散户吃不到']) {
    expect(el.textContent).toContain(v)
  }
  // 北交所已独立成页，这里只给入口
  expect(el.textContent).toContain('北交所 30cm 首板')
  expect(el.textContent).toContain('查看三档对照')
})

it('情绪温度计四个量的 r 值都在，且标注无预测力', async () => {
  const el = await render()
  expect(el.textContent).toContain('情绪温度计')
  expect(el.textContent).toContain('封板率')
  expect(el.textContent).toContain('1进2晋级率')
  expect(el.textContent).toContain('昨日涨停溢价')
  expect(el.textContent).toContain('最高板')
  expect(el.textContent).toContain('后视镜')
  // r 是 Pearson 相关系数，不是收益率；卡片保留 r -0.025 这一行，下面用文字描述方向/强弱
  expect(el.textContent).toContain('r -0.025')
  expect(el.textContent).toContain('极弱负相关（对次日收益）')
  expect(el.textContent).not.toContain('% 对次日收益')
  expect(el.textContent).not.toContain('−2.5%')
  expect(el.textContent).not.toContain('-2.5%')
})

it('判定阈值与说明文案一致：正文显示 ±0.07，不出现旧的 ±0.06', async () => {
  const el = await render()
  expect(el.textContent).toContain('±0.07 以内')
  expect(el.textContent).not.toContain('±0.06')
})

it('量化席位卡带滞后天数与信息时间差边界', async () => {
  const el = await render()
  expect(el.textContent).toContain('量化首板平铺')
  expect(el.textContent).toContain('11')
  expect(el.textContent).toContain('龙虎榜是 T+1 盘后才披露')
})

it('三把锁（负和 / 反身性 / 容量）必须都在', async () => {
  const el = await render()
  for (const w of ['负和', '反身性', '容量']) {
    expect(el.textContent).toContain(w)
  }
})

it('收束句必须落在「不是燃料」而非推荐某个套路', async () => {
  const el = await render()
  expect(el.textContent).toContain('它不是燃料')
})
