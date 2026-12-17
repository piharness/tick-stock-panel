import { lazy } from 'react'
import type { FrontendExtension } from '@/extensions/types'
import { IconAmbus } from '@/components/BrandIcons'

export const LowPosition = lazy(() => import('./Page').then(m => ({ default: m.LowPosition })))

const extension: FrontendExtension = {
  id: 'official.low-position',
  apiVersion: 1,
  routes: [
    { id: 'low-position', path: '/low-position', component: LowPosition },
  ],
  navigation: [
    { id: 'low-position', routeId: 'low-position', label: '低位潜伏', icon: IconAmbus },
  ],
}

export default extension
