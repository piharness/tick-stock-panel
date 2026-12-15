// @vitest-environment jsdom
// 策略页第二批修复回归:
// #15 当前命中/失效行分离 (标题、批量加自选、截断总数)
// #16 股票→ETF 切换清空命中/失效计数且不被股票摘要覆盖
// #17 数据不足 warnings / 逐策略 errors 可见
// #19 「全部」在 ETF / 历史 asOf 下禁用; 退出 showAll 不残留旧结果
import { act, type ReactNode } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { Screener } from './Screener'

const AS_OF = '2026-12-15'

const h = vi.hoisted(() => ({
  latestDate: '2026-12-15',
  autoRun: false,
  pool: ['s1'],
  sortRows: (rows: any[]) => rows,
  toggle: () => {},
  addToPool: () => {},
  removeFromPool: () => {},
  reorderPool: () => {},
  prune: () => {},
  batchAdd: vi.fn(),
  toast: vi.fn(),
  api: {
    screenerStrategies: vi.fn(),
    screenerCachedSummary: vi.fn(),
    screenerCachedResult: vi.fn(),
    screenerCached: vi.fn(),
    screenerRunAll: vi.fn(),
    screenerRunPreset: vi.fn(),
    watchlistList: vi.fn(),
    monitorRulesList: vi.fn(),
    minuteRefreshStatus: vi.fn(),
    strategyReload: vi.fn(),
    extDataSchemaAll: vi.fn(),
    extDataSeries: vi.fn(),
  },
}))

vi.mock('@/lib/api', () => ({ api: h.api, genRuleId: () => 'rule-1' }))
vi.mock('@/components/Toast', () => ({ toast: h.toast }))
vi.mock('@/lib/useSharedQueries', () => ({
  useDataStatus: () => ({
    data: { enriched: { latest_date: h.latestDate, earliest_date: '2026-12-01' } },
  }),
  usePreferences: () => ({
    data: { screener_auto_run: h.autoRun, minute_intraday_refresh: false },
  }),
  useCapabilities: () => ({ data: { capabilities: {} } }),
  useQuoteStatus: () => ({ data: { is_trading_hours: false, running: false } }),
}))
vi.mock('@/lib/useSharedMutations', () => ({
  useWatchlistBatchAdd: () => ({ isPending: false, mutate: h.batchAdd }),
}))
vi.mock('@/lib/useStrategyPool', () => ({
  useStrategyPool: () => ({
    pool: h.pool,
    addToPool: h.addToPool,
    removeFromPool: h.removeFromPool,
    reorderPool: h.reorderPool,
    prune: h.prune,
  }),
}))
vi.mock('@/lib/screener-columns', () => ({
  SCREENER_BUILTIN_COLUMNS: [],
  SCREENER_COLUMN_GROUPS: [],
  buildExtColumnsParam: () => '',
  loadScreenerColumnConfig: async () => [],
  saveScreenerColumnConfig: () => {},
  refreshExtColumns: (cols: any[]) => cols,
}))
vi.mock('@/lib/list-columns', () => ({ resolveCandleConfig: () => ({ days: 20 }) }))
vi.mock('@/components/screener/ScreenerFilter', () => ({
  defaultFilter: {},
  filterActive: () => false,
  countActiveFilters: () => 0,
  applyFilter: (rows: any[]) => rows,
  FilterPanel: () => null,
}))
vi.mock('@/components/stock-table/useTableSort', () => ({
  useTableSort: () => ({ sort: null, toggle: h.toggle, sortRows: h.sortRows }),
}))
vi.mock('@/lib/intraday-auction', () => ({
  useAuctionConfig: () => null,
  useAuctionSeries: () => ({}),
}))
vi.mock('@/lib/minuteBatchIncremental', () => ({
  fetchMinuteBatchIncremental: vi.fn(),
  minuteBatchQueryKey: (d?: string) => ['minute-batch', d ?? ''],
  minuteBatchRequestSignature: () => 'sig',
  shouldRefetchMinuteBatch: () => false,
}))
vi.mock('@/lib/klineBatchChunked', () => ({ fetchDailyBatchChunked: vi.fn() }))
vi.mock('framer-motion', () => ({
  motion: { div: ({ children }: { children: ReactNode }) => <div>{children}</div> },
}))
vi.mock('@/components/PageHeader', () => ({
  PageHeader: ({ title, right }: any) => <div><h1>{title}</h1><div>{right}</div></div>,
}))
vi.mock('@/components/AutoLoopStrip', () => ({ AutoLoopStrip: () => null }))
vi.mock('@/components/EmptyState', () => ({
  EmptyState: ({ title }: any) => <div data-testid="empty-state">{title}</div>,
}))
vi.mock('@/components/DatePicker', () => ({
  DatePicker: ({ value, onChange }: any) => (
    <div>
      <span>date:{value}</span>
      <button type="button" onClick={() => onChange('2026-12-14')}>pick-older</button>
    </div>
  ),
}))
vi.mock('@/components/StockPreviewDialog', () => ({ StockPreviewDialog: () => null }))
vi.mock('@/components/WatchlistAddMenu', () => ({
  WatchlistAddMenu: ({ onSelect, children }: any) => (
    <button type="button" onClick={() => onSelect(null)}>{children}</button>
  ),
}))
vi.mock('@/components/screener/StrategyCard', () => ({
  StrategyCard: ({ name, active, count, expiredCount, onRun, onSettings }: any) => (
    <div>
      <button
        type="button"
        data-testid={`card-${name}`}
        data-active={active ? '1' : '0'}
        data-count={count == null ? 'none' : String(count)}
        data-expired={expiredCount == null ? 'none' : String(expiredCount)}
        onClick={onRun}
      >{name}</button>
      <button type="button" data-testid={`settings-${name}`} onClick={onSettings}>settings</button>
    </div>
  ),
  CardSize: {},
  loadCardSize: () => 'normal',
  cardWrapCls: () => '',
}))
vi.mock('@/components/screener/ScreenerTable', () => ({
  ScreenerTable: ({ rows }: any) => (
    <div data-testid="result-table">
      {rows.map((r: any) => (
        <span key={r.symbol} data-symbol={r.symbol} data-expired={r._expired ? '1' : '0'}>
          {r.symbol}
        </span>
      ))}
    </div>
  ),
}))
vi.mock('@/components/screener/StrategySettingsDialog', () => ({
  StrategySettingsDialog: ({ strategyId, onSaved }: any) => strategyId ? (
    <button type="button" data-testid="apply-limit" onClick={() => onSaved(1)}>apply-limit</button>
  ) : null,
}))
vi.mock('@/components/screener/DefaultStrategyParamsDialog', () => ({
  DefaultStrategyParamsDialog: () => null,
}))
vi.mock('@/components/ResourceTransferDialog', () => ({ ResourceTransferButton: () => null }))
vi.mock('@/components/screener/StrategyPoolDialog', () => ({ StrategyPoolDialog: () => null }))
vi.mock('@/components/screener/StrategyCaptureDialog', () => ({ StrategyCaptureDialog: () => null }))
vi.mock('@/components/screener/StrategyBuilderDialog', () => ({ StrategyBuilderDialog: () => null }))
vi.mock('@/components/screener/StrategyStoreDialog', () => ({ StrategyStoreDialog: () => null }))
vi.mock('@/components/screener/CompositeStrategyDialog', () => ({ CompositeStrategyDialog: () => null }))
vi.mock('@/components/ListColumnCustomizer', () => ({ ListColumnCustomizer: () => null }))

let root: Root | null = null
let qc: QueryClient | null = null
const container = document.createElement('div')
document.body.appendChild(container)

const row1 = { symbol: '000001.SZ', score: 10 }
const row2 = { symbol: '000002.SZ', score: 5 }
const rowExpired = { symbol: '000003.SZ', score: 1, date: AS_OF }
const resultPayload = {
  as_of: AS_OF,
  strategy: 's1',
  rows: [row1, row2],
  total: 5,
  elapsed_ms: 1.2,
  warnings: ['本地数据仅覆盖 5 个交易日，低于暖机窗口'],
}
const todayEverRows = { '000001.SZ': row1, '000002.SZ': row2, '000003.SZ': rowExpired }

function setupApi(overrides: {
  summary?: any
  result?: any
  cached?: any
  runAll?: any
  strategies?: any
} = {}) {
  Object.values(h.api).forEach(fn => fn.mockReset())
  h.batchAdd.mockReset()
  h.toast.mockReset()
  h.api.screenerStrategies.mockResolvedValue({
    presets: [{
      id: 's1', name: '策略一', description: '', source: 'custom',
      asset_types: ['stock', 'etf'], timeframes: ['1d'],
    }],
  } as any)
  h.api.screenerCachedSummary.mockResolvedValue({
    as_of: AS_OF,
    results: { s1: { total: 2, as_of: AS_OF, computed_at: 1 } },
    today_ever_counts: { s1: 3 },
    updated_at: 1,
  })
  h.api.screenerCachedResult.mockResolvedValue({
    result: resultPayload,
    today_ever_rows: todayEverRows,
    strategy_ids_by_symbol: { '000001.SZ': ['s1'], '000002.SZ': ['s1'] },
    updated_at: 1,
  })
  h.api.screenerCached.mockResolvedValue({
    as_of: AS_OF,
    results: {
      s1: { total: 1, as_of: AS_OF, rows: [{ symbol: '600000.SH', score: 1 }] },
    },
    today_ever_matched: null,
    today_ever_rows: null,
    updated_at: 1,
  })
  h.api.watchlistList.mockResolvedValue({ symbols: [] })
  h.api.monitorRulesList.mockResolvedValue({ rules: [] })
  h.api.minuteRefreshStatus.mockResolvedValue({ healthy: false })
  h.api.strategyReload.mockResolvedValue({ ok: true })
  h.api.extDataSchemaAll.mockResolvedValue({ items: [] })
  h.api.extDataSeries.mockResolvedValue({ items: {} })
  h.api.screenerRunPreset.mockResolvedValue(resultPayload)
  h.api.screenerRunAll.mockResolvedValue({
    as_of: AS_OF, results: {}, pending: [], complete: true, error: null, started_at: 1,
  })
  if (overrides.strategies) h.api.screenerStrategies.mockResolvedValue(overrides.strategies)
  if (overrides.summary) h.api.screenerCachedSummary.mockResolvedValue(overrides.summary)
  if (overrides.result) h.api.screenerCachedResult.mockResolvedValue(overrides.result)
  if (overrides.cached) h.api.screenerCached.mockResolvedValue(overrides.cached)
  if (overrides.runAll) h.api.screenerRunAll.mockResolvedValue(overrides.runAll)
}

async function flush(ms = 25) {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, ms)) })
}

async function renderScreener() {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  root = createRoot(container)
  await act(async () => {
    root!.render(
      <QueryClientProvider client={qc!}>
        <Screener />
      </QueryClientProvider>,
    )
  })
  await flush()
}

const findButton = (predicate: (b: HTMLButtonElement) => boolean) =>
  [...container.querySelectorAll('button')].find(b => predicate(b as HTMLButtonElement)) as HTMLButtonElement | undefined

const findShowAll = () => findButton(b =>
  b.getAttribute('title')?.includes('「全部」') || b.getAttribute('title') === '显示全部策略个股')

async function click(el: HTMLElement | undefined) {
  expect(el).toBeTruthy()
  await act(async () => { el!.click() })
}

beforeEach(() => {
  h.autoRun = false
  h.latestDate = AS_OF
  localStorage.clear()
  container.innerHTML = ''
})
afterEach(() => {
  if (root) { act(() => { root!.unmount() }); root = null }
  qc?.clear()
  qc = null
  container.innerHTML = ''
})

it('#15 counts only current hits, shows truncated total, excludes expired from batch add; #17 shows warnings', async () => {
  setupApi()
  await renderScreener()

  await click(container.querySelector('[data-testid="card-策略一"]') as HTMLElement)
  await flush()

  const heading = container.querySelector('h2')?.textContent ?? ''
  expect(heading).toContain('命中 2 / 5')
  expect(heading).toContain('今日失效')
  // 表格仍展示失效行 (灰色标记)
  const cells = [...container.querySelectorAll('[data-testid="result-table"] [data-symbol]')]
  expect(cells.map(c => c.getAttribute('data-symbol'))).toEqual(
    ['000001.SZ', '000002.SZ', '000003.SZ'],
  )
  expect(container.querySelector('[data-symbol="000003.SZ"]')?.getAttribute('data-expired')).toBe('1')

  // 批量加自选只带当前命中, 不含失效行
  const batchBtn = findButton(b => b.textContent?.includes('批量加自选'))
  await click(batchBtn)
  expect(h.batchAdd).toHaveBeenCalledTimes(1)
  expect(h.batchAdd.mock.calls[0][0]).toEqual({
    symbols: ['000001.SZ', '000002.SZ'], groupId: null,
  })

  // 数据不足提示可见
  expect(container.textContent).toContain('低于暖机窗口')

  // display_limit 截断: 设上限 1 后标题仍是当前命中/总数, 批量只带 1 只
  await click(container.querySelector('[data-testid="settings-策略一"]') as HTMLElement)
  await click(container.querySelector('[data-testid="apply-limit"]') as HTMLElement)
  await flush()
  const heading2 = container.querySelector('h2')?.textContent ?? ''
  expect(heading2).toContain('命中 1 / 5')
  await click(findButton(b => b.textContent?.includes('批量加自选')))
  expect(h.batchAdd.mock.calls[1][0]).toEqual({ symbols: ['000001.SZ'], groupId: null })
})

it('#16 clears hit/expired counts on stock→ETF switch and stock summary never overwrites ETF cards', async () => {
  setupApi({
    summary: {
      as_of: AS_OF,
      results: { s1: { total: 3, as_of: AS_OF, computed_at: 1 } },
      today_ever_counts: { s1: 5 },
      updated_at: 1,
    },
  })
  await renderScreener()

  let card = container.querySelector('[data-testid="card-策略一"]')!
  expect(card.getAttribute('data-count')).toBe('3')
  expect(card.getAttribute('data-expired')).toBe('2')

  await click(findButton(b => b.textContent?.trim() === 'ETF'))
  await flush()

  card = container.querySelector('[data-testid="card-策略一"]')!
  expect(card.getAttribute('data-count')).toBe('none')
  expect(card.getAttribute('data-expired')).toBe('none')
})

it('#17 surfaces per-strategy run_all errors', async () => {
  h.autoRun = true
  setupApi({
    summary: { as_of: AS_OF, results: {}, today_ever_counts: {}, updated_at: null },
    runAll: {
      as_of: AS_OF, results: {}, pending: [],
      errors: { s1: 'boom: schema mismatch' },
      complete: true, error: null, started_at: 1,
    },
  })
  await renderScreener()
  await flush(40)

  expect(container.textContent).toContain('部分策略计算失败')
  expect(container.textContent).toContain('策略一')
  expect(container.textContent).toContain('boom: schema mismatch')
})

it('#19 disables showAll for historical asOf and ETF with visible reason', async () => {
  setupApi()
  await renderScreener()

  expect(findShowAll()?.disabled).toBe(false)

  // 历史 asOf
  await click(findButton(b => b.textContent === 'pick-older'))
  await flush()
  expect(findShowAll()?.disabled).toBe(true)
  expect(findShowAll()?.getAttribute('title')).toContain('最新交易日')

  // ETF
  await click(findButton(b => b.textContent?.trim() === 'ETF'))
  await flush()
  expect(findShowAll()?.disabled).toBe(true)
  expect(findShowAll()?.getAttribute('title')).toContain('ETF')
})

it('#19 leaving showAll clears stale strategy result', async () => {
  setupApi()
  await renderScreener()

  await click(container.querySelector('[data-testid="card-策略一"]') as HTMLElement)
  await flush()
  expect(container.querySelector('[data-testid="result-table"]')?.textContent).toContain('000001.SZ')

  // 进入「全部」
  await click(findShowAll())
  await flush()
  expect(container.querySelector('[data-testid="result-table"]')?.textContent).toContain('600000.SH')

  // 退出「全部」: 不显示无归属旧结果
  await click(findShowAll())
  await flush()
  expect(container.querySelector('[data-testid="result-table"]')).toBeNull()
  expect(container.textContent).toContain('点击策略卡片查看策略结果')
})
