<script setup lang="ts">
import { ref } from 'vue'

import type { PreviewTarget } from '@/api/integrations'
import GenerateYamlModal from '@/components/integrations/GenerateYamlModal.vue'
import CommandsPanel from '@/components/integrations/CommandsPanel.vue'
import AppIcon from '@/components/common/AppIcon.vue'
import PageHeader from '@/components/common/PageHeader.vue'

/** 生成预览弹窗状态：节点类型 / 机器人资源 / 原子命令 / 资源类型四目标双视图。 */
const previewOpen = ref(false)
const previewTarget = ref<PreviewTarget>('node_types')

function openPreview(target: PreviewTarget): void {
  previewTarget.value = target
  previewOpen.value = true
}
</script>

<template>
  <section class="page integrations-page">
    <PageHeader
      eyebrow="Integrations"
      title="集成中心"
      description="原子命令是唯一命令权威目录；节点类型按命令 1:1 动态投影，机器人资源与全部 YAML 均由数据库生成，可在生成预览中查看表格与 YAML。"
    >
      <template #actions>
        <button type="button" class="btn primary" @click="openPreview('node_types')">
          <AppIcon name="layers" :size="15" />
          生成预览 / 导出 YAML
        </button>
      </template>
    </PageHeader>

    <div class="panel integrations-panel">
      <CommandsPanel />
    </div>

    <GenerateYamlModal
      :open="previewOpen"
      :initial-target="previewTarget"
      @close="previewOpen = false"
    />
  </section>
</template>

<style scoped>
.integrations-page {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

/* 表格面板占满剩余高度，内部 CommandsPanel 自行管理工具栏固定与表格滚动 */
.integrations-panel {
  flex: 1 1 auto;
  min-height: 420px;
  display: flex;
  flex-direction: column;
  padding: 14px 16px 16px;
}

@media (max-width: 920px) {
  .integrations-page {
    flex: none;
    display: grid;
  }

  .integrations-panel {
    display: block;
    min-height: 0;
  }
}
</style>
