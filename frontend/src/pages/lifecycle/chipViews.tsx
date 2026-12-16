/**
 * 生命周期 · 筹码视图组件（判定页读数 / 证据页校准）。
 * 组件只收 props、不发请求，与页面解耦，测试直接 mount。
 */
import { Compass, Loader2 } from 'lucide-react'
import { Callout, Panel, StatStrip, SubHeading } from '@/components/ui'
import type { LifecycleChipsPayload } from '@/lib/api'

const pct = (v: number | null | undefined, d = 1) =>
  v == null || Number.isNaN(v) ? '—' : `${(v * 100).toFixed(d)}%`
const signed = (v: number | null | undefined, d = 1) =>
  v == null || Number.isNaN(v) ? '—' : `${v >= 0 ? '+' : ''}${(v * 100).toFixed(d)}%`
const statTone = (v: number | null | undefined): 'muted' | 'bull' | 'bear' | 'neutral' =>
  v == null ? 'muted' : v > 0 ? 'bull' : v < 0 ? 'bear' : 'neutral'

/**
 * 筹码博弈：判定页的紧凑读数。
 *
 * 它不产出买卖点，只把三组代理量摆到价格位置旁边：参与度（成交额 3 年分位）、
 * 出清（自顶累计换手）、券商先行（20 日相对全市场的超额）。所有阈值/历史中位
 * 由后端算好，前端只渲染——「底部分位中位 32%」不是这里 reduce 出来的。
 */
export function ChipReadout({
  c, loading, error,
}: { c?: LifecycleChipsPayload; loading: boolean; error?: unknown }) {
  if (error) {
    return (
      <Callout tone="neutral" className="mb-3" title="筹码层读取失败">
        价格生命周期不受影响；{String((error as Error)?.message ?? error)}
      </Callout>
    )
  }
  if (loading || !c) {
    return (
      <Panel className="mb-3" title="筹码博弈：谁还在场" hint="读取 2005 起全市场成交额/换手/券商…">
        <div className="flex items-center gap-2 text-[11px] text-muted">
          <Loader2 className="h-3.5 w-3.5 animate-spin" /> 读取筹码层…
        </div>
      </Panel>
    )
  }
  if (!c.available) {
    return (
      <Callout tone="neutral" className="mb-3" title="筹码层不可用">
        {c.reason ?? '缺少全市场日线。'}
      </Callout>
    )
  }
  const n = c.now
  const cumMedian = c.calibration.clearance.cum_turnover_median
  return (
    <Panel
      className="mb-3"
      title="筹码博弈：谁还在场"
      hint={`2005 起日频 · 成交额/换手/券商是参与行为的代理，不是资金流 · 截至 ${c.as_of}`}
    >
      <StatStrip
        cols={4}
        divider
        items={[
          {
            label: '参与度 · 成交额 3 年分位',
            value: pct(n.amount_pct, 0),
            tone: n.phase === 'hot' ? 'warn' : 'neutral',
            sub: `${n.phase_label} · 20 日均 ${n.amount_20d_yi == null ? '—' : `${Math.round(n.amount_20d_yi).toLocaleString()} 亿`}`,
          },
          {
            label: '距 250 日峰值',
            value: n.shrink == null ? '—' : `${n.shrink.toFixed(2)}×`,
            sub: `20 日均额 ÷ 近 250 日最高 · 全样本中位 ${c.calibration.baseline.shrink_median.toFixed(2)}×`,
          },
          {
            label: '券商 20 日超额',
            value: signed(n.sec_rs20),
            tone: statTone(n.sec_rs20),
            sub: `成交占比 ${n.sec_share_ratio == null ? '—' : `${n.sec_share_ratio.toFixed(2)}×`} 250 日中位 · 等权 ${n.sec_n} 只`,
          },
          {
            label: '自顶累计换手',
            value: n.cum_turn_since_top == null ? '—' : `${n.cum_turn_since_top.toFixed(2)} 次`,
            sub: n.top
              ? `顶 ${n.top} 起 ${n.since_top_months?.toFixed(1) ?? '—'} 月 · 历史出清段中位 ${cumMedian == null ? '—' : `${cumMedian.toFixed(2)} 次`}`
              : '尚无本轮顶部',
          },
        ]}
      />
      <p className="mt-3 max-w-[86ch] text-[11px] leading-5 text-muted">
        参与度 {pct(n.amount_pct, 0)}（{n.phase_label}）、量能 {n.shrink == null ? '—' : `${n.shrink.toFixed(2)}×`} 近 250 日峰值、券商相对强度 {signed(n.sec_rs20)}。
        {n.phase === 'ice' || n.phase === 'cool'
          ? `参与度落在低位区——只是「冷」，不是「到底」：历史底部分位中位 ${pct(c.calibration.bottoms.amount_pct.median, 0)}（n=${c.calibration.bottoms.amount_pct.n}，范围 ${pct(c.calibration.bottoms.amount_pct.min, 0)}–${pct(c.calibration.bottoms.amount_pct.max, 0)}）。`
          : n.phase === 'hot'
            ? '参与度落在高位区——历史顶部分位中位 ' + pct(c.calibration.tops.amount_pct.median, 0) + '，但顶部同样需要价格状态确认。'
            : '参与度在中性区——既不是冰点也不是过热。'}
        校准与反例见「证据 · 筹码校准」。
      </p>
      {c.findings.length > 0 && (
        <ul className="mt-2 space-y-0.5">
          {c.findings.slice(0, 2).map((f, i) => (
            <li key={i} className="text-[10px] leading-4 text-muted">· {f}</li>
          ))}
        </ul>
      )}
    </Panel>
  )
}

/**
 * 筹码校准（证据页）：历史顶/底坐标 + 事件研究。
 * 表里每一行都是后端 `chip_at` 的读数；空值保持「—」，不补 0。
 */
export function ChipEvidence({ c }: { c?: LifecycleChipsPayload }) {
  if (!c) return null
  if (!c.available) {
    return (
      <Callout tone="neutral" className="mb-3" title="筹码校准不可用">
        {c.reason ?? '缺少全市场日线。'}
      </Callout>
    )
  }
  const cal = c.calibration
  const study = c.validation
  return (
    <Panel
      title="筹码校准：顶与底长什么样"
      icon={Compass}
      hint={`历史 n 轮 · 底 ${cal.bottoms.n_dates} 个 / 顶 ${cal.tops.n_dates} 个 · 代理量不是资金流 · 数据自 ${c.data_start}`}
      className="mb-3"
    >
      <StatStrip
        cols={4}
        divider
        items={[
          {
            label: '底部 · 成交额 3 年分位',
            value: pct(cal.bottoms.amount_pct.median, 0),
            sub: `中位 · n=${cal.bottoms.amount_pct.n} · 区间 ${pct(cal.bottoms.amount_pct.min, 0)}–${pct(cal.bottoms.amount_pct.max, 0)}`,
          },
          {
            label: '顶部 · 成交额 3 年分位',
            value: pct(cal.tops.amount_pct.median, 0),
            sub: `中位 · n=${cal.tops.amount_pct.n} · 区间 ${pct(cal.tops.amount_pct.min, 0)}–${pct(cal.tops.amount_pct.max, 0)}`,
          },
          {
            label: '缩量速度 ↔ 出清时长',
            value: cal.clearance.half_life_vs_dn.rho == null ? '—' : cal.clearance.half_life_vs_dn.rho.toFixed(2),
            sub: `Spearman ρ · n=${cal.clearance.half_life_vs_dn.n} · 半衰期 vs 下跌天数`,
          },
          {
            label: '历史出清段累计换手',
            value: cal.clearance.cum_turnover_median == null ? '—' : `${cal.clearance.cum_turnover_median.toFixed(2)} 次`,
            sub: `中位 · n=${cal.clearance.n} · 自顶到底的流通盘累计换手`,
          },
        ]}
      />

      <div className="mt-4 overflow-x-auto">
        <table className="w-full min-w-[980px] text-[11px]">
          <thead>
            <tr className="border-b border-border/70 text-left text-[10px] tracking-[0.06em] text-muted">
              <th className="py-1.5 pr-2 font-medium">轮次</th>
              <th className="py-1.5 pr-2 font-medium">底（起涨）</th>
              <th className="py-1.5 pr-2 text-right font-medium">底分位</th>
              <th className="py-1.5 pr-2 text-right font-medium">底缩量</th>
              <th className="py-1.5 pr-2 text-right font-medium">底券商</th>
              <th className="py-1.5 pr-2 font-medium">顶</th>
              <th className="py-1.5 pr-2 text-right font-medium">顶分位</th>
              <th className="py-1.5 pr-2 text-right font-medium">顶缩量</th>
              <th className="py-1.5 pr-2 text-right font-medium">顶券商</th>
              <th className="py-1.5 pr-2 text-right font-medium">出清月</th>
              <th className="py-1.5 pr-2 text-right font-medium">半衰期</th>
              <th className="py-1.5 text-right font-medium">累计换手</th>
            </tr>
          </thead>
          <tbody>
            {c.history.map(r => (
              <tr key={r.cycle_no} className="border-b border-border/40 align-top">
                <td className="py-1.5 pr-2 font-mono tabular-nums text-muted">#{r.cycle_no}</td>
                <td className="py-1.5 pr-2 font-mono tabular-nums">{r.low}</td>
                <td className="py-1.5 pr-2 text-right font-mono tabular-nums">{pct(r.low_chip?.amount_pct, 0)}</td>
                <td className="py-1.5 pr-2 text-right font-mono tabular-nums">{r.low_chip?.shrink == null ? '—' : `${r.low_chip.shrink.toFixed(2)}×`}</td>
                <td className="py-1.5 pr-2 text-right font-mono tabular-nums">{r.low_chip?.sec_rs20 == null ? '—' : signed(r.low_chip.sec_rs20)}</td>
                <td className="py-1.5 pr-2 font-mono tabular-nums">{r.high ?? '—'}</td>
                <td className="py-1.5 pr-2 text-right font-mono tabular-nums">{pct(r.high_chip?.amount_pct, 0)}</td>
                <td className="py-1.5 pr-2 text-right font-mono tabular-nums">{r.high_chip?.shrink == null ? '—' : `${r.high_chip.shrink.toFixed(2)}×`}</td>
                <td className="py-1.5 pr-2 text-right font-mono tabular-nums">{r.high_chip?.sec_rs20 == null ? '—' : signed(r.high_chip.sec_rs20)}</td>
                <td className="py-1.5 pr-2 text-right font-mono tabular-nums">{r.dn_months == null ? '—' : r.dn_months.toFixed(1)}</td>
                <td className="py-1.5 pr-2 text-right font-mono tabular-nums">{r.clearance?.half_life_days == null ? '—' : `${r.clearance.half_life_days} 日`}</td>
                <td className="py-1.5 text-right font-mono tabular-nums">{r.clearance?.cum_turnover == null ? '—' : `${r.clearance.cum_turnover.toFixed(2)} 次`}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="mt-1.5 text-[10px] leading-4 text-muted">
        分位 = 20 日均成交额在滚动 750 交易日中的分位；缩量 = 20 日均额 ÷ 近 250 日峰值；券商 = 券商等权 20 日收益 − 全市场等权 20 日；
        半衰期 = 顶部起 20 日均额跌到 50% 所需交易日；累计换手 = 自顶到底每日「成交额 ÷ 推算流通市值」之和（单位：次）。
        首轮底（数据起点不足 3 年窗口）的分位为空，仍保留缩量/券商列。
      </div>

      {c.findings.length > 0 && (
        <div className="mt-4 border-t border-border/60 pt-3">
          <SubHeading right={<span>数字随数据更新，不是写死的格言</span>}>这组样本说了什么</SubHeading>
          <ul className="mt-2 space-y-1">
            {c.findings.map((f, i) => (
              <li key={i} className="text-[11px] leading-5 text-foreground">· {f}</li>
            ))}
          </ul>
        </div>
      )}

      <div className="mt-4 border-t border-border/60 pt-3">
        <SubHeading right={<span>事件段按 120 交易日去重 · 未做多重检验校正</span>}>事件研究：这些信号之后怎么走</SubHeading>
        <div className="mt-2 overflow-x-auto">
          <table className="w-full min-w-[720px] text-[11px]">
            <thead>
              <tr className="border-b border-border/70 text-left text-[10px] tracking-[0.06em] text-muted">
                <th className="py-1.5 pr-2 font-medium">信号</th>
                <th className="py-1.5 pr-2 text-right font-medium">段数</th>
                <th className="py-1.5 pr-2 text-right font-medium">60 日</th>
                <th className="py-1.5 pr-2 text-right font-medium">120 日</th>
                <th className="py-1.5 pr-2 text-right font-medium">250 日</th>
              </tr>
            </thead>
            <tbody>
              {study.map(v => (
                <tr key={v.id} className="border-b border-border/40 align-top">
                  <td className="py-2 pr-2">
                    <div className="font-medium text-foreground">{v.label}</div>
                    <div className="mt-0.5 text-[10px] leading-4 text-muted">{v.rule}</div>
                  </td>
                  <td className="py-2 pr-2 text-right font-mono tabular-nums text-foreground">{v.episodes}</td>
                  {(['60', '120', '250'] as const).map(h => {
                    const r = v.horizons[h]
                    const b = v.base[h]
                    return (
                      <td key={h} className="py-2 pr-2 text-right font-mono tabular-nums">
                        <div className="text-foreground">{r.median == null ? '—' : `${r.median > 0 ? '+' : ''}${r.median.toFixed(1)}%`}</div>
                        <div className="text-[10px] text-muted">胜率 {r.win == null ? '—' : `${r.win.toFixed(0)}%`}</div>
                        <div className="text-[10px] text-muted">基线 {b.median == null ? '—' : `${b.median > 0 ? '+' : ''}${b.median.toFixed(1)}%`} · {b.win == null ? '—' : `${b.win.toFixed(0)}%`}</div>
                      </td>
                    )
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="mt-1.5 text-[10px] leading-4 text-muted">
          前向收益按 {c.name} 收盘价计；基线 = 同一段指数历史（{c.data_start} 起）的无条件前瞻收益。
          事件段去重 120 交易日，但仍共享同一段行情，n 是「段」不是独立试验；「低位券商转正」是探索性定义，不构成可执行信号。
        </div>
      </div>

      <Callout tone="neutral" className="mt-3" title="口径边界">
        <ul className="space-y-0.5">
          {c.caveats.map((x, i) => <li key={i}>· {x}</li>)}
        </ul>
        <div className="mt-1 font-mono text-[10px] text-muted">来源：{c.source}</div>
      </Callout>
    </Panel>
  )
}
