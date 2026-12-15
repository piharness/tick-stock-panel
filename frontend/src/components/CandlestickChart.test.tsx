// @vitest-environment jsdom
// CandlestickChart 不再自带 fmtBigNum 副本: 必须与 lib/format 的 fmtBigNum 完全一致
// (旧副本只处理正数, 且 NaN/null 输出与共享实现不同)。
import { describe, expect, it } from 'vitest'
import { fmtBigNum as chartFmtBigNum } from './CandlestickChart'
import { fmtBigNum as libFmtBigNum } from '@/lib/format'

describe('CandlestickChart fmtBigNum', () => {
  it('与 lib/format 共用实现: 正负数/各档位/空值一致', () => {
    const values = [
      -2_500_000_000_000, -2_500_000_000, -50_000, -999, -0.4,
      0, 999, 9_999, 10_000, 50_000, 99_999_999, 100_000_000,
      2_500_000_000, 2_500_000_000_000, Number.NaN, null, undefined,
    ]
    for (const v of values) {
      expect(chartFmtBigNum(v)).toBe(libFmtBigNum(v))
    }
    expect(chartFmtBigNum(-2_500_000_000)).toBe('-25.00亿')
    expect(chartFmtBigNum(50_000)).toBe('5万')
    expect(chartFmtBigNum(Number.NaN)).toBe('—')
  })
})
