// @vitest-environment jsdom
// RPS 轮动弹窗:
// 1. 行业层级 concept_count 必须按当前层级实际成员列名并集计数(后端 concept_count
//    是拆分行业路径前的总数, level=2/3 时偏大);
// 2. 切换天数/层级后旧 AI 报告与错误必须清空, 不能留在新矩阵上方;
// 3. 行业模式文案用「行业」, 不写「概念」。
import { act, type ReactNode } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  RpsRotationDialog,
  countDimensionMembers,
  rankColorClass,
} from './RpsRotationDialog'

const mocks = vi.hoisted(() => ({
  rpsRotation: vi.fn(),
  rotationAnalyzeStream: vi.fn(),
}))

vi.mock('@/lib/api', () => ({
  api: {
    rpsRotation: mocks.rpsRotation,
    rotationAnalyzeStream: mocks.rotationAnalyzeStream,
  },
  friendlyStreamError: (m: string) => m,
}))
vi.mock('@/components/Modal', () => ({
  Modal: ({ children }: { children: ReactNode }) => <div>{children}</div>,
}))
vi.mock('@/components/financials/MarkdownRenderer', () => ({
  MarkdownRenderer: ({ content }: { content: string }) => <div>{content}</div>,
}))

function matrix() {
  return {
    dates: ['2026-12-12', '2026-12-11'],
    columns: {
      '2026-12-12': [['银行', 0.02], ['证券', 0.01]] as [string, number][],
      '2026-12-11': [['银行', 0.01], ['保险', 0.0]] as [string, number][],
    },
    // 后端完整行业路径去重总数(拆分前), 远大于 level=2 聚合后的成员数 3
    concept_count: 9,
  }
}

let container: HTMLDivElement
let root: Root | null = null
let qc: QueryClient | null = null

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  Object.values(mocks).forEach(m => m.mockReset())
  mocks.rpsRotation.mockResolvedValue(matrix())
  mocks.rotationAnalyzeStream.mockImplementation(async function* () {
    yield { type: 'meta', summary: '摘要' }
    yield { type: 'delta', content: '旧报告内容' }
  })
  container = document.createElement('div')
  document.body.appendChild(container)
})

afterEach(() => {
  if (root) {
    act(() => { root!.unmount() })
    root = null
  }
  qc?.clear()
  qc = null
  container.remove()
})

async function render(kind: 'concept' | 'industry' = 'concept') {
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  root = createRoot(container)
  await act(async () => {
    root!.render(
      <QueryClientProvider client={qc!}>
        <RpsRotationDialog kind={kind} onClose={() => {}} />
      </QueryClientProvider>,
    )
  })
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)) })
}

function buttonByText(text: string): HTMLButtonElement | undefined {
  return [...container.querySelectorAll<HTMLButtonElement>('button')]
    .find(b => (b.textContent ?? '').trim().includes(text))
}

async function clickGenerate() {
  const btn = buttonByText('生成分析')
  if (!btn) throw new Error('未找到「生成分析」按钮')
  await act(async () => { btn.click() })
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
}

describe('RpsRotationDialog 行业层级计数', () => {
  it('行业模式按 columns 实际成员并集计数, 不采用偏大的 concept_count', async () => {
    await render('industry')

    expect(mocks.rpsRotation).toHaveBeenCalledWith(12, 'industry', 2)
    expect(container.textContent).toContain('2 天 · 3 个行业')
    expect(container.textContent).not.toContain('9 个行业')
  })

  it('概念模式沿用后端 concept_count 与概念文案', async () => {
    await render('concept')

    expect(mocks.rpsRotation).toHaveBeenCalledWith(12, 'concept', undefined)
    expect(container.textContent).toContain('2 天 · 9 个概念')
  })

  it('辅助函数: 成员名去重并集 / 后 10 名弱色按聚合后总数判定', () => {
    expect(countDimensionMembers(matrix().columns)).toBe(3)
    expect(countDimensionMembers({})).toBe(0)
    expect(rankColorClass(85, 90)).toBe('text-bear')
    // 用未聚合的偏大 total 时同一排名落回 accent, 即审计指出的故障
    expect(rankColorClass(85, 387)).toBe('text-accent')
  })
})

describe('RpsRotationDialog 切换参数后旧 AI 报告失效', () => {
  it('切天数后旧报告清空并按新天数重取矩阵', async () => {
    await render('industry')
    await clickGenerate()
    expect(container.textContent).toContain('旧报告内容')

    const range = container.querySelector('input[type="range"]') as HTMLInputElement
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!
    await act(async () => {
      setter.call(range, '20')
      range.dispatchEvent(new Event('input', { bubbles: true }))
    })
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)) })

    expect(container.textContent).not.toContain('旧报告内容')
    expect(container.textContent).toContain('20 天')
    expect(mocks.rpsRotation).toHaveBeenLastCalledWith(20, 'industry', 2)
  })

  it('切行业层级后旧报告清空并按新层级重取矩阵', async () => {
    await render('industry')
    await clickGenerate()
    expect(container.textContent).toContain('旧报告内容')

    const lv3 = [...container.querySelectorAll<HTMLButtonElement>('button')]
      .find(b => (b.textContent ?? '').trim() === '3级')
    if (!lv3) throw new Error('未找到「3级」按钮')
    await act(async () => { lv3.click() })
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)) })

    expect(container.textContent).not.toContain('旧报告内容')
    expect(mocks.rpsRotation).toHaveBeenLastCalledWith(12, 'industry', 3)
  })
})

describe('RpsRotationDialog 维度文案', () => {
  it('行业模式空态提示与页脚写「行业」, 不写「概念轮动」', async () => {
    await render('industry')

    expect(container.textContent).toContain('天的行业轮动')
    expect(container.textContent).toContain('追踪行业在各日')
    expect(container.textContent).not.toContain('概念轮动')
    expect(container.textContent).not.toContain('追踪概念')
  })
})
