// @vitest-environment node
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  cnDateAddDays, cnDateAddMonths, cnDateFromUtc, cnDateString, cnDateTime,
  cnDateTimeFromUtc, cnEpochToMonthDayTime,
  cnHHMM, cnMMDDHHMM, cnMMDDHHMMSS, cnTimeParts, fmtBigNum,
  formatLogTime, formatScheduleDatePart, formatScheduleTimePart, isToday,
} from './format'

// 后端自选 added_at 是 datetime.utcnow() 写入的 naive UTC 串 (无 Z 后缀)。
// 若按 JS 默认的本地时区解析, 非北京时区会显示错日; 北京时间 00:00-08:00 加入的
// 记录则会被显示成前一天。以下用例在任何时区的机器上都必须通过。
describe('cnDateTimeFromUtc: naive UTC 串 → 北京时间', () => {
  it('跨 UTC 日界: 北京凌晨加入的不能显示成前一天', () => {
    // UTC 09-18 20:30 = 北京 09-19 04:30
    expect(cnDateTimeFromUtc('2026-09-18T20:30:00')).toBe('2026-09-19 04:30:00')
  })

  it('常规时段换算 (+8 小时)', () => {
    expect(cnDateTimeFromUtc('2026-09-19T03:21:07')).toBe('2026-09-19 11:21:07')
  })

  it('北京午夜显示 00:00 而非 24:00', () => {
    expect(cnDateTimeFromUtc('2026-09-18T16:00:00')).toBe('2026-09-19 00:00:00')
  })

  it('已带时区标记的串按原语义解析', () => {
    expect(cnDateTimeFromUtc('2026-09-18T20:30:00Z')).toBe('2026-09-19 04:30:00')
    expect(cnDateTimeFromUtc('2026-09-19T04:30:00+08:00')).toBe('2026-09-19 04:30:00')
  })

  it('空值与非法值返回空串 (不抛异常、不产生 Invalid Date)', () => {
    for (const v of ['', '   ', null, undefined, 'garbage', 'not-a-date']) {
      expect(cnDateTimeFromUtc(v)).toBe('')
    }
  })
})

describe('fmtBigNum: 正负数各档位与边界', () => {
  it('正数各档位保持不变', () => {
    expect(fmtBigNum(2_500_000_000_000)).toBe('2.50万亿')
    expect(fmtBigNum(2_500_000_000)).toBe('25.00亿')
    expect(fmtBigNum(50_000)).toBe('5万')
    expect(fmtBigNum(999)).toBe('999')
    expect(fmtBigNum(0)).toBe('0')
  })

  it('负数按绝对值缩放并前置负号 (旧实现直接吐原始长数字)', () => {
    expect(fmtBigNum(-2_500_000_000_000)).toBe('-2.50万亿')
    expect(fmtBigNum(-2_500_000_000)).toBe('-25.00亿')
    expect(fmtBigNum(-50_000)).toBe('-5万')
    expect(fmtBigNum(-999)).toBe('-999')
  })

  it('档位边界: 正负两端同口径', () => {
    for (const sign of [1, -1]) {
      const p = sign < 0 ? '-' : ''
      expect(fmtBigNum(sign * 1_000_000_000_000)).toBe(`${p}1.00万亿`)
      expect(fmtBigNum(sign * 1_000_000_000_000 - sign)).toBe(`${p}${(999_999_999_999 / 100_000_000).toFixed(2)}亿`)
      expect(fmtBigNum(sign * 100_000_000)).toBe(`${p}1.00亿`)
      expect(fmtBigNum(sign * 99_999_999)).toBe(`${p}${(99_999_999 / 10_000).toFixed(0)}万`)
      expect(fmtBigNum(sign * 10_000)).toBe(`${p}1万`)
      expect(fmtBigNum(sign * 9_999)).toBe(`${p}9999`)
    }
  })

  it('小数与非法值', () => {
    expect(fmtBigNum(12_345.6)).toBe('1万')
    expect(fmtBigNum(-12_345.6)).toBe('-1万')
    expect(fmtBigNum(-0.4)).toBe('-0')
    expect(fmtBigNum(Number.NaN)).toBe('—')
    expect(fmtBigNum(null)).toBe('—')
    expect(fmtBigNum(undefined)).toBe('—')
  })
})

describe('日历加减与完整北京日期时间', () => {
  it('cnDateAddDays: 跨年/跨月自然日算术（不经过本地时区）', () => {
    expect(cnDateAddDays('2026-12-31', 1)).toBe('2027-01-01')
    expect(cnDateAddDays('2026-01-01', -1)).toBe('2025-12-31')
    expect(cnDateAddDays('2024-02-28', 1)).toBe('2024-02-29')
  })

  it('cnDateAddMonths: 月末钳到目标月最后一天', () => {
    expect(cnDateAddMonths('2026-01-31', 1)).toBe('2026-02-28')
    expect(cnDateAddMonths('2024-01-31', 1)).toBe('2024-02-29')
    expect(cnDateAddMonths('2026-03-31', -1)).toBe('2026-02-28')
    expect(cnDateAddMonths('2026-12-15', -3)).toBe('2026-09-15')
  })

  it('cnDateTime: 任意瞬间 → 北京 YYYY-MM-DD HH:mm:ss', () => {
    expect(cnDateTime('2026-12-15T16:30:00Z')).toBe('2026-12-16 00:30:00')
    expect(cnDateTime('2026-12-15T12:00:00+08:00')).toBe('2026-12-15 12:00:00')
    expect(cnDateTime(null)).toBe('')
  })
})

describe('北京时间墙钟 helper: 不依赖运行环境本地时区', () => {
  it('cnTimeParts/cnDateString/cnHHMM: UTC 16:30 是北京次日 00:30', () => {
    const d = new Date('2026-12-15T16:30:00Z')
    expect(cnTimeParts(d)).toMatchObject({
      year: 2026, month: 12, day: 16, hour: 0, minute: 30, second: 0,
    })
    expect(cnDateString(d)).toBe('2026-12-16')
    expect(cnHHMM(d)).toBe('00:30')
    // naive 串按 UTC 解析 (与 cnDateFromUtc 口径一致)
    expect(cnDateString('2026-12-15T16:30:00')).toBe('2026-12-16')
    expect(cnDateFromUtc('2026-12-15T16:30:00')).toBe('2026-12-16')
  })

  it('带偏移的 ISO 保持原瞬间, 输出北京墙钟', () => {
    expect(cnDateString('2026-12-16T00:30:00+08:00')).toBe('2026-12-16')
    expect(cnHHMM('2026-12-16T00:30:00+08:00')).toBe('00:30')
    expect(cnMMDDHHMM('2026-11-18T17:04:56+08:00')).toBe('11-18 17:04')
    expect(cnMMDDHHMM('2026-11-18T16:44:45Z')).toBe('11-19 00:44')
    expect(cnMMDDHHMMSS('2026-12-15T02:03:04Z')).toBe('12-15 10:03:04')
  })

  it('epoch 毫秒 / 非法值', () => {
    expect(cnEpochToMonthDayTime(Date.UTC(2026, 11, 15, 12, 4, 0))).toBe('12/15 20:04')
    expect(cnEpochToMonthDayTime(Date.UTC(2026, 11, 28, 16, 0, 0))).toBe('12/29 00:00')
    for (const v of [null, undefined, Number.NaN, Number.POSITIVE_INFINITY]) {
      expect(cnEpochToMonthDayTime(v)).toBe('')
    }
    for (const v of ['', 'garbage', null, undefined, new Date('bad')]) {
      expect(cnTimeParts(v)).toBeNull()
      expect(cnDateString(v)).toBe('')
      expect(cnHHMM(v)).toBe('')
      expect(cnMMDDHHMM(v)).toBe('')
      expect(cnMMDDHHMMSS(v)).toBe('')
    }
  })

  it('Data 页调度/日志时间 helper 固定 Asia/Shanghai, 非法输入不产生 NaN/Invalid Date', () => {
    const utcMidnightCross = '2026-12-15T16:30:00Z'
    expect(formatScheduleDatePart(utcMidnightCross)).toBe('12-16')
    expect(formatScheduleTimePart(utcMidnightCross)).toBe('00:30')
    expect(formatLogTime('2026-12-15T16:30:05Z')).toBe('00:30:05')
    for (const v of ['', 'garbage']) {
      expect(formatScheduleDatePart(v)).toBe('')
      expect(formatScheduleTimePart(v)).toBe('')
      expect(formatLogTime(v)).toBe('')
      expect(isToday(v)).toBe(false)
    }
  })
})

describe('isToday: 按北京日期比较', () => {
  afterEach(() => vi.useRealTimers())

  it('UTC 16:30 = 北京次日 00:30, 同日 UTC 15:59 属北京前一天', () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-12-15T16:30:00Z'))
    expect(isToday('2026-12-15T16:30:00Z')).toBe(true)
    expect(isToday('2026-12-15T15:59:59Z')).toBe(false)
    expect(isToday('2026-12-16T00:00:00+08:00')).toBe(true)
  })
})
