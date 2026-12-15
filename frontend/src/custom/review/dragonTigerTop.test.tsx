import { describe, expect, it } from 'vitest'
import type { DragonTigerStockItem } from '@/lib/api'
import {
  dragonTigerRangeDays, dragonTigerRangeLabel,
  resolveDragonTigerWindow, selectTopBySymbol, summarizeDragonTiger,
} from './dragonTigerTop'

function row(over: Partial<DragonTigerStockItem> & { code: string }): DragonTigerStockItem {
  const { code, ...rest } = over
  return { thscode: code, ticker: code.slice(0, 6), name: code, ...rest }
}

describe('selectTopBySymbol', () => {
  it('同一标的同时有 1日/3日行时只取 1日行一次，不跨榜期混排', () => {
    const items = [
      row({ code: '600410.SH', name: '华胜天成', range_days: 1, net_value: 258_762_681 }),
      row({ code: '600410.SH', name: '华胜天成', range_days: 3, net_value: 607_129_131 }),
      row({ code: '000001.SZ', name: '平安银行', range_days: 1, net_value: 100_000_000 }),
      // 只有 3日行的标的不能挤进 1日榜排名
      row({ code: '600839.SH', name: '四川长虹', range_days: 3, net_value: 999_000_000 }),
    ]
    const top = selectTopBySymbol(items, 'net_value', { limit: 5 })
    expect(top.map(i => `${i.thscode}:${i.range_days}`)).toEqual([
      '600410.SH:1',
      '000001.SZ:1',
    ])
    expect(top[0].net_value).toBe(258_762_681)
  })

  it('整份数据只有 3日行时自动退到 3日榜', () => {
    const items = [
      row({ code: '600839.SH', range_days: 3, net_value: 2 }),
      row({ code: '600838.SH', range_days: 3, net_value: 5 }),
      row({ code: '600837.SH', range_days: 3, net_value: 3 }),
    ]
    expect(resolveDragonTigerWindow(items)).toBe(3)
    expect(selectTopBySymbol(items, 'net_value').map(i => i.thscode)).toEqual([
      '600838.SH', '600837.SH', '600839.SH',
    ])
  })

  it('显式指定榜期时不回退（严格口径）', () => {
    const items = [row({ code: '600839.SH', range_days: 3, net_value: 5 })]
    expect(selectTopBySymbol(items, 'net_value', { rangeDays: 1 })).toEqual([])
    expect(selectTopBySymbol(items, 'net_value', { rangeDays: 3 })).toHaveLength(1)
  })

  it('缺失/非法 net_value 不参与排名，也不会把 null 当 0 混入', () => {
    const items = [
      row({ code: '600519.SH', range_days: 1, net_value: null }),
      row({ code: '600518.SH', range_days: 1, net_value: undefined }),
      row({ code: '600517.SH', range_days: 1, net_value: Number.NaN }),
      row({ code: '600516.SH', range_days: 1, net_value: 10 }),
      row({ code: '600515.SH', range_days: 1, net_value: -5 }),
    ]
    const top = selectTopBySymbol(items, 'net_value', { limit: 5 })
    expect(top.map(i => i.thscode)).toEqual(['600516.SH', '600515.SH'])
  })

  it('缺失 range_days 的旧缓存按 1日榜处理，标签为 1日榜', () => {
    const items = [
      row({ code: '600519.SH', net_value: 2 }),
      row({ code: '600518.SH', net_value: 3 }),
    ]
    expect(dragonTigerRangeDays(items[0])).toBe(1)
    expect(dragonTigerRangeLabel(undefined)).toBe('1日榜')
    expect(dragonTigerRangeLabel(3)).toBe('3日榜')
    expect(selectTopBySymbol(items, 'net_value').map(i => i.thscode)).toEqual([
      '600518.SH', '600519.SH',
    ])
  })

  it('Top5 排序与数量：只取前 5，asc/where 生效', () => {
    const items = [1, 2, 3, 4, 5, 6, 7].map(n =>
      row({ code: `60000${n}.SH`, range_days: 1, net_value: n * 10 }),
    )
    const top = selectTopBySymbol(items, 'net_value', { limit: 5 })
    expect(top).toHaveLength(5)
    expect(top.map(i => i.net_value)).toEqual([70, 60, 50, 40, 30])

    const sell = selectTopBySymbol(items, 'net_value', {
      limit: 5, asc: true, where: i => (i.net_value ?? 0) < 35,
    })
    expect(sell.map(i => i.net_value)).toEqual([10, 20, 30])
  })

  it('同一榜期内重复 symbol 也会去重', () => {
    const items = [
      row({ code: '600410.SH', range_days: 1, net_value: 5 }),
      row({ code: '600410.SH', range_days: 1, net_value: 8 }),
      row({ code: '600411.SH', range_days: 1, net_value: 6 }),
    ]
    const top = selectTopBySymbol(items, 'net_value')
    expect(top.map(i => i.thscode)).toEqual(['600410.SH', '600411.SH'])
    expect(top[0].net_value).toBe(8)
  })
})

describe('summarizeDragonTiger', () => {
  it('按代码去重计数，并分榜期统计条数与只数', () => {
    const items = [
      row({ code: '600410.SH', range_days: 1, net_value: 1 }),
      row({ code: '600410.SH', range_days: 3, net_value: 2 }),
      row({ code: '000888.SZ', range_days: 1, net_value: 3 }),
      row({ code: '000888.SZ', range_days: 3, net_value: 4 }),
      row({ code: '002364.SZ', range_days: 1, net_value: 5 }),
    ]
    const s = summarizeDragonTiger(items)
    expect(s.rows).toBe(5)
    expect(s.uniqueSymbols).toBe(3)
    expect(s.byRange).toEqual([
      { rangeDays: 1, rows: 3, symbols: 3 },
      { rangeDays: 3, rows: 2, symbols: 2 },
    ])
  })
})
