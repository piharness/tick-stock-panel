// @vitest-environment jsdom
// 成分股弹窗 (#9): 历史日期 target.date 必须传给 market-snapshot, queryKey 带日期;
// 无日期时保持原行为 (不带参数 / 原 key 取最新)。
import { act, type ReactNode } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { DimensionMembersDialogContent } from './DimensionMembersDialogContent'

const mocks = vi.hoisted(() => ({
  dimensionMembers: vi.fn(),
  dimensionIntraday: vi.fn(),
  marketSnapshot: vi.fn(),
}))
vi.mock('@/lib/api', () => ({
  api: {
    dimensionMembers: mocks.dimensionMembers,
    dimensionIntraday: mocks.dimensionIntraday,
    marketSnapshot: mocks.marketSnapshot,
  },
}))
vi.mock('lightweight-charts', () => ({
  createChart: vi.fn(),
  LineStyle: { Dashed: 2 },
}))
vi.mock('@/lib/theme', () => ({
  useChartTheme: () => ({ text: '#000', grid: '#eee', border: '#ddd' }),
}))
vi.mock('@/components/Modal', () => ({
  Modal: ({ children }: { children: ReactNode }) => <div>{children}</div>,
}))

let root: Root | null = null
let qc: QueryClient
const container = document.createElement('div')
document.body.appendChild(container)

async function render(date?: string) {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  root = createRoot(container)
  await act(async () => {
    root!.render(
      <MemoryRouter>
        <QueryClientProvider client={qc}>
          <DimensionMembersDialogContent
            target={{ kind: 'concept', value: 'AI', sourceField: 'ext1.概念', date }}
            onClose={() => {}}
          />
        </QueryClientProvider>
      </MemoryRouter>,
    )
  })
  // 等 membersQuery → enabled 的 marketQuery 解析
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)) })
}

beforeEach(() => {
  Object.values(mocks).forEach(mock => mock.mockReset())
  mocks.dimensionMembers.mockResolvedValue({
    rows: [{ symbol: '000001.SZ', name: '测试股票' }],
    total: 1,
    date: '2026-12-12',
    label: '概念',
  })
  mocks.marketSnapshot.mockResolvedValue({
    as_of: '2026-12-12',
    rows: [{ symbol: '000001.SZ', name: '测试股票', close: 10, change_pct: 0.01 }],
  })
  mocks.dimensionIntraday.mockResolvedValue({ status: 'empty', points: [] })
})
afterEach(() => {
  if (root) { act(() => { root!.unmount() }); root = null }
  qc?.clear()
  container.innerHTML = ''
})

it('passes target.date to marketSnapshot and includes date in queryKey', async () => {
  await render('2026-12-12')

  expect(mocks.marketSnapshot).toHaveBeenCalledWith('2026-12-12')
  const keys = qc.getQueryCache().getAll().map(q => q.queryKey)
  expect(keys).toContainEqual(['market-snapshot', '2026-12-12'])
})

it('keeps legacy behavior (no date arg, base key) when target.date is absent', async () => {
  await render(undefined)

  expect(mocks.marketSnapshot).toHaveBeenCalledWith(undefined)
  const keys = qc.getQueryCache().getAll().map(q => q.queryKey)
  expect(keys).toContainEqual(['market-snapshot'])
})
