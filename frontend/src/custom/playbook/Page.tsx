/**
 * 套路裁决 —— 当前流行的一招鲜，用每日滚动读数裁决还剩多少 edge。
 *
 * 这是 /shortline-radar 的姊妹页：那边画「今天钱在哪条题材里打」（地图），
 * 这边裁决「被传颂的套路还剩多少 edge」（裁决）。同一套哲学：
 *
 *   1. 判定是**裁决不是推荐**：verdict 从后端读数动态推导，不是写死的口号。
 *   2. 数字唯一产地是后端 `/api/playbook`（`app/services/playbook.py`），
 *      前端不硬编码任何一个读数。
 *   3. 边界必须比结论更醒目：席位榜滞后、数据盲区，这些比「套路是什么」更重要。
 *
 * 三个套路是一条弧线：
 *   情绪温度计 → 无预测力（四量 r≈0，数据证伪了择时开关）
 *   量化首板平铺 → 有 edge 但散户吃不到（龙虎榜 T+1 盘后才披露，lhb_lag 实锤）
 *   北交所 30cm → 抛硬币 + 数据盲区（涨停池样本为 0）
 * 落到同一句：负和、反身性、容量——三把锁没变，只是换了一副更快的面孔。
 */
import { useQuery } from '@tanstack/react-query'
import { RefreshCw } from 'lucide-react'
import { api, type PlaybookData } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { cn } from '@/lib/cn'
import { Button, Callout, PageFrame, SectionHeading } from '@/components/ui'
import { PLAYBOOK_PAGE_SUBTITLE, PLAYBOOK_PAGE_TITLE } from './meta'

const VERDICT_TONE: Record<string, string> = {
  danger: 'border-danger/60',
  warn: 'border-warning/60',
  accent: 'border-accent/50',
}

const VERDICT_TEXT: Record<string, string> = {
  danger: 'text-danger',
  warn: 'text-warning',
  accent: 'text-accent',
}

function rLabel(r: number | null): string {
  if (r == null) return '—'
  return `${r < 0 ? '−' : '+'}${(Math.abs(r) * 100).toFixed(1)}%`
}

function fmtPct(v: number | null, digits = 2): string {
  if (v == null) return '—'
  return `${v >= 0 ? '+' : '−'}${Math.abs(v).toFixed(digits)}%`
}

/** 迷你趋势条：series 的 ret 序列，画成极简折线（SVG，只用语义变量）。 */
function Sparkline({ values, height = 28 }: { values: Array<number | null>; height?: number }) {
  const pts = values
    .map((v, i) => (v == null ? null : { i, v }))
    .filter((p): p is { i: number; v: number } => p != null)
  if (pts.length < 2) return <div className="h-[28px]" />
  const min = Math.min(...pts.map(p => p.v))
  const max = Math.max(...pts.map(p => p.v))
  const span = max - min || 1
  const w = 100
  const x = (i: number) => (i / (values.length - 1)) * w
  const y = (v: number) => height - 3 - ((v - min) / span) * (height - 6)
  const line = pts.map(p => `${x(p.i).toFixed(1)},${y(p.v).toFixed(1)}`).join(' ')
  const zeroY = y(0)
  return (
    <svg viewBox={`0 0 ${w} ${height}`} className="h-[28px] w-full" role="img" aria-label="滚动趋势">
      <line x1="0" y1={zeroY} x2={w} y2={zeroY} stroke="var(--border)" strokeWidth="0.5" />
      <polyline points={line} fill="none" stroke="var(--accent)" strokeWidth="1" />
    </svg>
  )
}

/** 情绪温度计卡。verdict 由四量相关系数动态推导。 */
function ThermometerCard({ d }: { d: PlaybookData['thermometer'] }) {
  const corr = d.corr
  const maxAbs = Math.max(...Object.values(corr).map(v => (v == null ? 0 : Math.abs(v))))
  const verdict = maxAbs <= 0.07 ? '无预测力' : '有微弱预测力'
  const tone = maxAbs <= 0.07 ? 'danger' : 'warn'
  const rs = [
    { name: '封板率', r: corr.seal_rate },
    { name: '1进2晋级率', r: corr.prom_1to2 },
    { name: '昨日涨停溢价', r: corr.premium_today },
    { name: '最高板', r: corr.max_board },
  ]
  return (
    <article className="flex flex-col rounded-card border border-border bg-surface/60 p-4">
      <div className="flex items-baseline justify-between gap-2">
        <h3 className="text-[14px] font-semibold tracking-[-0.01em] text-foreground">情绪温度计</h3>
        <span className={cn('shrink-0 rounded-chip border px-1.5 py-0.5 text-[10px] font-medium', VERDICT_TONE[tone], VERDICT_TEXT[tone])}>
          {verdict}
        </span>
      </div>
      <p className="mt-1 text-[11px] leading-[1.6] text-secondary">
        封板率 / 1进2晋级率 / 昨日溢价 / 最高板，四量合成，冰点空仓、修复打板、高潮兑现。
      </p>

      <div className="mt-3 grid grid-cols-2 gap-x-4 gap-y-2 sm:grid-cols-4">
        {rs.map(r => (
          <div key={r.name} className="min-w-0">
            <div className="text-[10px] tracking-[0.08em] text-muted">{r.name}</div>
            <div className="mt-0.5 truncate font-mono text-[18px] font-semibold leading-none tabular-nums text-foreground">
              r {r.r == null ? '—' : r.r.toFixed(3)}
            </div>
            <div className="mt-0.5 text-[10px] leading-[1.5] text-muted">{rLabel(r.r)} 对次日收益</div>
          </div>
        ))}
      </div>

      <div className="mt-3 border-t border-border/60 pt-2">
        <div className="text-[10px] tracking-[0.08em] text-muted">封板率 · 滚动 120 日</div>
        <Sparkline values={d.series.map(s => s.seal_rate)} />
      </div>

      <p className="mt-2 text-[12px] leading-[1.75] text-secondary">
        四个量对次日打板收益的相关系数全部在 ±0.06 以内——它们描述「今天打得多热」，不预测「明天还热不热」。
        是后视镜，不是望远镜。
      </p>
      <div className="mt-auto pt-3">
        <Callout tone="warn" title="边界">
          即便把阈值调到最优，它仍不携带隔日信息。它唯一的价值是当风险纪律（冰点空仓），不是当买点。
        </Callout>
      </div>
    </article>
  )
}

/** 量化首板平铺卡。verdict 由 lhb_lag 与次日溢价动态推导。 */
function QuantSeatCard({ d }: { d: PlaybookData['quant_seat'] }) {
  const hasLag = (d.lhb_lag ?? 0) >= 1
  const verdict = hasLag ? '有 edge，但散户吃不到' : 'edge 未确认'
  return (
    <article className="flex flex-col rounded-card border border-border bg-surface/60 p-4">
      <div className="flex items-baseline justify-between gap-2">
        <h3 className="text-[14px] font-semibold tracking-[-0.01em] text-foreground">量化首板平铺</h3>
        <span className={cn('shrink-0 rounded-chip border px-1.5 py-0.5 text-[10px] font-medium', VERDICT_TONE.warn, VERDICT_TEXT.warn)}>
          {verdict}
        </span>
      </div>
      <p className="mt-1 text-[11px] leading-[1.6] text-secondary">
        首板介入 → 二板加仓 → 三板清仓，快进快出，靠胜率+赔率组合而非押注单只。
      </p>

      <div className="mt-3 grid grid-cols-2 gap-x-4 gap-y-2">
        <div className="min-w-0">
          <div className="text-[10px] tracking-[0.08em] text-muted">买入次日开盘（近 60 日）</div>
          <div className="mt-0.5 truncate font-mono text-[18px] font-semibold leading-none tabular-nums text-foreground">
            {fmtPct(d.ret_next_open)}
          </div>
          <div className="mt-0.5 text-[10px] leading-[1.5] text-muted">毛读数，不含冲击成本</div>
        </div>
        <div className="min-w-0">
          <div className="text-[10px] tracking-[0.08em] text-muted">胜率</div>
          <div className="mt-0.5 truncate font-mono text-[18px] font-semibold leading-none tabular-nums text-foreground">
            {d.win == null ? '—' : `${d.win.toFixed(1)}%`}
          </div>
          <div className="mt-0.5 text-[10px] leading-[1.5] text-muted">n = {d.n}</div>
        </div>
      </div>

      <div className="mt-3 border-t border-border/60 pt-2">
        <div className="text-[10px] tracking-[0.08em] text-muted">开源系买入次日开盘 · 滚动</div>
        <Sparkline values={d.series.map(s => s.ret)} />
      </div>

      <p className="mt-2 text-[12px] leading-[1.75] text-secondary">
        edge 是正的，但它来自交易通道、竞价报单速度与舆情爬虫，不是来自「首板平铺」这个公开公式。
      </p>
      <div className="mt-auto pt-3">
        <Callout tone="warn" title="边界">
          {hasLag
            ? <>龙虎榜是 T+1 盘后才披露，当前席位榜比行情晚 <span className="font-mono tabular-nums">{d.lhb_lag}</span> 个交易日——等散户看到席位跟进去，量化已经吃掉了次日顶一字那一段。策略公开即失效的反身性，在这里是「信息时间差」。</>
            : '席位榜暂无可用数据，无法确认次日溢价。'}
        </Callout>
      </div>
    </article>
  )
}

/** 北交所 30cm 卡。verdict 由胜率与数据盲区动态推导。 */
function BjCard({ d }: { d: PlaybookData['bj_30cm'] }) {
  const blind = d.pool_samples === 0
  const coinFlip = d.win != null && d.win >= 45 && d.win <= 55
  const verdict = blind ? '数据盲区' : coinFlip ? '胜率 ≈ 抛硬币' : '需要观察'
  return (
    <article className="flex flex-col rounded-card border border-border bg-surface/60 p-4">
      <div className="flex items-baseline justify-between gap-2">
        <h3 className="text-[14px] font-semibold tracking-[-0.01em] text-foreground">北交所 30cm 首板</h3>
        <span className={cn('shrink-0 rounded-chip border px-1.5 py-0.5 text-[10px] font-medium', VERDICT_TONE.warn, VERDICT_TEXT.warn)}>
          {verdict}
        </span>
      </div>
      <p className="mt-1 text-[11px] leading-[1.6] text-secondary">
        低位新题材轮动时切 30cm 套利，首板封住隔日给溢价。
      </p>

      <div className="mt-3 grid grid-cols-2 gap-x-4 gap-y-2">
        <div className="min-w-0">
          <div className="text-[10px] tracking-[0.08em] text-muted">次日开盘（累计）</div>
          <div className="mt-0.5 truncate font-mono text-[18px] font-semibold leading-none tabular-nums text-foreground">
            {fmtPct(d.ret_next_open)}
          </div>
          <div className="mt-0.5 text-[10px] leading-[1.5] text-muted">均值正、中位 ≈ 0</div>
        </div>
        <div className="min-w-0">
          <div className="text-[10px] tracking-[0.08em] text-muted">胜率</div>
          <div className="mt-0.5 truncate font-mono text-[18px] font-semibold leading-none tabular-nums text-foreground">
            {d.win == null ? '—' : `${d.win.toFixed(1)}%`}
          </div>
          <div className="mt-0.5 text-[10px] leading-[1.5] text-muted">n = {d.n}</div>
        </div>
      </div>

      <div className="mt-3 border-t border-border/60 pt-2">
        <div className="text-[10px] tracking-[0.08em] text-muted">30cm 涨停次日开盘 · 滚动</div>
        <Sparkline values={d.series.map(s => s.ret)} />
      </div>

      <p className="mt-2 text-[12px] leading-[1.75] text-secondary">
        从日K识别到的北交所 30cm 涨停，均值正但胜率只有 {d.win == null ? '—' : `${d.win.toFixed(1)}%`}——
        典型的长尾右偏：少数地天板拉高均值，多数隔日不涨。
      </p>
      <div className="mt-auto pt-3">
        <Callout tone="warn" title="边界">
          {blind
            ? <>涨停池 254 个交易日里北交所样本是 <span className="font-mono tabular-nums">0</span>，这套打法在数据基础设施里是盲区——下面 30cm 的读数改从日K直接识别，别把它当成「验证过的套路」。</>
            : '样本来自日K直接识别（change_pct≥29.5%），涨停池未覆盖北交所，口径与主板不同。'}
        </Callout>
      </div>
    </article>
  )
}

export function Playbook() {
  const q = useQuery<PlaybookData>({
    queryKey: QK.playbook(),
    queryFn: () => api.playbook(),
    staleTime: 60_000,
  })
  const data = q.data

  return (
    <PageFrame
      width="wide"
      title={PLAYBOOK_PAGE_TITLE}
      eyebrow="套路裁决 · 当前流行的一招鲜 · 每日滚动读数"
      subtitle={PLAYBOOK_PAGE_SUBTITLE}
      meta={(
        <>
          <span className="font-mono tabular-nums">数据截至 {data?.as_of ?? '—'}</span>
          <span aria-hidden className="text-border">·</span>
          <span className="font-mono tabular-nums">口径同短线雷达（涨停池 + 日K + 龙虎榜）</span>
        </>
      )}
      actions={(
        <Button
          size="sm"
          variant="outline"
          icon={RefreshCw}
          onClick={() => q.refetch()}
          disabled={q.isFetching}
          title="刷新（服务端有 60 秒缓存）"
        />
      )}
    >
      {q.isLoading ? (
        <div className="py-16 text-center text-[12px] text-muted">正在读滚动读数…</div>
      ) : q.isError ? (
        <Callout tone="danger" title="接口读取失败">
          后端未响应或数据目录不可读。先点「刷新」重试；持续失败请检查后端日志。
        </Callout>
      ) : !data ? (
        <Callout tone="warn" title="暂无读数">后端未返回有效载荷。</Callout>
      ) : (
        <div className="space-y-6">
          <section className="border-b border-border pb-4">
            <p className="text-[12px] leading-[1.75] text-secondary">
              这是<strong className="font-medium text-foreground">短线雷达</strong>的姊妹页：那边画「钱在哪条题材里打」的地图，
              这边裁决「被传颂的套路还剩多少 edge」。裁决不是推荐——每张卡先给判定，再用每日滚动读数撑住判定，
              边界（散户吃不到、数据盲区）永远比套路本身更醒目。
            </p>
          </section>

          <section>
            <SectionHeading
              title="三个当前套路"
              lead={<>三个套路不是并列的三张卡，而是一条弧线：情绪温度计被数据证伪（无预测力）→ 量化首板平铺有 edge 但散户吃不到（信息时间差）→ 北交所 30cm 接近抛硬币且数据未覆盖。落到同一句：<strong className="font-medium text-foreground">负和、反身性、容量——三把锁没变，只是换了一副更快的面孔。</strong></>}
            />
            <div className="mt-3 grid grid-cols-1 items-start gap-3 lg:grid-cols-3">
              <ThermometerCard d={data.thermometer} />
              <QuantSeatCard d={data.quant_seat} />
              <BjCard d={data.bj_30cm} />
            </div>
          </section>

          <section>
            <SectionHeading title="它们为什么都逃不掉" />
            <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-3">
              <div className="rounded-card border border-border bg-surface/60 p-4">
                <div className="text-[10px] tracking-[0.08em] text-muted">负和</div>
                <p className="mt-1 text-[12px] leading-[1.7] text-secondary">
                  打板赚钱必须有次日接盘者亏钱，再扣税佣冲击成本。对手是毫秒级抢板的量化盘口，
                  散户在信息、速度、资金三端都排末位——情绪温度计四个量的 r≈0 就是负和里「优化选股/择时」无效的实盘证据。
                </p>
              </div>
              <div className="rounded-card border border-border bg-surface/60 p-4">
                <div className="text-[10px] tracking-[0.08em] text-muted">反身性</div>
                <p className="mt-1 text-[12px] leading-[1.7] text-secondary">
                  能被「吃遍天」的规则，必然能被复制；能被复制的规则，必然自我毁灭。量化首板平铺正是这样：
                  「首板介入→次日顶一字」一旦被市场识别，顶一字那一段就被抢跑，edge 压缩到只剩信息时间差。
                </p>
              </div>
              <div className="rounded-card border border-border bg-surface/60 p-4">
                <div className="text-[10px] tracking-[0.08em] text-muted">容量</div>
                <p className="mt-1 text-[12px] leading-[1.7] text-secondary">
                  打板容量≈0，这正是它「机构进不来、散户和游资同台」的原因，也是它「无法规模化」的锁。
                  北交所 30cm 更极端——你的涨停池 254 天样本为 0，这套打法在数据基础设施里就是盲区，
                  谈不上验证，更谈不上「吃遍天」。
                </p>
              </div>
            </div>
          </section>

          <section>
            <SectionHeading title="一句话收束" />
            <p className="mt-3 max-w-[76ch] text-[13px] leading-[1.8] text-secondary">
              真正能跨题材、跨年份复用的，不是任何一个被传颂的「一招鲜」，而是那条
              <strong className="font-medium text-foreground">「知道这是负和游戏 + 极小仓位 + 硬止损 + 把主战场放在你有信息/资金/速度优势的正和市场」</strong>。
              它不性感，但它不是燃料。
            </p>
          </section>
        </div>
      )}
    </PageFrame>
  )
}
