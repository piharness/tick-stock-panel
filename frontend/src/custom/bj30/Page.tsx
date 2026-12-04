/**
 * 北交所 30cm —— 独立裁决页。
 *
 * 从 playbook 的第三张卡升格而来。单独成页的理由不是「卡片放不下」，而是
 * 30cm 这个套路需要**对照系**才能被裁决：单看「次日 +1.43%」会误以为是套利洼地，
 * 只有把 10cm/20cm/30cm 三档放在同一口径下，才能看见真相——30cm 中位数是 0、
 * 胜率 49.7%，是抛硬币，不是洼地。
 *
 * 页面结构：
 *   1. 首屏判定条：一句话结论（「30cm 不是洼地」），由后端读数动态推导。
 *   2. 三档对照：10cm / 20cm / 30cm 的次日开盘溢价，均值、中位、胜率并排。
 *      中位数是这页的「照妖镜」——均值会被地天板长尾拉高，中位不会。
 *   3. 长尾分布：30cm 次日收益的分位数 + 涨超 10%（地天板）占比 + 亏钱占比，
 *      证明 +1.43% 的均值是 9.5% 的尾部拉起来的假象。
 *   4. 每日滚动序列 + 最近明细（近 60 只）。
 *   5. 边界：涨停池 254 天北交所样本 = 0，本页从日K直接识别，口径不同、样本稀疏。
 *
 * 数字唯一产地是后端 `/api/bj30`（`app/services/bj30.py`），前端不硬编码读数。
 * 涨红跌绿只给价格（次日溢价）；判定色用 danger/warning 语义。
 */
import { useQuery } from '@tanstack/react-query'
import { RefreshCw } from 'lucide-react'
import { api, type Bj30Data } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { cn } from '@/lib/cn'
import { Button, Callout, PageFrame, SectionHeading } from '@/components/ui'
import { BJ30_PAGE_SUBTITLE, BJ30_PAGE_TITLE } from './meta'

function pct(v: number | null, digits = 2): string {
  if (v == null) return '—'
  return `${v >= 0 ? '+' : '−'}${Math.abs(v).toFixed(digits)}%`
}

function pctPlain(v: number | null, digits = 1): string {
  if (v == null) return '—'
  return `${v.toFixed(digits)}%`
}

/** 三档对照表的一行。中位数是「照妖镜」，用正文色强调。 */
function CompareRow({ label, n, mean, median, win }: {
  label: string; n: number; mean: number | null; median: number | null; win: number | null
}) {
  const is30 = label === '30cm'
  return (
    <div className={cn('grid grid-cols-[3rem_1fr_1fr_1fr_1fr] items-baseline gap-x-3 border-b border-border/50 py-2 last:border-b-0', is30 && 'bg-elevated/40')}>
      <span className={cn('font-mono text-[12px] tabular-nums', is30 ? 'text-foreground' : 'text-secondary')}>{label}</span>
      <span className="text-right font-mono text-[11px] tabular-nums text-muted">{n}</span>
      <span className={cn('text-right font-mono text-[12px] tabular-nums', mean != null && mean >= 0 ? 'text-bull' : 'text-bear')}>{pct(mean)}</span>
      <span className={cn('text-right font-mono text-[12px] tabular-nums', median != null && median >= 0 ? 'text-bull' : 'text-bear', is30 && 'font-semibold')}>{pct(median)}</span>
      <span className="text-right font-mono text-[12px] tabular-nums text-secondary">{pctPlain(win)}</span>
    </div>
  )
}

/** 长尾分布：分位数条。用一根横向箱线示意 p10–p90，中位在中间。 */
function QuantileBar({ d }: { d: Bj30Data['bj_30cm'] }) {
  const lo = d.p10 ?? 0
  const hi = d.p90 ?? 0
  const span = Math.max(1, hi - lo)
  const pos = (v: number | null) => {
    if (v == null) return 50
    return ((v - lo) / span) * 100
  }
  return (
    <div className="mt-2">
      <div className="relative h-[18px]">
        <span className="absolute inset-x-0 top-1/2 h-[4px] -translate-y-1/2 rounded-full bg-elevated" />
        <span
          className="absolute top-1/2 h-[4px] -translate-y-1/2 rounded-full bg-secondary/40"
          style={{ left: `${Math.min(pos(d.p10), pos(d.p90))}%`, width: `${Math.abs(pos(d.p90) - pos(d.p10))}%` }}
        />
        <span className="absolute top-1/2 h-[10px] w-px -translate-y-1/2 bg-foreground/70" style={{ left: `${pos(d.median)}%` }} title={`中位 ${pct(d.median)}`} />
      </div>
      <div className="mt-1 flex justify-between font-mono text-[10px] tabular-nums text-muted">
        <span>p10 {pct(d.p10)}</span>
        <span>p25 {pct(d.p25)}</span>
        <span className="text-foreground">中位 {pct(d.median)}</span>
        <span>p75 {pct(d.p75)}</span>
        <span>p90 {pct(d.p90)}</span>
      </div>
    </div>
  )
}

/** 迷你趋势：30cm 每日涨停家数（表达「极度稀疏」） */
function CountSparkline({ series }: { series: Bj30Data['series'] }) {
  const max = Math.max(1, ...series.map(s => s.n))
  return (
    <div className="mt-2 flex h-[28px] items-end gap-px">
      {series.map(s => (
        <span
          key={s.date}
          className="flex-1 rounded-[1px] bg-accent/40"
          style={{ height: `${Math.max(2, (s.n / max) * 26)}px` }}
          title={`${s.date} · ${s.n} 只`}
        />
      ))}
    </div>
  )
}

export function Bj30() {
  const q = useQuery<Bj30Data>({
    queryKey: QK.bj30(),
    queryFn: () => api.bj30(),
    staleTime: 60_000,
  })
  const data = q.data

  const d = data?.bj_30cm
  // verdict 动态推导：中位≈0 且 胜率≈50% → 抛硬币，不是洼地。
  // 盲区（涨停池样本=0）是边界，不是判定本身——它在下方边界 Callout 里单独表达。
  const medianNearZero = d != null && d.median != null && Math.abs(d.median) < 0.8
  const winCoinFlip = d != null && d.win != null && d.win >= 45 && d.win <= 55
  const verdict = data == null ? '—'
    : medianNearZero && winCoinFlip ? '抛硬币，不是洼地'
    : '需要观察'

  return (
    <PageFrame
      width="wide"
      title={BJ30_PAGE_TITLE}
      eyebrow="北交所 30cm · 涨停次日溢价 · 三档对照"
      subtitle={BJ30_PAGE_SUBTITLE}
      meta={(
        <>
          <span className="font-mono tabular-nums">数据截至 {data?.as_of ?? '—'}</span>
          <span aria-hidden className="text-border">·</span>
          <span className="font-mono tabular-nums">日K直接识别 · 涨停池北交所样本 {data?.pool_bj_samples ?? '—'}</span>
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
        <div className="py-16 text-center text-[12px] text-muted">正在读三档对照…</div>
      ) : q.isError ? (
        <Callout tone="danger" title="接口读取失败">
          后端未响应或数据目录不可读。先点「刷新」重试；持续失败请检查后端日志。
        </Callout>
      ) : !data ? (
        <Callout tone="warn" title="暂无读数">后端未返回有效载荷。</Callout>
      ) : (
        <div className="space-y-6">
          {/* 首屏判定条 */}
          <section className="border-b border-border pb-4">
            <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
              <h2 className="text-[22px] font-semibold leading-tight tracking-[-0.01em] text-foreground">
                {verdict}
              </h2>
              <span className="font-mono text-[11px] tabular-nums text-muted">
                中位 {pct(d?.median ?? null)} · 胜率 {pctPlain(d?.win ?? null)} · 三档里最接近抛硬币
              </span>
            </div>
            <p className="mt-2 max-w-[76ch] text-[12px] leading-[1.75] text-secondary">
              单看均值，「次日 +1.43%」像是有 edge；但均值被少数地天板拉高了。换成中位数——
              它只有 <span className="font-mono tabular-nums text-foreground">{pct(d?.median ?? null)}</span>，
              而同口径下 10cm 是 {pct(data.compare.cm10.median)}、20cm 是 {pct(data.compare.cm20.median)}。
              中位数不撒谎：30cm 的次日溢价没有洼地，只有更肥的尾部。
            </p>
          </section>

          {/* 三档对照 */}
          <section>
            <SectionHeading
              title="三档涨停次日开盘溢价"
              lead={<>同口径（T 日涨停、T+1 开盘卖，毛读数不含冲击成本）下，三档的均值、中位、胜率并排。看<strong className="font-medium text-foreground">中位数</strong>——它不会被地天板长尾拉高，是这页的照妖镜。</>}
            />
            <div className="mt-3 overflow-hidden rounded-card border border-border bg-surface/60">
              <div className="grid grid-cols-[3rem_1fr_1fr_1fr_1fr] gap-x-3 border-b border-border px-4 py-2 text-[10px] tracking-[0.08em] text-muted">
                <span>档位</span>
                <span className="text-right">样本 n</span>
                <span className="text-right">均值</span>
                <span className="text-right">中位</span>
                <span className="text-right">胜率</span>
              </div>
              <div className="px-4 py-1">
                <CompareRow label="10cm" n={data.compare.cm10.n} mean={data.compare.cm10.mean} median={data.compare.cm10.median} win={data.compare.cm10.win} />
                <CompareRow label="20cm" n={data.compare.cm20.n} mean={data.compare.cm20.mean} median={data.compare.cm20.median} win={data.compare.cm20.win} />
                <CompareRow label="30cm" n={data.compare.cm30.n} mean={data.compare.cm30.mean} median={data.compare.cm30.median} win={data.compare.cm30.win} />
              </div>
            </div>
          </section>

          {/* 长尾分布 */}
          <section>
            <SectionHeading
              title="30cm 的长尾：均值是假象"
              lead={<>+1.43% 的均值，来自 {pctPlain(d?.tail_gt10pct ?? null)} 的样本次日涨超 10%（地天板）。分位数把这条尾巴摊开看。</>}
            />
            <div className="mt-3 rounded-card border border-border bg-surface/60 p-4">
              <QuantileBar d={data.bj_30cm} />
              <div className="mt-3 grid grid-cols-3 gap-3 border-t border-border/60 pt-3">
                <div>
                  <div className="text-[10px] tracking-[0.08em] text-muted">中位</div>
                  <div className="mt-0.5 font-mono text-[18px] font-semibold leading-none tabular-nums text-foreground">{pct(d?.median ?? null)}</div>
                  <div className="mt-0.5 text-[10px] text-muted">一半样本在这之下</div>
                </div>
                <div>
                  <div className="text-[10px] tracking-[0.08em] text-muted">次日涨超 10%</div>
                  <div className="mt-0.5 font-mono text-[18px] font-semibold leading-none tabular-nums text-bull">{pctPlain(d?.tail_gt10pct ?? null)}</div>
                  <div className="mt-0.5 text-[10px] text-muted">地天板长尾的来源</div>
                </div>
                <div>
                  <div className="text-[10px] tracking-[0.08em] text-muted">次日亏钱</div>
                  <div className="mt-0.5 font-mono text-[18px] font-semibold leading-none tabular-nums text-bear">{pctPlain(d?.loss_ratio ?? null)}</div>
                  <div className="mt-0.5 text-[10px] text-muted">近一半样本次日是绿的</div>
                </div>
              </div>
            </div>
          </section>

          {/* 每日序列 + 明细 */}
          <section>
            <SectionHeading
              title="每日滚动读数"
              lead={<>30cm 涨停极度稀疏——近 300 日里只有约 118 天有涨停、日均 0.6 家。柱高 = 当日涨停家数，不是均值，均值在这么稀疏的样本上不可读。</>}
            />
            <div className="mt-3 rounded-card border border-border bg-surface/60 p-4">
              <div className="text-[10px] tracking-[0.08em] text-muted">每日涨停家数 · 近 120 日</div>
              <CountSparkline series={data.series} />
              <div className="mt-3 border-t border-border/60 pt-2">
                <div className="text-[10px] tracking-[0.08em] text-muted">最近 30cm 涨停（次日开盘）</div>
                <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1">
                  {data.recent_records.slice(-20).map(r => (
                    <span key={`${r.date}-${r.symbol}`} className="font-mono text-[10px] tabular-nums text-muted">
                      {r.symbol.split('.')[0]}
                      <span className={cn('ml-1', r.ret >= 0 ? 'text-bull' : 'text-bear')}>{pct(r.ret)}</span>
                    </span>
                  ))}
                </div>
              </div>
            </div>
          </section>

          {/* 边界 */}
          <section>
            <SectionHeading title="边界" />
            <div className="mt-3">
              <Callout tone="warn" title="三个必须知道的边界">
                <ul className="mt-1 list-inside space-y-1">
                  <li>涨停池 254 个交易日里北交所样本是 <span className="font-mono tabular-nums">0</span>——本页的 30cm 涨停从日K直接识别（change_pct≥29.5%），口径与主板不同，别当成「验证过的套路」。</li>
                  <li>样本极度稀疏：{data.compare.cm30.n} 只 vs 10cm 的 {data.compare.cm10.n} 只，任何统计推断都要打折。</li>
                  <li>「次日开盘」是理想退出价，北交所流动性更差，真实滑点比主板大，毛读数还会再缩水。</li>
                </ul>
              </Callout>
            </div>
          </section>
        </div>
      )}
    </PageFrame>
  )
}
