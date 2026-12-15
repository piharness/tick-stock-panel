// @vitest-environment node
// 回归: 结果表二次筛选的现价区间/总市值/流通市值改用原始未复权价 raw_close,
// 缺失回退前复权 close; 筛选语义与展示/排序同口径。
import { describe, expect, it } from 'vitest'
import { applyFilter, defaultFilter, type ScreenerFilter } from './ScreenerFilter'

function f(overrides: Partial<ScreenerFilter>): ScreenerFilter {
  return { ...defaultFilter, ...overrides }
}

// close 为前复权价 (5), raw_close 为原始价 (10)
const row = {
  symbol: '600000.SH',
  name: '测试股',
  close: 5,
  raw_close: 10,
  total_shares: 1e8,   // raw 总市值 10 亿 / 前复权口径 5 亿
  float_shares: 1e8,   // raw 流通市值 10 亿
}

describe('applyFilter: 现价/市值按 raw_close 口径', () => {
  it('现价区间按 raw_close 判定 (而非前复权 close)', () => {
    expect(applyFilter([row], f({ priceMin: '8' }))).toHaveLength(1)
    expect(applyFilter([row], f({ priceMax: '8' }))).toHaveLength(0)
    expect(applyFilter([row], f({ priceMax: '12' }))).toHaveLength(1)
  })

  it('总市值区间按 raw_close * total_shares 判定', () => {
    expect(applyFilter([row], f({ marketCapMin: '8' }))).toHaveLength(1)
    expect(applyFilter([row], f({ marketCapMax: '8' }))).toHaveLength(0)
    expect(applyFilter([row], f({ marketCapMax: '12' }))).toHaveLength(1)
  })

  it('流通市值区间按 raw_close * float_shares 判定', () => {
    expect(applyFilter([row], f({ floatCapMin: '8' }))).toHaveLength(1)
    expect(applyFilter([row], f({ floatCapMax: '8' }))).toHaveLength(0)
    expect(applyFilter([row], f({ floatCapMax: '12' }))).toHaveLength(1)
  })

  it('raw_close 缺失或 null 时回退 close, 不报错', () => {
    const noRaw = { ...row, raw_close: undefined, close: 10 }
    const nullRaw = { ...row, raw_close: null, close: 10 }
    expect(applyFilter([noRaw], f({ priceMin: '8' }))).toHaveLength(1)
    expect(applyFilter([nullRaw], f({ priceMin: '8' }))).toHaveLength(1)
    expect(applyFilter([noRaw], f({ marketCapMin: '8' }))).toHaveLength(1)
  })
})
