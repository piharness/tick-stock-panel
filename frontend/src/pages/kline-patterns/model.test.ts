import { describe, expect, it } from 'vitest'
import type { K3Cell, K3Pattern, K3Snapshot } from '@/lib/api'
import {
  allRows,
  buildingLists,
  chipBandLabel,
  chipStatOf,
  costBp,
  costPp,
  filterRows,
  fmtAmountYi,
  fmtExc,
  fmtTurnover,
  hasStockConflict,
  latestSignalOf,
  overview,
  reasonLabel,
  sortRows,
  sortRowsByChip,
  stockRows,
  toneOf,
  volumeLabel,
  type K3Row,
} from './model'

function cell(partial: Partial<K3Cell> = {}): K3Cell {
  return {
    n: 0, days: 0, stocks: 0, mean: null, median: null, t: null,
    half1: null, half2: null, delta: null, wm: [null], wn: [0],
    baseline: null, recent_small: false, usage: 'watch', ...partial,
  }
}

function row(code: string, cn: string, family: K3Pattern['family'], c: Partial<K3Cell>): K3Row {
  return {
    pattern: { code, cn, family, definition: `${cn}定义`, boards: {} },
    cell: cell(c),
  }
}

const rows: K3Row[] = [
  row('g_143', '小阳-大阴-小阴', 'grammar', {
    n: 12, days: 8, mean: 0.002, delta: 0.001, usage: 'buy', recent_small: true,
    baseline: { n: 80000, days: 4000, mean: 0.0015, median: 0, t: 3.5, pos_cycles: 7, n_cycles: 7, state_mean: 0.002, state_days: 900, history_small: false },
  }),
  row('red_three_soldiers', '红三兵', 'classic', {
    n: 0, usage: 'avoid',
    baseline: { n: 42000, days: 4400, mean: -0.009, median: -0.007, t: -13, pos_cycles: 0, n_cycles: 7, state_mean: -0.004, state_days: 800, history_small: false },
  }),
  row('morning_star_gap', '早晨之星(跳空)', 'classic', {
    n: 7, days: 5, mean: 0.03, delta: -0.02, usage: 'buy', recent_small: true,
    baseline: { n: 409, days: 259, mean: 0.006, median: 0.002, t: 1.5, pos_cycles: 2, n_cycles: 7, state_mean: 0.01, state_days: 100, history_small: true },
  }),
  row('dir_DDD', '阴-阴-阴', 'vocab', {
    n: 4, days: 3, mean: -0.005, delta: -0.003, usage: 'avoid', recent_small: true,
  }),
]

describe('kline-patterns model', () => {
  it('filterRows: 范围 / 家族 / 搜索', () => {
    expect(filterRows(rows, { scope: 'recent_small' })).toHaveLength(3)
    expect(filterRows(rows, { scope: 'history_small' })).toHaveLength(1)
    expect(filterRows(rows, { family: 'classic' })).toHaveLength(2)
    expect(filterRows(rows, { query: '红三兵' })).toHaveLength(1)
    expect(filterRows(rows, { query: 'g_143' })).toHaveLength(1)
  })

  it('sortRows: 空值永远沉底且方向不翻转空的顺序', () => {
    const asc = sortRows(rows, 'mean', 'asc')
    expect(asc[0].pattern.code).toBe('dir_DDD')
    expect(asc[asc.length - 1].pattern.code).toBe('red_three_soldiers')
    const desc = sortRows(rows, 'mean', 'desc')
    expect(desc[0].pattern.code).toBe('morning_star_gap')
    expect(desc[desc.length - 1].pattern.code).toBe('red_three_soldiers')
  })

  it('overview 与 buildingLists: 用法互斥、回避按最负在前', () => {
    const o = overview(rows)
    expect(o).toMatchObject({ total: 4, active: 3, recentSmall: 3, historySmall: 1, buy: 2, turn: 0, avoid: 2, watch: 0 })
    const b = buildingLists(rows)
    expect(b.buy.map(r => r.pattern.code)).toEqual(['morning_star_gap', 'g_143'])
    expect(b.avoid.map(r => r.pattern.code)).toEqual(['red_three_soldiers', 'dir_DDD'])
  })

  it('allRows 按板块/持有期取格子，缺失返回空', () => {
    const snap = {
      patterns: [{
        code: 'x', cn: 'x', family: 'classic', definition: '',
        boards: { '0': { horizons: { '5': cell({ n: 1 }) } } },
      }],
      latest_signals: { x: { '0': { count: 2, examples: [{ symbol: '000001.SZ', name: '样例' }] } } },
    } as unknown as K3Snapshot
    expect(allRows(snap, 0, 5)).toHaveLength(1)
    expect(allRows(snap, 0, 20)).toHaveLength(0)
    expect(allRows(snap, 1, 5)).toHaveLength(0)
    expect(latestSignalOf(snap, 'x', 0)?.count).toBe(2)
    expect(latestSignalOf(snap, 'x', 1)).toBeNull()
  })

  it('筹码档：标签、当前档统计与排序（缺基线/缺档不补 0、空值沉底）', () => {
    expect(chipBandLabel('mid')).toBe('中性')
    expect(chipBandLabel('ice')).toBe('冰点')
    expect(chipBandLabel(null)).toBe('—')
    expect(chipBandLabel('custom')).toBe('custom')
    const withChip = row('a', '甲', 'classic', {
      baseline: {
        n: 1000, days: 500, mean: 0.001, median: 0, t: 1, pos_cycles: 3, n_cycles: 7,
        state_mean: 0.002, state_days: 100, history_small: false,
        chip_band: 'mid', chips: { ice: [-0.006, 389, 4925, -1.75, 0, 4], mid: [0.0045, 416, 4626, 1.36, 5, 7] },
        state_chip: [0.0108, 192, 2694, 2.04],
      },
    })
    const noBand = row('b', '乙', 'classic', {
      baseline: {
        n: 1000, days: 500, mean: 0.001, median: 0, t: 1, pos_cycles: 3, n_cycles: 7,
        state_mean: 0.002, state_days: 100, history_small: false, chip_band: 'ice', chips: {},
      },
    })
    const noBase = row('c', '丙', 'classic', {})
    expect(chipStatOf(withChip)).toEqual([0.0045, 416, 4626, 1.36, 5, 7])
    expect(chipStatOf(noBase)).toBeNull()
    expect(chipStatOf(noBand)).toBeNull()
    for (const dir of ['desc', 'asc'] as const) {
      const out = sortRowsByChip([noBase, noBand, withChip], dir)
      expect(out[0].pattern.code).toBe('a')
      expect(out.slice(1).every(r => chipStatOf(r) == null)).toBe(true)
    }
  })

  it('stockRows：股票为行，合并多组合/多类信号，去重并带行情；老快照回退 examples', () => {
    const snap = {
      patterns: [
        {
          code: 'p_buy', cn: '买点组合', family: 'classic', definition: '买点定义',
          boards: { '0': { horizons: { '5': cell({ usage: 'buy', n: 10 }) } } },
        },
        {
          code: 'p_avoid', cn: '回避组合', family: 'classic', definition: '回避定义',
          boards: { '0': { horizons: { '5': cell({ usage: 'avoid', n: 10 }) } } },
        },
        {
          code: 'p_watch', cn: '观察组合', family: 'classic', definition: '观察定义',
          boards: { '0': { horizons: { '5': cell({ usage: 'watch', n: 0 }) } } },
        },
      ],
      latest_signals: {
        p_buy: { '0': { count: 2, examples: [{ symbol: '000001.SZ', name: '甲' }, { symbol: '000002.SZ', name: '乙' }], symbols: ['000001.SZ', '000002.SZ'] } },
        p_avoid: { '0': { count: 1, examples: [{ symbol: '000001.SZ', name: '甲' }], symbols: ['000001.SZ'] } },
        p_watch: { '0': { count: 1, examples: [{ symbol: '000003.SZ', name: '丙' }] } },
      },
      latest_quotes: {
        '000001.SZ': { name: '甲', board: 0, close: 10.5, change_pct: 0.02, amount_yi: 12.3, turnover_rate: 3.2, volume_class: 'peak' },
      },
    } as unknown as K3Snapshot
    const rows = stockRows(snap, 0, 5)
    expect(rows.map(r => r.symbol)).toEqual(['000001.SZ', '000002.SZ'])
    // watch 组合不进入股票池
    expect(rows.some(r => r.symbol === '000003.SZ')).toBe(false)
    const a = rows.find(r => r.symbol === '000001.SZ')!
    expect(a.name).toBe('甲')
    expect(a.close).toBe(10.5)
    expect(a.amountYi).toBe(12.3)
    expect(a.volClass).toBe('peak')
    expect(a.buy.map(p => p.code)).toEqual(['p_buy'])
    expect(a.avoid.map(p => p.code)).toEqual(['p_avoid'])
    expect(hasStockConflict(a)).toBe(true)
    const b = rows.find(r => r.symbol === '000002.SZ')!
    expect(b.name).toBe('乙')          // 无行情快照时回退 examples 名称
    expect(b.close).toBeNull()          // 缺失不补 0
    expect(b.volClass).toBeNull()
    expect(b.buy.map(p => p.code)).toEqual(['p_buy'])
    expect(hasStockConflict(b)).toBe(false)
    // 无 symbols 的旧快照走 examples
    const old = { ...snap, latest_signals: { p_buy: { '0': { count: 1, examples: [{ symbol: '000004.SZ', name: '丁' }] } } } }
    expect(stockRows(old as unknown as K3Snapshot, 0, 5).map(r => r.symbol)).toEqual(['000004.SZ'])
  })

  it('格式与颜色语义：空值 —，正负走 bull/bear，成本从 cost_rt 派生', () => {
    expect(fmtExc(null)).toBe('—')
    expect(fmtExc(0.00123)).toBe('+0.12%')
    expect(fmtExc(-0.009)).toBe('-0.90%')
    expect(toneOf(0.1)).toBe('text-bull')
    expect(toneOf(-0.1)).toBe('text-bear')
    expect(toneOf(null)).toBe('text-muted')
    expect(costBp(0.0015)).toBe('15bp')
    expect(costPp(0.0015)).toBe('0.15pp')
    expect(costBp(0.002)).toBe('20bp')
    expect(reasonLabel('baseline_missing')).toBe('基线缺失')
    expect(reasonLabel('baseline_overlap')).toBe('基线重叠被拒')
    expect(reasonLabel(undefined)).toBe('—')
    expect(fmtAmountYi(12.5)).toBe('12.50亿')
    expect(fmtAmountYi(123.4)).toBe('123亿')
    expect(fmtAmountYi(null)).toBe('—')
    expect(fmtTurnover(3.2)).toBe('3.20%')
    expect(fmtTurnover(undefined)).toBe('—')
    expect(volumeLabel('up')).toBe('放量递增')
    expect(volumeLabel('peak')).toBe('先放后缩')
    expect(volumeLabel(null)).toBe('—')
    expect(volumeLabel('unknown')).toBe('unknown')
  })
})
