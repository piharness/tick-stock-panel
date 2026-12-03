// @vitest-environment jsdom
// 账户指令卡：启用后今日页必须能回答「明天收盘做什么」。
// 快照缺失（404）不得炸页面；有快照时指令与状态必须可见。
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { AccountCard } from './Execution'
import type { EtfWatchAccount } from '@/lib/api'

vi.mock('@/lib/api', () => ({
  api: { etfWatch: async () => { throw new Error('404') } },
}))
vi.mock('echarts', () => ({ init: () => ({ setOption: () => {}, resize: () => {}, dispose: () => {} }) }))

const account: EtfWatchAccount = {
  meta: {
    generated_at: '2026-11-22 16:00:00',
    policy: 'JB0：腿 1 六格 + 债券 B&H 吃剩余现金',
    engine: 'etf_watch_leg2_rule.replay_joint',
    adoption: '2026-11-20',
    init: 1_000_000,
    defensive: { symbol: '511010.SH', name: '511010 国债ETF国泰' },
    rules: {},
  },
  asof: '2026-11-20',
  state: {
    equity: 1_000_000,
    cash: 1_000_000,
    defensive: { value: 0, weight: 0 },
    leg1: { value: 0, positions: [] },
    trades_closed: 0,
  },
  instructions: [
    { no: 1, action: 'BUY', what: '159530.SZ 机器人ETF易方达（机械）', est_amount: 166_667,
      why: '腿 1 信号 2026-11-20 段首 · slot=权益/6', when: '下一交易日 09:25 竞价挂限价，限价有效至 14:50',
      limit_price: 1.145 },
    { no: 2, action: 'BUY', what: '511010 国债ETF国泰', est_amount: 500_000,
      why: '债券 B&H：收盘后保持 债券市值 = 权益 − 腿 1 持仓', when: '腿 1 成交之后' },
    { no: 3, action: 'HOLD', what: '511010 国债ETF国泰', est_amount: 1_500,
      why: '差额低于 3,000 元对齐阈值，暂不动', when: '累计到阈值再对齐' },
  ],
  equity_tail: [],
}

let host: HTMLDivElement
let root: Root

beforeEach(() => {
  Object.defineProperty(Element.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() })
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
})

afterEach(() => {
  act(() => root.unmount())
  host.remove()
})

async function render(node: React.ReactElement) {
  await act(async () => { root.render(node) })
  return host
}

it('渲染四项状态与全部指令', async () => {
  const el = await render(<AccountCard account={account} err="" />)
  const text = el.textContent!
  expect(text).toContain('权益')
  expect(text).toContain('1,000,000')
  expect(text).toContain('债券 511010')
  expect(text).toContain('159530.SZ 机器人ETF易方达（机械）')
  expect(text).toContain('166,667')
  expect(text).toContain('500,000')
  expect(text).toContain('买入')
  expect(text).toContain('限价 1.145')
  expect(text).toContain('纸面账户')
  expect(text).not.toContain('_probe_entry_timing.json')
})

it('持仓直接列出行业、ETF名称代码、入场日和市值', async () => {
  const withPositions: EtfWatchAccount = {
    ...account,
    instructions: [],
    state: {
      ...account.state,
      leg1: {
        value: 224_245,
        positions: [
          { industry: '机械', symbol: '159530.SZ', entry: '2026-11-23', exit: null, value: 118_318.72, entry_px: 1.128, entry_price: 1.234, last_price: 1.294, cost: 99_940 },
          { industry: '有色', symbol: '512400.SH', entry: '2026-11-30', exit: null, value: 105_926.51, entry_px: 1.269, entry_price: 1.315, last_price: 1.343, cost: 103_718.06 },
        ],
      },
    },
  }
  const names = new Map([
    ['159530.SZ', '机器人ETF易方达'],
    ['512400.SH', '有色金属ETF南方'],
  ])
  const el = await render(<AccountCard account={withPositions} err="" symbolNames={names} />)
  const text = el.textContent!

  expect(text).toContain('当前持仓 · 2 只')
  expect(text).toContain('机械 · 机器人ETF易方达')
  expect(text).toContain('159530.SZ')
  expect(text).toContain('11-23 入场')
  // 持仓卡改成「标签在上、数字在下」的两层读数（与候选卡同一个 Figure），
  // 所以标签与数值是两个节点，textContent 里不再有空格。
  expect(text).toContain('买入价')
  expect(text).toContain('1.234')
  expect(text).toContain('现价')
  expect(text).toContain('1.294')
  expect(text).toContain('浮盈')
  expect(text).toContain('价格=市价（原始），浮盈按复权口径')
  expect(text).toContain('118,319')
  expect(text).toContain('有色 · 有色金属ETF南方')
  expect(text).toContain('512400.SH')
  expect(text).toContain('继续持有')
})

// 持仓期时钟：整页规则是「固定 20 日」，但快照里 exit 只有真到期后才有值 ——
// 时钟必须由引擎的 hold/held/remaining 给出，页面不得自己用自然日数交易日。
it('持仓卡显示 20 日持有期时钟与剩余天数', async () => {
  const clocked: EtfWatchAccount = {
    ...account,
    instructions: [],
    state: {
      ...account.state,
      leg1: {
        value: 100_000,
        positions: [{
          industry: '机械', symbol: '159530.SZ', entry: '2026-11-23', exit: null,
          value: 100_000, entry_px: 1.0, entry_price: 1.0, last_price: 1.1, cost: 90_000,
          hold: 20, held: 7, remaining: 13,
        }],
      },
    },
  }
  const el = await render(<AccountCard account={clocked} err="" />)
  const text = el.textContent!
  expect(text).toContain('持有 7 / 20 个交易日')
  expect(text).toContain('剩 13 日到期')
  const clock = el.querySelector('[aria-label^="持有进度"]')
  expect(clock).not.toBeNull()
  expect(clock!.getAttribute('aria-label')).toContain('剩 13 个到期')
})

it('没有持有期字段时不出时钟，也不编一个 20', async () => {
  const legacy: EtfWatchAccount = {
    ...account,
    instructions: [],
    state: {
      ...account.state,
      leg1: {
        value: 100_000,
        positions: [{
          industry: '机械', symbol: '159530.SZ', entry: '2026-11-23', exit: null,
          value: 100_000, entry_px: 1.0, entry_price: 1.0, last_price: 1.1, cost: 90_000,
        }],
      },
    },
  }
  const el = await render(<AccountCard account={legacy} err="" />)
  expect(el.textContent).not.toContain('个交易日')
  expect(el.querySelector('[aria-label^="持有进度"]')).toBeNull()
})

// 六格容量：格数只认快照的 meta.slots（源头 etf_watch_portfolio.SLOTS）。
// 按金额画而不是按只数：引擎进场取 min(格, 现金)，一个仓可能只占 0.6 格，
// 也可能因浮盈涨到 1.16 格 —— 只数画不出来这两件事。
it('六格按金额画：每格 = 权益 ÷ 格数，超一格的百分比标 bull', async () => {
  const slotted: EtfWatchAccount = {
    ...account,
    meta: { ...account.meta, slots: 6 },
    instructions: [],
    state: {
      equity: 600_000,          // 每格 100,000
      cash: 0,
      defensive: { value: 200_000, weight: 0.333 },
      trades_closed: 0,
      leg1: {
        value: 400_000,
        positions: [
          { industry: '机械', symbol: '159530.SZ', entry: '2026-11-23', exit: null, value: 116_000, cost: 100_000 },
          { industry: '有色', symbol: '512400.SH', entry: '2026-11-30', exit: null, value: 60_000, cost: 60_000 },
          { industry: '电子', symbol: '515260.SH', entry: '2026-12-01', exit: null, value: 100_000, cost: 100_000 },
          { industry: '军工', symbol: '512710.SH', entry: '2026-12-01', exit: null, value: 100_000, cost: 100_000 },
        ],
      },
    },
  }
  const el = await render(<AccountCard account={slotted} err="" />)
  const text = el.textContent!

  expect(text).toContain('每格')
  expect(text).toContain('100,000')
  expect(text).toContain('= 权益 ÷ 6')
  // 截顶后：1.00 + 0.60 + 1.00 + 1.00 = 3.6，剩 2.4
  expect(text).toContain('已用 3.6 / 6 格')
  expect(text).toContain('剩 2.4 格')
  // 4 个仓 + 2 个空位 = 6 格
  const cells = [...el.querySelectorAll('[aria-label="六格容量"] li')]
  expect(cells.length).toBe(6)
  expect(cells.filter(li => li.textContent === '空').length).toBe(2)

  const overflow = cells.map(li => li.querySelector('span.font-mono')).find(s => s?.textContent === '116%')
  expect(overflow).toBeTruthy()
  expect(overflow!.className).toContain('text-bull')
})

// 老快照没有 slots：不画容量，也不拿 6 兜底 —— 编一个数会把「还能开几枪」说错。
it('快照缺 meta.slots 时不画六格', async () => {
  const legacy: EtfWatchAccount = {
    ...account,
    instructions: [],
    state: {
      ...account.state,
      leg1: {
        value: 100_000,
        positions: [{ industry: '机械', symbol: '159530.SZ', entry: '2026-11-23', exit: null, value: 100_000, cost: 90_000 }],
      },
    },
  }
  const el = await render(<AccountCard account={legacy} err="" />)
  expect(el.textContent).not.toContain('每格')
  expect(el.textContent).not.toContain('已用')
})

it('持仓代码可点击并回调 symbol/name', async () => {
  const withPositions: EtfWatchAccount = {
    ...account,
    instructions: [],
    state: {
      ...account.state,
      leg1: {
        value: 100_000,
        positions: [{ industry: '机械', symbol: '159530.SZ', entry: '2026-11-23', exit: null, value: 100_000, entry_px: 1.0, entry_price: 1.0, last_price: 1.1, cost: 90_000 }],
      },
    },
  }
  const onOpenSymbol = vi.fn()
  const el = await render(<AccountCard account={withPositions} err="" onOpenSymbol={onOpenSymbol} />)
  const btn = el.querySelector('[aria-label*="159530.SZ"]') as HTMLButtonElement | null
  expect(btn).not.toBeNull()
  act(() => btn!.click())
  expect(onOpenSymbol).toHaveBeenCalledWith('159530.SZ', '行业 ETF')
})

it('快照缺失时不炸页面，给出下一步命令', async () => {
  const el = await render(<AccountCard account={null} err="404 Not Found" />)
  const text = el.textContent!
  expect(text).toContain('etf_watch_account.py')
  expect(text).not.toContain('159530')
})
