// @vitest-environment jsdom
/**
 * 主线龙头页 —— 只看 DOM 断言，不验证样式。
 *
 * 守住的几条：
 * 1. 排序用序号（01），逻辑链条按人工顺序展开，节点角色可见；
 * 2. 未归类热点单独成区，不混进人工主线；
 * 3. 回放验证必须如实显示负超额，不能只写「验证通过」；
 * 4. loading / empty（no_data）/ error / 未验证 四态都要有明确文案。
 */
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { api, type LeaderChainData, type LeaderChainStock } from '@/lib/api'

const { LeaderChain } = await import('./Page')

function stock(p: Partial<LeaderChainStock> & Pick<LeaderChainStock, 'role' | 'symbol' | 'name'>): LeaderChainStock {
  return {
    role_label: p.role === 'leader' ? '核心龙头' : p.role === 'core' ? '中军' : '先锋',
    change_pct: 0.02, amount: 5e8, turnover_rate: 3.0, price: 10.0, ret5: 0.01, ret20: 0.05,
    market_cap: 1e11, boards: 0, score: 0.8, parts: { market_cap: 0.9, amount: 0.8, ret20: 0.7, turnover_rate: 0.5, change_pct: 0.4 },
    ...p,
  }
}

const stats = {
  member_count: 30, up_count: 18, down_count: 10, up_ratio: 0.6, avg_pct: 0.012,
  median_pct: 0.01, limit_up_count: 2, max_boards: 2, total_amount: 120e8, ret5: 0.03, ret20: 0.08,
}

const fixture: LeaderChainData = {
  as_of: '2026-12-16',
  prev_as_of: '2026-12-15',
  state: 'ok',
  reason: null,
  membership_as_of: '2026-12-16',
  method: {
    taxonomy_version: 1,
    taxonomy_revision: '2026-12-17',
    leader_weights: { market_cap: 0.25, amount: 0.25, ret20: 0.25, turnover_rate: 0.15, change_pct: 0.10 },
    heat_weights: { avg_pct: 0.30, up_ratio: 0.15, limit_up_density: 0.25, ret5: 0.20, amount: 0.10 },
    leader_candidate_share: 0.20, leader_candidate_min: 3, leader_candidate_cap: 10,
    ret5_days: 5, ret20_days: 20,
    role_labels: { leader: '核心龙头', core: '中军', pioneer: '先锋' },
    min_hot_concept_members: 8, hot_concept_limit: 12,
    price_basis: 'raw_close',
    membership_note: '测试快照',
    leader_score_note: '测试',
    heat_note: '测试',
  },
  summary: {
    lines: 1, nodes: 2, mapped_symbols: 40,
    market: { member_count: 5000, avg_pct: -0.005, median_pct: -0.006, up_ratio: 0.3, limit_up_count: 30, total_amount: 1e12 },
  },
  lines: [
    {
      id: 'autonomous', name: '自主可控', category: '科技成长',
      thesis: '外部管制越紧，替代越急。',
      heat_rank: 1, heat_score: 0.88,
      heat_parts: { avg_pct: 0.9, up_ratio: 0.8, limit_up_density: 0.7, ret5: 0.9, amount: 0.8 },
      stats,
      chains: [
        {
          id: 'hardware', title: '硬件链',
          nodes: [
            {
              ...stats, id: 'auto_semi_equipment', label: '半导体设备',
              logic: '扩产/验证先行', membership_count: 30,
              leaders: [
                stock({ role: 'leader', symbol: '688012.SH', name: '中微公司' }),
                stock({ role: 'core', symbol: '688072.SH', name: '拓荆科技', amount: 3e8 }),
                stock({ role: 'pioneer', symbol: '002371.SZ', name: '北方华创', boards: 2 }),
              ],
            },
            {
              ...stats, id: 'auto_semi_material', label: '半导体材料',
              logic: '设备验证通过→材料导入放量', membership_count: 20,
              leaders: [stock({ role: 'leader', symbol: '603650.SH', name: '彤程新材' })],
            },
          ],
        },
      ],
    },
  ],
  unmapped_hot: [
    {
      kind: 'concept', name: '玻璃基板', heat_score: 0.81,
      heat_parts: {},
      stats: { ...stats, avg_pct: 0.03, limit_up_count: 1 },
      leaders: [stock({ role: 'leader', symbol: '002456.SZ', name: '欧菲光', change_pct: 0.05 })],
    },
  ],
  validation: {
    generated_at: '2026-12-17T10:00:00',
    as_of: '2026-11-18',
    window: { signals: 60, start: '2026-08-19', end: '2026-11-18', forward_to: '2026-12-16', skipped_days: 0, node_samples: 3120 },
    horizons: {
      '1': {
        leader: { samples: 3120, role_mean: -0.0044, node_ew_mean: -0.0025, market_ew_mean: -0.003, excess_vs_node: -0.0019, win_rate_vs_node: 0.461, t_stat_vs_node: -3.47, excess_vs_market: null, win_rate_vs_market: null },
        core: { samples: 3120, role_mean: -0.006, node_ew_mean: -0.0025, market_ew_mean: -0.003, excess_vs_node: -0.0036, win_rate_vs_node: 0.443, t_stat_vs_node: -6.06, excess_vs_market: null, win_rate_vs_market: null },
        pioneer: { samples: 3120, role_mean: 0.0029, node_ew_mean: -0.0025, market_ew_mean: -0.003, excess_vs_node: 0.0054, win_rate_vs_node: 0.473, t_stat_vs_node: 5.92, excess_vs_market: null, win_rate_vs_market: null },
      },
      '5': {
        leader: { samples: 3116, role_mean: -0.0216, node_ew_mean: -0.0155, market_ew_mean: -0.02, excess_vs_node: -0.0061, win_rate_vs_node: 0.457, t_stat_vs_node: -4.97, excess_vs_market: null, win_rate_vs_market: null },
        core: { samples: 3120, role_mean: -0.0316, node_ew_mean: -0.0155, market_ew_mean: -0.02, excess_vs_node: -0.0161, win_rate_vs_node: 0.412, t_stat_vs_node: -12.66, excess_vs_market: null, win_rate_vs_market: null },
        pioneer: { samples: 3117, role_mean: -0.0169, node_ew_mean: -0.0155, market_ew_mean: -0.02, excess_vs_node: -0.0013, win_rate_vs_node: 0.429, t_stat_vs_node: -0.67, excess_vs_market: null, win_rate_vs_market: null },
      },
      '20': {
        leader: { samples: 3118, role_mean: -0.075, node_ew_mean: -0.0515, market_ew_mean: -0.06, excess_vs_node: -0.0235, win_rate_vs_node: 0.422, t_stat_vs_node: -10.72, excess_vs_market: null, win_rate_vs_market: null },
        core: { samples: 3119, role_mean: -0.0934, node_ew_mean: -0.0515, market_ew_mean: -0.06, excess_vs_node: -0.0419, win_rate_vs_node: 0.351, t_stat_vs_node: -18.7, excess_vs_market: null, win_rate_vs_market: null },
        pioneer: { samples: 3118, role_mean: -0.0793, node_ew_mean: -0.0515, market_ew_mean: -0.06, excess_vs_node: -0.0278, win_rate_vs_node: 0.346, t_stat_vs_node: -10.28, excess_vs_market: null, win_rate_vs_market: null },
      },
    },
    taxonomy_revision: '2026-12-17',
    membership_note: '测试快照',
    caveat: '成分是当前快照回看历史（归属漂移）。',
  },
}

let host: HTMLDivElement
let root: Root
let client: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.spyOn(api, 'leaderChain').mockResolvedValue(fixture)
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
        <MemoryRouter initialEntries={['/leader-chain']}>
          <LeaderChain />
        </MemoryRouter>
      </QueryClientProvider>,
    )
  })
  await act(async () => { await new Promise(r => setTimeout(r, 20)) })
  await act(async () => { await new Promise(r => setTimeout(r, 40)) })
  return host
}

it('渲染主线链条、节点角色与未归类热点', async () => {
  const el = await render()
  const text = el.textContent ?? ''
  expect(text).toContain('自主可控')
  expect(text).toContain('外部管制越紧')
  expect(text).toContain('硬件链')
  expect(text).toContain('半导体设备')
  expect(text).toContain('半导体材料')
  expect(text).toContain('设备验证通过→材料导入放量')
  expect(text).toContain('核心龙头')
  expect(text).toContain('中军')
  expect(text).toContain('先锋')
  expect(text).toContain('中微公司')
  expect(text).toContain('北方华创')
  // 未归类热点单独成区
  expect(text).toContain('未归类热点')
  expect(text).toContain('玻璃基板')
  expect(text).toContain('欧菲光')
  // 排序序号带前导 0
  expect(text).toContain('01')
  // 数据日与成分快照在页头
  expect(text).toContain('2026-12-16')
})

it('回放验证如实显示负超额与读法提示', async () => {
  const el = await render()
  const text = el.textContent ?? ''
  expect(text).toContain('回放验证')
  expect(text).toContain('没有正超额')
  expect(text).toContain('-0.19%')
  expect(text).toContain('46.1%')
  expect(text).toContain('2026-08-19')
  expect(text).toContain('3120')
})

it('缺回放产物时显示未验证，不补零', async () => {
  vi.spyOn(api, 'leaderChain').mockResolvedValue({ ...fixture, validation: null })
  const el = await render()
  expect(el.textContent).toContain('尚未回放验证')
  expect(el.textContent).toContain('validation.json')
})

it('no_data 状态显示原因', async () => {
  vi.spyOn(api, 'leaderChain').mockResolvedValue({
    ...fixture, state: 'no_data', as_of: '2026-12-16', reason: '2026-12-16 没有 enriched 日分区（不回退到其他交易日）。',
    lines: [], unmapped_hot: [], validation: null,
  })
  const el = await render()
  expect(el.textContent).toContain('当日没有可用的行情分区')
  expect(el.textContent).toContain('不回退到其他交易日')
})

it('接口失败显示错误态', async () => {
  vi.spyOn(api, 'leaderChain').mockRejectedValue(new Error('boom'))
  const el = await render()
  expect(el.textContent).toContain('接口读取失败')
})

it('加载中显示占位', async () => {
  vi.spyOn(api, 'leaderChain').mockReturnValue(new Promise<LeaderChainData>(() => {}))
  const el = await render()
  expect(el.textContent).toContain('正在计算主线龙头')
})
