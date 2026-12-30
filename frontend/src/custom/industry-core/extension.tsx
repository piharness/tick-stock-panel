import { lazy } from 'react'
import type { FrontendExtension } from '@/extensions/types'
import { IconCore } from '@/components/BrandIcons'

export const IndustryCore = lazy(() =>
  import('./Page').then(m => ({ default: m.IndustryCore })),
)

const extension: FrontendExtension = {
  id: 'official.industry-core',
  apiVersion: 1,
  routes: [
    { id: 'industry-core', path: '/industry-core', component: IndustryCore },
  ],
  navigation: [
    { id: 'industry-core', routeId: 'industry-core', label: '行业核心', icon: IconCore },
  ],
}

export default extension
