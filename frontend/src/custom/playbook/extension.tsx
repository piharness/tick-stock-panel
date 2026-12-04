import { lazy } from 'react'
import type { FrontendExtension } from '@/extensions/types'
import { IconPlaybook } from '@/components/BrandIcons'
import { PLAYBOOK_PAGE_TITLE } from './meta'

export const Playbook = lazy(() => import('./Page').then(m => ({ default: m.Playbook })))

const extension: FrontendExtension = {
  id: 'official.playbook',
  apiVersion: 1,
  routes: [
    { id: 'playbook', path: '/playbook', component: Playbook },
  ],
  navigation: [
    { id: 'playbook', routeId: 'playbook', label: PLAYBOOK_PAGE_TITLE, icon: IconPlaybook },
  ],
}

export default extension
