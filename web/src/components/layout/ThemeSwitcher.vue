<script setup lang="ts">
import { computed } from 'vue'

import { useTheme, type ThemePreference } from '@/composables/useTheme'

const { preference, setTheme } = useTheme()

const options = computed<Array<{ value: ThemePreference; label: string }>>(() => [
  { value: 'light', label: '浅色' },
  { value: 'dark', label: '深色' },
  { value: 'system', label: '跟随系统' },
])
</script>

<template>
  <div id="theme-toggle" class="theme-switcher" role="radiogroup" aria-label="主题切换">
    <button
      v-for="option in options"
      :key="option.value"
      type="button"
      class="theme-btn"
      :class="{ active: preference === option.value }"
      role="radio"
      :aria-checked="preference === option.value"
      :aria-label="`主题：${option.label}`"
      :title="`主题：${option.label}`"
      @click="setTheme(option.value)"
    >
      <svg
        v-if="option.value === 'light'"
        width="14"
        height="14"
        viewBox="0 0 16 16"
        fill="none"
        stroke="currentColor"
        stroke-width="1.4"
        stroke-linecap="round"
        aria-hidden="true"
      >
        <circle cx="8" cy="8" r="3.2" />
        <line x1="8" y1="1" x2="8" y2="2.6" />
        <line x1="8" y1="13.4" x2="8" y2="15" />
        <line x1="1" y1="8" x2="2.6" y2="8" />
        <line x1="13.4" y1="8" x2="15" y2="8" />
        <line x1="3.05" y1="3.05" x2="4.2" y2="4.2" />
        <line x1="11.8" y1="11.8" x2="12.95" y2="12.95" />
        <line x1="3.05" y1="12.95" x2="4.2" y2="11.8" />
        <line x1="11.8" y1="4.2" x2="12.95" y2="3.05" />
      </svg>
      <svg
        v-else-if="option.value === 'dark'"
        width="14"
        height="14"
        viewBox="0 0 16 16"
        fill="none"
        stroke="currentColor"
        stroke-width="1.4"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
      >
        <path d="M13.5 9.5A5.5 5.5 0 0 1 6.5 2.5a5.5 5.5 0 1 0 7 7z" />
      </svg>
      <svg
        v-else
        width="14"
        height="14"
        viewBox="0 0 16 16"
        fill="none"
        stroke="currentColor"
        stroke-width="1.4"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
      >
        <rect x="1.5" y="2.5" width="13" height="9" rx="1.5" />
        <line x1="5.5" y1="14" x2="10.5" y2="14" />
        <line x1="8" y1="11.5" x2="8" y2="14" />
      </svg>
    </button>
  </div>
</template>

<style scoped>
.theme-switcher {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  border: 1px solid var(--chrome-border-control);
  border-radius: 7px;
  background: var(--chrome-toggle-bg);
}

.theme-btn {
  display: grid;
  place-items: center;
  width: 28px;
  height: 26px;
  border: none;
  border-radius: 5px;
  background: transparent;
  color: var(--chrome-text-muted);
  cursor: pointer;
  transition:
    background 0.15s,
    color 0.15s;
}

.theme-btn:hover {
  background: var(--chrome-hover);
  color: var(--chrome-text-strong);
  filter: none;
}

.theme-btn.active {
  background: var(--chrome-nav-active-bg);
  color: var(--accent-navigation);
  box-shadow: 0 1px 3px rgb(0 0 0 / 10%);
}
</style>
