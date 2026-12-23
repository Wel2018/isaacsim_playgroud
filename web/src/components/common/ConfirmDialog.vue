<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { settleConfirm, useConfirmState } from '@/composables/useConfirm'

const state = useConfirmState()
const confirmButton = ref<HTMLButtonElement | null>(null)

function onKeydown(event: KeyboardEvent): void {
  if (!state.open) return
  if (event.key === 'Escape') {
    event.preventDefault()
    settleConfirm(false)
  } else if (event.key === 'Enter') {
    event.preventDefault()
    settleConfirm(true)
  }
}

watch(
  () => state.open,
  async (open) => {
    if (!open) return
    await nextTick()
    confirmButton.value?.focus()
  },
)

onMounted(() => window.addEventListener('keydown', onKeydown))
onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown))
</script>

<template>
  <Teleport to="body">
    <div v-if="state.open" class="modal-overlay" @click.self="settleConfirm(false)">
      <div class="modal-card" role="dialog" aria-modal="true" :aria-label="state.title">
        <h3>{{ state.title }}</h3>
        <p>{{ state.message }}</p>
        <div class="modal-actions">
          <button type="button" class="btn" @click="settleConfirm(false)">
            {{ state.cancelText }}
          </button>
          <button
            ref="confirmButton"
            type="button"
            class="btn"
            :class="state.danger ? 'danger' : 'primary'"
            @click="settleConfirm(true)"
          >
            {{ state.confirmText }}
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>
