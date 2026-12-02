/**
 * 每日复盘 —— 这一页的主内容。
 *
 * 为什么不是仪表盘：人每天收盘后要读的是「今天的判断」，不是「今天的分位」。
 * 所以这一节是文章：定性 → 变化 → 归因 → 昨天的检验 → 明天的三态 → 长期假设。
 *
 * 文字由后端按当日数据写死（同数据同文字），前端只负责排版，不做二次判断。
 */
import type { NarrativeReview } from '@/lib/api'
import { cn } from '@/lib/cn'
import { Tag } from '../structural-edge/ui'

const KIND_LABEL: Record<string, { text: string; tone: 'ok' | 'warn' | 'danger' | 'muted' }> = {
  shock: { text: '点火日', tone: 'warn' },
  confirming: { text: '确认窗口', tone: 'warn' },
  confirmed: { text: '确认通过', tone: 'ok' },
  failed: { text: '确认失败', tone: 'danger' },
  washout: { text: '低位弱势', tone: 'muted' },
  quiet: { text: '无事件', tone: 'muted' },
}

/** 把 `**加粗**` 渲染成 strong，其余原样。文字里只有这一种标记。 */
function rich(t: string) {
  const parts = t.split(/\*\*(.+?)\*\*/g)
  return parts.map((p, i) =>
    i % 2 === 1 ? (
      <strong key={i} className="font-medium text-foreground">{p}</strong>
    ) : (
      <span key={i}>{p}</span>
    ),
  )
}

function Para({ text }: { text: string }) {
  return <p className="mt-3 text-[14px] leading-[1.9] text-secondary">{rich(text)}</p>
}

function Playbook({
  pb,
}: {
  pb: { if_up: string; if_flat: string; if_down: string; stop: number | null }
}) {
  const rows: Array<[string, string, string]> = [
    ['涨', 'if_up', pb.if_up],
    ['平', 'if_flat', pb.if_flat],
    ['跌', 'if_down', pb.if_down],
  ]
  return (
    <div className="mt-5 border border-border">
      {rows.map(([tag, key, text]) => (
        <div key={key} className="flex gap-4 border-b border-border/60 px-4 py-3 last:border-0">
          <div className="mt-0.5 w-[26px] shrink-0 text-center font-mono text-[12px] text-muted">{tag}</div>
          <div className="text-[13px] leading-[1.8] text-secondary">{rich(text)}</div>
        </div>
      ))}
      {pb.stop != null ? (
        <div className="flex gap-4 bg-foreground/[0.03] px-4 py-2.5">
          <div className="w-[26px] shrink-0 text-center font-mono text-[12px] text-muted">线</div>
          <div className="text-[13px] leading-[1.8] text-secondary">
            失败线 <span className="font-mono tabular-nums text-foreground">{pb.stop}</span>
            ：收盘跌破它，规则作废，不等第三天。
          </div>
        </div>
      ) : null}
    </div>
  )
}

/**
 * 今天与数据日不一致时的说明。
 *
 * 分时段说人话：周末是休市、盘前是等开盘、盘中是还没收盘、收盘后是结算中、
 * 15:40 之后还没有就是待更新。不用同一句「数据未更新」糊过去——
 * 那会让人在早盘十点以为程序坏了。
 */
export function staleNote(
  date?: string,
  today?: string,
  clock?: { now: string; phase: string },
): { tag: string; text: string } | null {
  if (!date || !today || date === today) return null
  const d = new Date(`${today}T00:00:00`)
  const dow = d.getDay()
  const gap = (d.getTime() - new Date(`${date}T00:00:00`).getTime()) / 86400000
  const now = clock?.now
  let phase = clock?.phase
  if (!phase) phase = dow === 0 || dow === 6 ? 'weekend' : 'after'

  // 长假：后端用交易日探针直接判（phase = holiday），不靠「落后几天」去猜。
  // gap 只用来分「节前最后一天」与「节中第 N 天」，决定说哪句话。
  if (phase === 'holiday' || (phase !== 'weekend' && gap >= 4)) {
    const off = Math.round(gap) - 1 // 中间被跳过的自然日数
    if (off <= 3) {
      return {
        tag: '假期休市',
        text: `今天不开市。${date} 是节前最后一个交易日，这份复盘在开市前一直有效；开市后自动恢复每日更新。`,
      }
    }
    return {
      tag: '假期休市',
      text: `已连续 ${off} 天没有新的收盘数据。${date} 的复盘仍是最近一份，开市当天收盘后恢复更新。`,
    }
  }

  switch (phase) {
    case 'weekend':
      return {
        tag: '休市',
        text: `今天是周${dow === 0 ? '日' : '六'}，没有行情。以下是 ${date}（最近交易日）的复盘，下一交易日开盘前仍然有效。`,
      }
    case 'pre_open':
      return {
        tag: '盘前',
        text: `现在${now ? ` ${now}，` : ''}今天 09:30 开盘。以下是 ${date} 的复盘，今日这篇在收盘后生成。`,
      }
    case 'trading':
      return {
        tag: '盘中',
        text: `现在${now ? ` ${now}，` : ''}今天还没收盘。以下是 ${date} 的复盘，今日这篇在收盘后生成。`,
      }
    case 'break':
      return {
        tag: '午间休市',
        text: `11:30–13:00 休市。以下是 ${date} 的复盘，今日这篇在收盘后生成。`,
      }
    case 'settling':
      return {
        tag: '收盘结算中',
        text: `今天已收盘，复盘通常 15:40 前生成。先看 ${date} 这篇。`,
      }
    default:
      return {
        tag: '待更新',
        text: `今天已收盘，${date} 的复盘仍在生效；今日这篇还没生成，稍后刷新。`,
      }
  }
}

export function DailyReview({ data, loading }: { data?: NarrativeReview; loading?: boolean }) {
  if (loading && !data) {
    return <div className="mt-10 text-[13px] text-muted">正在生成今日复盘…</div>
  }
  if (!data || data.ok === false) {
    return (
      <div className="mt-10 border-l-2 border-warning pl-4 text-[13px] text-secondary">
        复盘不可读：{data?.error ?? '未知原因'}。
      </div>
    )
  }

  const k = KIND_LABEL[data.kind ?? 'quiet'] ?? KIND_LABEL.quiet
  const f = data.facts

  return (
    <article className="mt-8">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <Tag tone={k.tone}>{k.text}</Tag>
        <span className="font-mono text-[12px] tabular-nums text-muted">
          {data.date} · 前一日 {data.prev_date}
        </span>
        {f ? (
          <span className="font-mono text-[12px] tabular-nums text-muted">
            中位 {f.median_pct != null ? `${f.median_pct > 0 ? '+' : ''}${f.median_pct}%` : '—'} · 涨停 {f.limit_up} · 广度 {f.above20}%
          </span>
        ) : null}
      </div>

      {(() => {
        const n = staleNote(data.date, data.today, data.clock)
        if (!n) return null
        return (
          <div className="mt-4 flex items-start gap-3 border-l-2 border-border pl-3">
            <span className="mt-[1px] shrink-0 font-mono text-[11px] tracking-[0.04em] text-muted">{n.tag}</span>
            <span className="max-w-[42em] text-[12px] leading-[1.75] text-muted">{n.text}</span>
          </div>
        )
      })()}

      <h2 className="mt-4 text-[26px] font-medium leading-[1.35] tracking-[-0.01em] text-foreground">
        {data.headline}
      </h2>

      {data.verdict ? (
        <p className="mt-4 max-w-[46em] border-l-2 border-accent pl-4 text-[14px] font-medium leading-[1.8] text-foreground">
          {data.verdict}
        </p>
      ) : null}

      <div className="mt-3 max-w-[46em] border-b border-border pb-1" />

      {(data.sections ?? []).map((sec, idx) => (
        <section key={sec.h} className={cn('max-w-[46em]', idx === 0 ? 'mt-6' : 'mt-9')}>
          <h3 className="flex items-center gap-2.5 text-[14px] font-medium tracking-[0.02em] text-foreground">
            <span aria-hidden className="h-[2px] w-[16px] shrink-0 bg-foreground/35" />
            {sec.h}
          </h3>
          {sec.ps.map((p, i) => <Para key={i} text={p} />)}
          {sec.h === '明天怎么办' && data.playbook ? <Playbook pb={data.playbook} /> : null}
          {sec.table && sec.table.length > 0 ? (
            <div className="mt-4 border border-border">
              <div className="grid grid-cols-[1.4fr_56px_1fr] gap-x-3 border-b border-border px-3 py-1.5 text-[10px] text-muted">
                <span>昨天的判断</span>
                <span>结果</span>
                <span>口径</span>
              </div>
              {sec.table.map((r, i) => (
                <div
                  key={i}
                  className="grid grid-cols-[1.4fr_56px_1fr] items-baseline gap-x-3 border-b border-border/60 px-3 py-2 text-[12px] last:border-0"
                >
                  <span className="text-secondary">{r.claim}</span>
                  <span
                    className={cn(
                      'font-mono text-[11px]',
                      r.result === 'hit' ? 'text-bull' : r.result === 'miss' ? 'text-bear' : 'text-muted',
                    )}
                  >
                    {r.result === 'hit' ? '兑现' : r.result === 'miss' ? '未中' : '待验'}
                  </span>
                  <span className="text-[11px] text-muted">{r.detail}</span>
                </div>
              ))}
            </div>
          ) : null}
        </section>
      ))}

      {data.history && data.history.length > 1 ? (
        <div className="mt-12 max-w-[46em] border-t border-border pt-4">
          <div className="text-[11px] tracking-[0.12em] text-muted">往期复盘</div>
          <ul className="mt-2 space-y-1.5">
            {data.history.slice(0, 10).map(h => (
              <li key={h.date} className="flex gap-3 text-[12px] leading-[1.7]">
                <span className="w-[76px] shrink-0 font-mono tabular-nums text-muted">{h.date}</span>
                <span className="text-secondary">{h.headline}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </article>
  )
}
