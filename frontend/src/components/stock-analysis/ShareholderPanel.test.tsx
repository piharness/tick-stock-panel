// @vitest-environment node
/** 股东户数变化率是非价格指标：不用 bull/bear 价格色，0 中性且不带 +。 */
import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import type { ShareholderProfile } from '@/lib/api'
import { ShareholderPanel } from './ShareholderPanel'

function profile(chgQ: number | null, chgYoy: number | null): ShareholderProfile {
  return {
    symbol: '600000.SH',
    available: true,
    reason: null,
    holder: {
      latest: {
        period_end: '2026-09-30',
        notice_date: null,
        holder_num: 123_456,
        chg_q: chgQ,
        chg_yoy: chgYoy,
        avg_mcap: 12.3,
        pct_yoy: 0.5,
      },
      trend: [],
      percentile_basis: '同报告期全市场',
    },
    top_float: { period_end: null, rows: [], org_ratio: null },
    lift: [],
    pressure: {
      turnover_pct: null,
      holder_pct: null,
      as_of: '2026-12-15',
      turnover_window: 20,
      quadrant: { key: null, label: '', stats: null, all: null },
      stats_meta: null,
    },
  }
}

describe('ShareholderPanel 户数变化率颜色', () => {
  it('户数增加用 warning、减少用 accent，不用 bull/bear', () => {
    const up = renderToStaticMarkup(<ShareholderPanel data={profile(0.12, -0.08)} loading={false} error={false} />)
    expect(up).toContain('text-warning">+12.0%')
    expect(up).toContain('text-accent">-8.0%')
    expect(up).not.toContain('text-bull')
    expect(up).not.toContain('text-bear')
  })

  it('变化为 0 时中性 muted，且不带 + 号', () => {
    const flat = renderToStaticMarkup(<ShareholderPanel data={profile(0, 0)} loading={false} error={false} />)
    expect(flat).toContain('text-muted">0.0%')
    expect(flat).not.toContain('+0.0%')
    expect(flat).not.toContain('text-bull')
    expect(flat).not.toContain('text-bear')
  })
})
