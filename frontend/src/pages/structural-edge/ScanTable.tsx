/**
 * 行业 ETF 判定矩阵 —— 今日扫描与历史回放共用同一张表。
 *
 * 为什么要抽出来：单日回放如果另写一份表格/判定文案，就会产生「今天说四条全过、
 * 回放说候选」的第二套口径。这里只做展示，判定字段仍来自 analysis/etf_watch.py 的 scan。
 *
 * 2026-12 改成「四条判据 × 行业」的过/不过矩阵（原版是 7 列文字表）：
 *   原表把「位置 / 形态 / 容量」摊成数字列、判定压成一列 Tag、理由再写一列散文 ——
 *   读者要自己把三处对上才知道「这个行业是被哪条挡住的」。矩阵把这四件事并成四列，
 *   每格 = 一个点 + 驱动它的那个数，于是「今天挡人的是哪条」变成扫一列的事。
 *
 * 点的语义沿用全站：蓝点 = 过（达标），灰点 = 不过，红点 = 硬阻断（F1 跌破 −50%，
 * 规则是「不买不加」，不是「还没跌到位」——这两件事在 §不买清单里是分开写的）。
 */
import type { ReactNode } from 'react'
import type { EtfWatchIndustry, EtfWatchPayload, EtfWatchStatus } from '@/lib/api'
import { cn } from '@/lib/cn'
import { DataTable, type Col, Empty, Tag, type Tone } from './ui'

export type ScanPayload = {
  meta: Pick<EtfWatchPayload['meta'], 'thresholds' | 'vol_convention'>
  industries: EtfWatchIndustry[]
}

export const statusTone = (s: EtfWatchStatus): Tone =>
  s === 'CANDIDATE' ? 'ok' : s === 'BLOCKED_F1' ? 'danger' : s === 'BLOCKED' ? 'warn' : 'muted'

export const statusLabel: Record<EtfWatchStatus, string> = {
  CANDIDATE: '四条全过',
  BLOCKED: '区间内被排除',
  BLOCKED_F1: '回撤 >50%',
  HIGH: '高位',
  NEUTRAL: '不在区间',
}

const RANK: Record<EtfWatchStatus, number> = {
  CANDIDATE: 0, BLOCKED_F1: 1, BLOCKED: 2, HIGH: 3, NEUTRAL: 4,
}

const fmtAmt = (v: number) => (v >= 1e8 ? `${(v / 1e8).toFixed(1)} 亿` : `${(v / 1e4).toFixed(0)} 万`)
const pct = (v: number) => `${(v * 100).toFixed(1)}%`
/** 阈值文案里的整数百分比：−0.35 → "−35"（用真减号，与正文里的区间写法一致）。 */
const thPct = (v: number) => `−${Math.abs(Math.round(v * 100))}`

/**
 * 一格判据：点 = 判定，后面的数字 = 证据。
 *
 * 只给点，读者要回头翻阈值；只给数字，读者要自己比。两者并排才「一眼看出被哪条挡住」。
 * 点带 aria-label 而不是 aria-hidden：颜色不能是唯一的信息载体。
 */
function Judge({ tone, title, children }: { tone: 'ok' | 'no' | 'block'; title: string; children?: ReactNode }) {
  const label = tone === 'ok' ? '过' : tone === 'block' ? '阻断' : '不过'
  return (
    <span className="inline-flex items-center gap-1.5" title={title}>
      <span
        role="img"
        aria-label={label}
        className={cn(
          'h-[7px] w-[7px] shrink-0 rounded-full',
          // 过 = 实心蓝，阻断 = 实心红，不过 = 空心环。
          // 用「实心/空心」而不只用颜色深浅：浅色主题里 40% 的灰点几乎化进白底，
          // 一列「不过」会整列消失；空心环在两种主题下都靠形状成立，也不依赖色觉。
          tone === 'ok' ? 'bg-accent' : tone === 'block' ? 'bg-danger' : 'border border-muted/60',
        )}
      />
      {children != null && <span className="font-mono text-[11px] tabular-nums text-secondary">{children}</span>}
    </span>
  )
}

/**
 * 判定标签。与 statusLabel 只差一种情况：数据停更。
 *
 * 引擎的 qualified 把「数据停更」和「四条判据」压进了同一个布尔，于是 status 退化成
 * BLOCKED，标签会写成「区间内被排除」——与那一行的四个蓝点自相矛盾。四条全过却仍不是
 * 候选，只可能是停更（这是 qualified 的定义），所以这一支可以从判据本身推出来，不算第二套口径。
 */
function judgeLabel(x: EtfWatchIndustry): string {
  if (x.status !== 'CANDIDATE' && x.r1 && x.r2 && x.r3 && x.f6) {
    return x.stale_days != null ? `停更 ${x.stale_days}d` : '数据停更'
  }
  return statusLabel[x.status]
}

export function ScanTable({
  payload, swipeHint, emptyText = '今天没有行业进入扫描池。',
}: {
  payload: ScanPayload
  swipeHint?: boolean
  emptyText?: string
}) {
  const rows = [...payload.industries].sort(
    (a, b) => RANK[a.status] - RANK[b.status] || a.dd - b.dd,
  )
  const th = payload.meta.thresholds

  if (rows.length === 0) {
    return <Empty text={emptyText} />
  }

  // 被哪条挡住 = 按 F1 → F2 → F3 → F6 的优先级取第一条不过的（与 status 的推导同序：
  // status 只看 dd<=deep、r1，剩下的都归 BLOCKED，所以这里必须自己走一遍优先级）。
  const fails = { f1: 0, f2: 0, f3: 0, f6: 0, stale: 0 }
  for (const x of rows) {
    if (x.status === 'CANDIDATE') continue
    if (!x.r1) fails.f1 += 1
    else if (!x.r2) fails.f2 += 1
    else if (!x.r3) fails.f3 += 1
    else if (!x.f6) fails.f6 += 1
    else fails.stale += 1
  }
  const passed = rows.filter(x => x.status === 'CANDIDATE').length
  const blocked = rows.length - passed
  const failText = ([
    ['F1 位置', fails.f1],
    ['F2 形态', fails.f2],
    ['F3 市场', fails.f3],
    ['F6 容量', fails.f6],
    ['停更', fails.stale],
  ] as const).filter(([, n]) => n > 0).map(([k, n]) => `${k} ${n}`).join('、')

  const cols: Col<EtfWatchIndustry>[] = [
    {
      head: '行业',
      w: '18%',
      render: x => (
        <span className="font-medium">
          {x.industry}
          {x.stale_days != null && x.stale_days > 3 && (
            <span className="ml-1.5 text-[11px] font-normal text-warning">停更 {x.stale_days}d</span>
          )}
        </span>
      ),
    },
    {
      head: '位置 F1',
      headCls: 'whitespace-nowrap',
      w: '18%',
      render: x => (
        <Judge
          tone={x.dd <= th.deep ? 'block' : x.r1 ? 'ok' : 'no'}
          title={x.dd <= th.deep
            ? `回撤 ${pct(x.dd)} 已跌破 ${thPct(th.deep)}%：不买不加`
            : x.r1
              ? `回撤 ${pct(x.dd)} 在 ${thPct(th.deep)}%~${thPct(th.low)}% 区间内`
              : `回撤 ${pct(x.dd)} 未进入 ${thPct(th.deep)}%~${thPct(th.low)}% 区间`}
        >
          {pct(x.dd)}
        </Judge>
      ),
    },
    {
      head: '形态 F2',
      headCls: 'whitespace-nowrap',
      w: '14%',
      render: x => (
        <Judge
          tone={x.r2 ? 'ok' : 'no'}
          title={x.vol_pct == null
            ? '波动分位不可算'
            : `20 日波动分位 ${Math.round(x.vol_pct * 100)}%，阈 ${Math.round(th.vol_hi * 100)}%`}
        >
          {x.vol_pct != null ? `${Math.round(x.vol_pct * 100)}%` : '—'}
        </Judge>
      ),
    },
    {
      head: '市场 F3',
      headCls: 'whitespace-nowrap',
      w: '8%',
      render: x => (
        <Judge
          tone={x.r3 ? 'ok' : 'no'}
          title={x.r3 ? '市场状态 ≠ 上行·低波（允许买入）' : '市场状态 = 上行·低波：牛市里的落后是产业抛弃'}
        />
      ),
    },
    {
      head: '容量 F6',
      headCls: 'whitespace-nowrap',
      w: '17%',
      render: x => (
        <Judge
          tone={x.f6 ? 'ok' : 'no'}
          title={`同行业最大一只的 20 日均额 ${fmtAmt(x.amt20)}，阈 ${fmtAmt(th.min_amt20)}`}
        >
          {fmtAmt(x.amt20)}
        </Judge>
      ),
    },
    {
      head: '判定',
      w: '25%',
      render: x => (
        <span title={x.reasons.length ? x.reasons.join('；') : undefined}>
          <Tag tone={statusTone(x.status)}>{judgeLabel(x)}</Tag>
        </span>
      ),
    },
  ]

  return (
    <div>
      {/* 口径与汇总不跟着表格限宽：它们是句子，一行写完最好；表格限宽是为了少横穿。 */}
      <div className="text-[11px] leading-[1.7] text-muted">
        <div>
          <b className="text-secondary">F1</b> 位置（{thPct(th.deep)}% &lt; 回撤 ≤ {thPct(th.low)}%；
          跌破 {thPct(th.deep)}% 直接阻断）· <b className="text-secondary">F2</b> 形态（{payload.meta.vol_convention} &gt;{' '}
          {Math.round(th.vol_hi * 100)}%）· <b className="text-secondary">F3</b> 市场（≠ 上行·低波）·{' '}
          <b className="text-secondary">F6</b> 容量（同行业最大一只 20 日均额 ≥ {fmtAmt(th.min_amt20)}）。
        </div>
        <div className="mt-1">
          <span className="font-mono tabular-nums text-secondary">{rows.length}</span> 个行业 ·{' '}
          <span className="font-mono tabular-nums text-secondary">{passed}</span> 条四条全过
          {blocked > 0 && <> · 其余 {blocked} 条按第一条不过的判据算：{failText}</>}
        </div>
      </div>
      {/* 限宽：矩阵每格只有「点 + 一个数」，摊到 1600px 时一行要横穿 1.5 米才读完，
          而扫列（这张表真正被这样用）并不需要那么宽。上界与卡片网格同量级。 */}
      <div className="max-w-[900px]">
        <DataTable
          cols={cols}
          rows={rows}
          rowKey={x => x.industry}
          swipeHint={swipeHint}
        />
      </div>
    </div>
  )
}
