// @vitest-environment jsdom
// DatePicker 的「今天」/「今年」高亮必须按北京时间 (Asia/Shanghai) 判定,
// 不能在 UTC 16:00-24:00 (北京次日 00:00-08:00) 之间高亮成前一天。
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { DatePicker } from './DatePicker'

let host: HTMLDivElement
let root: Root

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  vi.useRealTimers()
})

async function openPicker(value = '') {
  await act(async () => {
    root.render(<DatePicker value={value} onChange={() => {}} />)
  })
  const trigger = host.querySelector('button') as HTMLButtonElement
  await act(async () => trigger.click())
}

function buttonByText(text: string): HTMLButtonElement | undefined {
  return [...document.body.querySelectorAll<HTMLButtonElement>('button')]
    .find(b => (b.textContent ?? '').trim() === text)
}

describe('DatePicker 北京时间契约', () => {
  it('UTC 16:30 (=北京次日 00:30) 时「今天」高亮北京次日', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-12-15T16:30:00Z')) // 北京 2026-12-16 00:30
    await openPicker('')
    const day16 = buttonByText('16')
    expect(day16).toBeTruthy()
    expect(day16!.className).toContain('border-accent/40')
    // 12-15 已是北京昨天, 不应被当作今天高亮
    const day15 = buttonByText('15')
    expect(day15).toBeTruthy()
    expect(day15!.className).not.toContain('border-accent/40')
  })

  it('UTC 16:30 (=北京次年 1 月 1 日 00:30) 时年份网格高亮北京当年', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-12-31T16:30:00Z')) // 北京 2027-01-01 00:30
    await openPicker('')
    const monthLabel = [...document.body.querySelectorAll<HTMLButtonElement>('button')]
      .find(b => (b.textContent ?? '').includes('月'))
    expect(monthLabel?.textContent).toContain('2027 年 1 月')
    await act(async () => monthLabel!.click())
    const thisYear = buttonByText('2027')
    const prevYear = buttonByText('2026')
    expect(thisYear).toBeTruthy()
    expect(prevYear).toBeTruthy()
    expect(thisYear!.className).toContain('border-accent/40')
    expect(prevYear!.className).not.toContain('border-accent/40')
  })
})
