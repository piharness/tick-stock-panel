/**
 * 冲击账本 —— 每一次 S1 点火都记一条，按 T+1 / T+3 / T+5 / T+20 结算。
 *
 * 两件事分开：
 *   「现在」用 structure 块（它每日本地重算，回答点火/确认/失败与仓位上限）；
 *   「每一次」用 shocks 块（它只读账本文件，回答历史上点火之后到底怎么样了）。
 * 两者共用 `shock_rules` 的同一套阈值，所以不会出现「页面说失败、台账说确认」。
 *
 * 台账只覆盖 regime_history 的起点（2025-05-07）之后；2014 年以来的 80 次冲击
 * 作为冻结先验并列，不混进实测。样本不足 10 条时明说「累积中」——
 * 拿 3 条当验证，比没有账本更糟。
 */
import type { ReactNode } from 'react'
import type { NarrativeAudit, NarrativeShockEvent, NarrativeShocks, NarrativeStructure } from '@/lib/api'
import { cn } from '@/lib/cn'
import { Note, Tag, type Tone } from '../structural-edge/ui'

const REGIME_LABEL: Record<string, string> = {
  washout: '洗盘档',
  repair: '修复档',
  trend: '趋势档',
}

const VERDICT_LABEL: Record<string, string> = {
  open: '待结算',
  confirmed: '确认',
  failed: '失败',
}

function sgn(v: number | null | undefined, d = 2) {
  if (v == null || !Number.isFinite(v)) return '—'
  return `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(d)}`
}

function cellTone(v: number | null | undefined) {
  if (v == null || !Number.isFinite(v) || v === 0) return 'text-muted'
  return v > 0 ? 'text-bull' : 'text-bear'
}

function VerdictTag({ v }: { v: string }) {
  const tone = v === 'confirmed' ? 'ok' : v === 'failed' ? 'danger' : 'muted'
  return <Tag tone={tone}>{VERDICT_LABEL[v] ?? v}</Tag>
}

/** 一条门槛：名字、门槛值、当前值（可为空）、是否已过。 */
function Gate({
  label, need, now, pass, note,
}: {
  label: string
  need: string
  now?: string | null
  pass?: boolean | null
  note?: string
}) {
  return (
    <div className="flex items-baseline justify-between gap-3 border-b border-border/60 py-[7px] last:border-0">
      <div className="min-w-0">
        <div className="text-[12px] text-foreground">{label}</div>
        {note ? <div className="mt-0.5 text-[11px] leading-[1.6] text-muted">{note}</div> : null}
      </div>
      <div className="shrink-0 text-right">
        <div className="font-mono text-[13px] tabular-nums text-foreground">{need}</div>
        {now ? (
          <div
            className={cn(
              'mt-0.5 font-mono text-[11px] tabular-nums',
              pass === true ? 'text-bull' : pass === false ? 'text-bear' : 'text-muted',
            )}
          >
            {now}
          </div>
        ) : null}
      </div>
    </div>
  )
}

function TodayCard({ s }: { s?: NarrativeStructure }) {
  const st = s?.state ?? 'none'
  const cap = s?.position_cap_pct ?? 0
  const m = s?.metrics
  const cp = s?.confirm
  const cd = s?.confirm_detail
  const curAbove = m?.above20_pct
  const needAbove = cp?.above20_min_pct ?? cd?.above20_need_pct

  const title =
    st === 'ignition' ? '点火已记录 · 未到确认窗口'
      : st === 'confirmed' ? '三日确认通过 · 可以加仓'
        : st === 'failed' ? '三日确认失败 · 清仓'
          : st === 'exited' ? `已退出 · ${s?.exit_reason ?? '触发止损'}`
            : '当前没有进行中的冲击'

  const rule =
    st === 'ignition' ? 'text-warning'
      : st === 'confirmed' ? 'text-bull'
        : st === 'failed' || st === 'exited' ? 'text-bear'
          : 'text-muted'

  return (
    <div className="mt-6 border border-border">
      <div className="flex flex-wrap items-start justify-between gap-4 border-b border-border px-4 py-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span className={cn('text-[13px] font-medium', rule)}>{title}</span>
            {s?.shock_date ? (
              <span className="font-mono text-[11px] tabular-nums text-muted">冲击 {s.shock_date}</span>
            ) : null}
            {s?.regime ? <Tag tone="muted">{REGIME_LABEL[s.regime]}</Tag> : null}
            {s?.climax ? <Tag tone="danger">高潮日</Tag> : null}
          </div>
          <div className="mt-1.5 text-[11px] leading-[1.7] text-muted">
            {st === 'ignition'
              ? '第 1 天只能判「是不是一次冲击」，判不了结构。仓位只给首仓上限，确认后再加。'
              : st === 'confirmed'
                ? '确认只对 20 日交易有显著区分（p=0.001），对 60 日不显著（p=0.36）。'
                : st === 'failed'
                  ? '确认失败不是预测，是规则输出：三条门槛任一不过，就不该留在场内。'
                  : st === 'exited'
                    ? '退出由止损规则触发；退出 5 个交易日后回到「无结构」，不把旧仓当现仓。'
                    : '最近 130 个交易日没有满足条件的冲击；此时不给仓位，也不猜方向。'}
          </div>
        </div>
        <div className="shrink-0 text-right">
          <div className="text-[11px] tracking-[0.12em] text-muted">仓位上限</div>
          <div className="mt-0.5 font-mono text-[26px] font-medium leading-none tabular-nums text-foreground">
            {cap}
            <span className="ml-0.5 text-[14px] font-normal text-muted">%</span>
          </div>
        </div>
      </div>

      <div className="grid gap-0 px-4 py-2 sm:grid-cols-2 sm:gap-x-10">
        <div>
          <Gate
            label="① 沪深300 高于冲击日收盘"
            need={cp ? cp.price_above.toFixed(2) : '—'}
            now={
              cd?.ret3_pct != null ? `${sgn(cd.ret3_pct)}%`
                : s?.price_vs_shock_pct != null ? `${sgn(s.price_vs_shock_pct)}%`
                  : null
            }
            pass={
              cd?.ret3_pct != null ? cd.ret3_pct > 0
                : s?.price_vs_shock_pct != null ? s.price_vs_shock_pct > 0
                  : null
            }
            note={
              cp
                ? `现价 ${s?.price_now ?? '—'} · 跌破 ${cp.stop_below?.toFixed(0)}（${sgn(cp.stop_pct)}%）无条件清`
                : undefined
            }
          />
          <Gate
            label="② MA20 上方占比"
            need={needAbove != null ? `${needAbove.toFixed(1)}%` : '—'}
            now={curAbove != null ? `现 ${curAbove.toFixed(1)}%` : null}
            pass={curAbove != null && needAbove != null ? curAbove >= needAbove : null}
            note={needAbove != null && curAbove != null
              ? `还差 ${Math.max(0, needAbove - curAbove).toFixed(1)}pp`
              : undefined}
          />
        </div>
        <div>
          <Gate
            label="③ 三日均量 / 冲击日"
            need={cp ? `${cp.amt_min_yi.toLocaleString('zh-CN')} 亿` : '—'}
            now={cd?.amt_keep != null ? `${cd.amt_keep.toFixed(2)}×` : null}
            pass={cd?.amt_keep != null ? cd.amt_keep >= 0.8 : null}
            note={cp ? `判定窗口约 ${cp.date_approx}（第 3 个交易日收盘）` : undefined}
          />
          <Gate
            label="确认后的持有条件"
            need="广度 ≥35%"
            now={curAbove != null ? `现 ${curAbove.toFixed(1)}%` : null}
            pass={curAbove != null ? curAbove >= 35 : null}
            note="另两条：自峰值回撤 12%、持有超过 120 个交易日"
          />
        </div>
      </div>
    </div>
  )
}

const NARR: Record<string, { label: string; tone: Tone }> = {
  hold: { label: '成立', tone: 'ok' },
  partial: { label: '部分成立', tone: 'warn' },
  refuted: { label: '被证伪', tone: 'danger' },
  unknown: { label: '无法判定', tone: 'muted' },
}

const VERDICT_TONE: Record<string, Tone> = { ok: 'ok', warn: 'warn', danger: 'danger', muted: 'muted' }

const HYP: Record<string, { label: string; tone: Tone }> = {
  hit: { label: '兑现', tone: 'ok' },
  miss: { label: '未满足', tone: 'danger' },
  pending: { label: '待数据', tone: 'muted' },
  manual: { label: '人工', tone: 'muted' },
}

function Decomp({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[64px_1fr] items-baseline gap-3 border-b border-border/60 py-[7px] last:border-0">
      <div className="whitespace-nowrap text-[11px] text-muted">{label}</div>
      <div className="text-[12px] leading-[1.75] text-secondary">{children}</div>
    </div>
  )
}

/**
 * 事件解剖：把冲击日拆成「机械回补」与「消息」，再把二手叙事与假设并排放。
 *
 * 数字全部来自 `narrative_audit`（冻结的 crosssec + 每日重算的假设状态）；
 * 语料与叙事判定是人写的，代码不生成——页面只负责让两者对质。
 */
export function AuditCard({ a }: { a: NarrativeAudit }) {
  const cs = a.crosssec
  const reg = cs?.regression
  const boards = cs?.resid_by_board ?? []
  const growth = boards.find(b => b.board === '科创板')
  const main = boards.find(b => b.board === '主板')
  const gap = growth && main ? growth.resid_med_pp - main.resid_med_pp : null
  const ts = a.time_split
  const ts5 = a.time_split_5m
  const lu = cs?.limit_up_profile
  const judged = a.hypotheses.filter(h => h.status === 'hit' || h.status === 'miss').length

  return (
    <div className="mt-10 border border-border">
      <div className="flex flex-wrap items-baseline justify-between gap-3 border-b border-border px-4 py-3">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <span className="text-[11px] font-medium tracking-[0.12em] text-muted">事件解剖</span>
          <span className="font-mono text-[12px] tabular-nums text-foreground">{a.date}</span>
          {a.corpus ? (
            <span
              className="cursor-help text-[11px] text-muted underline decoration-dotted decoration-muted/40 underline-offset-4"
              title={[
                a.corpus.tiers.map(t => `${t.key} ${t.label} ${t.n}`).join(' · '),
                a.corpus.note,
              ].filter(Boolean).join('\n')}
            >
              二手语料 {a.corpus.n} 条
            </span>
          ) : null}
          {a.hypotheses.length ? (
            <span className="text-[11px] text-muted">假设已结算 {judged}/{a.hypotheses.length}</span>
          ) : null}
        </div>
        <div className="font-mono text-[11px] tabular-nums text-muted">冻结 {a.frozen_at}</div>
      </div>

      {a.verdict ? (
        <div className="flex items-start gap-3 border-b border-border/60 px-4 py-3">
          <div className="shrink-0 pt-[2px]">
            <Tag tone={VERDICT_TONE[a.verdict.tone] ?? 'muted'}>{a.verdict.tag}</Tag>
          </div>
          <p className="text-[12px] leading-[1.8] text-secondary">{a.verdict.text}</p>
        </div>
      ) : null}

      {reg ? (
        <p className="border-b border-border/60 px-4 py-3 text-[12px] leading-[1.8] text-secondary">
          「前期跌多少 + 波动多大」解释了当日个股差异的
          <span className="font-mono text-foreground"> {Math.round(reg.r2 * 100)}%</span>
          {gap != null ? (
            <>
              ；剔除后成长板仍比主板多
              <span className="font-mono text-foreground"> {gap.toFixed(1)}pp</span>
              —— 那才是消息的钱。
            </>
          ) : '。'}
        </p>
      ) : null}

      <div className="grid gap-x-8 px-4 py-2 lg:grid-cols-2">
        <div>
          {ts5 ? (
            <>
              <Decomp label="按时间拆">
                上午 <span className="font-mono text-foreground">{sgn(ts5.morning_med_pct)}%</span>
                <span className="text-muted">（{ts5.up_share_1130_pct.toFixed(1)}% 上涨）</span> → 午后
                <span className="font-mono text-foreground"> {sgn(ts5.afternoon_med_pct)}%</span>；涨停 11:30 仅
                {ts5.limit_up_1130} 家、收盘 <span className="font-mono text-foreground">{ts5.limit_up_1500}</span> 家
              </Decomp>
              <Decomp label="政策落地">
                13:00 跳空 <span className="font-mono text-foreground">{sgn(ts5.gap_med_pct)}%</span>，首 5 分钟
                <span className="font-mono text-foreground"> {sgn(ts5.first5_med_pct)}%</span>，之后
                <span className="font-mono text-foreground"> {sgn(ts5.rest_med_pct)}%</span>；35 分钟合计
                <span className="font-mono text-foreground"> {sgn(ts5.policy_beta_35m_pct)}%</span>
              </Decomp>
            </>
          ) : ts ? (
            <Decomp label="按时间拆">
              上午 上证 {sgn(ts.sse_am_pct)}% / 创业板 {sgn(ts.chinext_am_pct)}% → 午后边际
              <span className="font-mono text-foreground"> +{ts.sse_pm_pp.toFixed(2)}pp / +{ts.chinext_pm_pp.toFixed(2)}pp</span>
            </Decomp>
          ) : null}
          {reg ? (
            <Decomp label="按横截面拆">
              R² <span className="font-mono text-foreground">{reg.r2.toFixed(2)}</span> · 前期跌幅
              <span className="font-mono text-foreground"> {reg.coef_std[0].toFixed(2)}</span>
              <span className="text-muted">（t {reg.t[0]}）</span> · 波动
              <span className="font-mono text-foreground"> +{reg.coef_std[1].toFixed(2)}</span>
              <span className="text-muted">（t {reg.t[1]}）</span> · n {cs?.n ?? '—'}
            </Decomp>
          ) : null}
        </div>
        <div>
          {boards.length ? (
            <Decomp label="按残差拆">
              {boards.map((b, i) => (
                <span key={b.board}>
                  {i > 0 ? <span className="text-muted"> · </span> : null}
                  {b.board} <span className="font-mono text-foreground">{sgn(b.resid_med_pp, 1)}</span>
                </span>
              ))}
              <span className="text-muted">（pp，残差中位）</span>
            </Decomp>
          ) : null}
          {lu ? (
            <Decomp label="涨停画像">
              涨停 {lu.n} 家，前期 20 日跌幅中位
              <span className="font-mono text-foreground"> {sgn(lu.ret20_med_pct)}%</span>
              <span className="text-muted">（全市场 {sgn(lu.ret20_all_med_pct)}%）</span>—— 涨停不是超跌的奖赏。
            </Decomp>
          ) : null}
        </div>
      </div>

      {a.narratives.length ? (
        <div className="border-t border-border px-4 py-3">
          <div className="text-[11px] tracking-[0.12em] text-muted">叙事，逐条判定</div>
          <div className="mt-2 grid gap-x-8 gap-y-1.5 sm:grid-cols-2">
            {a.narratives.map(n => {
              const v = NARR[n.verdict] ?? NARR.unknown
              return (
                <div key={n.id} className="flex items-baseline gap-2">
                  <span className="shrink-0 font-mono text-[10px] text-muted">{n.id}</span>
                  <span className="min-w-0 flex-1 text-[12px] leading-[1.7] text-secondary">
                    <span className="text-foreground">{n.title}</span>
                    <span className="text-muted"> · {n.line}</span>
                  </span>
                  <Tag tone={v.tone}>{v.label}</Tag>
                </div>
              )
            })}
          </div>
        </div>
      ) : null}

      {a.hypotheses.length ? (
        <div className="border-t border-border px-4 py-3">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <div className="text-[11px] tracking-[0.12em] text-muted">假设与结算</div>
            <div className="text-[11px] text-muted">每日按最新数据重算；待数据 = 指标尚未披露</div>
          </div>
          <div className="mt-1">
            {a.hypotheses.map(h => {
              const st = HYP[h.status] ?? HYP.manual
              return (
                <div
                  key={h.id}
                  className="grid grid-cols-[26px_1fr_auto] items-baseline gap-3 border-b border-border/60 py-[7px] last:border-0"
                >
                  <span className="font-mono text-[10px] text-muted">{h.id}</span>
                  <div className="min-w-0">
                    <div className="text-[12px] leading-[1.7] text-foreground">{h.claim}</div>
                    <div className="text-[11px] leading-[1.6] text-muted">
                      {h.reading || h.rule}
                      {h.observed_at ? (
                        <span className="ml-1.5 whitespace-nowrap text-muted/70">{h.observed_at} 记</span>
                      ) : null}
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-[10px] text-muted">{h.at}</span>
                    <Tag tone={st.tone}>{st.label}</Tag>
                  </div>
                </div>
              )
            })}
          </div>
        </div>
      ) : null}

      <div className="border-t border-border/60 px-4 py-2.5 text-[11px] leading-[1.7] text-muted">
        机械项 = 前期 20 日收益、20 日波动、前一日成交额；残差 = 剔除三项后按板块的中位数。
        横截面在事件首次出现时冻结，之后不随补数据重算。「未满足」= 预登记的合取条件没有同时成立，
        不等于命题被证伪——H1 要求「两融没跟上」与「指数收涨」同时成立，指数下跌时它是不可判，不是假。
      </div>
    </div>
  )
}

function EventRow({ e }: { e: NarrativeShockEvent }) {
  const f = e.frozen
  const s = e.settle
  return (
    <tr className="border-b border-border/60 align-baseline last:border-0">
      <td className="whitespace-nowrap py-2 pr-3 font-mono text-[12px] tabular-nums text-foreground">
        {e.date}
      </td>
      <td className="whitespace-nowrap py-2 pr-3 text-[12px] text-secondary">
        {REGIME_LABEL[e.regime] ?? e.regime}
        <span className="ml-1.5 font-mono text-[11px] text-muted">{e.cap_pct}%</span>
      </td>
      <td className="whitespace-nowrap py-2 pr-3 text-right font-mono text-[12px] tabular-nums text-secondary">
        {f.limit_up}
        <span className="ml-1 text-[10px] text-muted">{f.first_board_share_pct?.toFixed(0)}%</span>
      </td>
      <td className={cn('whitespace-nowrap py-2 pr-3 text-right font-mono text-[12px] tabular-nums', cellTone(s.t1?.ret_pct))}>
        {s.t1 ? `${sgn(s.t1.ret_pct)}%` : '—'}
      </td>
      <td className="whitespace-nowrap py-2 pr-3 text-right">
        {s.t3 ? (
          <span className={cn('font-mono text-[12px] tabular-nums', cellTone(s.t3.ret_pct))}>
            {sgn(s.t3.ret_pct)}%
            <span className="ml-1 text-[10px] text-muted">
              {s.t3.above20_pct.toFixed(0)}/{s.t3.above20_need_pct.toFixed(0)}
            </span>
          </span>
        ) : (
          <span className="text-[11px] text-muted">待 3 日</span>
        )}
      </td>
      <td className={cn('whitespace-nowrap py-2 pr-3 text-right font-mono text-[12px] tabular-nums', cellTone(s.t5?.ret_pct))}>
        {s.t5 ? `${sgn(s.t5.ret_pct)}%` : '—'}
      </td>
      <td className="whitespace-nowrap py-2 pr-3 text-right">
        {s.t20 ? (
          <span className={cn('font-mono text-[12px] tabular-nums', cellTone(s.t20.ret_pct))}>
            {sgn(s.t20.ret_pct)}%
            {s.t20.mdd_pct != null ? (
              <span className="ml-1 text-[10px] text-muted">回撤 {s.t20.mdd_pct.toFixed(1)}%</span>
            ) : null}
          </span>
        ) : s.latest ? (
          <span className={cn('font-mono text-[12px] tabular-nums', cellTone(s.latest.ret_pct))}>
            {sgn(s.latest.ret_pct)}%
            <span className="ml-1 text-[10px] text-muted">第 {s.latest.days} 日</span>
          </span>
        ) : (
          <span className="text-[11px] text-muted">—</span>
        )}
      </td>
      <td className="whitespace-nowrap py-2">
        <VerdictTag v={e.verdict} />
        {e.verdict_at ? <span className="ml-1.5 font-mono text-[10px] text-muted">{e.verdict_at}</span> : null}
      </td>
    </tr>
  )
}

/** 进行中的冲击：一句话状态。账本里唯一「现在」要读的东西，单独拎出来，不埋进历史表。 */
function OpenStrip({ e }: { e: NarrativeShockEvent }) {
  const s = e.settle
  const f = e.frozen
  const days = s.latest?.days
  return (
    <div className="mt-4 border-l-2 border-warning bg-warning/[0.04] py-2.5 pl-3.5">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="text-[13px] font-medium text-foreground">进行中 · {e.date} 点火</span>
        <Tag tone="warn">{REGIME_LABEL[e.regime] ?? e.regime} · 首仓 {e.cap_pct}%</Tag>
        <span className="font-mono text-[11px] tabular-nums text-muted">
          第 {days ?? 0} 天 · 涨停 {f.limit_up} 家 · 广度 {f.above20_pct}%
        </span>
      </div>
      <p className="mt-1 text-[12px] leading-[1.7] text-secondary">
        T+1{' '}
        <span className={cn('font-mono tabular-nums', cellTone(s.t1?.ret_pct))}>
          {s.t1 ? `${sgn(s.t1.ret_pct)}%` : '待'}
        </span>
        {s.latest ? (
          <>
            {' '}· 至今{' '}
            <span className={cn('font-mono tabular-nums', cellTone(s.latest.ret_pct))}>
              {sgn(s.latest.ret_pct)}%（第 {s.latest.days} 天）
            </span>
          </>
        ) : null}
        。第 3 个交易日收盘结算：广度 ≥{e.thresholds.above20_min_pct}%。
      </p>
    </div>
  )
}

function ScoreRow({
  label, actual, prior, note,
}: {
  label: string
  actual: string
  prior: string
  note?: string
}) {
  return (
    <div className="grid grid-cols-[1fr_auto_auto] items-baseline gap-x-4 border-b border-border/60 py-[7px] last:border-0">
      <div className="min-w-0 text-[12px] text-secondary">
        {label}
        {note ? <span className="ml-1.5 text-[11px] text-muted">{note}</span> : null}
      </div>
      <div className="font-mono text-[12px] tabular-nums text-foreground">{actual}</div>
      <div className="w-[76px] text-right font-mono text-[11px] tabular-nums text-muted">{prior}</div>
    </div>
  )
}

export function ShockLedger({
  block, structure, loading, compact = false,
}: {
  block?: NarrativeShocks
  structure?: NarrativeStructure
  loading?: boolean
  /** compact：作为「底层账本」嵌在复盘下面，不再重复今日卡与说明。 */
  compact?: boolean
}) {
  const events = block?.events ?? []
  const liveStart = block?.live_start ?? '2025-05-07'
  const openEvents = events.filter(e => e.verdict === 'open')
  const liveEvents = events.filter(e => e.verdict !== 'open' && e.date >= liveStart)
  const priorEvents = events.filter(e => e.date < liveStart)
  const audit = events.find(e => e.audit)?.audit
  const sb = block?.scoreboard
  const read = sb?.status === 'readable'

  return (
    <div className={compact ? 'mt-3' : 'mt-8'}>
      <div className="flex flex-wrap items-baseline justify-between gap-3">
        <div className="text-[11px] font-medium tracking-[0.18em] text-muted">
        {compact ? '账本 · 每次点火的结算' : '卷零 · 冲击账本'}
      </div>
        <div className="font-mono text-[11px] tabular-nums text-muted">
          {block?.coverage
            ? `${block.coverage.start} ~ ${block.coverage.end} · ${block.coverage.days} 个交易日 · 规则 v${block.rules_version}`
            : loading ? '读取中' : '—'}
          {block?.stale ? <span className="ml-2 text-warning">落后一天</span> : null}
        </div>
      </div>

      {!compact ? (
        <>
          <h2 className="mt-3 text-[22px] font-medium leading-[1.3] tracking-[-0.01em] text-foreground">
            每一次点火，都要在三日之后给一个交代
          </h2>
          <p className="mt-2 max-w-[52em] text-[13px] leading-[1.8] text-secondary">
            这一页不预测下周。它只做一件事：把每一次满足条件的冲击日记下来，
            在 T+1 / T+3 / T+5 / T+20 各结算一次，然后把「规则说的」和「实际发生的」并排放。
            先验是 2014 年以来 116 次冲击的冻结统计；实测从 {block?.coverage?.start ?? '2025-05'} 起累积。
          </p>
          <TodayCard s={structure} />
        </>
      ) : null}

      {block && block.ok === false ? (
        <div className="mt-6 border-l-2 border-warning pl-4 text-[13px] text-secondary">
          账本不可读：{block.error ?? '未知原因'}。上面的「现在」仍可看，历史结算暂缺。
        </div>
      ) : null}

      {openEvents.map(e => <OpenStrip key={e.date} e={e} />)}

      <div className="mt-4 overflow-x-auto">
        <table className="w-full min-w-[760px] border-collapse text-left">
          <thead>
            <tr className="border-b border-border text-[11px] tracking-[0.06em] text-muted">
              <th className="py-1.5 pr-3 font-normal">冲击日</th>
              <th className="py-1.5 pr-3 font-normal">档位 · 首仓</th>
              <th className="py-1.5 pr-3 text-right font-normal">涨停 · 首板</th>
              <th className="py-1.5 pr-3 text-right font-normal">T+1</th>
              <th className="py-1.5 pr-3 text-right font-normal">T+3 · 广度</th>
              <th className="py-1.5 pr-3 text-right font-normal">T+5</th>
              <th className="py-1.5 pr-3 text-right font-normal">T+20 · 至今</th>
              <th className="py-1.5 font-normal">判定</th>
            </tr>
          </thead>
          <tbody>
            {[...openEvents, ...liveEvents].length === 0 ? (
              <tr>
                <td colSpan={8} className="py-6 text-[12px] text-muted">
                  {loading ? '读取中…' : '账本为空：还没有满足条件的冲击日。'}
                </td>
              </tr>
            ) : (
              [...openEvents, ...liveEvents].map(e => <EventRow key={e.date} e={e} />)
            )}
          </tbody>
        </table>
      </div>

      {priorEvents.length > 0 ? (
        <details className="group mt-2 border-t border-border">
          <summary className="flex cursor-pointer select-none list-none items-baseline gap-2 py-2.5 text-[12px] text-muted transition-colors hover:text-foreground [&::-webkit-details-marker]:hidden">
            <span className="shrink-0 transition-transform duration-150 group-open:rotate-90">›</span>
            <span>
              展开全部历史（2005 年以来 {priorEvents.length} 条 · 冻结先验，不参与记分板）
            </span>
          </summary>
          <div className="overflow-x-auto pb-4">
            <table className="w-full min-w-[760px] border-collapse text-left">
              <tbody>
                {priorEvents.map(e => <EventRow key={e.date} e={e} />)}
              </tbody>
            </table>
          </div>
        </details>
      ) : null}

      {audit ? <AuditCard a={audit} /> : null}

      <div className="mt-10 grid gap-8 lg:grid-cols-[1.1fr_1fr]">
        <div>
          <div className="text-[11px] tracking-[0.12em] text-muted">假设记分板</div>
          <div className="mt-2">
            <div className="grid grid-cols-[1fr_auto_auto] gap-x-4 border-b border-border pb-1 text-[10px] text-muted">
              <span>口径</span>
              <span>实测</span>
              <span className="w-[76px] text-right">先验</span>
            </div>
            <ScoreRow
              label="三日确认率"
              actual={`${sb?.confirm_rate_pct ?? '—'}%（${sb?.n_confirmed ?? 0}/${sb?.n_settled ?? 0}）`}
              prior={`${sb?.prior_confirm_rate_pct ?? 49}%`}
              note={read ? undefined : '累积中'}
            />
            <ScoreRow
              label="确认组 T+20 中位"
              actual={sb?.confirmed_f20_median_pct != null ? `${sgn(sb.confirmed_f20_median_pct)}%` : '—'}
              prior={`${sgn(sb?.prior_confirmed_f20_pct ?? 6.6)}%`}
            />
            <ScoreRow
              label="失败组 T+20 中位"
              actual={sb?.failed_f20_median_pct != null ? `${sgn(sb.failed_f20_median_pct)}%` : '—'}
              prior={`${sgn(sb?.prior_failed_f20_pct ?? -0.49)}%`}
            />
          </div>
          <p className="mt-3 text-[11px] leading-[1.8] text-muted">
            {read
              ? '样本已过 10 条，实测与先验的偏差可以当读数看。'
              : `实测仅 ${sb?.n_settled ?? 0} 条已结算，任何偏差都还在噪声里。这一栏现在的用处，是防止把「规则」当「已验证」。`}
          </p>
        </div>

        <div>
          <div className="text-[11px] tracking-[0.12em] text-muted">读法</div>
          <ul className="mt-2 space-y-2 text-[12px] leading-[1.8] text-secondary">
            <li>
              <span className="text-foreground">T+3 的「50/53」</span>是「T+3 收盘的 MA20 上方占比 / 当时要求达到的占比」。
              右边小于左边时，这一条就没过。
            </li>
            <li>
              <span className="text-foreground">失败组也可能赚钱</span>：确认失败只说明「三天内没有形成跟随」，
              不代表 20 日一定亏。账本照实记，不替规则掩饰。
            </li>
            <li>
              <span className="text-foreground">实测从 2025-05-07 起</span>逐日预登记；更早的冲击是历史回放（折叠区），
              只作冻结先验、不参与记分板——两段口径不同，混在一起等于改历史。
            </li>
          </ul>
        </div>
      </div>

      <Note tone="muted" label="这一节不做什么">
        <p>
          不预测下周一涨跌，不给个股，不改仓位以外的任何事情。它只保证一件事：
          <span className="text-foreground">每一次点火都会留下一条不可事后修改的记录</span>，
          三个月后回来看，规则是被支持还是被证伪，一查就知道。
        </p>
      </Note>
    </div>
  )
}
