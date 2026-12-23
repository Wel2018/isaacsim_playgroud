<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterView, useRoute } from 'vue-router'

import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import ToastHost from '@/components/common/ToastHost.vue'
import AppSidebar from '@/components/layout/AppSidebar.vue'
import AppStatusBar from '@/components/layout/AppStatusBar.vue'
import LogsDrawer from '@/components/layout/LogsDrawer.vue'
import { initTheme } from '@/composables/useTheme'
import { useRealtimeStore } from '@/stores/realtime'
import { useSceneStore } from '@/stores/scene'

const SIDEBAR_STORAGE_KEY = 'isaacsim-playgroud-sidebar-collapsed'

const route = useRoute()
const sceneStore = useSceneStore()
const realtime = useRealtimeStore()

const logsOpen = ref(false)
const sidebarCollapsed = ref(true)

function readSidebarPreference(): void {
  try {
    const stored = window.localStorage.getItem(SIDEBAR_STORAGE_KEY)
    sidebarCollapsed.value = stored === null ? true : stored === '1'
  } catch {
    sidebarCollapsed.value = true
  }
}

function toggleSidebar(): void {
  sidebarCollapsed.value = !sidebarCollapsed.value
  try {
    window.localStorage.setItem(SIDEBAR_STORAGE_KEY, sidebarCollapsed.value ? '1' : '0')
  } catch {
    // localStorage 不可用时仅保留本次会话状态
  }
}

function isTypingTarget(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null
  if (!el || typeof el.tagName !== 'string') return false
  const tag = el.tagName.toUpperCase()
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el.isContentEditable) return true
  return false
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && logsOpen.value) {
    logsOpen.value = false
    return
  }
  if (event.ctrlKey || event.metaKey || event.altKey || event.repeat) return
  if (event.key !== '~' && event.key !== '`' && event.code !== 'Backquote') return
  if (isTypingTarget(event.target)) return
  event.preventDefault()
  logsOpen.value = !logsOpen.value
}

onMounted(() => {
  readSidebarPreference()
  initTheme()
  realtime.start()
  void Promise.allSettled([sceneStore.bootstrap()])
  window.addEventListener('keydown', onKeydown)
})

onBeforeUnmount(() => {
  realtime.stop()
  window.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <div class="app-shell" :class="{ 'sidebar-collapsed': sidebarCollapsed }">
    <AppSidebar :collapsed="sidebarCollapsed" @toggle="toggleSidebar" />
    <div class="content">
      <main class="layout" :class="{ 'layout-compact': route.meta.compact === true }">
        <RouterView />
      </main>
    </div>
    <AppStatusBar class="shell-statusbar" :logs-open="logsOpen" @toggle-logs="logsOpen = !logsOpen" />
  </div>
  <Transition name="logs-drawer">
    <LogsDrawer v-if="logsOpen" @close="logsOpen = false" />
  </Transition>
  <ToastHost />
  <ConfirmDialog />
</template>
