// @vitest-environment jsdom
/**
 * 行业核心页 —— 守住研究口径与 DOM 契约。
 *
 * 1. 首屏必须写明「研究口径 · 不是买入建议」，不能滑成买入推荐；
 * 2. 每个核心有价格尺、主锚、7 项条件、缺口；
 * 3. 筛选 / 明细 / 无产物降级态可用。
 */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import {
  api,
  type IndustryCoreData,
  type IndustryCoreRow,
} from '@/lib/api'

const { IndustryCore } = await import('./Page')

function checks(over: Partial<Record<string, boolean>> = {}) {
  const labels: Record<string, string> = {
    core: '核心地位稳定', valuation: '价格进入便宜/极端带', earnings: '盈利未恶化',
    quality: '质量与现金流未坏', cycle: '周期位置不高',
    stress: '处于自身恐慌区', data: '价格带可锚定',
  }
  return Object.entries(labels).map(([key, label]) => ({
    key, label, ok: over[key] ?? true, detail: `${label} detail`,
  }))
}

function row(over: Partial<IndustryCoreRow> = {}): IndustryCoreRow {
  const ok = checks({ stress: false })
  return {
    industry: '机械设备', symbol: '600031.SH', name: '样本机械', state: 'bottom_forming',
    gap_pp: 8, mcap: 3.2e12, price: 9.04,
    core: {
      score: 0.85, mcap_rank: 1, rev_rank: 1, ni_top3_years: 5, rev_top3_years: 5,
      years: 5, n_years: 10, stable: true, norm_roe: 0.107, norm_ocf_ni: null,
      last_rev: 8.4e11, components: { mcap: 1, revenue: 1, roe: 0.8, ocf: 0, ni_stability: 1 },
    },
    price_bands: {
      primary: 'norm_pe', zone: 'fair', fair: [9.5, 11.5], cheap: [7.5, 8.5],
      extreme: 7.0, current_percentile: 0.57,
      history: { samples: 121, years: 10, window_years: 10, min_years: 5 },
      methods: {
        norm_pe: {
          key: 'norm_pe', current: 12.5, percentile: 0.57,
          bands: { fair: [9.5, 11.5], cheap: [7.5, 8.5], extreme: 7.0 },
          samples: 121, history_years: 10, zone: 'fair', cheap_side: 'low',
        },
      },
      warnings: ['周期位置：研究口径'], distance_to_cheap_pct: 0.197, method: '主锚 = 正常化 PE',
    },
    anchor_reason: null,
    trap_flags: [
      { key: 'holder_yoy', label: '股东户数同比 +31.0%', severity: 'warn',
        detail: '户数上升，筹码可能更分散；这是辅助警告，不是卖出信号。' },
    ],
    expectations: {
      fcf_yield: 0.04, historical_revenue_cagr: 0.12,
      scenarios: [
        { required_return: 0.08, epv_ratio: 0.5, implied_growth: 0.04 },
        { required_return: 0.10, epv_ratio: 0.4, implied_growth: 0.06 },
        { required_return: 0.12, epv_ratio: 0.3333, implied_growth: 0.08 },
      ],
    },
    fundamentals: {
      ttm_rev: 8.4e11, ttm_ni: 3.6e11, rev_yoy: 0.02, ni_yoy: 0.03,
      q_rev_yoy: 0.01, q_ni_yoy: 0.02, gm_delta: null, roe: 0.1, ocf_ni: null,
      debt: null, norm_roe: 0.107, cycle_pos: 1.1, pos_year_ratio: 1, n_years: 10,
    },
    stress: { ret5: -0.02, ret20: -0.05, ret20_pct: 0.3, dd250: -0.2, price_date: '2026-12-30' },
    conditions: ok,
    verdict: {
      status: '接近（研究口径）', passed: 6, total: 7,
      failed: ['处于自身恐慌区'], condition_met: false,
    },
    evidence: {
      level: 'research', verified: false, prereg_doc: 'docs/industry-core-prereg-20261230.md',
      note: '研究口径；规则已预注册，尚未完成前向验证，不构成买入判定',
    },
    ...over,
  }
}

const fixture: IndustryCoreData = {
  available: true, reason: null, stale: false, page_as_of: '2026-12-30',
  as_of: '2026-12-30', generated_at: '2026-12-30', version: 'industry-core-v1.3-20261230',
  config_hash: 'abc123', prereg_doc: 'docs/industry-core-prereg-20261230.md',
  summary: {
    industries: 2, cores: 2, anchorable: 1, cheap_or_extreme: 1,
    conditions_met: 0, near: 1, trap_flagged: 1, missing_industries: [],
    zones: { fair: 1, unavailable: 1 },
  },
  market: {
    state: 'risk_off', breadth_20d: 0.42, eq_ma20_bp: -18.2,
    note: '近 20 日仅 42.0% 的个股上涨', index: { symbol: '000001.SH', as_of: '2026-12-30', ret20: -0.04, dd250: -0.1 },
  },
  cores: [
    row(),
    row({
      industry: '银行', symbol: '601398.SH', name: '样本银行', price_bands: null,
      anchor_reason: '金融业缺少行业专用模型（资产质量/PPOP/EV 等）；本版不提供 PB 或通用 PE/FCF 价格带',
      trap_flags: [],
      expectations: null,
      verdict: { status: '无法锚定', passed: 1, total: 7, failed: ['价格带可锚定'], condition_met: false },
    }),
  ],
  forward: {
    summary: {
      signals: 0, pending_entry: 0, tracking: 0, matured: 0,
      horizons: {
        '20': { n_done: 0, n_pending: 0, gross_mean: null, gross_median: null,
          net_excess_mean: null, net_excess_median: null, net_excess_win: null,
          net_excess_stress_mean: null },
        '60': { n_done: 0, n_pending: 0, gross_mean: null, gross_median: null,
          net_excess_mean: null, net_excess_median: null, net_excess_win: null,
          net_excess_stress_mean: null },
      },
      started_as_of: '2026-12-30', last_evaluated_as_of: '2026-12-30',
    },
    entries: [], started_as_of: '2026-12-30', last_evaluated_as_of: '2026-12-30',
    config_hash: 'abc123', prereg_doc: 'docs/industry-core-prereg-20261230.md',
  },
  trap_gaps: ['审计意见', '监管问询/处罚', '股权质押', '大股东增减持', '分析师预期修正'],
  trap_note: '陷阱雷达只使用本地可复核数据。',
  expectation_note: '以正常化 FCF 为基数，未扣净负债，仅作预期诊断。',
  caveat: '价格带是研究口径，不是目标价。',
  evidence: { level: 'research', verified: false, prereg_doc: 'docs/industry-core-prereg-20261230.md' },
}

let host: HTMLDivElement
let root: Root
let client: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.spyOn(api, 'industryCore').mockResolvedValue(fixture)
  host = document.createElement('div')
  document.body.appendChild(host)
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } })
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => root.unmount())
  client.clear()
  host.remove()
  vi.restoreAllMocks()
})

async function render() {
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/industry-core']}>
          <IndustryCore />
        </MemoryRouter>
      </QueryClientProvider>,
    )
  })
  await act(async () => { await new Promise(r => setTimeout(r, 20)) })
  await act(async () => { await new Promise(r => setTimeout(r, 40)) })
  return host
}

async function click(el: Element | null | undefined) {
  if (!el) throw new Error('目标节点不存在')
  await act(async () => {
    ;(el as HTMLElement).click()
    await new Promise(r => setTimeout(r, 0))
  })
  await act(async () => { await new Promise(r => setTimeout(r, 20)) })
}

function button(el: HTMLElement, text: string) {
  return Array.from(el.querySelectorAll('button')).find(b => (b.textContent ?? '').includes(text))
}

it('首屏写明研究口径、价格尺、7 项条件与缺口', async () => {
  const el = await render()
  const text = el.textContent ?? ''
  expect(text).toContain('行业核心')
  expect(text).toContain('研究口径 · 不是买入建议')
  expect(text).toContain('优先看')
  expect(text).toContain('样本机械')
  expect(text).toContain('买入理由（研究口径）')
  expect(text).toContain('处于自身恐慌区')
  expect(text).toContain('合理带')
  expect(text).toContain('便宜带')
  expect(text).not.toContain('正常化 PB')
  expect(text).toContain('核心稳固')
  expect(text).toContain('条件 6/7')
  expect(text).toContain('陷阱雷达')
  expect(text).toContain('预期差')
  expect(text).toContain('前向纸面账本')
  expect(text).toContain('尚未出现 7/7 信号')
})

it('接近/满足筛选与明细展开可用', async () => {
  const el = await render()
  await click(button(el, '接近/满足'))
  const text = el.textContent ?? ''
  expect(text).toContain('样本机械')
  expect(text).not.toContain('样本银行')

  await click(button(el, '全部'))
  const detail = button(el, '明细')
  await click(detail)
  const after = el.textContent ?? ''
  expect(after).toContain('明细 · 样本机械')
  expect(after).toContain('估值锚交叉')
  expect(after).toContain('陷阱提示')
  expect(after).toContain('预注册')
})

it('清单缺失时降级为可读提示，不补零', async () => {
  vi.spyOn(api, 'industryCore').mockResolvedValue({
    ...fixture, available: false, reason: 'data/industry_core/latest.json 缺失或不可读',
    cores: [], summary: { ...fixture.summary, cores: 0, near: 0, conditions_met: 0 },
  })
  const el = await render()
  expect(el.textContent).toContain('行业核心清单尚未生成')
  expect(el.textContent).toContain('data/industry_core/latest.json 缺失或不可读')
})
