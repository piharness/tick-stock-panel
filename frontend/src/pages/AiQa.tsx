/**
 * 问盘 —— 一个问题、一天数据、一条判断。
 *
 * 这一页要解决的是「我想知道今天这一件事」，不是「给我一份今天的报告」。
 * 固定复盘（/review）回答的是后者：它每天问同一个问题，所以输出可以模板化。
 * 一旦用户问的是具体的一句人话，模板就没用了 —— 需要的是**把这句话接到当天的
 * 数据上**，并且让 AI 拿到两块它自己不会去算的旁证：
 *
 *   1) 昨日涨跌分组 → 今天谁在涨（回答"是不是跌深反抽"，两页同样的指数涨幅
 *      在这里才分得开，见 ai_qa._grouped_reaction_block）；
 *   2) regime_history 的条件前瞻分布（回答"这个形态历史上后来怎么了"，
 *      而不是让模型凭印象说"通常会有延续"）。
 *
 * 页面顺序就是提问顺序，与 /etf-intraday 的「决策面」同一条：
 *   1) 问什么（输入 + 常用问法，首屏一眼）；
 *   2) 数据怎么答（正文 + 右侧读数栏：口径、旁证、事后验没验）；
 *   3) 问过的（按日留档，明天回来看今天答得对不对）。
 *
 * 三条口径不在页面重算：
 *   - 旁证数字一律用后端 meta 里的快照，不在这里二次计算（页面算一遍、
 *     记录里存另一遍，回看时就会对不上）；
 *   - 「事后验证」只报中位涨幅的累计，不报指数涨幅（指数由权重股决定）；
 *   - 数据不足时显示「看不到」，不补零 —— 零会被读成"平盘"。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowUpRight, Copy, Loader2, Play, Sparkles, Trash2 } from 'lucide-react'
import {
  api,
  type AiQaAnalogStat,
  type AiQaContext,
  type AiQaOutcome,
  type AiQaRecord,
} from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import {
  Badge, Button, Callout, Dot, PageFrame, RailBlock, ReaderLayout,
  SectionHeading, Tabs,
} from '@/components/ui'
import { DateInput } from '@/components/DateInput'
import { MarkdownRenderer } from '@/components/financials/MarkdownRenderer'
import { toast } from '@/components/Toast'
import { cn } from '@/lib/cn'

const TABS: Array<{ key: 'ask' | 'history'; label: string; note: string }> = [
  { key: 'ask', label: '提问', note: '问一件事' },
  { key: 'history', label: '历史', note: '按日回看' },
]
type TabKey = (typeof TABS)[number]['key']

/** 常用问法 —— 不是「模板」，是把用户真会问的那句话写下来，省掉冷启动的空输入。 */
const PRESETS = [
  '今天股市的走向有什么猫腻',
  '今天涨的是哪些票，钱是从哪儿来的',
  '这个位置，明天还有延续性吗',
  '高位股今天怎么样了，情绪顶端还活着吗',
] as const

type Phase = 'idle' | 'loading' | 'streaming' | 'done' | 'error'

/** 与后端 MAX_QUESTION_CHARS 同值：前端先挡，避免用户写完 3000 字才被告知太长。 */
const MAX_QUESTION = 2000

interface AnswerMeta {
  as_of?: string
  model?: string
  summary?: string
  context?: AiQaContext
}

function pct(v: number | null | undefined, digits = 2) {
  if (v == null) return '—'
  return `${v > 0 ? '+' : ''}${(v * 100).toFixed(digits)}%`
}

function todayIso() {
  return new Date().toLocaleDateString('sv-SE')
}

/** 涨跌染色只给价格/收益 —— 与全站一致：红涨绿跌。 */
function toneOf(v: number | null | undefined) {
  if (v == null) return 'text-secondary'
  return v > 0 ? 'text-bull' : v < 0 ? 'text-bear' : 'text-secondary'
}

export function AiQa() {
  const [tab, setTab] = useState<TabKey>('ask')
  const [question, setQuestion] = useState('')
  const [asOf, setAsOf] = useState('')
  const [phase, setPhase] = useState<Phase>('idle')
  const [content, setContent] = useState('')
  const [meta, setMeta] = useState<AnswerMeta>({})
  const [error, setError] = useState('')
  const [viewing, setViewing] = useState<AiQaRecord | null>(null)

  const qc = useQueryClient()
  const streamRef = useRef(0)     // 每次提问自增；旧流发现序号变了就停手
  const savedRef = useRef(false)  // 本次流是否已落档，避免重复保存

  const datesQuery = useQuery({
    queryKey: QK.aiQaDates,
    queryFn: () => api.aiQaDates(120),
    staleTime: 10 * 60_000,
  })
  const recordsQuery = useQuery({
    queryKey: QK.aiQaRecords,
    queryFn: () => api.aiQaRecords(),
    staleTime: 60_000,
  })
  const records = useMemo<AiQaRecord[]>(
    () => recordsQuery.data?.records ?? [],
    [recordsQuery.data],
  )

  // 「今天」到底指哪天：行情最新日（盘中就有），不是 regime 最新日（盘后才有）。
  // 用 regime 的日期会让页面在盘中把数据日显示成昨天。
  const latestDate = datesQuery.data?.latest_market
    ?? datesQuery.data?.dates?.[0]
    ?? todayIso()

  // 当前展示的这天：历史回看优先，否则用控件值 / 流的 meta
  const shownDate = viewing?.as_of ?? meta.as_of ?? (asOf || latestDate)

  const outcomeQuery = useQuery({
    queryKey: QK.aiQaOutcome(shownDate),
    queryFn: () => api.aiQaOutcome(shownDate),
    staleTime: 5 * 60_000,
    enabled: !!shownDate,
  })

  // 同一问题曾被问过几次 —— 历史列表里给一个「又问了」的提示，
  // 因为同一个问题跨日重问，本身就是读者最想横向比的东西。
  const questionCounts = useMemo(() => {
    const m = new Map<string, number>()
    for (const r of records) m.set(r.question.trim(), (m.get(r.question.trim()) ?? 0) + 1)
    return m
  }, [records])

  const ask = useCallback(async (raw?: string) => {
    // 按钮在生成中会 disabled，但快捷键不会自己变哑：⌘/Ctrl+Enter 曾经能在
    // 生成途中再发一次请求（白烧一次模型调用，前一次的回答被丢弃）。
    if (phase === 'loading' || phase === 'streaming') return
    const q = (raw ?? question).trim()
    if (!q) {
      toast('先写下要问的问题', 'error')
      return
    }
    if (raw) setQuestion(raw)

    // 序号自增就是「取消」：旧流每收到一个 chunk 都会比对序号，不等就自己停手。
    const seq = ++streamRef.current
    savedRef.current = false
    setViewing(null)
    setPhase('loading')
    setContent('')
    setMeta({})
    setError('')
    setTab('ask')

    const target = asOf || undefined
    try {
      for await (const chunk of api.aiQaAskStream(q, target)) {
        if (streamRef.current !== seq) return
        if (chunk.type === 'meta') {
          setMeta({
            as_of: chunk.as_of,
            model: chunk.model,
            summary: chunk.summary,
            context: chunk.context,
          })
          setPhase('streaming')
        } else if (chunk.type === 'delta') {
          setPhase('streaming')
          setContent(prev => prev + (chunk.content ?? ''))
        } else if (chunk.type === 'error') {
          setPhase('error')
          setError(chunk.message ?? '回答失败')
          return
        } else if (chunk.type === 'done') {
          setPhase('done')
        }
      }
      if (streamRef.current !== seq) return
      setPhase(p => (p === 'error' ? p : 'done'))
    } catch (e) {
      if (streamRef.current !== seq) return
      setPhase('error')
      setError(e instanceof Error ? e.message : String(e))
    }
  }, [question, asOf, phase])

  // 完成后自动落档：用户不需要额外按一次「保存」，
  // 而留档是这页存在的前提（明天要回看今天）。
  useEffect(() => {
    if (phase !== 'done' || savedRef.current) return
    if (!content.trim() || !meta.as_of) return
    savedRef.current = true
    api.aiQaSaveRecord({
      as_of: meta.as_of,
      question: question.trim(),
      content,
      summary: meta.summary ?? '',
      model: meta.model ?? '',
      context: meta.context,
    }).then(() => {
      qc.invalidateQueries({ queryKey: QK.aiQaRecords })
    }).catch(() => {
      // 落档失败不覆盖回答：正文已经在屏幕上，提示一句就够
      toast('回答已生成，但留档失败（不影响本次阅读）', 'error')
    })
  }, [phase, content, meta, question, qc])

  const openRecord = useCallback((r: AiQaRecord) => {
    streamRef.current++
    // 这条记录本来就在档里。不置位的话，下面的自动落档 effect 会看到
    // phase=done + content + meta.as_of 全齐，把同一条再存一遍 —— 历史里
    // 就多出一条一模一样的副本（2026-12-08 修）。
    savedRef.current = true
    setViewing(r)
    setQuestion(r.question)
    setContent(r.content)
    setMeta({ as_of: r.as_of, model: r.model, summary: r.summary, context: r.context })
    setError('')
    setPhase('done')
    setTab('ask')
  }, [])

  const removeRecord = useCallback(async (r: AiQaRecord) => {
    try {
      await api.aiQaDeleteRecord(r.id)
      toast('已删除这条记录', 'success')
      if (viewing?.id === r.id) {
        setViewing(null)
        setContent('')
        setPhase('idle')
      }
      qc.invalidateQueries({ queryKey: QK.aiQaRecords })
    } catch {
      toast('删除失败', 'error')
    }
  }, [qc, viewing])

  const copy = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(content)
      toast('已复制 Markdown 原文', 'success')
    } catch {
      toast('复制失败', 'error')
    }
  }, [content])

  const isRunning = phase === 'loading' || phase === 'streaming'
  const ctx = meta.context ?? {}
  const outcome = outcomeQuery.data

  return (
    <PageFrame
      title="问盘"
      eyebrow="问盘 · 一个问题、一天数据、一条判断"
      subtitle="先问，再看数字怎么答；答过的都留在这一天，明天回来验。"
      meta={
        <>
          <span className="font-mono tabular-nums">数据日 {shownDate}</span>
          <span className="text-muted">·</span>
          <span className="font-mono">{meta.model || '模型待定'}</span>
        </>
      }
      actions={
        <>
          <DateInput
            value={asOf}
            onChange={setAsOf}
            max={latestDate}
            ariaLabel="提问针对的交易日"
            className="h-8 w-[132px] rounded-btn border border-border bg-elevated px-2 text-[12px] text-foreground"
            placeholder="最新交易日"
          />
          <Button
            icon={isRunning ? Loader2 : Play}
            variant="solid"
            onClick={() => ask()}
            disabled={isRunning}
            title={asOf ? `针对 ${asOf} 提问` : '针对最新交易日提问'}
          >
            {isRunning ? '生成中' : '提问'}
          </Button>
        </>
      }
      tabs={<Tabs items={TABS} value={tab} onChange={k => setTab(k as TabKey)} idPrefix="aiqa" />}
      width="reading"
      sticky
    >
      {tab === 'ask' ? (
        <div className="flex flex-col gap-8 pb-16">
          {/* 1) 问什么 */}
          <section>
            <SectionHeading
              title="问什么"
              lead="问题会连同当天的盘面、昨日涨跌分组、历史同类形态一起交给模型。"
              right={
                asOf ? (
                  <Badge tone="warn" mono>针对 {asOf}</Badge>
                ) : (
                  <Badge tone="neutral" mono>最新 {latestDate}</Badge>
                )
              }
            />
            <div className="mt-3">
              <textarea
                value={question}
                onChange={e => setQuestion(e.target.value)}
                onKeyDown={e => {
                  if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') { e.preventDefault(); ask() }
                }}
                rows={2}
                maxLength={MAX_QUESTION}
                placeholder="比如：今天股市的走向有什么猫腻？（⌘/Ctrl + Enter 直接提问）"
                className="w-full resize-none rounded-btn border border-border bg-elevated px-3 py-2.5 text-[13px] leading-[1.6] text-foreground outline-none transition-colors placeholder:text-muted focus:border-accent"
              />
              {question.length > MAX_QUESTION * 0.8 ? (
                <div className="mt-1 text-right text-[10px] text-muted">
                  <span className={question.length >= MAX_QUESTION ? 'text-warning' : undefined}>
                    {question.length}
                  </span>
                  {' / '}{MAX_QUESTION}
                </div>
              ) : null}
              <div className="mt-2 flex flex-wrap items-center gap-1.5">
                {PRESETS.map(p => (
                  <button
                    key={p}
                    type="button"
                    onClick={() => ask(p)}
                    disabled={isRunning}
                    className={cn(
                      'rounded-chip border border-border bg-elevated/60 px-2 py-1 text-[11px] text-secondary',
                      'transition-colors hover:border-accent/60 hover:text-foreground',
                      'disabled:cursor-not-allowed disabled:opacity-50',
                    )}
                  >
                    {p}
                  </button>
                ))}
              </div>
            </div>
          </section>

          {/* 2) 答案 */}
          {phase === 'error' ? (
            <Callout tone="danger" title="这次没答上来">
              <div className="text-[12.5px] leading-[1.7]">{error || '未知错误'}</div>
              <div className="mt-1.5 text-[11px] text-muted">
                常见原因：AI 未配置或额度用尽（设置 → AI）、该交易日没有数据、问题过长。
              </div>
            </Callout>
          ) : null}

          {phase === 'idle' && !content ? (
            <EmptyState
              presetCount={PRESETS.length}
              recordsCount={records.length}
              onPickAsk={() => setTab('history')}
            />
          ) : null}

          {phase !== 'idle' && (content || isRunning) ? (
            <ReaderLayout
              rail={
                <>
                  <RailBlock label="本次口径">
                    <div className="flex flex-col gap-1">
                      <span>数据日 <span className="font-mono tabular-nums text-foreground">{meta.as_of ?? '—'}</span></span>
                      <span>模型 <span className="font-mono text-foreground">{meta.model ?? '—'}</span></span>
                      <span className="text-muted">{meta.summary ?? '—'}</span>
                    </div>
                  </RailBlock>

                  <RailBlock label="旁证 · 昨日涨跌分组">
                    {ctx.has_reaction && ctx.reaction?.spearman != null ? (
                      <div className="flex flex-col gap-1.5">
                        <div>
                          秩相关{' '}
                          <span className={cn('font-mono tabular-nums', ctx.reaction.spearman < 0 ? 'text-bull' : 'text-bear')}>
                            {ctx.reaction.spearman.toFixed(3)}
                          </span>
                          <div className="text-muted">
                            {ctx.reaction.spearman < -0.2
                              ? '为负 → 涨的是昨天跌的（跌深反抽）'
                              : ctx.reaction.spearman > 0.2
                                ? '为正 → 强者恒强'
                                : '接近 0 → 无明显方向'}
                          </div>
                        </div>
                        <div className="flex flex-col gap-0.5">
                          {ctx.reaction.groups.slice(0, 3).map(g => (
                            <div key={g.label} className="flex items-baseline justify-between gap-2">
                              <span className="truncate">{g.label}</span>
                              <span className={cn('font-mono tabular-nums', toneOf(g.median_pct))}>{pct(g.median_pct)}</span>
                            </div>
                          ))}
                          {ctx.reaction.groups.length > 3 ? (
                            <div className="text-muted">…另 {ctx.reaction.groups.length - 3} 组（昨日越强越弱）</div>
                          ) : null}
                        </div>
                        <div className="text-muted">对照日 {ctx.reaction.prev_day} · n={ctx.reaction.total}</div>
                      </div>
                    ) : (
                      <span className="text-muted">这一天的分组数据不完整，未纳入本次回答。</span>
                    )}
                  </RailBlock>

                  <RailBlock label="旁证 · 历史同类形态">
                    {ctx.has_analog && ctx.analog ? (
                      <AnalogMini analog={ctx.analog} />
                    ) : (
                      <span className="text-muted">历史类比不可用。</span>
                    )}
                  </RailBlock>

                  <RailBlock label="事后验证">
                    <OutcomeBlock date={shownDate} outcome={outcome} loading={outcomeQuery.isLoading} />
                  </RailBlock>
                </>
              }
            >
              <div className="flex items-center justify-between gap-3 pb-2">
                <div className="flex min-w-0 items-center gap-2">
                  <Dot tone={isRunning ? 'warn' : phase === 'done' ? 'accent' : 'neutral'} />
                  <span className="truncate text-[11px] text-secondary">
                    {viewing ? `留档 ${viewing.created_at.replace('T', ' ').slice(0, 16)}` : isRunning ? '生成中…' : '已留档'}
                  </span>
                  {viewing ? <Badge tone="neutral">回看</Badge> : null}
                </div>
                <div className="flex shrink-0 items-center gap-1">
                  {content ? <Button icon={Copy} size="sm" onClick={copy}>复制</Button> : null}
                  {viewing ? (
                    <Button icon={ArrowUpRight} size="sm" onClick={() => { setViewing(null); setContent(''); setPhase('idle') }}>
                      回到提问
                    </Button>
                  ) : null}
                </div>
              </div>

              <div className="border-t border-border pt-5">
                {viewing ? (
                  <div className="mb-4 text-[13px] text-secondary">
                    <span className="text-muted">问：</span>
                    {viewing.question}
                  </div>
                ) : null}
                {content ? (
                  <MarkdownRenderer content={content} />
                ) : (
                  <div className="flex items-center gap-2 text-[13px] text-muted">
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    正在装配盘面与旁证…
                  </div>
                )}
                {isRunning && content ? <span className="ml-0.5 inline-block h-3.5 w-1 animate-pulse bg-accent align-middle" /> : null}
              </div>
            </ReaderLayout>
          ) : null}
        </div>
      ) : (
        <HistoryView
          records={records}
          loading={recordsQuery.isLoading}
          questionCounts={questionCounts}
          activeId={viewing?.id}
          onOpen={openRecord}
          onDelete={removeRecord}
        />
      )}
    </PageFrame>
  )
}

// ================================================================
// 子视图
// ================================================================

function EmptyState({
  presetCount, recordsCount, onPickAsk,
}: { presetCount: number; recordsCount: number; onPickAsk: () => void }) {
  return (
    <div className="rounded-card border border-border bg-surface/60 px-5 py-6">
      <div className="flex items-center gap-2 text-[13px] font-medium text-foreground">
        <Sparkles className="h-3.5 w-3.5 text-accent" />
        还没问过
      </div>
      <p className="mt-2 max-w-[62ch] text-[13px] leading-[1.75] text-secondary">
        上面有 {presetCount} 个常用问法，点一下就直接发问；也可以自己写。
        回答会连着当天的盘面数字、昨日涨跌分组、历史同类形态一起生成，并自动留档到这一天。
      </p>
      {recordsCount > 0 ? (
        <div className="mt-4 flex items-center gap-2">
          <Button icon={ArrowUpRight} size="sm" onClick={onPickAsk}>
            回看已留档的 {recordsCount} 条
          </Button>
        </div>
      ) : null}
    </div>
  )
}

function AnalogMini({ analog }: { analog: NonNullable<AiQaContext['analog']> }) {
  // 只展示「最接近今天形态」的那一条（条件 C）；拿不到就退到 A。
  // 其余条件在正文里由模型引用 —— 侧栏是复核栏，不是统计表。
  const entries = Object.entries(analog as Record<string, unknown>)
    .filter(([k, v]) => v != null && typeof v === 'object' && (k.startsWith('C') || k.startsWith('A')))
  if (!entries.length) return <span className="text-muted">历史类比不可用。</span>
  const [name, stat] = entries[0]
  return <AnalogStatBlock name={name} stat={stat as Record<string, unknown>} />
}

function AnalogStatBlock({
  name, stat,
}: { name: string; stat: Record<string, unknown> }) {
  const n = typeof stat.n === 'number' ? stat.n : null
  const pick = (k: string): AiQaAnalogStat | null => {
    const v = stat[k]
    return v != null && typeof v === 'object' ? (v as AiQaAnalogStat) : null
  }
  const rows: Array<[string, AiQaAnalogStat | null]> = [
    ['次日', pick('m1')],
    ['后 3 日', pick('cum3')],
    ['后 5 日', pick('cum5')],
  ]
  return (
    <div className="flex flex-col gap-1.5">
      <div className="truncate text-foreground">{name}</div>
      <div className="flex flex-col gap-0.5">
        {rows.map(([label, s]) => (
          <div key={label} className="flex items-baseline justify-between gap-2">
            <span>{label}</span>
            {s ? (
              <span className="font-mono tabular-nums">
                <span className={toneOf(s.median)}>{pct(s.median)}</span>
                <span className="ml-1.5 text-muted">{Math.round(s.win * 100)}%</span>
              </span>
            ) : <span className="text-muted">—</span>}
          </div>
        ))}
      </div>
      <div className="text-muted">n={n ?? '—'} · 中位涨幅累计 / 为正比例</div>
    </div>
  )
}

function OutcomeBlock({
  date, outcome, loading,
}: { date: string; outcome?: AiQaOutcome; loading: boolean }) {
  if (loading) return <span className="text-muted">读取中…</span>
  if (!outcome) return <span className="text-muted">—</span>
  if (!outcome.available) {
    // 后端 reason 是诊断语言（"该日不在 regime_history 中"），读者看到的是
    // 「还没到时候」—— 技术原因留在日志里，页面只说人话。
    const friendly = /regime_history/.test(outcome.reason ?? '')
      ? '今天收盘并入 regime 后才有读数'
      : outcome.reason ?? '这一天还没有后续数据'
    return (
      <div className="flex flex-col gap-1">
        <span className="text-muted">{friendly}</span>
        <span className="text-muted">
          并入后这里显示次日 / 后 3 日 / 后 5 日的实际走势（全市场中位涨幅累计）。
        </span>
      </div>
    )
  }
  const rows: Array<[string, number | null | undefined, string]> = [
    ['次日', outcome.t1?.median_pct, outcome.t1?.date ?? ''],
    ['后 3 日', outcome.t3?.cum_median_pct, outcome.t3?.date ?? ''],
    ['后 5 日', outcome.t5?.cum_median_pct, outcome.t5?.date ?? ''],
  ]
  const hasAny = rows.some(r => r[1] != null)
  return (
    <div className="flex flex-col gap-1">
      {hasAny ? rows.map(([label, v, d]) => (
        <div key={label} className="flex items-baseline justify-between gap-2">
          <span>{label}</span>
          {v != null ? (
            <span className="font-mono tabular-nums">
              <span className={toneOf(v)}>{pct(v)}</span>
              <span className="ml-1.5 text-muted">{d.slice(5)}</span>
            </span>
          ) : <span className="text-muted">—</span>}
        </div>
      )) : <span className="text-muted">还没有后续交易日</span>}
      <div className="mt-0.5 text-muted">
        {hasAny
          ? '全市场中位涨幅累计，不是指数涨跌 —— 回答的是「大多数股票后来怎么了」。'
          : `${date} 收盘并入后才有读数。`}
      </div>
    </div>
  )
}

function HistoryView({
  records, loading, questionCounts, activeId, onOpen, onDelete,
}: {
  records: AiQaRecord[]
  loading: boolean
  questionCounts: Map<string, number>
  activeId?: string
  onOpen: (r: AiQaRecord) => void
  onDelete: (r: AiQaRecord) => void
}) {
  // 按交易日分组，组内保留 created_at 倒序（后端已排序）
  const grouped = useMemo(() => {
    const m = new Map<string, AiQaRecord[]>()
    for (const r of records) {
      const arr = m.get(r.as_of) ?? []
      arr.push(r)
      m.set(r.as_of, arr)
    }
    return [...m.entries()].sort((a, b) => (a[0] < b[0] ? 1 : -1))
  }, [records])

  if (loading) {
    return (
      <div className="flex items-center gap-2 py-10 text-[13px] text-muted">
        <Loader2 className="h-3.5 w-3.5 animate-spin" /> 读取留档…
      </div>
    )
  }
  if (!records.length) {
    return (
      <div className="rounded-card border border-border bg-surface/60 px-5 py-6 text-[13px] text-secondary">
        还没有留档。问过一次之后，这里会按交易日攒起来 —— 明天回来看今天答得对不对。
      </div>
    )
  }

  return (
    <div className="flex flex-col gap-7 pb-16">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-muted">
        <span>共 <span className="font-mono tabular-nums text-foreground">{records.length}</span> 条</span>
        <span>·</span>
        <span><span className="font-mono tabular-nums text-foreground">{grouped.length}</span> 个交易日</span>
        <span>·</span>
        <span>点条目回到那一天的回答；同一天重复提问会各留一版</span>
      </div>

      {grouped.map(([day, items]) => (
        <section key={day}>
          <SectionHeading
            title={<span className="font-mono tabular-nums">{day}</span>}
            right={<span className="text-[11px] text-muted">{items.length} 条</span>}
          />
          <div className="mt-2 flex flex-col">
            {items.map(r => {
              // 次数是「这个问题一共被问过几次」，跨日也算 —— 所以标签不能说
              // 「同日重问」：12-08 问过、12-09 再问，12-08 那条并不在同日重问。
              const times = questionCounts.get(r.question.trim()) ?? 0
              return (
                <div
                  key={r.id}
                  className={cn(
                    'group flex items-start gap-3 border-b border-border/60 px-1 py-3 transition-colors',
                    activeId === r.id ? 'bg-elevated/70' : 'hover:bg-elevated/40',
                  )}
                >
                  <button
                    type="button"
                    onClick={() => onOpen(r)}
                    className="min-w-0 flex-1 text-left"
                  >
                    <div className="flex items-baseline gap-2">
                      <span className="truncate text-[13px] font-medium text-foreground">{r.question}</span>
                      {times > 1 ? <Badge tone="warn">问过 {times} 次</Badge> : null}
                    </div>
                    <div className="mt-1 line-clamp-2 text-[11px] leading-[1.65] text-muted">
                      {r.summary || r.content.replace(/[#*\n]/g, ' ').slice(0, 90)}
                    </div>
                  </button>
                  <div className="flex shrink-0 items-center gap-2 pt-0.5">
                    <span className="hidden text-[10px] text-muted sm:block">
                      {r.created_at.replace('T', ' ').slice(11, 16)}
                      {r.model ? ` · ${r.model}` : ''}
                    </span>
                    <button
                      type="button"
                      onClick={() => onDelete(r)}
                      title="删除这条记录"
                      className="rounded-chip p-1 text-muted opacity-0 transition-opacity hover:text-danger group-hover:opacity-100"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>
              )
            })}
          </div>
        </section>
      ))}

      <Callout tone="neutral" title="留档怎么用">
        每条记录都带当次的旁证快照（昨日涨跌分组的秩相关、历史类比的中位与胜率），
        所以隔一天再看时，正文里引用的数字仍能对上 —— 不会出现「页面上是 −0.52、
        记录里是另一个数」这种对不上的情况。
      </Callout>
    </div>
  )
}
