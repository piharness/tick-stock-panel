// @vitest-environment jsdom
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it } from 'vitest'
import { resolveStockTurnoverRate, StockInfoBar } from './StockInfoBar'

it('优先使用行内 turnover_rate（后端历史股本口径），不被当前 float_shares 覆盖', () => {
  expect(resolveStockTurnoverRate({ volume: 100, turnover_rate: 2.5 }, 100_000))
    .toEqual({ value: 2.5, estimated: false })
})

it('行内缺 turnover_rate 时才按当前流通股本回退估算并标记 estimated', () => {
  // 100 手 × 100 / 100000 股 × 100 = 10%
  expect(resolveStockTurnoverRate({ volume: 100 }, 100_000))
    .toEqual({ value: 10, estimated: true })
})

it('既无行内值也无流通股本时返回 null', () => {
  expect(resolveStockTurnoverRate({ volume: 100 }, undefined)).toBeNull()
  expect(resolveStockTurnoverRate({ volume: 0, turnover_rate: null }, 100_000)).toBeNull()
})

it('turnover_rate 为 0 是有效值，不能当缺失回退重算', () => {
  expect(resolveStockTurnoverRate({ volume: 100, turnover_rate: 0 }, 100_000))
    .toEqual({ value: 0, estimated: false })
})

let host: HTMLDivElement
let root: Root

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
})

function renderBar(rows: { date: string; open: number; high: number; low: number; close: number; volume: number }[]) {
  act(() => {
    root.render(createElement(StockInfoBar, {
      symbol: '600000.SH',
      rows,
      fields: [],
      onFieldsChange: () => {},
    }))
  })
  return host.innerHTML
}

const row = (date: string, close: number) => ({
  date, open: 10, high: close, low: 10, close, volume: 100,
})

it('涨跌为 0 时用中性色、不带 + 号', () => {
  const html = renderBar([row('2026-12-14', 10), row('2026-12-15', 10)])
  expect(host.textContent).not.toContain('+0.00')
  expect(html).toContain('color: rgb(161, 161, 170);')
  expect(html).not.toContain('color: rgb(199, 64, 64);')
  expect(html).not.toContain('color: rgb(45, 155, 101);')
})

it('上涨红涨带 +、下跌绿跌带 -', () => {
  const up = renderBar([row('2026-12-14', 10), row('2026-12-15', 10.5)])
  expect(up).toContain('color: rgb(199, 64, 64);')
  expect(host.textContent).toContain('+0.50')
  expect(host.textContent).toContain('+5.00%')

  const down = renderBar([row('2026-12-14', 10), row('2026-12-15', 9.5)])
  expect(down).toContain('color: rgb(45, 155, 101);')
  expect(host.textContent).toContain('-0.50')
  expect(host.textContent).toContain('-5.00%')
})

it('无昨收（只有一根 K 线）时涨跌额/幅显示 —，不用中性 0 冒充平盘', () => {
  const html = renderBar([row('2026-12-15', 10)])
  expect(html).toContain('color: rgb(161, 161, 170);')
  expect(host.textContent).toContain('—')
  expect(host.textContent).not.toContain('+0.00')
})
