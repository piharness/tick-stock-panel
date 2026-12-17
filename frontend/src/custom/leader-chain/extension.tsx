import { lazy } from 'react'
import type { FrontendExtension } from '@/extensions/types'
import { IconChain } from '@/components/BrandIcons'

export const LeaderChain = lazy(() => import('./Page').then(m => ({ default: m.LeaderChain })))

const extension: FrontendExtension = {
  id: 'official.leader-chain',
  apiVersion: 1,
  routes: [
    { id: 'leader-chain', path: '/leader-chain', component: LeaderChain },
  ],
  navigation: [
    { id: 'leader-chain', routeId: 'leader-chain', label: '主线龙头', icon: IconChain },
  ],
}

export default extension
