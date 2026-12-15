// @vitest-environment node
// 回归: 现价/流通市值列的展示口径用原始未复权价 raw_close, 缺失才回退前复权 close。
import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { renderBuiltinDataCell } from './primitives'
import type { ColumnConfig } from '@/lib/list-columns'

function cellHtml(r: any, key: string): string {
  const col: ColumnConfig = {
    id: `builtin:${key}`, source: { type: 'builtin', key }, label: key, visible: true, align: 'right',
  }
  const el = renderBuiltinDataCell(r, col)
  expect(el).not.toBeNull()
  return renderToStaticMarkup(el as any)
}

function cellText(r: any, key: string): string {
  return cellHtml(r, key).replace(/<[^>]+>/g, '')
}

describe('renderBuiltinDataCell: 市价口径', () => {
  it('price 列优先显示 raw_close, 而非前复权 close', () => {
    expect(cellText({ close: 5, raw_close: 10.25 }, 'price')).toBe('10.25')
  })

  it('price 列 raw_close 缺失/null 时回退 close, 不报错', () => {
    expect(cellText({ close: 5 }, 'price')).toBe('5.00')
    expect(cellText({ close: 5, raw_close: null }, 'price')).toBe('5.00')
  })

  it('float_val 列用 raw_close 计算流通市值', () => {
    const text = cellText({ close: 5, raw_close: 10, float_shares: 1e8 }, 'float_val')
    expect(text).toBe('10.00亿')
  })

  it('float_val 列 raw_close 缺失时回退 close', () => {
    const text = cellText({ close: 5, float_shares: 1e8 }, 'float_val')
    expect(text).toBe('5.00亿')
  })
})

describe('renderBuiltinDataCell: 涨跌停价用价格语义色', () => {
  it('涨停价用 bull（不是 danger），跌停价用 bear', () => {
    const up = cellHtml({ limit_up_price: 11, limit_down_price: 9 }, 'limit_up_price')
    expect(up).toContain('text-bull')
    expect(up).not.toContain('text-danger')
    const down = cellHtml({ limit_up_price: 11, limit_down_price: 9 }, 'limit_down_price')
    expect(down).toContain('text-bear')
  })

  it('涨跌停价缺失时用中性 muted，不涂红/绿', () => {
    const up = cellHtml({ limit_up_price: null, limit_down_price: null }, 'limit_up_price')
    expect(up).toContain('text-muted')
    expect(up).not.toContain('text-bull')
    const down = cellHtml({ limit_up_price: null, limit_down_price: null }, 'limit_down_price')
    expect(down).toContain('text-muted')
    expect(down).not.toContain('text-bear')
  })
})
