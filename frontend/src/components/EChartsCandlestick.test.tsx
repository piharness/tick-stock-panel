// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { EChartsCandlestick, resolveTurnoverRate, type OHLC } from './EChartsCandlestick'
import { toOHLC } from './StockDailyKChart'

const chart = vi.hoisted(() => ({
  handlers: {} as Record<string, (event?: any) => void>,
  setOption: vi.fn(),
  on: vi.fn(),
  off: vi.fn(),
  dispatchAction: vi.fn(),
  resize: vi.fn(),
  dispose: vi.fn(),
  getZr: () => ({ on: vi.fn(), off: vi.fn() }),
  getOption: () => ({ dataZoom: [{ start: 0, end: 100 }] }),
  containPixel: () => false,
  convertFromPixel: () => [0, 0],
}))

vi.mock('echarts', () => ({ init: () => chart }))

// 超过 COMPACT_THRESHOLD(60): 切标的后 dataZoom 一响就会走紧凑态转换, 进而重写 markPoint
const DAYS = Array.from({ length: 62 }, (_, i) =>
  new Date(Date.UTC(2024, 0, 1 + i)).toISOString().slice(0, 10))
const rows = (base: number): OHLC[] =>
  DAYS.map(date => ({ date, open: base, high: base + 1, low: base - 1, close: base, volume: 1 }))

let host: HTMLDivElement
let root: ReturnType<typeof createRoot>

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  localStorage.removeItem('tf-theme')
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  chart.handlers = {}
  chart.setOption.mockClear()
  chart.on.mockImplementation((name: string, callback: (event?: any) => void) => {
    chart.handlers[name] = callback
  })
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  vi.unstubAllGlobals()
})

/** 最后一次 setOption 里 K 线的 markPoint (买卖箭头来源) */
function lastMarkPoint(): string {
  const option = chart.setOption.mock.calls.at(-1)?.[0] as any
  const k = option?.series?.find((s: any) => s.name === 'K')
  return JSON.stringify(k?.markPoint ?? null)
}

/** 模拟竖虚线命中某根 K 线 (鼠标在数据区内移动时 echarts 派发的事件) */
async function hoverCandle(index: number) {
  await act(async () => { chart.handlers.updateAxisPointer?.({ axesInfo: [{ value: index }] }) })
}

it('切标的后响应 dataZoom 仍用当前标的的买卖标记, 不回退到上一只', async () => {
  const render = async (symbol: string, data: OHLC[], markerLabel: string, markerDate: string) => {
    await act(async () => root.render(
      <EChartsCandlestick
        data={data}
        markers={[{ date: markerDate, kind: 'buy', label: markerLabel }]}
        symbol={symbol}
        height={400}
        showInfoBar={false}
        visibleBars="all"
        activeIndicators={['vol']}
      />,
    ))
  }

  await render('600000', rows(10), 'A-BUY', DAYS[10])
  await render('000001', rows(100), 'B-SELL', DAYS[20])

  // 切换标的后图表实例被复用, dataZoom 监听仍是最初注册的那个; 首次 setOption 已是当前标的
  expect(lastMarkPoint()).toContain('B-SELL')

  await act(async () => { chart.handlers.dataZoom?.() })

  expect(lastMarkPoint()).toContain('B-SELL')
  expect(lastMarkPoint()).not.toContain('A-BUY')
})

it('切股后鼠标未离开图表, 竖虚线重新命中即恢复「至今/周期」', async () => {
  const render = async (symbol: string) => {
    await act(async () => root.render(
      <EChartsCandlestick data={rows(10)} symbol={symbol} height={400} visibleBars="all" />,
    ))
  }

  await render('600000')
  const surface = host.firstElementChild as HTMLElement
  await act(async () => { surface.dispatchEvent(new MouseEvent('mouseenter')) })
  await hoverCandle(30)
  expect(host.textContent).toContain('至今')

  // 切股: 上一只的悬停上下文作废, 清掉「至今/周期」
  await render('000001')
  expect(host.textContent).not.toContain('至今')

  // 鼠标没离开图表区 (只是切股), 竖虚线重新命中即恢复, 不靠 mouseenter
  await hoverCandle(20)
  expect(host.textContent).toContain('至今')
  expect(host.textContent).toContain('周期')

  // 移出图表区 → 重新收起
  await act(async () => { surface.dispatchEvent(new MouseEvent('mouseleave')) })
  expect(host.textContent).not.toContain('至今')
})

it('resolveTurnoverRate 优先用后端行内 turnover_rate，缺失时才按当前股本估算', () => {
  expect(resolveTurnoverRate({ volume: 100, turnover_rate: 2.5 }, 100_000))
    .toEqual({ value: 2.5, estimated: false })
  // 缺失行内字段时回退：100 手 × 100 / 100000 股 × 100 = 10%
  expect(resolveTurnoverRate({ volume: 100 }, 100_000))
    .toEqual({ value: 10, estimated: true })
  expect(resolveTurnoverRate({ volume: 1 }, undefined)).toBeNull()
})

it('toOHLC 保留行内 turnover_rate，缺失行映射为 null', () => {
  const res = toOHLC([
    { date: '2026-12-15', open: 10, high: 11, low: 9, close: 10.5, volume: 100, turnover_rate: 1.23 },
    { date: '2026-12-16', open: 10, high: 11, low: 9, close: 10.5, volume: 100 },
  ])
  expect(res[0].turnover_rate).toBe(1.23)
  expect(res[1].turnover_rate).toBeNull()
})

it('信息栏：行内有 turnover_rate 时用后端历史股本口径，不用当前 float_shares 重算', async () => {
  const data = rows(10)
  data[data.length - 1] = { ...data[data.length - 1], volume: 100, turnover_rate: 2.34 }
  await act(async () => root.render(
    <EChartsCandlestick
      data={data}
      symbol="600000"
      height={400}
      visibleBars="all"
      stockInfo={{ float_shares: 100_000 }}
    />,
  ))
  expect(host.textContent).toContain('换手')
  expect(host.textContent).toContain('2.34%')
  expect(host.textContent).not.toContain('换手(估)')
  // 若误用当前股本：100*100/100000*100 = 10.00%
  expect(host.textContent).not.toContain('10.00%')
})

it('信息栏：行内缺 turnover_rate 时回退估算并标注「估」', async () => {
  const data = rows(10)
  data[data.length - 1] = { ...data[data.length - 1], volume: 100 }
  await act(async () => root.render(
    <EChartsCandlestick
      data={data}
      symbol="600000"
      height={400}
      visibleBars="all"
      stockInfo={{ float_shares: 100_000 }}
    />,
  ))
  expect(host.textContent).toContain('换手(估)')
  expect(host.textContent).toContain('10.00%')
})

it('信息栏：无 turnover_rate 且无股本（指数场景）时不显示换手也不报错', async () => {
  await act(async () => root.render(
    <EChartsCandlestick data={rows(10)} symbol="000001.SH" height={400} visibleBars="all" />,
  ))
  expect(host.textContent).not.toContain('换手')
})

it('平盘：信息栏与 K 线/成交量不用红绿价格色，且不显示 +0.00%', async () => {
  // rows(10) 每根都是 open === close（平盘）
  await act(async () => root.render(
    <EChartsCandlestick data={rows(10)} symbol="600000" height={400} visibleBars="all" activeIndicators={['vol']} />,
  ))
  expect(host.textContent).toContain('0.00%')
  expect(host.textContent).not.toContain('+0.00%')
  const html = host.innerHTML
  // 开盘/收盘价都用中性 muted 色（#A1A1AA），不是 bull/bear
  expect(html).toContain('>开</span><span style="color:#A1A1AA">10.00</span>')
  expect(html).toContain('>收</span><span style="color:#A1A1AA;font-weight:600">10.00</span>')
  const option = chart.setOption.mock.calls.at(-1)?.[0] as any
  const k = option.series.find((s: any) => s.name === 'K')
  expect(k.data.every((item: any) => item?.itemStyle?.color === '#A1A1AA')).toBe(true)
  const vol = option.series.find((s: any) => s.name === '成交量')
  expect(vol.data[0].itemStyle.color).toContain('161,161,170')
})

it('上涨：信息栏用 bull 红色并带 + 号；下跌用 bear 绿色', async () => {
  const up = rows(10)
  up[up.length - 1] = { ...up[up.length - 1], open: 10, high: 10.6, low: 9.9, close: 10.5 }
  await act(async () => root.render(
    <EChartsCandlestick data={up} symbol="600000" height={400} visibleBars="all" />,
  ))
  expect(host.textContent).toContain('+5.00%')
  expect(host.innerHTML).toContain('>收</span><span style="color:#C74040;font-weight:600">10.50</span>')
  expect(host.innerHTML).toContain('color:#C74040;margin-left:8px">+5.00%')

  const down = rows(10)
  down[down.length - 1] = { ...down[down.length - 1], open: 10, high: 10.1, low: 9.4, close: 9.5 }
  await act(async () => root.render(
    <EChartsCandlestick data={down} symbol="600000" height={400} visibleBars="all" />,
  ))
  expect(host.textContent).toContain('-5.00%')
  expect(host.innerHTML).toContain('>收</span><span style="color:#2D9B65;font-weight:600">9.50</span>')
})
