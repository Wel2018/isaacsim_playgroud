import { createRouter, createWebHashHistory } from 'vue-router'

import DashboardView from '@/views/DashboardView.vue'
import ExecuteView from '@/views/ExecuteView.vue'
import IntegrationsView from '@/views/IntegrationsView.vue'
import InstructionsView from '@/views/InstructionsView.vue'
import ScenesView from '@/views/ScenesView.vue'
import SettingsView from '@/views/SettingsView.vue'

const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/', redirect: '/dashboard' },
    {
      path: '/dashboard',
      name: 'dashboard',
      component: DashboardView,
      meta: { title: '仪表盘' },
    },
    { path: '/scenes', name: 'scenes', component: ScenesView, meta: { title: '场景' } },
    {
      path: '/instructions',
      name: 'instructions',
      component: InstructionsView,
      meta: { title: '指令' },
    },
    {
      path: '/integrations',
      name: 'integrations',
      component: IntegrationsView,
      meta: { title: '集成中心' },
    },
    {
      path: '/execute',
      name: 'execute',
      component: ExecuteView,
      meta: { title: '执行', compact: true },
    },
    { path: '/settings', name: 'settings', component: SettingsView, meta: { title: '设置' } },
    { path: '/:pathMatch(.*)*', redirect: '/dashboard' },
  ],
})

router.afterEach((to) => {
  const title = typeof to.meta.title === 'string' ? to.meta.title : ''
  document.title = title ? `${title} · Isaac Sim Playgroud Service` : 'Isaac Sim Playgroud Service'
})

export default router
