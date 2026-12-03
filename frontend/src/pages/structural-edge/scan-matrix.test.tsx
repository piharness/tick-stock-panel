// @vitest-environment jsdom
// 判定矩阵：四条判据各占一列，点在列内对齐，点=判定、数字=证据。
// 关键契约：深跌（dd ≤ 深跌阈值）是「阻断」而不是「不过」——两件事在规则里是分开写的；
// 停更要能被看见（四条全过但当天不是候选的唯一原因）；汇总按「第一条不过的判据」计数。
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { ScanTable, type ScanPayload } from './ScanTable'
import type { EtfWatchIndustry } from '@/lib/api'

vi.mock('echarts', () => ({ init: () => ({ setOption: () => {}, resize: () => {}, dispose: () => {} }) }))

const base: Omit<EtfWatchIndustry, 'industry' | 'dd' | 'status' | 'reasons'> = {
  vol_pct: 0.9, stale_days: null, n_etf: 3, best_symbol: '159530.SZ', best_name: '机器人ETF',
  amt20: 1.2e8, r1: true, r2: true, r3: true, f6: true,
}

const payload: ScanPayload = {
  meta: {
    thresholds: { low: -0.35, deep: -0.5, vol_hi: 0.66, min_amt20: 5e7, cooldown: 60, hold: 20 },
    vol_convention: '20 日已实现波动的 500 日分位',
  },
  industries: [
    { ...base, industry: '全过', dd: -0.40, status: 'CANDIDATE', reasons: [] },
    { ...base, industry: '不在区间', dd: -0.20, status: 'NEUTRAL', r1: false, reasons: ['不在 −35~−50% 区间'] },
    { ...base, industry: '深跌', dd: -0.62, status: 'BLOCKED_F1', r1: false, reasons: ['F1 深跌 >50%：不买不加'] },
    { ...base, industry: '容量不够', dd: -0.44, status: 'BLOCKED', f6: false, amt20: 3e7, reasons: ['F6 成交额 3000 万 < 5,000 万'] },
    { ...base, industry: '停更', dd: -0.45, status: 'BLOCKED', stale_days: 5, reasons: ['数据停更 5 日'] },
  ],
}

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

async function render() {
  await act(async () => { root.render(<ScanTable payload={payload} />) })
  return host
}

it('四条判据各占一列，判定点按列对齐', async () => {
  const el = await render()
  const heads = [...el.querySelectorAll('thead th')].map(th => th.textContent)
  expect(heads).toContain('位置 F1')
  expect(heads).toContain('形态 F2')
  expect(heads).toContain('市场 F3')
  expect(heads).toContain('容量 F6')
  // 5 行 × 4 判据 = 20 个点，每行正好四个
  expect(el.querySelectorAll('tbody [role="img"]').length).toBe(20)
  const firstRow = el.querySelector('tbody tr')!
  expect(firstRow.querySelectorAll('[role="img"]').length).toBe(4)
})

it('深跌标「阻断」，与「不在区间」是两个不同的点', async () => {
  const el = await render()
  const rows = [...el.querySelectorAll('tbody tr')]
  const deep = rows.find(r => r.textContent?.includes('深跌'))!
  const out = rows.find(r => r.textContent?.includes('不在区间'))!
  const deepDots = [...deep.querySelectorAll('[role="img"]')].map(d => d.getAttribute('aria-label'))
  const outDots = [...out.querySelectorAll('[role="img"]')].map(d => d.getAttribute('aria-label'))
  expect(deepDots[0]).toBe('阻断')
  expect(outDots[0]).toBe('不过')
  // 阻断点用 danger，不用 accent
  expect(deep.querySelector('[role="img"][aria-label="阻断"]')!.className).toContain('bg-danger')
})

it('停更要能被看见：四条全过但不是候选时必须写明原因', async () => {
  const el = await render()
  const row = [...el.querySelectorAll('tbody tr')].find(r => r.textContent?.includes('停更'))!
  // 四条判据全过，判定却不是「四条全过」
  const dots = [...row.querySelectorAll('[role="img"]')].map(d => d.getAttribute('aria-label'))
  expect(dots).toEqual(['过', '过', '过', '过'])
  // 引擎把停更折进 BLOCKED，默认标签会写成「区间内被排除」——与四个蓝点自相矛盾，
  // 所以这一支必须改写成停更本身。
  expect(row.textContent).toContain('停更 5d')
  expect(row.textContent).not.toContain('四条全过')
  expect(row.textContent).not.toContain('区间内被排除')
})

it('汇总按「第一条不过的判据」计数，不按条数相加', async () => {
  const el = await render()
  const text = el.textContent ?? ''
  expect(text).toContain('5')
  expect(text).toContain('1')
  expect(text).toContain('条四条全过')
  // F1 挡 2（不在区间 + 深跌）、F6 挡 1、停更 1；F2/F3 全过所以不出现
  expect(text).toContain('F1 位置 2')
  expect(text).toContain('F6 容量 1')
  expect(text).toContain('停更 1')
  expect(text).not.toContain('F2 形态 0')
})

it('被挡原因不只存在于 Tag：原始理由仍挂在行内 title 上', async () => {
  const el = await render()
  expect(el.querySelector('[title*="F1 深跌"]')).not.toBeNull()
})
