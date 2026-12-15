// @vitest-environment jsdom
/** 监控通知涨跌幅：>0 bull、<0 bear、0 中性 muted（不再用 danger）。 */
import { describe, expect, it } from 'vitest'
import { alertPctTone } from './AlertToast'

describe('alertPctTone', () => {
  it('上涨用 bull，且方向 up', () => {
    expect(alertPctTone(1.23)).toEqual({ className: 'text-bull', trend: 'up' })
  })

  it('下跌用 bear，且方向 down', () => {
    expect(alertPctTone(-2.5)).toEqual({ className: 'text-bear', trend: 'down' })
  })

  it('0 涨跌用中性 muted，方向 flat（不误判为上涨）', () => {
    expect(alertPctTone(0)).toEqual({ className: 'text-muted', trend: 'flat' })
  })
})
