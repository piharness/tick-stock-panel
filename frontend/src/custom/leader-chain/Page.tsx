/**
 * 主线龙头图谱 `/leader-chain`。
 *
 * 回答的是：今天哪些主线在升温、每条产业链节点上谁是最核心的龙头、节点之间
 * 按什么逻辑传导。后端唯一数据源 `/api/leader-chain`（app/services/leader_chain.py）。
 *
 * 页面刻意的选择：
 * - 排序用序号（01/02/…），不用 cat 色块：热度是有序的，不是互斥类别；
 * - 一条主线 = 一张卡、一条链 = 一段小节、一个节点 = 一行（逻辑行 + 节点行 +
 *   角色按钮）；链条按人工逻辑顺序直排，不画 SVG 图 —— 窄屏同样可读；
 * - 角色按钮不套第二层边框（卡片内只有 hairline 与留白）；涨跌色只给价格/收益；
 * - 回放验证区必须如实显示负超额，并说明这页是「跟踪」不是「买入清单」。
 */
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { RefreshCw } from 'lucide-react'
import {
  Badge,
  Button,
  Callout,
  Card,
  CatBadge,
  Footnote,
  Metric,
  MetricGrid,
  PageFrame,
  SectionHeading,
  StatStrip,
  Table,
  TableCell,
  TableHeaderCell,
  TableRow,
  type CatTone,
} from '@/components/ui'
import { StockPreviewDialog } from '@/components/StockPreviewDialog'
import { api, type LeaderChainData, type LeaderChainLine, type LeaderChainNode, type LeaderChainStock, type LeaderChainValidation } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { fmtBigNum, fmtPct, fmtPrice, priceColorClass } from '@/lib/format'
import { cn } from '@/lib/cn'

const CATEGORY_TONE: Record<string, CatTone> = {
  科技成长: 1,
  高端制造: 2,
  大消费: 3,
  医药: 4,
  周期: 5,
  金融: 6,
}

function Pct({ value, digits = 2, className }: { value: number | null | undefined; digits?: number; className?: string }) {
  return (
    <span className={cn('font-mono tabular-nums', priceColorClass(value), className)}>
      {fmtPct(value, digits)}
    </span>
  )
}

function StockChip({ stock, onOpen }: { stock: LeaderChainStock; onOpen: (symbol: string) => void }) {
  const isLeader = stock.role === 'leader'
  const tip = [
    `${stock.role_label}：${stock.name ?? stock.symbol}（${stock.symbol}）`,
    `综合分 ${stock.score.toFixed(2)}（${Object.entries(stock.parts).map(([k, v]) => `${k} ${(v * 100).toFixed(0)}%`).join(' / ')}）`,
    `现价 ${fmtPrice(stock.price)} · 当日 ${fmtPct(stock.change_pct)}`,
    `成交额 ${fmtBigNum(stock.amount)} · 换手 ${stock.turnover_rate == null ? '—' : `${stock.turnover_rate.toFixed(1)}%`} · 总市值 ${fmtBigNum(stock.market_cap)}`,
    `5日 ${fmtPct(stock.ret5)} · 20日 ${fmtPct(stock.ret20)} · 连板 ${stock.boards}`,
  ].join('\n')
  return (
    <button
      type="button"
      onClick={() => onOpen(stock.symbol)}
      title={tip}
      className={cn(
        'inline-flex items-center gap-1 whitespace-nowrap rounded-chip px-1.5 py-0.5 text-meta transition-colors hover:bg-elevated',
        isLeader ? 'font-medium text-foreground' : 'text-secondary',
      )}
    >
      <span className={cn('text-label', isLeader ? 'text-accent' : 'text-muted')}>{stock.role_label}</span>
      <span>{stock.name ?? stock.symbol}</span>
      <Pct value={stock.change_pct} />
      {stock.boards >= 1 && (
        <span className="font-mono text-label tabular-nums text-warning">{stock.boards}板</span>
      )}
    </button>
  )
}

function NodeRow({
  node,
  index,
  onOpenStock,
}: {
  node: LeaderChainNode
  index: number
  onOpenStock: (symbol: string) => void
}) {
  return (
    <div className="border-t border-border/40 py-1.5 first:border-t-0">
      {node.logic && (
        <div className="flex items-baseline gap-1.5 text-label leading-4 text-muted">
          <span aria-hidden className="shrink-0 font-mono">{index === 0 ? '起' : '↓'}</span>
          <span>{node.logic}</span>
        </div>
      )}
      <div className="mt-0.5 flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
        <span className="text-body font-medium text-foreground">{node.label}</span>
        <Pct value={node.avg_pct} />
        <span className="text-meta text-muted">
          涨停 {node.limit_up_count} · 最高 {node.max_boards} 板 · {node.member_count} 只
        </span>
        <span className="text-meta text-muted">
          5日 <Pct value={node.ret5} /> · 成交 {fmtBigNum(node.total_amount)}
        </span>
      </div>
      <div className="mt-1 flex flex-wrap items-center gap-x-1 gap-y-0.5">
        {node.leaders.length > 0 ? (
          node.leaders.map(stock => (
            <StockChip key={stock.symbol} stock={stock} onOpen={onOpenStock} />
          ))
        ) : (
          <span className="text-meta text-muted">节点暂无可用行情或成分（不回退其他日期）</span>
        )}
      </div>
    </div>
  )
}

function LineCard({
  line,
  onOpenStock,
}: {
  line: LeaderChainLine
  onOpenStock: (symbol: string) => void
}) {
  const stats = line.stats
  return (
    <Card className="p-3">
      <header className="flex flex-col gap-2">
        <div className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-1">
          <span className="font-mono text-label tabular-nums text-muted">
            {String(line.heat_rank).padStart(2, '0')}
          </span>
          <h3 className="text-title font-semibold leading-tight text-foreground">{line.name}</h3>
          {line.category !== line.name && (
            <CatBadge tone={CATEGORY_TONE[line.category] ?? 1}>{line.category}</CatBadge>
          )}
          <Badge
            tone="neutral"
            mono
            title={`热度分 ${line.heat_score.toFixed(3)}；分项：${Object.entries(line.heat_parts).map(([k, v]) => `${k} ${(v * 100).toFixed(0)}%`).join(' / ')}`}
          >
            热度 {line.heat_score.toFixed(2)}
          </Badge>
        </div>
        <MetricGrid cols={4}>
          <Metric label="等权涨幅" size="sm" value={<Pct value={stats.avg_pct} />} />
          <Metric label="5日等权" size="sm" value={<Pct value={stats.ret5} />} />
          <Metric label="涨停" size="sm" value={stats.limit_up_count} />
          <Metric label="成交额" size="sm" value={fmtBigNum(stats.total_amount)} />
        </MetricGrid>
      </header>
      <p className="mt-2 max-w-[90ch] text-body leading-[1.7] text-secondary">{line.thesis}</p>
      <div className="mt-2 space-y-2.5">
        {line.chains.map(chain => (
          <div key={chain.id}>
            <div className="text-label font-medium tracking-[0.08em] text-muted">{chain.title}</div>
            <div className="mt-0.5">
              {chain.nodes.map((node, i) => (
                <NodeRow key={node.id} node={node} index={i} onOpenStock={onOpenStock} />
              ))}
            </div>
          </div>
        ))}
      </div>
    </Card>
  )
}

function HotCard({
  hot,
  onOpenStock,
}: {
  hot: LeaderChainData['unmapped_hot'][number]
  onOpenStock: (symbol: string) => void
}) {
  return (
    <Card className="p-3">
      <div className="flex items-baseline justify-between gap-2">
        <span className="truncate text-body font-medium text-foreground">{hot.name}</span>
        <span className="shrink-0 font-mono text-label tabular-nums text-muted">热度 {hot.heat_score.toFixed(2)}</span>
      </div>
      <div className="mt-1 flex flex-wrap items-baseline gap-x-2 text-meta text-muted">
        <span>等权 <Pct value={hot.stats.avg_pct} /></span>
        <span>5日 <Pct value={hot.stats.ret5} /></span>
        <span>涨停 {hot.stats.limit_up_count}</span>
        <span>{hot.stats.member_count} 只</span>
        <span>成交 {fmtBigNum(hot.stats.total_amount)}</span>
      </div>
      <div className="mt-1.5 flex flex-wrap items-center gap-x-1 gap-y-0.5">
        {hot.leaders.map(stock => (
          <StockChip key={`${hot.name}-${stock.symbol}-${stock.role}`} stock={stock} onOpen={onOpenStock} />
        ))}
      </div>
    </Card>
  )
}

const HORIZONS = ['1', '5', '20'] as const
const ROLES = ['leader', 'core', 'pioneer'] as const
const ROLE_FALLBACK: Record<(typeof ROLES)[number], string> = {
  leader: '核心龙头',
  core: '中军',
  pioneer: '先锋',
}

function ValidationPanel({ validation }: { validation: LeaderChainValidation | null }) {
  if (!validation) {
    return (
      <Callout tone="warn" title="尚未回放验证">
        还没有 <span className="font-mono">data/leader_chain/validation.json</span>。在 backend 目录运行
        <span className="font-mono"> .venv/Scripts/python.exe -m scripts.leader_chain_replay --days 60 </span>
        生成后刷新本页。缺失显示为「未验证」，不补零。
      </Callout>
    )
  }
  const leaderRows = HORIZONS.flatMap(h =>
    ROLES.map(role => ({ h, role, row: validation.horizons[h][role] })),
  ).filter(x => x.row.samples > 0)
  const leaderHorizonNeg = HORIZONS.some(h => {
    const ex = validation.horizons[h]?.leader?.excess_vs_node
    return ex != null && ex <= 0
  })
  return (
    <div className="space-y-3">
      <p className="max-w-[100ch] text-body leading-[1.7] text-secondary">
        问的是：t 日收盘后用 t 日及以前的数据选出角色，到 t+h 日的收益是否高于同一节点等权。
        回放窗口 <span className="font-mono tabular-nums">{validation.window.start} → {validation.window.end}</span>，
        {validation.window.signals} 个信号日，前瞻到 <span className="font-mono tabular-nums">{validation.window.forward_to}</span>，
        节点样本 {validation.window.node_samples}（当日选股前的数据，无未来函数）。
      </p>
      {leaderHorizonNeg && (
        <Callout tone="warn" title="读法">
          当前回放中「核心龙头」相对节点等权没有正超额（见下表负值）。这页定位为
          「跟踪资金正在选谁」的观察工具，不是收益预测，也不是买入清单；中军/先锋列在同一张表里，方便对照。
        </Callout>
      )}
      {leaderRows.length > 0 ? (
        <Table>
          <thead>
            <tr>
              <TableHeaderCell>周期</TableHeaderCell>
              <TableHeaderCell>角色</TableHeaderCell>
              <TableHeaderCell align="right">样本</TableHeaderCell>
              <TableHeaderCell align="right">角色均值</TableHeaderCell>
              <TableHeaderCell align="right">节点等权</TableHeaderCell>
              <TableHeaderCell align="right">超额 vs 节点</TableHeaderCell>
              <TableHeaderCell align="right">胜率 vs 节点</TableHeaderCell>
              <TableHeaderCell align="right">t（仅描述）</TableHeaderCell>
            </tr>
          </thead>
          <tbody>
            {leaderRows.map(({ h, role, row }) => (
              <TableRow key={`${h}-${role}`}>
                <TableCell numeric>{h} 日</TableCell>
                <TableCell>{ROLE_FALLBACK[role]}</TableCell>
                <TableCell align="right" numeric>{row.samples}</TableCell>
                <TableCell align="right" numeric><Pct value={row.role_mean} /></TableCell>
                <TableCell align="right" numeric><Pct value={row.node_ew_mean} /></TableCell>
                <TableCell align="right" numeric>
                  {row.excess_vs_node == null ? '—' : <Pct value={row.excess_vs_node} />}
                </TableCell>
                <TableCell align="right" numeric>
                  {row.win_rate_vs_node == null ? '—' : `${(row.win_rate_vs_node * 100).toFixed(1)}%`}
                </TableCell>
                <TableCell align="right" numeric>{row.t_stat_vs_node == null ? '—' : row.t_stat_vs_node.toFixed(2)}</TableCell>
              </TableRow>
            ))}
          </tbody>
        </Table>
      ) : (
        <Callout tone="warn" title="回放产物为空">产物里没有可用样本；先重跑回放脚本。</Callout>
      )}
      {validation.caveat && <Footnote>口径限制：{validation.caveat}</Footnote>}
    </div>
  )
}

function MethodNotes({ data }: { data: LeaderChainData }) {
  const m = data.method
  return (
    <Footnote>
      <div>成分：节点成分 = 同花顺概念/行业当前快照（概念成员可再按一级行业对齐），显式 seed 为人工锚定的核心标的；成分快照日期为 {data.membership_as_of ?? '—'}，不是历史成分，回看有归属漂移。</div>
      <div className="mt-1">
        角色：核心龙头 = 节点总市值前 {(m.leader_candidate_share * 100).toFixed(0)}%（至少 {m.leader_candidate_min}、至多 {m.leader_candidate_cap} 只）候选池内，
        按 {Object.entries(m.leader_weights).map(([k, v]) => `${k} ${(v * 100).toFixed(0)}%`).join(' / ')} 的节点内分位加权第一；
        中军 = 其余成交额最大；先锋 = 其余连板最高（无连板则当日涨幅最高）。分位缺失记 0，ST/退市整理股剔除。
      </div>
      <div className="mt-1">
        热度：跨主线分位加权（{Object.entries(m.heat_weights).map(([k, v]) => `${k} ${(v * 100).toFixed(0)}%`).join(' / ')}），
        是排序分，不是概率，也不是收益预测；成交额取 log 后分位。
      </div>
      <div className="mt-1">
        价格口径：显示价用不复权 raw_close；5 日 / 20 日收益用前复权 close，按实际交易日（分别取 {m.ret5_days} / {m.ret20_days} 个交易日前）；
        涨跌幅为小数、换手率为百分数值；均来自 enriched 日线（{data.as_of}）。
      </div>
      <div className="mt-1">
        未归类热点：同花顺概念中成员 ≥ {m.min_hot_concept_members} 只、按同一热度公式排名前 {m.hot_concept_limit} 条，
        剔除宽基/交易属性/财报类概念与已纳入主线节点的概念，用来兜住明天才出现的新题材。
      </div>
    </Footnote>
  )
}

export function LeaderChain() {
  const [preview, setPreview] = useState<string | null>(null)
  const q = useQuery({
    queryKey: QK.leaderChain(),
    queryFn: () => api.leaderChain(),
    staleTime: 60_000,
  })
  const data = q.data
  const market = data?.summary?.market

  return (
    <PageFrame
      width="wide"
      title="主线龙头"
      eyebrow="主线龙头 · 热点行业 → 产业链节点 → 核心龙头"
      subtitle="把热点行业拆成产业链节点，每个节点只回答：现在谁是核心龙头、节点之间按什么逻辑传导。"
      meta={(
        <>
          <span className="font-mono tabular-nums">数据日 {data?.as_of ?? '—'}</span>
          <span aria-hidden className="text-border">·</span>
          <span className="font-mono tabular-nums">成分快照 {data?.membership_as_of ?? '—'}</span>
          <span aria-hidden className="text-border">·</span>
          <span>人工逻辑链 v{data?.method?.taxonomy_revision ?? '—'}</span>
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
        <div className="py-16 text-center text-meta text-muted">正在计算主线龙头…</div>
      ) : q.isError ? (
        <Callout tone="danger" title="接口读取失败">
          后端未响应或数据目录不可读。先点「刷新」重试；持续失败请检查后端日志。
        </Callout>
      ) : !data || data.state !== 'ok' ? (
        <Callout tone="warn" title="当日没有可用的行情分区">
          {data?.reason ?? '先在「数据」页同步日 K，再回到本页。'}
        </Callout>
      ) : (
        <div className="space-y-6">
          <StatStrip
            cols={4}
            divider
            items={[
              {
                label: '覆盖主线 / 节点',
                value: `${data.summary.lines} / ${data.summary.nodes}`,
                sub: `映射标的 ${data.summary.mapped_symbols} 只（去重）`,
              },
              {
                label: '市场等权涨幅',
                value: <Pct value={market?.avg_pct} />,
                sub: market ? `中位 ${fmtPct(market.median_pct)} · 上涨占比 ${market.up_ratio == null ? '—' : `${(market.up_ratio * 100).toFixed(0)}%`}` : '—',
              },
              {
                label: '全市场涨停',
                value: market?.limit_up_count ?? 0,
                sub: `成交额 ${fmtBigNum(market?.total_amount)}`,
              },
              {
                label: '数据日 / 前一交易日',
                value: data.as_of ?? '—',
                sub: data.prev_as_of ? `前一日 ${data.prev_as_of}` : '—',
              },
            ]}
          />

          <Callout tone="neutral" title="怎么读">
            序号 01、02… 是主线热度排序（跨主线分位加权），不是收益预测。每张卡先读标题行的
            <span className="font-medium text-foreground"> 逻辑链条 </span>
            （上游→下游），再看每个节点上的角色：核心龙头 = 大且强的综合第一，中军 = 资金主战场，
            先锋 = 情绪弹性。点任意股票打开个股详情。三者的回放对照在最下方「回放验证」。
          </Callout>

          <section>
            <SectionHeading
              title="主线热度榜"
              lead="每条主线是一组产业链链，节点按人工逻辑顺序直排（不是按当日强弱排序）；节点行开头的「起 / ↓ 逻辑」说明它与上一节点的传导关系。"
              right={<span className="font-mono tabular-nums">共 {data.lines.length} 条</span>}
            />
            <div className="mt-3 space-y-3">
              {data.lines.map(line => (
                <LineCard key={line.id} line={line} onOpenStock={setPreview} />
              ))}
            </div>
          </section>

          <section>
            <SectionHeading
              title="未归类热点（数据兜底）"
              lead={`人工逻辑链覆盖不到的新题材靠数据补：同花顺概念成员 ≥ ${data.method.min_hot_concept_members} 只、未被任何节点使用的热度前 ${data.method.hot_concept_limit} 条，按同一热度公式排序。`}
              right={<span className="font-mono tabular-nums">共 {data.unmapped_hot.length} 条</span>}
            />
            {data.unmapped_hot.length > 0 ? (
              <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
                {data.unmapped_hot.map(hot => (
                  <HotCard key={hot.name} hot={hot} onOpenStock={setPreview} />
                ))}
              </div>
            ) : (
              <p className="mt-3 text-meta text-muted">当前没有未纳入主线的概念热度条目。</p>
            )}
          </section>

          <section>
            <SectionHeading
              title="回放验证"
              lead="独立于页面自评：用历史分区重放「信号日选角色 → 未来 1/5/20 日」的收益，比较同一节点等权。"
            />
            <div className="mt-3">
              <ValidationPanel validation={data.validation} />
            </div>
          </section>

          <section>
            <SectionHeading title="口径" />
            <div className="mt-3">
              <MethodNotes data={data} />
            </div>
          </section>
        </div>
      )}

      <StockPreviewDialog symbol={preview} onClose={() => setPreview(null)} />
    </PageFrame>
  )
}
