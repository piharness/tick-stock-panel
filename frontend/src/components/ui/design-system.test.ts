/**
 * 设计系统守卫（基础设施）：先钉住本次示范页，后续新页面逐步加入列表。
 *
 * 为什么要有测试：docs/ui-design-language.md 写了语义字阶和内容原语，但只靠
 * 口头约定会在下一次改版里退回 `text-[10px]` 与手写 `<table>`。这里读取源码，
 * 直接检查「字号必须走 token」「内容必须走原语」。
 */
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

const read = (rel: string) => readFileSync(new URL(rel, import.meta.url), 'utf8')
const PAGE = '../../pages/EtfIntraday.tsx'

describe('design system: /etf-intraday 示范页', () => {
  it('字号只用语义 token，不写任意 px', () => {
    expect(read(PAGE)).not.toMatch(/text-\[\d+px\]/)
  })

  it('核心 UI 原语同样只用语义字阶', () => {
    for (const file of ['Panel.tsx', 'primitives.tsx', 'Stats.tsx', 'Tabs.tsx', 'Controls.tsx', 'PageFrame.tsx', 'Content.tsx']) {
      expect(read(`./${file}`)).not.toMatch(/text-\[\d+px\]/)
    }
    expect(read('../PageHeader.tsx')).not.toMatch(/text-\[\d+px\]/)
  })

  it('卡片/指标/表格使用内容原语，不手写一套边框与单元格样式', () => {
    const src = read(PAGE)
    for (const name of ['Card', 'Metric', 'MetricGrid', 'Table', 'TableHeaderCell', 'TableCell', 'Footnote', 'SignedNumber']) {
      expect(src).toContain(name)
    }
    expect(src).not.toContain('function Signed(')
    expect(src).not.toMatch(/rounded-card border border-border bg-surface/)
  })
})
