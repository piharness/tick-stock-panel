// @vitest-environment jsdom
/**
 * 生命周期页 · 三个价格时钟（2026-12-20）。
 *
 * 这一块的价值全在「不同步要说出来」：指数/对照/个股中位不在同一状态时，
 * 不能用单一指数替全市场做判断。测试钉住：
 *   1) 三个时钟的读数各自取自 payload（指数、peer、个股中位、广度）；
 *   2) 状态不同 → divergence=true；同向 → false；
 *   3) peer / 广度 / 个股状态缺失时降级，不伪造数字；
 *   4) 渲染里带数据日与「政策/融资时钟不在本页模型内」的边界说明。
 */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it } from 'vitest'
import { ThreeClocks, clockSnapshot, type ClockInput } from './clockViews'

// React 18 的 act() 在 jsdom 下需要显式环境标记；否则组件测试会刷警告。
;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

let host: HTMLDivElement
let root: Root

beforeEach(() => {
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
})

afterEach(() => {
  act(() => root.unmount())
  host.remove()
})

const shares = {
  uptrend: 0.05,
  top_forming: 0.05,
  downtrend: 0.15,
  bottom_forming: 0.70,
  range: 0.05,
}

function input(over: Partial<ClockInput> = {}): ClockInput {
  return {
    name: '上证指数',
    as_of: '2026-12-18',
    current: {
      state: 'top_forming', state_label: '顶部形成',
      drawdown: -0.145, since_top_months: 7.1, cycle_no: 12,
    },
    peer: {
      name: '中证500',
      current: {
        state: 'bottom_forming', state_label: '底部形成',
        drawdown: -0.282, since_top_months: 5.8, cycle_no: 1,
      },
    },
    breadth: {
      n: 5512, median_dd: -0.437,
      share_below_25: 0.865, share_above_10: 0.046,
      as_of: '2026-12-18',
    },
    stock_state: { n: 5512, shares, as_of: '2026-12-18' },
    ...over,
  }
}

it('index / peer / stock clocks are read from the payload', () => {
  const s = clockSnapshot(input())
  expect(s.index.state).toBe('top_forming')
  expect(s.index.drawdown).toBeCloseTo(-0.145)
  expect(s.peer?.name).toBe('中证500')
  expect(s.peer?.state).toBe('bottom_forming')
  expect(s.stocks?.dominantState).toBe('bottom_forming')
  expect(s.stocks?.dominantShare).toBeCloseTo(0.70)
  expect(s.stocks?.medianDd).toBeCloseTo(-0.437)
  expect(s.divergence).toBe(true)
})

it('aligned clocks are not flagged as divergent', () => {
  const s = clockSnapshot(input({
    peer: {
      name: '中证500',
      current: {
        state: 'top_forming', state_label: '顶部形成',
        drawdown: -0.10, since_top_months: 6, cycle_no: 1,
      },
    },
    stock_state: {
      n: 5512,
      shares: { uptrend: 0.10, top_forming: 0.60, downtrend: 0.10, bottom_forming: 0.10, range: 0.10 },
      as_of: '2026-12-18',
    },
  }))
  expect(s.divergence).toBe(false)
  expect(s.stocks?.dominantState).toBe('top_forming')
})

it('degrades without peer / breadth / stock state', () => {
  const s = clockSnapshot(input({ peer: null, breadth: null, stock_state: null }))
  expect(s.peer).toBeNull()
  expect(s.stocks).toBeNull()
  expect(s.divergence).toBe(false)
  expect(s.index.state).toBe('top_forming')
})

it('renders the clocks, the data date, and the policy-clock boundary', async () => {
  await act(async () => { root.render(<ThreeClocks d={input()} />) })
  const text = host.textContent ?? ''
  expect(text).toContain('三个价格时钟')
  expect(text).toContain('上证指数')
  expect(text).toContain('中证500')
  expect(text).toContain('底部形成')
  expect(text).toContain('-14.5%')
  expect(text).toContain('-43.7%')
  expect(text).toContain('三个时钟没有对齐')
  expect(text).toContain('2026-12-18')
  expect(text).toContain('政策底、融资底、市场底')
})

it('does not claim three clocks are aligned when peer/stock data is missing', async () => {
  await act(async () => { root.render(<ThreeClocks d={input({ peer: null, breadth: null, stock_state: null })} />) })
  const text = host.textContent ?? ''
  expect(text).toContain('当前可比的价格时钟同向')
  expect(text).toContain('个股广度缺失')
  expect(text).not.toContain('三个价格时钟同向')
})
