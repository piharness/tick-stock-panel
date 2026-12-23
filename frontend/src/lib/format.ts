// 数字 / 价格 / 涨跌幅 格式化(§6.0.2 等宽数字)

/**
 * 原始 bp 值（已经是 bp 单位，不再乘 100）：+650.6 / -753.3。
 * 与 fmtPct 的区别：fmtPct 吃小数比例（0.0366 → +3.66%），本函数吃 bp。
 */
export function fmtBp(v: number | null | undefined, digits = 1): string {
  if (v == null || Number.isNaN(v)) return '—'
  return `${v > 0 ? '+' : ''}${v.toFixed(digits)}`
}

/**
 * 百分点值（已经是 % 单位，不再乘 100）：90 → 90.0%。
 * 与 fmtPct 的区别：fmtPct 吃小数比例（0.9 → +90.0%），本函数吃百分点。
 */
export function fmtPctPoint(v: number | null | undefined, digits = 1): string {
  if (v == null || Number.isNaN(v)) return '—'
  return `${v.toFixed(digits)}%`
}

/**
 * 百分点差（已经是百分点单位，带符号）：+3.0pp。
 * 与 fmtPctPoint 的区别：显式 pp 单位，用于两个百分比之差（毛利率同比、增速加速度）。
 */
export function fmtPp(v: number | null | undefined, digits = 1): string {
  if (v == null || Number.isNaN(v)) return '—'
  return `${v > 0 ? '+' : ''}${v.toFixed(digits)}pp`
}

export function fmtPrice(v: number | null | undefined, digits = 2): string {
  if (v == null || Number.isNaN(v)) return '—'
  return v.toFixed(digits)
}

export function fmtPct(v: number | null | undefined, digits = 2): string {
  if (v == null || Number.isNaN(v)) return '—'
  const sign = v > 0 ? '+' : ''
  return `${sign}${(v * 100).toFixed(digits)}%`
}

export function fmtVolume(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return '—'
  const sign = v < 0 ? '-' : ''
  const a = Math.abs(v)
  if (a >= 1e8) return `${sign}${(a / 1e8).toFixed(2)}亿`
  if (a >= 1e4) return `${sign}${(a / 1e4).toFixed(2)}万`
  return v.toFixed(0)
}

// A 股语义色:红涨绿跌 → 仅用于价格相关元素
export function priceColorClass(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v) || v === 0) return 'text-muted'
  return v > 0 ? 'text-bull' : 'text-bear'
}

export function fmtBigNum(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return '—'
  // 按绝对值判定档位并缩放, 再补回负号; 正数行为与旧实现完全一致
  const sign = v < 0 ? '-' : ''
  const a = Math.abs(v)
  if (a >= 1_000_000_000_000) return `${sign}${(a / 1_000_000_000_000).toFixed(2)}万亿`
  if (a >= 100_000_000) return `${sign}${(a / 100_000_000).toFixed(2)}亿`
  if (a >= 10_000) return `${sign}${(a / 10_000).toFixed(0)}万`
  return v.toFixed(0)
}

export function fmtDate(s: string | Date | null | undefined): string {
  if (s == null) return '—'
  const d = typeof s === 'string' ? new Date(s) : s
  if (isNaN(d.getTime())) return String(s)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

/**
 * 后端 naive UTC ISO 串 → 北京时间串; 空/非法返回 ''。
 *
 * 不能走 fmtDate: 后端落盘的这类时间戳无 Z 后缀, JS 会把它按**本地时区**解析 ——
 * 非北京时区 (CI 的 UTC、欧美用户) 会显示错日, 北京时区则会把北京时间 00:00-08:00
 * 的记录显示成前一天。必须显式按 UTC 解析再按 Asia/Shanghai 渲染。
 *
 * 与 kline.ts 的 cnToday/cnNowHHMM 分工不同: 那两个处理「当前时刻」, 这里处理任意时间戳。
 */
// options 固定, 提到模块级复用: 构造 Intl.DateTimeFormat 约 47µs, 而本函数会在排序
// 比较里被调用 O(n·log n) 次。
const CN_DATE_TIME = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit',
  hourCycle: 'h23',
})
const CN_DATE = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric', month: '2-digit', day: '2-digit',
})

/** naive UTC 串 → Date; 空/非法返回 null。naive 串按 UTC 解析, 已带偏移的保持原样。 */
function parseUtcNaive(utcIso: string | null | undefined): Date | null {
  const raw = String(utcIso ?? '').trim()
  if (!raw) return null
  const d = new Date(/(?:Z|[+-]\d{2}:?\d{2})$/i.test(raw) ? raw : `${raw}Z`)
  return isNaN(d.getTime()) ? null : d
}

/** naive UTC ISO 串 → 北京日期 'YYYY-MM-DD'; 空/非法返回 ''。 */
export function cnDateFromUtc(utcIso: string | null | undefined): string {
  const d = parseUtcNaive(utcIso)
  return d ? CN_DATE.format(d) : ''
}

/** naive UTC ISO 串 → 北京日期时间 'YYYY-MM-DD HH:mm:ss'; 空/非法返回 ''。 */
export function cnDateTimeFromUtc(utcIso: string | null | undefined): string {
  const d = parseUtcNaive(utcIso)
  if (!d) return ''
  const parts = CN_DATE_TIME.formatToParts(d)
  const pick = (type: string) => parts.find(p => p.type === type)?.value ?? ''
  return `${pick('year')}-${pick('month')}-${pick('day')} ${pick('hour')}:${pick('minute')}:${pick('second')}`
}

// ===== 北京时间墙钟 (Asia/Shanghai, 不依赖浏览器/运行环境本地时区) =====

const pad2 = (n: number) => String(n).padStart(2, '0')

export interface CnTimeParts {
  year: number
  month: number
  day: number
  hour: number
  minute: number
  second: number
}

/**
 * 任意瞬间 → 北京时间墙钟字段。
 * 输入: Date(瞬间) / 带偏移 ISO / naive UTC 串(无偏移, 按 UTC 解析); 空/非法返回 null。
 */
export function cnTimeParts(value: Date | string | null | undefined): CnTimeParts | null {
  const d = value instanceof Date ? (isNaN(value.getTime()) ? null : value) : parseUtcNaive(value)
  if (!d) return null
  const parts = CN_DATE_TIME.formatToParts(d)
  const pick = (type: string) => Number(parts.find(p => p.type === type)?.value ?? NaN)
  const result = {
    year: pick('year'), month: pick('month'), day: pick('day'),
    hour: pick('hour'), minute: pick('minute'), second: pick('second'),
  }
  return Number.isFinite(result.year) && Number.isFinite(result.hour) ? result : null
}

/** 北京时间日期 'YYYY-MM-DD' (Date 为瞬间); 非法返回 ''。 */
export function cnDateString(value: Date | string | null | undefined): string {
  const p = cnTimeParts(value)
  return p ? `${p.year}-${pad2(p.month)}-${pad2(p.day)}` : ''
}

/**
 * 'YYYY-MM-DD' 加减自然日（纯日历算术，不经过本地时区）。
 * 默认日期范围/回测窗口的「今天」一律用 cnDateString(new Date()) 取北京今天，
 * 再用本函数回推，避免 toISOString().slice(0,10) 在北京 00:00–08:00 得到 UTC 昨天。
 */
export function cnDateAddDays(dateStr: string, days: number): string {
  const d = new Date(`${dateStr}T00:00:00Z`)
  if (isNaN(d.getTime())) return dateStr
  d.setUTCDate(d.getUTCDate() + days)
  return d.toISOString().slice(0, 10)
}

/** 'YYYY-MM-DD' 加减自然月（日对日，月末钳到目标月最后一天，UTC 日历算术）。 */
export function cnDateAddMonths(dateStr: string, months: number): string {
  const d = new Date(`${dateStr}T00:00:00Z`)
  if (isNaN(d.getTime())) return dateStr
  const day = d.getUTCDate()
  d.setUTCDate(1)
  d.setUTCMonth(d.getUTCMonth() + months)
  const lastDay = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 0)).getUTCDate()
  d.setUTCDate(Math.min(day, lastDay))
  return d.toISOString().slice(0, 10)
}

/** 北京时间时刻 'HH:mm'; 空/非法返回 ''。 */
export function cnHHMM(value: Date | string | null | undefined): string {
  const p = cnTimeParts(value)
  return p ? `${pad2(p.hour)}:${pad2(p.minute)}` : ''
}

/** 北京时间 'MM-DD HH:mm'; 空/非法返回 ''。 */
export function cnMMDDHHMM(value: Date | string | null | undefined): string {
  const p = cnTimeParts(value)
  return p ? `${pad2(p.month)}-${pad2(p.day)} ${pad2(p.hour)}:${pad2(p.minute)}` : ''
}

/** 北京时间 'MM-DD HH:mm:ss'; 空/非法返回 ''。 */
export function cnMMDDHHMMSS(value: Date | string | null | undefined): string {
  const p = cnTimeParts(value)
  return p ? `${pad2(p.month)}-${pad2(p.day)} ${pad2(p.hour)}:${pad2(p.minute)}:${pad2(p.second)}` : ''
}

/** 任意瞬间/时间串 → 北京时间 'YYYY-MM-DD HH:mm:ss'; 空/非法返回 ''。 */
export function cnDateTime(value: Date | string | null | undefined): string {
  const p = cnTimeParts(value)
  return p ? `${p.year}-${pad2(p.month)}-${pad2(p.day)} ${pad2(p.hour)}:${pad2(p.minute)}:${pad2(p.second)}` : ''
}

/** epoch 毫秒 → 北京时间 'MM/DD HH:mm' (监控触发条原展示格式); 空/非法返回 ''。 */
export function cnEpochToMonthDayTime(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms)) return ''
  const p = cnTimeParts(new Date(ms))
  return p ? `${pad2(p.month)}/${pad2(p.day)} ${pad2(p.hour)}:${pad2(p.minute)}` : ''
}

// ===== Data 页面工具函数 =====

export function formatNumber(n: number): string {
  if (n >= 100_000_000) return `${(n / 100_000_000).toFixed(1)}亿`
  if (n >= 10_000) return `${(n / 10_000).toFixed(1)}万`
  return n.toLocaleString()
}

export function formatDuration(seconds: number): string {
  if (seconds < 60) return `${seconds}s`
  const m = Math.floor(seconds / 60)
  const s = seconds % 60
  if (m < 60) return s > 0 ? `${m}m ${s}s` : `${m}m`
  const h = Math.floor(m / 60)
  const rm = m % 60
  return rm > 0 ? `${h}h ${rm}m` : `${h}h`
}

export function formatScheduleDatePart(iso: string): string {
  const p = cnTimeParts(iso)
  return p ? `${pad2(p.month)}-${pad2(p.day)}` : ''
}

export function formatScheduleTimePart(iso: string): string {
  const p = cnTimeParts(iso)
  return p ? `${pad2(p.hour)}:${pad2(p.minute)}` : ''
}

export function isToday(iso: string): boolean {
  const p = cnTimeParts(iso)
  const n = cnTimeParts(new Date())
  return !!p && !!n && p.year === n.year && p.month === n.month && p.day === n.day
}

export function formatLogTime(iso: string): string {
  const p = cnTimeParts(iso)
  return p ? `${pad2(p.hour)}:${pad2(p.minute)}:${pad2(p.second)}` : ''
}

/**
 * 扩展数据列数字格式化 — 千分位逗号 + 单位换算 + 小数位。
 * 供自选/策略列表的扩展数据 number 单元格统一调用。
 *
 * opts:
 *   - thousandSeparator: true 则加英文逗号(1,234,567)
 *   - unitConvert: 'none'(默认不换算) / 'wan'(÷1e4 加"万") / 'yi'(÷1e8 加"亿") / 'auto'(≥1e8用亿, ≥1e4用万)
 *   - unitDecimals: 换算后保留小数位(默认 2); unitConvert=none 时此值仅控制原值小数位
 */
export function formatExtNumber(
  val: number,
  opts: { thousandSeparator?: boolean; unitConvert?: 'none' | 'wan' | 'yi' | 'auto'; unitDecimals?: number } = {},
): string {
  const { thousandSeparator, unitConvert = 'none', unitDecimals } = opts
  if (!Number.isFinite(val)) return '—'

  let n = val
  let suffix = ''
  let decimals = unitDecimals ?? 2

  if (unitConvert === 'wan') {
    n = val / 1e4
    suffix = '万'
  } else if (unitConvert === 'yi') {
    n = val / 1e8
    suffix = '亿'
  } else if (unitConvert === 'auto') {
    const abs = Math.abs(val)
    if (abs >= 1e8) { n = val / 1e8; suffix = '亿' }
    else if (abs >= 1e4) { n = val / 1e4; suffix = '万' }
    else { decimals = unitDecimals ?? 0 }
  } else {
    // none: 整数不带小数, 小数保留原精度(最多 4 位去尾零)
    decimals = unitDecimals ?? (Number.isInteger(val) ? 0 : 4)
  }

  // toFixed 后去尾零(none 模式下小数原精度场景)
  let str = n.toFixed(decimals)
  if (unitConvert === 'none' && !unitDecimals && !Number.isInteger(val)) {
    // 去掉 toFixed(4) 产生的尾零, 如 1.2300 → 1.23
    str = String(Number(str))
  }

  // 千分位逗号(仅整数部分)
  if (thousandSeparator) {
    const [intPart, fracPart] = str.split('.')
    const grouped = intPart.replace(/\B(?=(\d{3})+(?!\d))/g, ',')
    str = fracPart != null ? `${grouped}.${fracPart}` : grouped
  }

  return str + suffix
}
