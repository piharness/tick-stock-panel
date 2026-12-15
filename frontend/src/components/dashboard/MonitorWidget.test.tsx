// @vitest-environment jsdom
/** 看板监控小组件涨跌幅：>0 bull、<0 bear、0 muted（不再用 danger）。 */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { AlertEvent } from '@/lib/api'

const alerts = vi.hoisted(() => ({ rows: [] as AlertEvent[] }))

vi.mock('@/lib/api', () => ({
  api: {
    alertsList: async () => ({ alerts: alerts.rows }),
  },
}))
vi.mock('@/lib/useCustomSignalNames', () => ({
  useCustomSignalNames: () => [],
}))

import { MonitorWidget } from './widgets'

let host: HTMLDivElement
let root: Root
let client: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  alerts.rows = [
    { ts: 1, source: 'signal', type: '', symbol: '600001.SH', name: 'A', message: 'ok', price: 10, change_pct: 0.025 },
    { ts: 2, source: 'signal', type: '', symbol: '600002.SH', name: 'B', message: 'ok', price: 10, change_pct: 0 },
    { ts: 3, source: 'signal', type: '', symbol: '600003.SH', name: 'C', message: 'ok', price: 10, change_pct: -0.012 },
  ]
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  client.clear()
})

it('监控中心涨跌幅用 bull/bear/muted，不再用 danger', async () => {
  await act(async () => {
    root.render(
      <MemoryRouter>
        <QueryClientProvider client={client}>
          <MonitorWidget onStockClick={() => {}} />
        </QueryClientProvider>
      </MemoryRouter>,
    )
  })
  for (let i = 0; i < 4; i++) {
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
  }
  const spans = [...host.querySelectorAll('span')]
  const up = spans.find(s => s.textContent === '+2.50%')
  expect(up).toBeTruthy()
  expect(up!.classList.contains('text-bull')).toBe(true)
  expect(up!.classList.contains('text-danger')).toBe(false)

  const flat = spans.find(s => s.textContent === '0.00%')
  expect(flat).toBeTruthy()
  expect(flat!.classList.contains('text-muted')).toBe(true)

  const down = spans.find(s => s.textContent === '-1.20%')
  expect(down).toBeTruthy()
  expect(down!.classList.contains('text-bear')).toBe(true)
})
