import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import * as api from '@/api'
import type {
  CompileResponse,
  InstructionModel,
  ResourceTypeSpec,
  SceneDetail,
  SceneSummary,
  TaskRun,
  TaskRunRequestPayload,
  WatchResource,
} from '@/api/types'
import { errorMessage } from '@/utils/errors'

const LAST_SCENE_KEY = 'isaacsim-playgroud-scene'

export const useSceneStore = defineStore('scene', () => {
  const scenes = ref<SceneSummary[]>([])
  const selectedId = ref('')
  const detail = ref<SceneDetail | null>(null)
  const selectedInstructionId = ref('')
  const compileResult = ref<CompileResponse | null>(null)
  const lastRun = ref<TaskRun | null>(null)
  const loading = ref(false)
  const saving = ref(false)
  const uploading = ref(false)
  const error = ref('')

  const resourceTypes = computed<ResourceTypeSpec[]>(
    () => detail.value?.resource_types?.types ?? [],
  )
  const resources = computed<WatchResource[]>(() => detail.value?.resources ?? [])
  const instructions = computed<InstructionModel[]>(() => detail.value?.instructions ?? [])
  const currentInstruction = computed<InstructionModel | null>(
    () =>
      instructions.value.find((item) => item.id === selectedInstructionId.value) ??
      instructions.value[0] ??
      null,
  )
  const runtimeSessionId = computed(() => {
    if (!selectedId.value) return ''
    return detail.value?.session_id || `scene.${selectedId.value}`
  })
  const selected = computed<SceneSummary | undefined>(() =>
    scenes.value.find((item) => item.id === selectedId.value),
  )

  function typeSpec(typeId: string): ResourceTypeSpec | undefined {
    return resourceTypes.value.find((item) => item.id === typeId)
  }

  async function loadScenes(): Promise<void> {
    try {
      scenes.value = await api.listScenes()
      error.value = ''
    } catch (err) {
      error.value = errorMessage(err)
      scenes.value = []
    }
  }

  /** 上传本地 USD 场景；成功后刷新列表并选中新场景。409 冲突时抛出由调用方确认覆盖。 */
  async function uploadUsd(file: File, overwrite = false): Promise<SceneSummary> {
    uploading.value = true
    error.value = ''
    try {
      const summary = await api.uploadSceneUsd(file, overwrite)
      await loadScenes()
      await selectScene(summary.id, true)
      return summary
    } catch (err) {
      error.value = errorMessage(err)
      throw err
    } finally {
      uploading.value = false
    }
  }

  async function selectScene(id: string, force = false): Promise<void> {
    if (!id) {
      detail.value = null
      selectedId.value = ''
      selectedInstructionId.value = ''
      compileResult.value = null
      return
    }
    if (!force && id === selectedId.value && detail.value?.id === id) return
    selectedId.value = id
    loading.value = true
    error.value = ''
    compileResult.value = null
    try {
      const loaded = await api.getScene(id)
      detail.value = loaded
      // 同场景强制刷新（如保存后）时保留当前选中的指令；切换场景后旧 id 不存在则回退第一条。
      const currentInstructionId = selectedInstructionId.value
      selectedInstructionId.value = loaded.instructions?.some(
        (item) => item.id === currentInstructionId,
      )
        ? currentInstructionId
        : (loaded.instructions?.[0]?.id ?? '')
      if (loaded.resource_types?.warning) error.value = loaded.resource_types.warning
      try {
        window.localStorage.setItem(LAST_SCENE_KEY, id)
      } catch {
        // 隐私模式下忽略 localStorage 写入失败
      }
    } catch (err) {
      error.value = errorMessage(err)
      detail.value = null
    } finally {
      loading.value = false
    }
  }

  async function bootstrap(): Promise<void> {
    await loadScenes()
    if (scenes.value.length === 0) return
    let preferred = ''
    try {
      preferred = window.localStorage.getItem(LAST_SCENE_KEY) || ''
    } catch {
      preferred = ''
    }
    const first = scenes.value[0]
    const target = scenes.value.some((item) => item.id === preferred)
      ? preferred
      : (first?.id ?? '')
    await selectScene(target)
  }

  async function saveResources(
    resourcesToSave: WatchResource[],
    meta: { name?: string; description?: string; session_id?: string } = {},
  ): Promise<void> {
    if (!selectedId.value) return
    saving.value = true
    error.value = ''
    try {
      const saved = await api.saveSceneResources(selectedId.value, {
        ...meta,
        resources: resourcesToSave,
      })
      if (detail.value) {
        detail.value = { ...detail.value, ...saved }
      }
      await loadScenes()
      await selectScene(selectedId.value, true)
    } catch (err) {
      error.value = errorMessage(err)
      throw err
    } finally {
      saving.value = false
    }
  }

  async function saveInstructions(
    instructionList: InstructionModel[],
    preserveInstructionId?: string,
  ): Promise<void> {
    if (!selectedId.value) return
    saving.value = true
    error.value = ''
    try {
      const saved = await api.saveSceneInstructions(selectedId.value, instructionList)
      if (detail.value) {
        detail.value = { ...detail.value, ...saved }
      }
      // 指令 id 可能在右键对话框中被重命名：优先保持调用方指定的（新）id。
      const wantedId = preserveInstructionId ?? selectedInstructionId.value
      selectedInstructionId.value = saved.instructions?.some((item) => item.id === wantedId)
        ? wantedId
        : (saved.instructions?.[0]?.id ?? '')
      compileResult.value = null
      await loadScenes()
      await selectScene(selectedId.value, true)
    } catch (err) {
      error.value = errorMessage(err)
      throw err
    } finally {
      saving.value = false
    }
  }

  async function deleteConfig(): Promise<void> {
    if (!selectedId.value) return
    saving.value = true
    error.value = ''
    try {
      await api.deleteScene(selectedId.value)
      await loadScenes()
      await selectScene(selectedId.value, true)
    } catch (err) {
      error.value = errorMessage(err)
      throw err
    } finally {
      saving.value = false
    }
  }

  async function exportYaml(): Promise<string> {
    if (!selectedId.value) return ''
    error.value = ''
    try {
      return await api.exportSceneYaml(selectedId.value)
    } catch (err) {
      error.value = errorMessage(err)
      throw err
    }
  }

  async function syncSession(): Promise<string> {
    if (!selectedId.value) return ''
    error.value = ''
    try {
      const session = await api.syncSceneSession(selectedId.value)
      return session.id
    } catch (err) {
      error.value = errorMessage(err)
      throw err
    }
  }

  async function importYaml(yaml: string): Promise<void> {
    if (!selectedId.value) return
    saving.value = true
    error.value = ''
    try {
      await api.importSceneYaml(selectedId.value, yaml)
      await loadScenes()
      await selectScene(selectedId.value, true)
    } catch (err) {
      error.value = errorMessage(err)
      throw err
    } finally {
      saving.value = false
    }
  }

  async function compile(
    instructionId: string,
    instruction?: InstructionModel,
  ): Promise<CompileResponse | null> {
    if (!selectedId.value) return null
    error.value = ''
    try {
      compileResult.value = await api.compileSceneInstruction(
        selectedId.value,
        instructionId,
        instruction,
      )
      return compileResult.value
    } catch (err) {
      error.value = errorMessage(err)
      return null
    }
  }

  async function run(
    instructionId: string,
    payload: TaskRunRequestPayload = {},
  ): Promise<TaskRun | null> {
    if (!selectedId.value) return null
    error.value = ''
    try {
      const result = await api.runSceneInstruction(selectedId.value, instructionId, payload)
      lastRun.value = result
      return result
    } catch (err) {
      error.value = errorMessage(err)
      return null
    }
  }

  return {
    scenes,
    selectedId,
    detail,
    selectedInstructionId,
    compileResult,
    lastRun,
    loading,
    saving,
    uploading,
    error,
    resourceTypes,
    resources,
    instructions,
    currentInstruction,
    runtimeSessionId,
    selected,
    typeSpec,
    loadScenes,
    uploadUsd,
    selectScene,
    bootstrap,
    saveResources,
    saveInstructions,
    deleteConfig,
    exportYaml,
    importYaml,
    syncSession,
    compile,
    run,
  }
})
