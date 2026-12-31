// @vitest-environment jsdom
// 回归: 信号被删除/停用后，已选中的触发信号必须仍然可见且可移除；
// 旧行为把它从选择器隐藏，override 里却保留残留 id，回测直接报
// 「策略引用了不存在的信号」。
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import { SignalPicker } from './SignalPicker'

const fixtures = vi.hoisted(() => ({
  signals: [
    { id: 'gap_up', name: '高开', kind: 'entry', timeframe: 'daily', enabled: true, column: 'csg_gap_up' },
    { id: 'paused', name: '已停用信号', kind: 'entry', timeframe: 'daily', enabled: false, column: 'csg_paused' },
  ],
}))

vi.mock('@/lib/api', () => ({
  api: {
    customSignalsList: async () => ({ signals: fixtures.signals }),
  },
}))

let root: Root | null = null
const container = document.createElement('div')
document.body.appendChild(container)

afterEach(() => {
  if (root) act(() => { root!.unmount() })
  root = null
  container.innerHTML = ''
})

async function render(signals: string[], onChange: (next: string[]) => void) {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  root = createRoot(container)
  await act(async () => {
    root!.render(
      <QueryClientProvider client={qc}>
        <SignalPicker signals={signals} onChange={onChange} kind="entry" />
      </QueryClientProvider>,
    )
  })
  // 等 customSignalsList 查询回填
  await act(async () => { await new Promise(r => setTimeout(r, 50)) })
}

function findButton(text: string): HTMLButtonElement | undefined {
  return Array.from(container.querySelectorAll<HTMLButtonElement>('button'))
    .find(button => button.textContent?.includes(text))
}

it('已删除的选中信号仍显示，点击可移除', async () => {
  const onChange = vi.fn()
  await render(['csg_f_intraday_return'], onChange)

  const chip = findButton('csg_f_intraday_return')
  expect(chip).toBeTruthy()
  expect(chip!.getAttribute('title')).toContain('信号已删除')

  act(() => { chip!.click() })
  expect(onChange).toHaveBeenCalledWith([])
})

it('已停用的选中信号显示名称与停用原因，点击可移除', async () => {
  const onChange = vi.fn()
  await render(['csg_paused'], onChange)

  const chip = findButton('已停用信号')
  expect(chip).toBeTruthy()
  expect(chip!.getAttribute('title')).toContain('已停用')

  act(() => { chip!.click() })
  expect(onChange).toHaveBeenCalledWith([])
})
