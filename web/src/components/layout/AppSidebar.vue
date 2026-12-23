<script setup lang="ts">
import { RouterLink } from 'vue-router'

import ThemeSwitcher from './ThemeSwitcher.vue'

defineProps<{ collapsed: boolean }>()
const emit = defineEmits<{ (event: 'toggle'): void }>()

const navItems = [
  {
    to: '/dashboard',
    label: '仪表盘',
    path: 'M4 13h6V4H4v9zm0 7h6v-5H4v5zm10 0h6V11h-6v9zm0-16v5h6V4h-6z',
  },
  {
    to: '/scenes',
    label: '场景',
    path: 'M12 3l8 4.5v9L12 21l-8-4.5v-9L12 3zM12 12l8-4.5M12 12v9M12 12L4 7.5',
  },
  {
    to: '/instructions',
    label: '指令',
    path: 'M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01',
  },
  {
    to: '/integrations',
    label: '集成',
    path: 'M10 3h4v4h3a1 1 0 0 1 1 1v3h-4v2h4v3a1 1 0 0 1-1 1h-3v4h-4v-4H7a1 1 0 0 1-1-1v-3h4v-2H6V8a1 1 0 0 1 1-1h3V3z',
  },
  {
    to: '/execute',
    label: '执行',
    path: 'M4 6h16M4 12h16M4 18h16M8 4v4M16 10v4M10 16v4',
  },
]

const bottomNavItems = [
  {
    to: '/settings',
    label: '设置',
    path: 'M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1-1.5 1.7 1.7 0 0 0-1.9.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1 1.7 1.7 0 0 0-.3-1.9l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.9.3H10a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.9-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.9V10a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z',
  },
]
</script>

<template>
  <aside class="sidebar" :class="{ collapsed }">
    <div class="sidebar-brand">
      <span class="brand-mark" title="Isaac Sim Playgroud Service">IS</span>
      <div class="brand-text">
        <strong>Isaac Sim Playgroud Service</strong>
        <small>REST 控制 · WebSocket 实时 · SSE 日志</small>
      </div>
      <button
        type="button"
        class="sidebar-toggle"
        :aria-label="collapsed ? '展开侧栏' : '折叠侧栏'"
        :aria-expanded="!collapsed"
        :title="collapsed ? '展开侧栏' : '折叠侧栏'"
        @click="emit('toggle')"
      >
        <svg
          width="15"
          height="15"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <path d="M15 6l-6 6 6 6" />
        </svg>
      </button>
    </div>

    <nav class="sidebar-nav" aria-label="功能导航">
      <RouterLink
        v-for="item in navItems"
        :key="item.to"
        :to="item.to"
        active-class="router-link-active"
        :title="item.label"
        :aria-label="item.label"
      >
        <span class="nav-icon" aria-hidden="true">
          <svg
            width="18"
            height="18"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.7"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <path :d="item.path" />
          </svg>
        </span>
        <span class="nav-label">{{ item.label }}</span>
      </RouterLink>
    </nav>

    <div class="sidebar-bottom">
      <nav class="sidebar-nav sidebar-nav-bottom" aria-label="系统">
        <RouterLink
          v-for="item in bottomNavItems"
          :key="item.to"
          :to="item.to"
          active-class="router-link-active"
          :title="item.label"
          :aria-label="item.label"
        >
          <span class="nav-icon" aria-hidden="true">
            <svg
              width="18"
              height="18"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="1.7"
              stroke-linecap="round"
              stroke-linejoin="round"
            >
              <path :d="item.path" />
            </svg>
          </span>
          <span class="nav-label">{{ item.label }}</span>
        </RouterLink>
      </nav>

      <div class="sidebar-footer">
        <ThemeSwitcher />
        <div class="sidebar-meta">
          <span>Web UI</span>
        </div>
      </div>
    </div>
  </aside>
</template>
