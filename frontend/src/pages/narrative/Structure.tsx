/**
 * 卷零 · 结构：先判断这是不是一次反转。
 *
 * 这一节回答两个问题，且只回答这两个：
 *   1) 今天是不是一次「冲击」（点火）？—— 是，就只给试仓上限；
 *   2) 三天后跟不跟？—— 跟，把止损上移到冲击日低点；不跟，清仓。
 *
 * 它**不命名牛市**。第 1 天判不了结构；第 3 天确认与「20 日为正」共享 3 天，
 * 剔除重叠后沪深300 差 +1.9pp、p=0.10（不再显著），60 日 p=0.36；
 * 第 20 天的「结构确认」也不显著（p=0.68）。所以确认是止损规则，不是方向预测。
 * 这些数字冻结在 data.ts，实时状态来自 /api/narrative/ledger 的 structure 块。
 */
import type { NarrativeStructure } from '@/lib/api'
import { cn } from '@/lib/cn'
import {
  Section, DataTable, Callout, Tag, StatGrid, Empty, type Col,
} from '../structural-edge/ui'
import {
  STRUCT_CASES, STRUCT_KILL, STRUCT_RATES, STRUCT_REGIME_LABELS, STRUCT_STATE_LABELS,
  STRUCT_STRATEGY, STRUCT_TESTS, type StructRateRow, type StructStrategyRow,
} from './data'

const sgn = (v: number, d = 1) => `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(d)}`
const tone = (v: number) => (v > 0 ? 'text-bull' : v < 0 ? 'text-bear' : 'text-foreground')

const JUDGE: Record<string, string> = {
  ok: '通过', danger: '不通过', warn: '警示', muted: '参考',
}

const rateCols: Col<StructRateRow>[] = [
  { head: '分组', w: '22%', render: r => <span className="text-[12px] font-medium text-foreground">{r.group}</span> },
  { head: 'N', align: 'right', render: r => <span className="font-mono text-[11.5px] tabular-nums text-muted">{r.n}</span> },
  {
    head: '未来 20 日（均）', align: 'right',
    render: r => <span className={cn('font-mono text-[12px] tabular-nums', tone(r.f20))}>{sgn(r.f20)}%</span>,
  },
  {
    head: '未来 60 日（均）', align: 'right',
    render: r => <span className={cn('font-mono text-[12px] tabular-nums', tone(r.f60))}>{sgn(r.f60)}%</span>,
  },
  {
    head: '60 日命中', align: 'right',
    render: r => <span className="font-mono text-[11.5px] tabular-nums text-muted">{r.hit60.toFixed(1)}%</span>,
  },
  { head: '读法', render: r => <span className="text-[11.5px] leading-[1.65] text-secondary">{r.note}</span> },
]

const stratCols: Col<StructStrategyRow>[] = [
  { head: '方案', w: '24%', render: r => <span className="text-[12px] font-medium text-foreground">{r.name}</span> },
  { head: 'CAGR', align: 'right', render: r => <span className={cn('font-mono text-[12px] tabular-nums', tone(r.cagr))}>{sgn(r.cagr, 2)}%</span> },
  { head: '波动', align: 'right', render: r => <span className="font-mono text-[12px] tabular-nums text-muted">{r.vol.toFixed(1)}%</span> },
  { head: '最大回撤', align: 'right', render: r => <span className="font-mono text-[12px] tabular-nums text-bear">{sgn(r.dd, 1)}%</span> },
  { head: 'Sharpe', align: 'right', render: r => <span className="font-mono text-[12px] tabular-nums">{r.sharpe.toFixed(2)}</span> },
  { head: '读法', render: r => <span className="text-[11.5px] leading-[1.65] text-secondary">{r.note}</span> },
]

export function Structure({
  block, loading,
}: {
  block: NarrativeStructure | undefined
  loading: boolean
}) {
  const b = block
  const state = b?.state ?? 'none'
  const regime = b?.regime ? STRUCT_REGIME_LABELS[b.regime] : '—'
  const stateLabel = STRUCT_STATE_LABELS[state] ?? '无结构'
  const cap = b?.position_cap_pct ?? 0
  const m = b?.metrics
  const plan = b?.confirm
  const detail = b?.confirm_detail

  const stateTone = state === 'confirmed' ? 'ok' : (state === 'failed' || state === 'exited') ? 'danger'
    : state === 'ignition' ? 'warn' : 'muted'
  const headline =
    state === 'confirmed' ? `三日确认成立：按 70% 上限持有。但净窗口分不开 20 日，这不是方向预测。`
      : state === 'failed' ? `三日确认失败：按规则退出，不等下一根阳线。`
        : state === 'exited' ? `确认后已触发退出：当前不持有，等下一次冲击。`
          : state === 'ignition' ? `这是${regime}的一次冲击，不是牛市确认。`
            : `没有结构信号：不试仓，等下一次冲击。`
  const body =
    state === 'ignition'
      ? (b?.regime === 'washout'
        ? `历史同档 13 次，未来 60 日平均 ${sgn(-1.0)}%、中位 ${sgn(5.0)}%，20 日最大回撤中位 ${sgn(-7.7)}%。上限 25%，等第 3 个交易日收盘。`
        : b?.regime === 'repair'
          ? `历史修复档 39 次，未来 60 日平均 ${sgn(11.7)}%、命中 74.4%。但第 1 天仍不命名结构，上限 40%。`
          : `历史趋势档 64 次，未来 60 日平均 ${sgn(5.2)}%；多数是延续，不是反转，上限 40%。`)
      : state === 'confirmed'
        ? `第 3 天确认与「20 日为正」共享 3 天。剔除后 17 日差 +1.9pp、p=0.10，不再显著；对 60 日也不显著（p=0.36）。`
        : state === 'exited'
          ? `退出原因：${b?.exit_reason ?? '规则触发'}${b?.exit_date ? `（${b.exit_date}）` : ''}。上限归零，不因为“已经确认过”而继续持有。`
          : state === 'failed'
            ? `第 3 天价格/广度/量能至少一条没跟上。历史失败组 20 日均值 ${sgn(-0.5)}%，没有正期望。`
            : `最近 130 个交易日没有满足条件的冲击。没有冲击就不试仓，不硬造状态。`

  return (
    <Section
      id="structure"
      no="零"
      title="先判断这是不是一次反转"
      first
      asOf={b?.as_of ?? undefined}
      source="analysis/_regime_reversal_eval.py → _regime_facts.py · 全 A 等权 · 沪深300 · 单边 10bp"
      lead={
        <>
          涨停潮不是反转。29 次单日 ≥300 家涨停，未来 60 日收益中位数 <span className="font-mono tabular-nums text-foreground">−1.7%</span>；
          真正有区分力的是<span className="text-foreground">冲击前的广度位置</span>和<span className="text-foreground">三天后的跟随</span>。
          第 1 天判不了结构，第 3 天能判的是 20 日交易。
        </>
      }
    >
      {loading ? (
        <Empty text="正在读取结构状态…" />
      ) : !b?.ok ? (
        <Empty text={`结构块不可用：${b?.error ?? '接口未返回'}`} />
      ) : (
        <>
          <div className="mt-6 flex flex-wrap items-end justify-between gap-x-10 gap-y-5 border-b border-border pb-6">
            <div className="min-w-0 max-w-[54em]">
              <Tag tone={stateTone}>{stateLabel}{b.regime ? ` · ${regime}` : ''}</Tag>
              <p className="mt-2.5 text-[22px] font-medium leading-[1.4] tracking-[-0.01em] text-foreground">
                {headline}
              </p>
              <p className="mt-2 max-w-[48em] text-[13px] leading-[1.75] text-secondary">{body}</p>
              {b.climax ? (
                <p className="mt-2 text-[12px] leading-[1.7] text-warning">
                  位置 &gt;90% 且量比 &gt;2：记「高潮」，不加仓，只收紧退出。
                </p>
              ) : null}
            </div>
            <div className="shrink-0 border-l border-border pl-4 lg:pl-6">
              <div className="text-[11px] tracking-[0.12em] text-muted">试仓上限</div>
              <div className="mt-1 font-mono text-[44px] font-medium leading-none tabular-nums text-foreground">
                {cap}%
              </div>
              <p className="mt-2 max-w-[17em] text-[11px] leading-[1.7] text-muted">
                上限，不是目标。确认后 70% 的理由是可承受暴露时间缩短，不是方向被看对；失败清仓。
              </p>
            </div>
          </div>

          <StatGrid
            cols={3}
            items={[
              {
                k: '冲击日',
                v: b.shock_date?.slice(5) ?? '—',
                d: m ? `中位涨幅 ${sgn(m.med_ret_pct ?? 0, 2)}% · 涨停 ${m.limit_up ?? 0} 家 · 量比 ${(m.amt_ratio ?? 0).toFixed(2)}×` : undefined,
              },
              {
                k: '三日确认',
                v: plan ? `约 ${plan.date_approx.slice(5)}` : state === 'confirmed' ? '已通过' : state === 'failed' ? '未通过' : '—',
                d: plan
                  ? `收盘 > ${plan.price_above.toFixed(1)} · 广度 ≥ ${plan.above20_min_pct.toFixed(0)}% · 量能 ≥ ${plan.amt_min_yi.toFixed(0)} 亿`
                  : detail
                    ? `+3 日 ${sgn(detail.ret3_pct ?? 0, 2)}% · 广度 ${detail.above20_t3_pct.toFixed(1)}% · 量能保留 ${detail.amt_keep.toFixed(2)}×`
                    : undefined,
              },
              {
                k: '止损',
                v: plan ? plan.stop_below.toFixed(1) : '—',
                d: plan ? `冲击日最低点，距收盘 ${sgn(plan.stop_pct, 2)}%` : '确认后按广度 <35% 或跌破冲击日低点退出',
              },
            ]}
          />

          <div className="mt-9">
            <div className="text-[12px] font-medium text-foreground">今天的证据链</div>
            <DataTable
              cols={[
                { head: '条件', w: '34%', render: r => <span className="text-[12px] text-foreground">{r.label}</span> },
                {
                  head: '读数', align: 'right', w: '15%',
                  render: r => (
                    <span className="font-mono text-[12px] tabular-nums">
                      {r.value == null ? '—' : `${r.unit === '×' ? r.value.toFixed(2) : r.value.toFixed(1)}${r.unit}`}
                    </span>
                  ),
                },
                { head: '判据', w: '30%', render: r => <span className="text-[11.5px] leading-[1.6] text-muted">{r.threshold}</span> },
                {
                  head: '判定', align: 'right',
                  render: r => (
                    <Tag tone={r.tone}>
                      {r.key === 'regime' ? regime : (JUDGE[r.tone] ?? '参考')}
                    </Tag>
                  ),
                },
              ]}
              rows={b.evidence ?? []}
              rowKey={r => r.key}
              minWidth={680}
              dense
              reason="冲击腿 A/B 是「或」关系：中位涨幅 ≥4% 或广度单日 +15pp，满足一条即可点火；量能与上涨占比是必要条件。涨停家数只作展示，不作主判据。"
            />
          </div>

          <Callout tone="warn" label="两天钟：第 1 天与第 3 天能回答的不是同一个问题">
            <p>
              第 1 天：只能判「是不是一次冲击」。29 次单日 ≥300 家涨停，未来 60 日收益中位数 <span className="font-mono tabular-nums text-foreground">−1.7%</span>，
              所以涨停潮本身不能叫反转。
            </p>
            <p className="mt-1.5">
              第 3 天：确认组 +6.6% vs 失败组 −0.5%（p=0.001）——但确认条件里「3 日价格为正」与
              「20 日为正」<span className="text-foreground">共享 3 天</span>。把这 3 天剔掉、只看之后的 17 日，
              差从 +7.1pp 掉到 <span className="text-foreground">+1.9pp（p=0.10）</span>；
              60 日 +8.4% vs +5.0%（p=0.36）——<span className="text-foreground">结构判不了</span>。
              第 20 天再做「结构确认」，后续 60 日差异也只有 +6.4% vs +4.7%（p=0.68）。
              结构反转不是一个可以在早期被“确认”的对象；它只能在事后被命名。
            </p>
          </Callout>

          <div className="mt-9">
            <div className="text-[12px] font-medium text-foreground">历史基准率：同一「冲击」，不同前期广度，不是同一件事</div>
            <DataTable
              cols={rateCols}
              rows={STRUCT_RATES}
              rowKey={r => r.group}
              minWidth={860}
              reason="未来收益用全 A 等权指数（不是沪深300），样本 2005-01 ~ 2026-11；同一冲击 10 日内去重。N 是事件数，不是天数。"
            />
          </div>

          <div className="mt-9 grid gap-x-10 gap-y-7 lg:grid-cols-2">
            {STRUCT_CASES.map(c => (
              <div key={c.key} className="border-t border-border pt-4">
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <div className="text-[13px] font-medium text-foreground">{c.title}</div>
                  <Tag tone={c.tone}>{c.regime}</Tag>
                </div>
                <div className="mt-3 grid grid-cols-3 gap-x-4 gap-y-2 font-mono text-[11px] tabular-nums text-muted">
                  <span>前日广度 <span className="text-foreground">{c.before.toFixed(1)}%</span></span>
                  <span>当日广度 <span className="text-foreground">{c.above.toFixed(1)}%</span></span>
                  <span>单日变化 <span className="text-foreground">{sgn(c.delta)}pp</span></span>
                  <span>中位涨幅 <span className="text-foreground">{sgn(c.med, 2)}%</span></span>
                  <span>涨停 <span className="text-foreground">{c.limitUp}</span></span>
                  <span>量比 <span className="text-foreground">{c.amt.toFixed(2)}×</span></span>
                </div>
                <div className="mt-3 space-y-1.5 text-[12px] leading-[1.7] text-secondary">
                  <div><span className="text-muted">仓位：</span>{c.cap}</div>
                  <div><span className="text-muted">确认：</span>{c.confirm}</div>
                  <div><span className="text-muted">止损：</span>{c.stop}</div>
                  <div className="text-foreground">{c.result}</div>
                </div>
              </div>
            ))}
          </div>

          <div className="mt-9">
            <div className="text-[12px] font-medium text-foreground">成本后：它值不值得做</div>
            <DataTable
              cols={stratCols}
              rows={STRUCT_STRATEGY}
              rowKey={r => r.name}
              minWidth={820}
              reason="纯择时与叠加都只做沪深300，不含选股；单边 10bp。105 笔事件胜率 41.9%，但右尾很厚（最好 +130.7%，最差 −9.9%）——这是趋势型收益，不是高胜率。"
            />
            <div className="mt-3 flex flex-wrap gap-x-6 gap-y-1 font-mono text-[11px] tabular-nums text-muted">
              <span>置换 200 次：真实 Sharpe {STRUCT_TESTS.placebo.real} / 安慰剂均值 {STRUCT_TESTS.placebo.mean} / p={STRUCT_TESTS.placebo.p}</span>
              <span>参数网格：Sharpe 0.48–0.58（买入持有 0.39）</span>
            </div>
          </div>

          <div className="mt-9">
            <div className="text-[12px] font-medium text-foreground">杀死条件：四条，写在这里就不用再争</div>
            <DataTable
              cols={[
                { head: '#', w: '44px', render: r => <span className="font-mono text-[11px] text-muted">{r.id}</span> },
                { head: '待检验的说法', w: '30%', render: r => <span className="text-[12px] text-foreground">{r.claim}</span> },
                { head: '看到什么就认它死', render: r => <span className="text-[12px] leading-[1.7] text-secondary">{r.kill}</span> },
              ]}
              rows={[...STRUCT_KILL]}
              rowKey={r => r.id}
              minWidth={720}
            />
          </div>

          <div className="mt-5 text-[11px] leading-[1.8] text-muted">
            {b.disclaimer} 口径与样本见 docs/structural-reversal.md；历史基准率不随当日状态变化。
          </div>
        </>
      )}
    </Section>
  )
}
