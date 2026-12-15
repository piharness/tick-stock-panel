import { lazy, Suspense } from 'react'
import { createBrowserRouter, Navigate, useSearchParams } from 'react-router-dom'
import { Layout } from './components/Layout'
import { useSettings } from './lib/useSharedQueries'
import { Logo } from './components/Logo'
import { ExtensionBoundary } from './extensions/ExtensionBoundary'
import {
  finalizeFrontendExtensions,
  getFrontendExtensionLoadErrors,
  getFrontendExtensionRoutes,
} from './extensions/registry'

// 代码分割: 页面全部 lazy 加载, 避免首屏打包所有页面 (ECharts / lightweight-charts /
// framer-motion 等重库) → 大幅减小首屏 bundle。命名导出用 .then 映射为 default。
// Layout / Onboarding / Auth 为应用外壳与入口, 保持同步加载。
const Watchlist = lazy(() => import('./pages/Watchlist').then(m => ({ default: m.Watchlist })))
const Screener = lazy(() => import('./pages/Screener').then(m => ({ default: m.Screener })))
const Backtest = lazy(() => import('./pages/Backtest').then(m => ({ default: m.Backtest })))
const Factors = lazy(() => import('./pages/Factors').then(m => ({ default: m.Factors })))
const Data = lazy(() => import('./pages/Data').then(m => ({ default: m.Data })))
const Dashboard = lazy(() => import('./pages/Dashboard').then(m => ({ default: m.Dashboard })))
const AnalysisDetail = lazy(() => import('./pages/AnalysisDetail').then(m => ({ default: m.AnalysisDetail })))
const Indices = lazy(() => import('./pages/Indices').then(m => ({ default: m.Indices })))
const Branding = lazy(() => import('./pages/Branding').then(m => ({ default: m.Branding })))
const Settings = lazy(() => import('./pages/Settings').then(m => ({ default: m.Settings })))
const Regime = lazy(() => import('./pages/Regime').then(m => ({ default: m.Regime })))
const Lifecycle = lazy(() => import('./pages/Lifecycle').then(m => ({ default: m.Lifecycle })))
const KlinePatterns = lazy(() => import('./pages/KlinePatterns').then(m => ({ default: m.KlinePatterns })))
const EtfSignals = lazy(() => import('./pages/EtfSignals').then(m => ({ default: m.EtfSignals })))
const Decision = lazy(() => import('./pages/Decision').then(m => ({ default: m.Decision })))
// 2026-12-03 归档：/handbook 与 /library 并入 /etf-intraday，两个 lazy import 已移除。
// 2026-12-03 归档：/common-sense（市场常识）整页删除，lazy import 已移除。
// 组件代码保留在 pages/structural-edge/，只是不再进路由与导航。
// 筹码久期是独立研究线（理论稿，未验证），不并进「事件低吸」图书馆：两者的对象与读者都不同。
const ChipTheory = lazy(() => import('./pages/chip/ChipTheory').then(m => ({ default: m.ChipTheory })))
const EtfIntraday = lazy(() => import('./pages/EtfIntraday').then(m => ({ default: m.EtfIntraday })))
// 2026-12-14 融合：/etf-lifecycle 整页并入 /lifecycle（判定/截面/证据/执行 四 tab），
// 旧路径只做重定向并保留 hash；视图组件迁至 pages/lifecycle/etfViews.tsx。
const AiQa = lazy(() => import('./pages/AiQa').then(m => ({ default: m.AiQa })))
const Dev = lazy(() => import('./pages/Dev').then(m => ({ default: m.Dev })))
// Onboarding 只在首次使用时进入, Auth 只在登录页用到 — 均改按需加载
const Onboarding = lazy(() => import('./pages/Onboarding').then(m => ({ default: m.Onboarding })))
const Auth = lazy(() => import('./pages/Auth').then(m => ({ default: m.Auth })))

const CORE_ROUTE_PATHS = new Set([
  '/',
  '/onboarding',
  '/login',
  '/overview',
  '/analysis',
  '/analysis/:menuId',
  '/watchlist',
  '/screener',
  '/backtest',
  '/factors',
  '/mining',
  '/data',
  '/decisions',
  '/chip',
  '/etf-intraday',
  '/etf-lifecycle',
  '/ai-qa',
  // 旧路径仍在用（书签/文档），保留在冲突清单里；它们只做重定向。
  '/long-strategy',
  '/structural-edge',
  '/position-art',
  '/indices',
  '/regime',
  '/lifecycle',
  '/kline-patterns',
  '/etf-signals',
  '/branding',
  '/settings',
  '/dev',
  '/settings/keys',
  '/settings/ai',
  '/settings/queries',
])

finalizeFrontendExtensions(CORE_ROUTE_PATHS)
const frontendExtensionRoutes = getFrontendExtensionRoutes()
const frontendExtensionErrors = getFrontendExtensionLoadErrors()
if (frontendExtensionErrors.length > 0) {
  console.error('部分前端扩展加载失败', frontendExtensionErrors)
}

// 旧链接兼容：结构优势 + 仓位艺术已合并，2026-11-24 又拆成雷达（执行）与图书馆（理论）。
// 必须保留 hash（#buy / #sizing-audit / #archive-b / #register），否则旧书签会停在页面顶部。
// 分流按锚点性质：执行类锚点 → /handbook（机会雷达），理论类锚点 → /library（图书馆）；
// 没有 hash 时按来源给合理落点：仓位艺术 → 反例登记，其余 → 雷达（默认落点就是每天那页）。
const DAILY_HASHES = new Set(['today', 'account', 'cash', 'scan', 'ledger', 'next', 'register'])
function LegacyHandbookRedirect() {
  const hash = window.location.hash
  const h = hash.replace(/^#/, '')
  // 2026-12-03：/handbook 与 /library 已归档，全部旧锚点统一落到决策台。
  // 2026-12-04：口径页改名「数据」，理论类锚点落 #data。
  return <Navigate to={`/etf-intraday${DAILY_HASHES.has(h) || !h ? '#today' : '#data'}`} replace />
}

// 2026-12-14 融合：/etf-lifecycle → /lifecycle，旧 hash（bottom/all/proof/grid/rules）
// 由 /lifecycle 的 viewFromHash 映射到新 tab，原样透传。
function LegacyEtfLifecycleRedirect() {
  const hash = window.location.hash
  return <Navigate to={`/lifecycle${hash}`} replace />
}

// 旧链接兼容: 挖掘已并入因子页 (/factors?tab=mining), 保留 run/candidate 等参数重定向
function MiningRedirect() {
  const [searchParams] = useSearchParams()
  const search = searchParams.toString()
  return <Navigate to={`/factors?tab=mining${search ? `&${search}` : ''}`} replace />
}

// 首次使用守卫 —— 未完成向导则重定向到 /onboarding
// 只挂在根路由上;/onboarding 本身不被守卫,避免循环重定向。
// settings 由 Layout 预取,守卫判定不产生额外请求。
function OnboardingGuard({ children }: { children: React.ReactNode }) {
  const settings = useSettings()

  // 仅首次加载(本地无缓存)时显示占位。
  // 后台重取 (isFetching) 时本地已有上一份缓存可用, 直接放行, 避免切页时整屏 logo 闪烁。
  // 防误重定向已由 Onboarding/AI 等处 invalidate 前的 setQueryData 同步缓存兜底。
  if (settings.isLoading) {
    return (
      <div className="min-h-full bg-base grid place-items-center">
        <div className="flex flex-col items-center gap-3 text-muted">
          <Logo size={28} className="text-foreground" />
          <div className="text-xs">加载中…</div>
        </div>
      </div>
    )
  }

  // 查询出错或字段缺失时不拦截 —— 宁可放行,也不把用户卡在空白页
  if (settings.data && settings.data.onboarding_completed === false) {
    return <Navigate to="/onboarding" replace />
  }

  return <>{children}</>
}

// 按需路由的加载占位 (与 OnboardingGuard 的加载态同风格)
function RouteFallback() {
  return (
    <div className="min-h-full bg-base grid place-items-center">
      <Logo size={28} className="text-foreground" />
    </div>
  )
}

export const router = createBrowserRouter([
  {
    path: '/onboarding',
    element: (
      <Suspense fallback={<RouteFallback />}>
        <Onboarding />
      </Suspense>
    ),
  },
  {
    path: '/login',
    element: (
      <Suspense fallback={<RouteFallback />}>
        <Auth />
      </Suspense>
    ),
  },
  {
    path: '/',
    element: (
      <OnboardingGuard>
        <Layout />
      </OnboardingGuard>
    ),
    children: [
      { index: true, element: <Dashboard /> },
      { path: 'overview', element: <Navigate to="/" replace /> },
      { path: 'analysis', element: <Navigate to="/settings?tab=pages&section=ext-pages" replace /> },
      { path: 'analysis/:menuId', element: <AnalysisDetail /> },
      { path: 'watchlist', element: <Watchlist /> },
      { path: 'screener', element: <Screener /> },
      { path: 'backtest', element: <Backtest /> },
      { path: 'factors', element: <Factors /> },
      { path: 'mining', element: <MiningRedirect /> },
      { path: 'data', element: <Data /> },
      { path: 'indices', element: <Indices /> },
    { path: 'regime', element: <Regime /> },
    { path: 'lifecycle', element: <Lifecycle /> },
    { path: 'kline-patterns', element: <KlinePatterns /> },
    { path: 'etf-signals', element: <EtfSignals /> },
    { path: 'decisions', element: <Decision /> },
    // 2026-12-03 归档：两页并入 /etf-intraday，旧链接重定向到对应锚点。
    { path: 'handbook', element: <Navigate to="/etf-intraday#today" replace /> },
    { path: 'library', element: <Navigate to="/etf-intraday#data" replace /> },
    { path: 'chip', element: <ChipTheory /> },
    { path: 'etf-intraday', element: <EtfIntraday /> },
    { path: 'etf-lifecycle', element: <LegacyEtfLifecycleRedirect /> },
    { path: 'ai-qa', element: <AiQa /> },
    { path: 'long-strategy', element: <LegacyHandbookRedirect /> },
    { path: 'structural-edge', element: <LegacyHandbookRedirect /> },
    { path: 'position-art', element: <LegacyHandbookRedirect /> },
      { path: 'branding', element: <Branding /> },
      { path: 'settings', element: <Settings /> },
      // 隐藏路由：开发者工具（不暴露在菜单，仅供调试）
      { path: 'dev', element: <Dev /> },
      // 旧路由兼容重定向
      { path: 'settings/keys', element: <Navigate to="/settings?tab=data-sources" replace /> },
      { path: 'settings/ai', element: <Navigate to="/settings?tab=ai" replace /> },
      { path: 'settings/queries', element: <Navigate to="/settings?tab=queries" replace /> },
      ...frontendExtensionRoutes.map(route => {
        const ExtensionPage = route.component
        return {
          path: route.path.slice(1),
          element: (
            <ExtensionBoundary extensionId={route.extensionId}>
              <ExtensionPage />
            </ExtensionBoundary>
          ),
        }
      }),
    ],
  },
])
