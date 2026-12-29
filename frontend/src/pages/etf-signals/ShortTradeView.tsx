import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { RefreshCw } from 'lucide-react'

import { api, type EtfShortTradeForwardEntry, type EtfShortTradeSnapshot } from '@/lib/api'
import { fmtBigNum, fmtBp, fmtPct, fmtPctPoint, fmtPrice } from '@/lib/format'
import { QK } from '@/lib/queryKeys'
import {
  Badge,
  Button,
  Callout,
  Footnote,
  SectionHeading,
  StatStrip,
  Table,
  TableCell,
  TableHeaderCell,
  TableRow,
} from '@/components/ui'

function signedTone(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v) || v === 0) return 'text-muted'
  return v > 0 ? 'text-bull' : 'text-bear'
}

function statusOf(e: EtfShortTradeForwardEntry): {
  label: string
  tone: 'accent' | 'warn' | 'danger' | 'neutral'
} {
  if (e.status === 'settled') return { label: '已结算', tone: 'accent' }
  if (e.status === 'holding') return { label: '持有中', tone: 'warn' }
  if (e.status === 'unavailable') return { label: '未入场', tone: 'danger' }
  return { label: '待入场', tone: 'neutral' }
}

function RefreshButton() {
  const qc = useQueryClient()
  const mut = useMutation({
    mutationFn: () => api.refreshEtfShortTrade(),
    onSuccess: snap => { void qc.setQueryData(QK.etfShortTrade, snap) },
  })
  return (
    <Button
      icon={RefreshCw}
      variant="outline"
      size="sm"
      onClick={() => mut.mutate()}
      disabled={mut.isPending}
      title="重建短交易快照（会重算当日池并幂等登记前向账本）"
    >
      {mut.isPending ? '重建中…' : '重建快照'}
    </Button>
  )
}

function PoolTable({ snap }: { snap: EtfShortTradeSnapshot }) {
  const pool = snap.pool
  if (pool.length === 0) {
    return (
      <Callout tone="neutral" title="今日没有满足全部条件的 ETF">
        {!snap.market.shrink5
          ? `全市场 20 日均额连续下降天数不足（当前 ${snap.market.a20_down_streak} 日），市场门未开。`
          : '底部形成 → 高波 → 当日跌 1~2% → 同主题流动性筛选没有留下标的；不硬凑。'}
      </Callout>
    )
  }
  return (
    <Table>
      <thead>
        <tr>
          <TableHeaderCell>代码 / 名称</TableHeaderCell>
          <TableHeaderCell>主题</TableHeaderCell>
          <TableHeaderCell align="right">T 日收盘</TableHeaderCell>
          <TableHeaderCell align="right">当日涨跌</TableHeaderCell>
          <TableHeaderCell align="right">20 日波动分位</TableHeaderCell>
          <TableHeaderCell align="right">20 日均额</TableHeaderCell>
          <TableHeaderCell>计划</TableHeaderCell>
        </tr>
      </thead>
      <tbody>
        {pool.map(row => (
          <TableRow key={row.symbol}>
            <TableCell>
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="font-mono text-meta tabular-nums">{row.symbol}</span>
                <Badge tone="accent" variant="dot">{row.state_label ?? row.state ?? '底部形成'}</Badge>
                {row.stale && <Badge tone="warn" variant="dot">结构陈旧</Badge>}
              </div>
              <div className="mt-0.5 text-meta text-foreground">{row.name ?? '—'}</div>
            </TableCell>
            <TableCell muted>{row.theme ?? '—'}</TableCell>
            <TableCell align="right" numeric>{fmtPrice(row.close, 3)}</TableCell>
            <TableCell align="right" numeric className={signedTone(row.day_chg)}>
              {fmtPct(row.day_chg)}
            </TableCell>
            <TableCell align="right" numeric>
              {row.volpct == null ? '—' : fmtPctPoint(row.volpct * 100, 1)}
            </TableCell>
            <TableCell align="right" numeric>{fmtBigNum(row.amt20)}</TableCell>
            <TableCell muted>
              <div>{row.entry_plan === 'next_open' ? 'T+1 开盘' : row.entry_plan}</div>
              <div className="font-mono text-label tabular-nums">
                +{fmtPctPoint(row.tp_pct * 100, 0)} / {fmtPctPoint(row.sl_pct * 100, 0)} · {row.max_hold_days}日
              </div>
            </TableCell>
          </TableRow>
        ))}
      </tbody>
    </Table>
  )
}

export function ShortTradeView() {
  const q = useQuery({
    queryKey: QK.etfShortTrade,
    queryFn: () => api.etfShortTrade(),
  })
  const snap = q.data

  if (q.isLoading) {
    return <div className="px-4 py-10 text-meta text-muted">计算短交易快照中…</div>
  }
  if (q.isError || !snap) {
    return (
      <div className="space-y-3 px-4 py-4">
        <Callout tone="danger" title="短交易快照不可用">
          {(q.error as Error)?.message ?? '当前没有可用的快照'}
        </Callout>
        <RefreshButton />
      </div>
    )
  }
  const s = snap.forward_ledger.summary
  const f = snap.funnel
  const evidence = snap.evidence
  const seen = snap.forward_ledger.entries.slice(0, 80)
  return (
    <div className="space-y-5 px-4 py-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-meta text-muted">
          信号日 {snap.as_of} · 计划 {snap.next_entry} 买入 · 前向观察候选
        </span>
        <RefreshButton />
      </div>

      <Callout tone="warn" title="前向候选，不是已验证规则">
        同一主题只取 20 日均额最大的 ETF；5% / -5% / 20 个交易日退出结构来自全部信号上的
        864 组网格（拆分复权修复后重跑，未做 FDR，加入筛选后未重新优化退出）。
        页面记录信号池和前向账本，不构成投资建议。
      </Callout>

      <StatStrip
        divider
        cols={4}
        items={[
          { label: '信号日', value: snap.as_of, sub: `计划 ${snap.next_entry} 买入` },
          {
            label: '下一交易日池',
            value: snap.pool.length,
            sub: `可判 ${f.fresh} → 底部 ${f.state_bottom} → 高波 ${f.high_vol} → 跌1~2% ${f.day_drop} → 同主题 ${f.after_liquidity} → 池 ${f.final}`,
            tone: snap.pool.length ? 'accent' : 'neutral',
          },
          {
            label: '市场缩量门',
            value: snap.market.shrink5 ? '已满足' : '未满足',
            sub: `20 日均额连降 ${snap.market.a20_down_streak} 日 · a20/a60 ${snap.market.ratio.toFixed(2)}`,
            tone: snap.market.shrink5 ? 'accent' : 'warn',
          },
          {
            label: '前向账本',
            value: s.formal,
            sub: `已结算 ${s.settled} · 待结算 ${s.pending} · 迟到 ${s.late}`,
            tone: s.formal ? 'neutral' : 'muted',
          },
        ]}
      />

      <SectionHeading
        no="01"
        title="下一交易日开盘池"
        lead="T 日盘后冻结；T+1 开盘买入。同一主题只取 20 日均额最大的一只，不评分、不跨主题排序。"
        right={`${snap.pool.length} 只`}
      >
        <PoolTable snap={snap} />
        <Footnote className="mt-2">
          结构：状态为 <span className="font-mono">bottom_forming</span>，20 日波动 500 日分位 &gt;66%，
          当日涨跌 -2%~-1%，全市场 20 日均额连降 ≥5 日；同主题只取 20 日均额最大；不设回撤过滤。
          止盈/止损按 T+1 实际开盘价计算。
        </Footnote>
      </SectionHeading>

      <SectionHeading
        no="02"
        title="规则与口径"
        lead="只读快照；五态来自 /lifecycle 当前快照，复权层来自 ETF 拆分前复权。"
      >
        <div className="grid gap-x-6 gap-y-3 text-meta text-secondary md:grid-cols-2">
          <div>
            <div className="mb-1 text-label font-medium text-muted">入场</div>
            <ul className="space-y-1">
              {snap.rules.entry.map(line => <li key={line}>· {line}</li>)}
            </ul>
          </div>
          <div className="space-y-2">
            <div>
              <div className="mb-1 text-label font-medium text-muted">时点</div>
              <div>{snap.rules.timing}</div>
            </div>
            <div>
              <div className="mb-1 text-label font-medium text-muted">退出</div>
              <div>{snap.rules.exit}</div>
            </div>
            <div>
              <div className="mb-1 text-label font-medium text-muted">成本</div>
              <div>往返 {snap.rules.cost_bp}bp</div>
            </div>
          </div>
        </div>
        <div className="mt-3">
          <div className="mb-1 text-label font-medium text-muted">同主题选择</div>
          <div className="text-meta text-secondary">{snap.rules.selection}</div>
        </div>
        <Footnote className="mt-3">
          {snap.rules.universe} {snap.rules.ranking} {snap.rules.execution}
        </Footnote>
        <Footnote className="mt-1">{snap.rules.evidence_scope}</Footnote>
      </SectionHeading>

      <SectionHeading
        no="03"
        title="历史研究证据（候选）"
        lead={evidence ? `${evidence.label} · ${evidence.selected_signals} 条信号 / ${evidence.n} 笔完成 / ${evidence.pending} 笔待成熟` : '证据快照缺失'}
        right={evidence ? `研究日 ${evidence.research_as_of}` : undefined}
      >
        {evidence ? (
          <>
            <StatStrip
              divider
              cols={5}
              items={[
                { label: '逐笔均值', value: `${fmtBp(evidence.mean_bp)}bp`, sub: '净额已扣 15bp', tone: evidence.mean_bp > 0 ? 'bull' : 'bear' },
                { label: '自然月簇均值', value: `${fmtBp(evidence.month_mean_bp)}bp`, sub: '按自然月等权', tone: evidence.month_mean_bp > 0 ? 'bull' : 'bear' },
                { label: '月簇 t', value: evidence.month_t.toFixed(2), sub: '统计上不显著' },
                { label: '胜率', value: fmtPctPoint(evidence.win_rate_pct, 1), sub: `n=${evidence.n}` },
                { label: '1% 尾亏', value: `${fmtBp(evidence.p1_bp)}bp`, sub: `最差 ${fmtBp(evidence.worst_bp)}bp`, tone: 'bear' },
              ]}
            />
            <Footnote className="mt-3">
              训练段 / 测试段逐笔均值：{fmtBp(evidence.train_mean_bp)} / {fmtBp(evidence.test_mean_bp)}bp；
              T 日收盘口径：{fmtBp(evidence.t_close_mean_bp)}bp（月簇 {fmtBp(evidence.t_close_month_mean_bp)}bp，含收盘后数据，不可当成交价）。
            </Footnote>
            <ul className="mt-2 space-y-1 text-meta leading-[1.7] text-muted">
              {evidence.caveats.map(line => <li key={line}>· {line}</li>)}
            </ul>
          </>
        ) : (
          <Callout tone="warn" title="历史证据快照缺失">
            当前只看实时池和前向账本；不要把“没有证据”读成“证据为负”。
          </Callout>
        )}
      </SectionHeading>

      <SectionHeading
        no="04"
        title="前向账本"
        lead={snap.forward_ledger.note}
        right={`${s.total} 条`}
      >
        <StatStrip
          divider
          cols={5}
          items={[
            { label: '正式登记', value: s.formal, sub: `迟到 ${s.late} 条 · 共 ${s.total} 条` },
            { label: '已结算', value: s.settled, sub: `待入场/持有 ${s.pending} · 未入场 ${s.unavailable}` },
            {
              label: '平均净收益',
              value: s.mean_net_bp == null ? '—' : `${fmtBp(s.mean_net_bp)}bp`,
              sub: '只统计正式且已结算',
              tone: s.mean_net_bp != null && s.mean_net_bp > 0 ? 'bull' : s.mean_net_bp != null && s.mean_net_bp < 0 ? 'bear' : 'muted',
            },
            {
              label: '胜率',
              value: s.win_rate == null ? '—' : fmtPctPoint(s.win_rate * 100, 1),
              sub: `已结算 ${s.settled} 笔`,
            },
            { label: '损坏行', value: s.corrupt_lines, sub: '跳过，不参与汇总' },
          ]}
        />
        {s.late > 0 && s.formal === 0 && (
          <Callout tone="warn" title="规则切换日的迟到记录">
            本页新口径在规则切换后登记；当前记录按纪律标为迟到，不计入正式汇总。从下一交易日起登记正式样本。
          </Callout>
        )}
        {seen.length === 0 ? (
          <div className="mt-3 text-meta text-muted">
            尚无登记。信号日收盘数据落盘后自动登记；不补历史。
          </div>
        ) : (
          <Table className="mt-3">
            <thead>
              <tr>
                <TableHeaderCell>信号日</TableHeaderCell>
                <TableHeaderCell>标的</TableHeaderCell>
                <TableHeaderCell>状态</TableHeaderCell>
                <TableHeaderCell>入场</TableHeaderCell>
                <TableHeaderCell>退出</TableHeaderCell>
                <TableHeaderCell align="right">净收益</TableHeaderCell>
                <TableHeaderCell>登记</TableHeaderCell>
              </tr>
            </thead>
            <tbody>
              {seen.map(e => {
                const st = statusOf(e)
                return (
                  <TableRow key={e.id}>
                    <TableCell numeric>{e.as_of}</TableCell>
                    <TableCell>
                      <span className="font-mono text-meta tabular-nums">{e.symbol}</span>
                      <span className="ml-2 text-meta text-muted">{e.name ?? '—'}</span>
                    </TableCell>
                    <TableCell>
                      <Badge tone={st.tone} variant="dot">{st.label}</Badge>
                    </TableCell>
                    <TableCell numeric muted>
                      {e.entry_date ? `${e.entry_date} @ ${fmtPrice(e.entry_px, 3)}` : '—'}
                    </TableCell>
                    <TableCell muted>
                      {e.status === 'settled' && e.exit_date
                        ? `${e.exit_date} · ${e.exit_reason_label ?? e.exit_reason ?? '—'}`
                        : e.status === 'unavailable'
                          ? (e.exit_reason_label ?? e.reason ?? '—')
                          : '—'}
                    </TableCell>
                    <TableCell align="right" numeric className={signedTone(e.net_ret)}>
                      {e.net_ret == null ? '—' : fmtPct(e.net_ret)}
                    </TableCell>
                    <TableCell>
                      <span className="font-mono text-label tabular-nums text-muted">
                        {e.recorded_at.slice(5, 16).replace('T', ' ')}
                      </span>
                      {e.late && <span className="ml-1 text-label text-warning">迟到</span>}
                    </TableCell>
                  </TableRow>
                )
              })}
            </tbody>
          </Table>
        )}
        {snap.forward_ledger.truncated && (
          <Footnote className="mt-2">仅展示最近 80 条；汇总包含账本全部正式记录。</Footnote>
        )}
      </SectionHeading>

      <Footnote>
        数据：五态 {snap.data_quality.lifecycle_as_of} · 日K {snap.data_quality.daily_adj_as_of} · 市场环境 {snap.data_quality.regime_as_of}
        {' · '}结构陈旧 {snap.data_quality.lifecycle_structural_stale} 只 · 数据停更 {snap.data_quality.lifecycle_data_stale} 只
        {' · '}构建于 {snap.meta.built_at.replace('T', ' ').slice(0, 19)}（{snap.meta.elapsed_s.toFixed(2)}s）。
      </Footnote>
    </div>
  )
}
