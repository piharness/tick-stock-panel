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
import type { NarrativeShockEvent, NarrativeShocks, NarrativeStructure } from '@/lib/api'
import { cn } from '@/lib/cn'
import { Callout, Tag } from '../structural-edge/ui'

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

      <div className="mt-8 overflow-x-auto">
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
            {events.length === 0 ? (
              <tr>
                <td colSpan={8} className="py-6 text-[12px] text-muted">
                  {loading ? '读取中…' : '账本为空：还没有满足条件的冲击日。'}
                </td>
              </tr>
            ) : (
              events.map(e => <EventRow key={e.date} e={e} />)
            )}
          </tbody>
        </table>
      </div>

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
              <span className="text-foreground">台账起点是 2025-05</span>，因为 regime_history 从那里开始。
              2014 年以来的 80 次冲击只作为先验，不混入实测——两段口径不同，混在一起等于改历史。
            </li>
          </ul>
        </div>
      </div>

      <Callout tone="muted" label="这一节不做什么">
        <p>
          不预测下周一涨跌，不给个股，不改仓位以外的任何事情。它只保证一件事：
          <span className="text-foreground">每一次点火都会留下一条不可事后修改的记录</span>，
          三个月后回来看，规则是被支持还是被证伪，一查就知道。
        </p>
      </Callout>
    </div>
  )
}
