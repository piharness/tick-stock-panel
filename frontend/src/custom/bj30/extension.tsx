import { lazy } from 'react'
import type { FrontendExtension } from '@/extensions/types'
import { IconBj30 } from '@/components/BrandIcons'
import { BJ30_PAGE_TITLE } from './meta'

export const Bj30 = lazy(() => import('./Page').then(m => ({ default: m.Bj30 })))

const extension: FrontendExtension = {
  id: 'official.bj30',
  apiVersion: 1,
  routes: [
    { id: 'bj30', path: '/bj30', component: Bj30 },
  ],
  navigation: [
    { id: 'bj30', routeId: 'bj30', label: BJ30_PAGE_TITLE, icon: IconBj30 },
  ],
}

export default extension
