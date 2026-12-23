<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { listAtomicCommands } from '@/api/integrations'
import type { AtomicCommand, CommandFieldDoc } from '@/api/integrations'
import type {
  AtomicOpSpec,
  InstructionModel,
  InstructionStep,
  ParamSpec,
  WatchResource,
} from '@/api/types'
import CodeBlock from '@/components/common/CodeBlock.vue'
import ContextMenu from '@/components/common/ContextMenu.vue'
import type { ContextMenuItem } from '@/components/common/ContextMenu.vue'
import AppIcon from '@/components/common/AppIcon.vue'
import PageHeader from '@/components/common/PageHeader.vue'
import SearchableSelect from '@/components/common/SearchableSelect.vue'
import { useRowContextMenu } from '@/composables/useRowContextMenu'
import { confirmAction } from '@/composables/useConfirm'
import { useSceneStore } from '@/stores/scene'
import { useToastStore } from '@/stores/toast'
import { errorMessage } from '@/utils/errors'
import { stringify } from '@/utils/format'

const sceneStore = useSceneStore()
const toast = useToastStore()
const router = useRouter()

const draft = ref<InstructionModel[]>([])
/** 最近一次从服务端加载/保存成功的干净快照，用于步骤级脏状态比对与放弃修改。 */
const pristine = ref<InstructionModel[]>([])
const activeId = ref('')
const activeStepId = ref('')
const running = ref(false)
const stepNameInputRef = ref<HTMLInputElement | null>(null)

// ---- L2 底层原子命令全集（指令步骤可绕过 L1 业务原子命令直接选用） ----------------

const atomicCommands = ref<AtomicCommand[]>([])

async function loadAtomicCommands(): Promise<void> {
  try {
    const resp = await listAtomicCommands()
    atomicCommands.value = resp.items.filter((item) => item.is_active)
  } catch {
    // 拉取失败时下拉仍保留资源已赋能的 L1 业务原子命令，不阻塞页面。
    atomicCommands.value = []
  }
}

onMounted(() => {
  void loadAtomicCommands()
})

function atomicCommand(kind: string): AtomicCommand | undefined {
  return atomicCommands.value.find((item) => item.kind === kind)
}

/** 网页参数表单规格：在通用 ParamSpec 上补充复杂 JSON 字段标记。 */
interface UiParamSpec extends ParamSpec {
  complex?: boolean
  complexKind?: string
}

/** target 由步骤资源自动绑定、duration/timeout_s 有独立控件，均不进参数表单。 */
const HIDDEN_COMMAND_FIELDS = new Set(['target', 'duration', 'timeout_s', 'id', 'kind'])
const COMPLEX_FIELD_TYPES = new Set(['vector2', 'vector3', 'vector4', 'quaternion', 'array', 'object'])

function complexDefault(type: string): unknown {
  if (type === 'vector2') return [0, 0]
  if (type === 'vector3') return [0, 0, 0]
  if (type === 'vector4') return [0, 0, 0, 0]
  if (type === 'quaternion') return [1, 0, 0, 0]
  if (type === 'array') return []
  return {}
}

function simpleParamType(doc: CommandFieldDoc): ParamSpec['type'] {
  if (Array.isArray(doc.enum) && doc.enum.length > 0) return 'enum'
  switch (doc.type) {
    case 'number':
    case 'integer':
    case 'float':
      return 'number'
    case 'boolean':
    case 'bool':
      return 'bool'
    case 'resource':
      return 'resource'
    default:
      return 'string'
  }
}

/** 把原子命令的字段/参数字段声明投影为动态表单规格（复杂结构用 JSON 文本编辑）。 */
function commandParamSpecs(command: AtomicCommand): UiParamSpec[] {
  const specs: UiParamSpec[] = []
  const seen = new Set<string>()
  const pushDocs = (docs: Record<string, CommandFieldDoc> | undefined): void => {
    for (const [id, doc] of Object.entries(docs || {})) {
      if (HIDDEN_COMMAND_FIELDS.has(id) || seen.has(id)) continue
      seen.add(id)
      const complex = COMPLEX_FIELD_TYPES.has(doc.type)
      specs.push({
        id,
        label: doc.label || id,
        description: doc.description || '',
        type: complex ? 'string' : simpleParamType(doc),
        unit: doc.unit || '',
        min: typeof doc.minimum === 'number' ? doc.minimum : undefined,
        max: typeof doc.maximum === 'number' ? doc.maximum : undefined,
        enum: Array.isArray(doc.enum) ? doc.enum : [],
        required: command.required.includes(id),
        complex,
        complexKind: complex ? doc.type : undefined,
        default: complex ? complexDefault(doc.type) : doc.default,
      })
    }
  }
  pushDocs(command.field_docs as Record<string, CommandFieldDoc> | undefined)
  pushDocs(command.param_docs as Record<string, CommandFieldDoc> | undefined)
  return specs
}

function commandDefaultParams(command: AtomicCommand): Record<string, unknown> {
  const values: Record<string, unknown> = {}
  for (const param of commandParamSpecs(command)) {
    if (param.complex) {
      values[param.id] = complexDefault(param.complexKind || 'object')
    } else if (param.default !== undefined && param.default !== null) {
      values[param.id] = param.default
    } else if (param.type === 'number') {
      values[param.id] = 0
    } else if (param.type === 'bool') {
      values[param.id] = false
    } else if (param.type === 'enum') {
      values[param.id] = param.enum?.[0] ?? ''
    } else {
      values[param.id] = ''
    }
  }
  return values
}

/** 复杂字段（vector/object/array）以格式化 JSON 文本展示。 */
function jsonParamText(step: InstructionStep, param: UiParamSpec): string {
  const value = step.params[param.id]
  if (typeof value === 'string') return value
  if (value === undefined || value === null) {
    return JSON.stringify(complexDefault(param.complexKind || 'object'))
  }
  return JSON.stringify(value)
}

function onJsonParamInput(step: InstructionStep, param: UiParamSpec, event: Event): void {
  const raw = (event.target as HTMLTextAreaElement).value
  try {
    step.params[param.id] = JSON.parse(raw)
  } catch {
    // 编辑中途允许非法 JSON 文本暂存，编译时由后端给出明确校验错误。
    step.params[param.id] = raw
  }
}

function cloneInstructions(source: InstructionModel[] | undefined | null): InstructionModel[] {
  return JSON.parse(JSON.stringify(source ?? [])) as InstructionModel[]
}

function syncDraft(): void {
  const source = sceneStore.detail?.instructions ?? []
  pristine.value = cloneInstructions(source)
  draft.value = cloneInstructions(source)
  activeId.value = sceneStore.selectedInstructionId || draft.value[0]?.id || ''
  const first = draft.value.find((item) => item.id === activeId.value) ?? draft.value[0]
  activeStepId.value = first?.steps[0]?.id ?? ''
  sceneStore.compileResult = null
}

watch(() => sceneStore.detail, syncDraft, { immediate: true })
watch(
  () => sceneStore.selectedInstructionId,
  (id) => {
    if (id && id !== activeId.value) activeId.value = id
  },
)

const active = computed<InstructionModel | null>(
  () => draft.value.find((item) => item.id === activeId.value) ?? draft.value[0] ?? null,
)

const activeStep = computed<InstructionStep | null>(() => {
  const instruction = active.value
  if (!instruction) return null
  return (
    instruction.steps.find((step) => step.id === activeStepId.value) ?? instruction.steps[0] ?? null
  )
})

const activeStepIndex = computed(() => {
  const instruction = active.value
  const step = activeStep.value
  if (!instruction || !step) return -1
  return instruction.steps.findIndex((item) => item.id === step.id)
})

watch(activeId, () => {
  const instruction = draft.value.find((item) => item.id === activeId.value) ?? draft.value[0]
  activeStepId.value = instruction?.steps[0]?.id ?? ''
})

const dirty = computed(
  () => JSON.stringify(draft.value) !== JSON.stringify(sceneStore.detail?.instructions ?? []),
)

// ---- 步骤级脏状态（黄色标记）与放弃单个步骤修改 ------------------------------

/** 当前 active 指令在干净快照中的对应记录（id 优先，顺序兜底，兼容 id 重命名场景）。 */
function pristineActiveInstruction(): InstructionModel | null {
  const index = draft.value.findIndex((item) => item.id === activeId.value)
  if (index < 0) return pristine.value[0] ?? null
  return pristine.value.find((item) => item.id === activeId.value) ?? pristine.value[index] ?? null
}

function pristineStepFor(step: InstructionStep): InstructionStep | null {
  const instruction = active.value
  const pristineInstruction = pristineActiveInstruction()
  if (!instruction || !pristineInstruction) return null
  const index = instruction.steps.findIndex((item) => item.id === step.id)
  return (
    pristineInstruction.steps.find((item) => item.id === step.id) ??
    pristineInstruction.steps[index] ??
    null
  )
}

function isStepDirty(step: InstructionStep): boolean {
  const original = pristineStepFor(step)
  // 干净快照中不存在 = 本次未保存会话内新增的步骤，同样视为已修改。
  if (!original) return true
  return JSON.stringify(original) !== JSON.stringify(step)
}

const activeStepDirty = computed(() =>
  activeStep.value ? isStepDirty(activeStep.value) : false,
)

const dirtyStepIds = computed(() => {
  const instruction = active.value
  if (!instruction) return new Set<string>()
  return new Set(instruction.steps.filter((step) => isStepDirty(step)).map((step) => step.id))
})

function isInstructionDirty(item: InstructionModel): boolean {
  const index = draft.value.findIndex((candidate) => candidate.id === item.id)
  const original = pristine.value.find((candidate) => candidate.id === item.id) ?? pristine.value[index]
  if (!original) return true
  return JSON.stringify(original) !== JSON.stringify(item)
}

/** 放弃单个步骤：已存在的步骤整体还原为快照；新增未保存的步骤直接移除。 */
function discardStep(step: InstructionStep): void {
  const instruction = active.value
  if (!instruction) return
  const index = instruction.steps.findIndex((item) => item.id === step.id)
  if (index < 0) return
  const original = pristineStepFor(step)
  if (original) {
    instruction.steps.splice(index, 1, JSON.parse(JSON.stringify(original)) as InstructionStep)
    toast.success(`已放弃步骤「${step.name || index + 1}」的未保存修改`)
  } else {
    instruction.steps.splice(index, 1)
    if (activeStepId.value === step.id) {
      activeStepId.value = instruction.steps[Math.min(index, instruction.steps.length - 1)]?.id ?? ''
    }
    toast.success('已移除该新增步骤')
  }
}

async function focusStepName(index: number): Promise<void> {
  const step = active.value?.steps[index]
  if (!step) return
  activeStepId.value = step.id
  await nextTick()
  stepNameInputRef.value?.focus()
  stepNameInputRef.value?.select()
}

// 每个 watch 资源默认支持所属类型的全部业务原子操作，因此资源下拉不再按
// 赋能名单过滤；保留 computed 名称以减少模板改动面。
const enabledResources = computed<WatchResource[]>(() => sceneStore.resources)

/** 资源所属类型的首个业务原子命令 id（新建步骤 / 切换资源时的默认 op）。 */
function firstTypeOpId(resource: WatchResource | undefined): string {
  if (!resource) return ''
  return sceneStore.typeSpec(resource.type)?.ops[0]?.id ?? ''
}

function resourceById(id: string): WatchResource | undefined {
  return sceneStore.resources.find((item) => item.id === id)
}

function opSpec(resource: WatchResource, opId: string): AtomicOpSpec | undefined {
  return sceneStore.typeSpec(resource.type)?.ops.find((op) => op.id === opId)
}

function opLabel(resourceId: string, opId: string): string {
  const resource = resourceById(resourceId)
  const l1Label = resource ? opSpec(resource, opId)?.label : ''
  if (l1Label) return l1Label
  const command = atomicCommand(opId)
  return command?.display_name || command?.label || opId
}

function stepSummary(step: InstructionStep): string {
  const resource = resourceById(step.resource)
  const label = resource?.label || resource?.id || '未选资源'
  return `${label} · ${opLabel(step.resource, step.op)}`
}

function defaultParams(op: AtomicOpSpec): Record<string, unknown> {
  const values: Record<string, unknown> = {}
  for (const param of op.params) {
    values[param.id] =
      param.default ?? (param.type === 'number' ? 0 : param.type === 'bool' ? false : '')
  }
  return values
}

function makeStep(): InstructionStep {
  const resource = enabledResources.value[0]
  const opId = firstTypeOpId(resource)
  const op = resource ? opSpec(resource, opId) : undefined
  return {
    id: `step_${Date.now().toString(36)}`,
    name: '',
    resource: resource?.id ?? '',
    op: opId,
    params: op ? defaultParams(op) : {},
  }
}

function createInstruction(): void {
  const base = 'instruction'
  let id = base
  let index = 2
  while (draft.value.some((item) => item.id === id)) {
    id = `${base}_${index}`
    index += 1
  }
  const created: InstructionModel = {
    id,
    name: `新操作指令 ${draft.value.length + 1}`,
    description: '',
    steps: [makeStep()],
  }
  draft.value.push(created)
  activeId.value = id
  activeStepId.value = created.steps[0]?.id ?? ''
}

async function deleteInstruction(targetId?: string): Promise<void> {
  const target = targetId
    ? draft.value.find((item) => item.id === targetId)
    : active.value
  if (!target) return
  const ok = await confirmAction({
    title: '删除操作指令',
    message: `确定删除「${target.name || target.id}」（id: ${target.id}，${target.steps.length} 个步骤）？此操作在点击「保存指令」后生效。`,
    confirmText: '删除',
    danger: true,
  })
  if (!ok) return
  draft.value = draft.value.filter((item) => item.id !== target.id)
  if (activeId.value === target.id) activeId.value = draft.value[0]?.id ?? ''
}

// ---- 左侧指令列表右键菜单 + 指令信息对话框（id / 名称 / 描述） ----------------

const {
  menu: instructionMenu,
  open: openInstructionMenu,
  close: closeInstructionMenu,
  onSelect: onInstructionMenuSelect,
} = useRowContextMenu<string>()

const instructionMenuItems = computed<ContextMenuItem[]>(() => [
  { key: 'edit-info', label: '编辑指令信息（id / 名称 / 描述）' },
  { key: 'create', label: '新建指令', dividerBefore: true },
  { key: 'delete', label: '删除指令', danger: true },
])

const onInstructionSelect = onInstructionMenuSelect((key, id) => {
  const target = draft.value.find((item) => item.id === id)
  if (key === 'edit-info' && target) openInstructionInfo(target)
  else if (key === 'create') createInstruction()
  else if (key === 'delete') void deleteInstruction(id)
})

const infoOpen = ref(false)
const infoOriginalId = ref('')
const infoError = ref('')
const infoForm = reactive({ id: '', name: '', description: '' })

function openInstructionInfo(item: InstructionModel): void {
  infoOriginalId.value = item.id
  infoForm.id = item.id
  infoForm.name = item.name ?? ''
  infoForm.description = item.description ?? ''
  infoError.value = ''
  infoOpen.value = true
}

function closeInstructionInfo(): void {
  infoOpen.value = false
}

async function applyInstructionInfo(): Promise<void> {
  const newId = infoForm.id.trim()
  if (!/^[A-Za-z0-9][A-Za-z0-9._:-]*$/.test(newId)) {
    infoError.value = '指令 id 仅允许字母、数字与 . _ - :，且需以字母或数字开头'
    return
  }
  if (draft.value.some((item) => item.id === newId && item.id !== infoOriginalId.value)) {
    infoError.value = '已存在相同 id 的指令，请更换 id'
    return
  }
  const target = draft.value.find((item) => item.id === infoOriginalId.value)
  if (!target) {
    infoOpen.value = false
    return
  }
  target.id = newId
  target.name = infoForm.name.trim()
  target.description = infoForm.description.trim()
  activeId.value = newId
  infoOpen.value = false
  // 对话框确认即落库：id 重命名依赖整表保存，save 会把新 id 作为选中 id 保持。
  await save(newId)
}

function addStep(): void {
  if (!active.value) return
  const step = makeStep()
  active.value.steps.push(step)
  activeStepId.value = step.id
}

function removeStep(index: number): void {
  if (!active.value) return
  const removed = active.value.steps[index]
  active.value.steps.splice(index, 1)
  if (removed?.id === activeStepId.value) {
    const next = active.value.steps[index] ?? active.value.steps[index - 1] ?? null
    activeStepId.value = next?.id ?? ''
  }
}

function moveStep(index: number, delta: number): void {
  if (!active.value) return
  const target = index + delta
  if (target < 0 || target >= active.value.steps.length) return
  const [item] = active.value.steps.splice(index, 1)
  if (item) active.value.steps.splice(target, 0, item)
}

// ---- 步骤列表行右键菜单（上移 / 下移 / 删除步骤） ---------------------------

const {
  menu: stepMenu,
  open: openStepMenu,
  close: closeStepMenu,
  onSelect: onStepMenuSelect,
} = useRowContextMenu<number>()

const stepMenuItems = computed<ContextMenuItem[]>(() => {
  const index = stepMenu.value.row
  const total = active.value?.steps.length ?? 0
  if (index === null) return []
  const step = active.value?.steps[index]
  return [
    { key: 'rename', label: '重命名步骤…' },
    { key: 'move-up', label: '上移', disabled: index === 0 },
    { key: 'move-down', label: '下移', disabled: index >= total - 1 },
    {
      key: 'discard',
      label: '放弃此步骤修改',
      disabled: !step || !isStepDirty(step),
      dividerBefore: true,
    },
    { key: 'remove', label: '删除步骤', danger: true },
  ]
})

const onStepSelect = onStepMenuSelect((key, index) => {
  if (key === 'rename') void focusStepName(index)
  else if (key === 'move-up') moveStep(index, -1)
  else if (key === 'move-down') moveStep(index, 1)
  else if (key === 'discard') {
    const step = active.value?.steps[index]
    if (step) discardStep(step)
  } else if (key === 'remove') removeStep(index)
})

function onResourceChange(step: InstructionStep, event: Event): void {
  const resource = resourceById((event.target as HTMLSelectElement).value)
  step.resource = resource?.id ?? ''
  step.op = firstTypeOpId(resource)
  const op = resource ? opSpec(resource, step.op) : undefined
  step.params = op ? defaultParams(op) : {}
}

/** 原子操作切换：写入 op 并按新 op/命令规格重置参数（原 select @change 逻辑）。 */
function onOpValueChange(step: InstructionStep, opId: string): void {
  step.op = opId
  const resource = resourceById(step.resource)
  const op = resource ? opSpec(resource, opId) : undefined
  if (op) {
    step.params = defaultParams(op)
    return
  }
  const command = atomicCommand(opId)
  step.params = command ? commandDefaultParams(command) : {}
}

/**
 * 当前步骤的原子操作选项（两组）：
 * 1. 业务原子命令：当前 watch 资源已赋能的 L1 ops（保持配置顺序）；
 * 2. 底层原子命令：命令目录中的全部启用 kind（L2 全集），可直接被步骤选用。
 */
const opOptions = computed(() => {
  const step = activeStep.value
  const resource = step ? resourceById(step.resource) : undefined
  const options: Array<{
    value: string
    label: string
    english: string
    group: string
    hint?: string
    keywords: string[]
  }> = []

  if (resource) {
    // 以资源类型目录为准列出全部 L1 业务原子命令（默认全部支持，无需赋能勾选）。
    for (const spec of sceneStore.typeSpec(resource.type)?.ops ?? []) {
      const opId = spec.id
      const kind = spec.command?.kind
      options.push({
        value: opId,
        label: spec.label || opId,
        english: opId,
        group: '业务原子命令（所属类型全部可用）',
        hint: typeof kind === 'string' ? kind : undefined,
        keywords: [opId, typeof kind === 'string' ? kind : ''].filter(Boolean),
      })
    }
  }

  for (const command of atomicCommands.value) {
    options.push({
      value: command.kind,
      label: command.display_name || command.label || command.kind,
      english: command.kind,
      group: '底层原子命令（全集）',
      hint: command.category,
      keywords: [
        command.kind,
        command.label ?? '',
        command.display_name,
        command.category,
        command.description,
      ].filter(Boolean),
    })
  }

  return options
})

function paramSpecs(step: InstructionStep): UiParamSpec[] {
  const resource = resourceById(step.resource)
  const l1Params = resource ? opSpec(resource, step.op)?.params : undefined
  if (l1Params) return l1Params
  const command = atomicCommand(step.op)
  return command ? commandParamSpecs(command) : []
}

function resourceOptions(step: InstructionStep, param: ParamSpec): WatchResource[] {
  return sceneStore.resources.filter(
    (item) => !param.resource_type || item.type === param.resource_type,
  )
}

function onParamInput(step: InstructionStep, param: ParamSpec, event: Event): void {
  const raw = (event.target as HTMLInputElement | HTMLSelectElement).value
  if (param.type === 'number') {
    const value = Number(raw)
    step.params[param.id] = Number.isFinite(value) ? value : raw
  } else if (param.type === 'bool') {
    step.params[param.id] = (event.target as HTMLInputElement).checked
  } else {
    step.params[param.id] = raw
  }
}

async function save(preserveInstructionId?: string): Promise<void> {
  if (!sceneStore.selectedId) return
  for (const instruction of draft.value) {
    if (!/^[A-Za-z0-9][A-Za-z0-9._:-]*$/.test(instruction.id)) {
      toast.error(`指令 id 非法：${instruction.id}`)
      return
    }
    const seen = new Set<string>()
    for (const step of instruction.steps) {
      if (seen.has(step.id)) {
        toast.error(`指令 ${instruction.id} 的步骤 id 重复：${step.id}`)
        return
      }
      seen.add(step.id)
    }
  }
  try {
    await sceneStore.saveInstructions(
      draft.value,
      preserveInstructionId ?? active.value?.id ?? activeId.value,
    )
    toast.success('操作指令已保存')
  } catch (err) {
    toast.error(errorMessage(err))
  }
}

async function compile(): Promise<void> {
  if (!active.value) return
  const result = await sceneStore.compile(active.value.id, active.value)
  if (result) {
    toast.success(result.valid ? '编译成功' : '编译发现错误，请查看下方详情')
  } else {
    toast.error(sceneStore.error || '编译失败')
  }
}

async function run(): Promise<void> {
  if (!active.value) return
  if (dirty.value) {
    toast.error('请先保存操作指令')
    return
  }
  running.value = true
  try {
    const runResult = await sceneStore.run(active.value.id)
    if (runResult) {
      toast.success(`已提交运行：${runResult.task_id}`)
      await router.push('/execute')
    } else {
      toast.error(sceneStore.error || '运行失败')
    }
  } finally {
    running.value = false
  }
}
</script>

<template>
  <section class="page instructions-page">
    <PageHeader
      eyebrow="ATOMIC OPS / INSTRUCTIONS"
      title="操作指令"
      description="把已赋能的原子操作按参数实例化、排序，组合为可复用并可直接运行的操作指令。"
    />

    <div class="panel scene-bar">
      <label class="scene-picker">
        <span>当前场景</span>
        <select
          class="field-select"
          :value="sceneStore.selectedId"
          @change="sceneStore.selectScene(($event.target as HTMLSelectElement).value)"
        >
          <option v-if="sceneStore.scenes.length === 0" value="">暂无场景</option>
          <option v-for="item in sceneStore.scenes" :key="item.id" :value="item.id">
            {{ item.name || item.id }}（{{ item.id }}）
          </option>
        </select>
      </label>
      <span class="tag">{{ sceneStore.resources.length }} 个 watch 资源</span>
      <span v-if="sceneStore.detail?.session_id" class="tag ok">
        会话 {{ sceneStore.detail.session_id }}
      </span>
      <div class="grow" />
      <button type="button" class="btn" @click="$router.push('/scenes')">
        <AppIcon name="chevronRight" :size="15" class="flip-x-icon" />
        返回场景配置
      </button>
    </div>

    <div v-if="sceneStore.error" class="msg-banner error">{{ sceneStore.error }}</div>
    <div v-if="!sceneStore.selectedId" class="empty-state">请先在「场景」页选择 USD 场景。</div>
    <div v-else-if="sceneStore.resources.length === 0" class="empty-state">
      当前场景尚未配置 watch 资源，请先到「场景」页从 USD 中勾选对象并赋能原子操作。
    </div>
    <div v-else class="workspace">
      <article class="panel instruction-sidebar">
        <div class="panel-head">
          <h2>操作指令 <span class="sub">{{ draft.length }}</span></h2>
          <button type="button" class="btn sm primary" @click="createInstruction">
            <AppIcon name="plus" :size="14" />
            新建
          </button>
        </div>
        <div class="panel-pad">
          <div class="list instruction-list">
            <button
              v-for="item in draft"
              :key="item.id"
              type="button"
              class="list-item instruction-item context-row"
              :class="{ active: active?.id === item.id, dirty: isInstructionDirty(item) }"
              title="左键打开；右键编辑 id / 名称 / 描述或删除"
              @click="activeId = item.id"
              @contextmenu.prevent="openInstructionMenu($event, item.id)"
            >
              <span class="ins-item-title">
                <strong>{{ item.name || item.id }}</strong>
                <span
                  v-if="isInstructionDirty(item)"
                  class="dirty-dot"
                  title="有未保存修改"
                />
              </span>
              <small class="ins-item-id">{{ item.id }}</small>
              <small v-if="item.description" class="ins-item-desc">{{ item.description }}</small>
              <small class="ins-item-meta">{{ item.steps.length }} 步 · 右键可编辑信息/删除</small>
            </button>
          </div>
          <div v-if="draft.length === 0" class="empty-state sm">点击「+ 新建」创建第一条指令</div>
        </div>
      </article>

      <article v-if="active" class="panel instruction-main">
        <div class="panel-head instruction-head">
          <div class="instruction-title-block">
            <h2>
              {{ active.name || active.id }}
              <span class="instruction-id-chip">{{ active.id }}</span>
              <span v-if="dirty" class="dirty-badge">有未保存修改</span>
            </h2>
            <p v-if="active.description" class="instruction-desc">{{ active.description }}</p>
            <p v-else class="instruction-desc muted">
              未填写描述；在左侧指令上点击右键可编辑 id / 名称 / 描述
            </p>
          </div>
          <div class="toolbar">
            <button type="button" class="btn sm" @click="openInstructionInfo(active)">
              <AppIcon name="info" :size="14" />
              指令信息
            </button>
            <button type="button" class="btn sm danger-ghost" @click="deleteInstruction()">
              <AppIcon name="trash" :size="14" />
              删除指令
            </button>
            <button type="button" class="btn sm primary" :disabled="sceneStore.saving" @click="save()">
              <AppIcon name="save" :size="14" />
              {{ sceneStore.saving ? '保存中…' : dirty ? '保存指令 *' : '保存指令' }}
            </button>
            <button type="button" class="btn sm" @click="compile">
              <AppIcon name="terminal" :size="14" />
              编译预览
            </button>
            <button
              type="button"
              class="btn sm primary"
              :disabled="running || dirty || active.steps.length === 0"
              @click="run"
            >
              <AppIcon name="play" :size="14" />
              {{ running ? '提交中…' : '运行指令' }}
            </button>
          </div>
        </div>
        <div class="panel-pad">
          <div class="steps-workspace">
            <div class="step-tabs">
              <div class="step-tabs-head">
                <span class="field-label">步骤（{{ active.steps.length }}）</span>
                <button type="button" class="btn sm" @click="addStep">
                  <AppIcon name="plus" :size="14" />
                  添加步骤
                </button>
              </div>
              <div
                v-if="active.steps.length"
                class="step-tab-list"
                role="tablist"
                aria-label="步骤列表"
                aria-orientation="vertical"
              >
                <button
                  v-for="(step, index) in active.steps"
                  :key="step.id"
                  type="button"
                  role="tab"
                  class="step-tab context-row"
                  :class="{
                    active: activeStep?.id === step.id,
                    dirty: dirtyStepIds.has(step.id),
                  }"
                  :aria-selected="activeStep?.id === step.id"
                  :title="
                    dirtyStepIds.has(step.id)
                      ? '该步骤已修改未保存；右键可放弃修改'
                      : '右键打开步骤操作菜单（重命名/上移/下移/删除）'
                  "
                  @click="activeStepId = step.id"
                  @contextmenu.prevent="openStepMenu($event, index)"
                >
                  <span class="step-index">{{ index + 1 }}</span>
                  <span class="step-tab-text">
                    <strong>
                      {{ step.name || `步骤 ${index + 1}` }}
                      <span
                        v-if="dirtyStepIds.has(step.id)"
                        class="dirty-dot"
                        title="已修改未保存"
                      />
                    </strong>
                    <small>{{ stepSummary(step) }}</small>
                  </span>
                </button>
              </div>
              <div v-else class="empty-state sm">
                暂无步骤，点击「+ 添加步骤」开始组合原子操作。
              </div>
            </div>

            <div class="step-detail" :class="{ dirty: activeStepDirty }">
              <template v-if="activeStep">
                <div class="step-head">
                  <span class="field-label">步骤 {{ activeStepIndex + 1 }} 详情</span>
                  <span v-if="activeStep.name" class="step-name-chip">{{ activeStep.name }}</span>
                  <span v-if="activeStepDirty" class="dirty-badge">已修改 · 未保存</span>
                  <span class="field-hint">右键左侧步骤可重命名 / 上移 / 下移 / 放弃 / 删除</span>
                  <div class="grow" />
                  <button
                    v-if="activeStepDirty"
                    type="button"
                    class="btn sm warn-btn"
                    title="把该步骤还原为上次保存的内容；新增步骤将直接移除"
                    @click="discardStep(activeStep)"
                  >
                    ↩ 放弃修改
                  </button>
                </div>
                <div class="step-rename-row">
                  <label class="field step-name-field">
                    <span class="field-label">步骤名称（可重命名，显示在左侧步骤页签）</span>
                    <input
                      ref="stepNameInputRef"
                      v-model="activeStep.name"
                      class="field-input sm"
                      :placeholder="`步骤 ${activeStepIndex + 1}`"
                    />
                  </label>
                </div>
                <div class="step-fields">
                  <label class="field">
                    <span class="field-label">资源</span>
                    <select
                      class="field-select sm"
                      :value="activeStep.resource"
                      aria-label="步骤资源"
                      @change="onResourceChange(activeStep, $event)"
                    >
                      <option v-if="!enabledResources.length" value="">暂无 watch 资源，请先到「场景」页添加</option>
                      <option v-for="res in enabledResources" :key="res.id" :value="res.id">
                        {{ res.label || res.id }}（{{ res.type }}）
                      </option>
                    </select>
                  </label>
                  <div class="field">
                    <span class="field-label">原子操作</span>
                    <SearchableSelect
                      :model-value="activeStep.op"
                      :options="opOptions"
                      placeholder="搜索业务原子命令或底层原子命令"
                      empty-text="无匹配的业务原子命令或原子命令"
                      @update:model-value="activeStep.op = $event"
                      @change="onOpValueChange(activeStep, $event)"
                    />
                  </div>
                </div>
                <div class="params-grid">
                  <label
                    v-for="param in paramSpecs(activeStep)"
                    :key="param.id"
                    class="param-field"
                  >
                    <span class="field-label">
                      {{ param.label || param.id }}
                      <small v-if="param.unit">（{{ param.unit }}）</small>
                    </span>
                    <select
                      v-if="param.type === 'enum'"
                      class="field-select sm"
                      :value="String(activeStep.params[param.id] ?? param.default ?? '')"
                      @change="onParamInput(activeStep, param, $event)"
                    >
                      <option
                        v-for="choice in param.enum ?? []"
                        :key="String(choice)"
                        :value="String(choice)"
                      >
                        {{ choice }}
                      </option>
                    </select>
                    <select
                      v-else-if="param.type === 'resource'"
                      class="field-select sm"
                      :value="String(activeStep.params[param.id] ?? '')"
                      @change="onParamInput(activeStep, param, $event)"
                    >
                      <option value="">请选择目标资源</option>
                      <option
                        v-for="res in resourceOptions(activeStep, param)"
                        :key="res.id"
                        :value="res.id"
                      >
                        {{ res.label || res.id }}（{{ res.type }}）
                      </option>
                    </select>
                    <input
                      v-else-if="param.type === 'bool'"
                      type="checkbox"
                      :checked="Boolean(activeStep.params[param.id])"
                      @change="onParamInput(activeStep, param, $event)"
                    />
                    <textarea
                      v-else-if="param.complex"
                      class="field-input sm json-param-input"
                      rows="2"
                      spellcheck="false"
                      :title="`${param.complexKind ?? 'json'} 类型，请输入 JSON（如 [0, 0, 0]）`"
                      :value="jsonParamText(activeStep, param)"
                      @input="onJsonParamInput(activeStep, param, $event)"
                    ></textarea>
                    <input
                      v-else
                      class="field-input sm"
                      :type="param.type === 'number' ? 'number' : 'text'"
                      :min="param.min ?? undefined"
                      :max="param.max ?? undefined"
                      :value="String(activeStep.params[param.id] ?? param.default ?? '')"
                      @input="onParamInput(activeStep, param, $event)"
                    />
                  </label>
                  <label class="param-field">
                    <span class="field-label">时长（秒，可选）</span>
                    <input
                      class="field-input sm"
                      type="number"
                      min="0"
                      :value="activeStep.duration ?? ''"
                      placeholder="默认 1.0"
                      @input="
                        activeStep.duration =
                          ($event.target as HTMLInputElement).value === ''
                            ? null
                            : Number(($event.target as HTMLInputElement).value)
                      "
                    />
                  </label>
                  <label class="param-field">
                    <span class="field-label">超时（秒，可选）</span>
                    <input
                      class="field-input sm"
                      type="number"
                      min="1"
                      :value="activeStep.timeout_s ?? ''"
                      placeholder="默认"
                      @input="
                        activeStep.timeout_s =
                          ($event.target as HTMLInputElement).value === ''
                            ? null
                            : Number(($event.target as HTMLInputElement).value)
                      "
                    />
                  </label>
                </div>
              </template>
              <div v-else class="empty-state sm">请选择或添加一个步骤。</div>
            </div>
          </div>

          <div v-if="sceneStore.compileResult" class="compile-result">
            <div class="panel-subhead">
              <span>编译预览 · {{ sceneStore.compileResult.task_id }}</span>
              <span class="tag" :class="sceneStore.compileResult.valid ? 'ok' : 'bad'">
                {{ sceneStore.compileResult.valid ? '校验通过' : '存在错误' }}
              </span>
            </div>
            <div
              v-for="(issue, idx) in [
                ...sceneStore.compileResult.errors,
                ...sceneStore.compileResult.warnings,
              ]"
              :key="idx"
              class="msg-banner"
              :class="sceneStore.compileResult.errors.includes(issue) ? 'error' : 'warn'"
            >
              {{ issue.code }} @ {{ issue.path }}：{{ issue.message }}
            </div>
            <details open>
              <summary>展开后的底层原子命令</summary>
              <CodeBlock
                :code="stringify(sceneStore.compileResult.commands)"
                language="json"
                title="原子命令 commands"
              />
            </details>
            <details>
              <summary>生成的任务 YAML</summary>
              <CodeBlock
                :code="sceneStore.compileResult.yaml"
                language="yaml"
                title="isaacsim-task/v1"
              />
            </details>
          </div>
        </div>
      </article>
      <div v-else class="panel empty-state">请新建或选择一条操作指令。</div>
    </div>

    <ContextMenu
      :visible="stepMenu.visible"
      :x="stepMenu.x"
      :y="stepMenu.y"
      :items="stepMenuItems"
      @select="onStepSelect"
      @close="closeStepMenu"
    />

    <ContextMenu
      :visible="instructionMenu.visible"
      :x="instructionMenu.x"
      :y="instructionMenu.y"
      :items="instructionMenuItems"
      @select="onInstructionSelect"
      @close="closeInstructionMenu"
    />

    <div v-if="infoOpen" class="modal-overlay" @click.self="closeInstructionInfo">
      <div class="modal-card instruction-info-modal" role="dialog" aria-modal="true" aria-label="编辑指令信息">
        <div class="info-modal-head">
          <h3>编辑指令信息</h3>
          <button type="button" class="modal-close" aria-label="关闭" @click="closeInstructionInfo">×</button>
        </div>
        <p class="info-modal-tip">
          指令 id 是编译与运行接口使用的稳定标识；修改 id 会在保存后以新 id 存储，步骤内容保持不变。
        </p>
        <label class="field">
          <span class="field-label">指令 id</span>
          <input v-model="infoForm.id" class="field-input" placeholder="如 pick_a" spellcheck="false" />
        </label>
        <label class="field">
          <span class="field-label">名称</span>
          <input v-model="infoForm.name" class="field-input" placeholder="如 抓取方块 A" />
        </label>
        <label class="field">
          <span class="field-label">描述</span>
          <textarea
            v-model="infoForm.description"
            class="field-input info-desc-input"
            rows="3"
            placeholder="这条指令做什么、适用场景…"
          ></textarea>
        </label>
        <div v-if="infoError" class="msg-banner error">{{ infoError }}</div>
        <div class="modal-actions">
          <button type="button" class="btn" @click="closeInstructionInfo">取消</button>
          <button type="button" class="btn primary" :disabled="sceneStore.saving" @click="applyInstructionInfo">
            {{ sceneStore.saving ? '保存中…' : '保存并关闭' }}
          </button>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.page {
  display: grid;
  gap: 14px;
}

.scene-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px 14px;
  padding: 12px 14px;
}

.scene-picker {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--text-muted);
  font-size: var(--font-size-xs);
  font-weight: 600;
}

.workspace {
  display: grid;
  grid-template-columns: minmax(190px, 0.42fr) minmax(440px, 1.58fr);
  gap: 14px;
  align-items: start;
}

.instruction-list {
  display: grid;
  gap: 4px;
  max-height: 62vh;
  overflow: auto;
  align-content: start;
  padding-right: 2px;
}

.instruction-item {
  display: grid;
  gap: 2px;
  width: 100%;
  padding: 7px 9px;
  border: 1px solid var(--border-subtle);
  border-left: 3px solid transparent;
  border-radius: 7px;
  background: var(--surface-panel-2);
  color: var(--text-default);
  text-align: left;
  cursor: pointer;
  min-width: 0;
}

.instruction-item:hover {
  background: var(--surface-hover);
}

.instruction-item.active {
  border-color: var(--border-default);
  border-left-color: var(--accent-action);
  background: var(--surface-panel);
}

.instruction-item strong,
.instruction-item small {
  overflow: hidden;
  text-overflow: ellipsis;
}

.instruction-item strong {
  color: var(--text-strong);
  font-size: var(--font-size-xs);
}

.instruction-item small {
  color: var(--text-muted);
  font-size: 10px;
  white-space: nowrap;
}

.instruction-item.dirty {
  border-color: rgba(217, 160, 0, 0.55);
  border-left-color: #d9a000;
  background: rgba(245, 197, 66, 0.12);
}

.ins-item-title {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.ins-item-title strong {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ins-item-desc {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  white-space: normal;
  line-height: 1.4;
}

.ins-item-meta {
  opacity: 0.75;
}

.dirty-dot {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #e0a800;
  box-shadow: 0 0 0 2px rgba(224, 168, 0, 0.22);
}

.dirty-badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 1px 8px;
  border-radius: 999px;
  border: 1px solid rgba(217, 160, 0, 0.55);
  background: rgba(245, 197, 66, 0.16);
  color: #9a6b00;
  font-size: 10px;
  font-weight: 700;
  white-space: nowrap;
}

.instruction-head {
  align-items: flex-start;
  gap: 10px;
}

.instruction-title-block {
  display: grid;
  gap: 4px;
  min-width: 0;
  flex: 1 1 260px;
}

.instruction-title-block h2 {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin: 0;
}

.instruction-id-chip {
  font-family: var(--font-mono);
  font-size: 10px;
  font-weight: 500;
  color: var(--text-muted);
  border: 1px solid var(--border-subtle);
  border-radius: 999px;
  padding: 1px 8px;
}

.instruction-desc {
  margin: 0;
  color: var(--text-default);
  font-size: var(--font-size-xs);
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.instruction-desc.muted {
  color: var(--text-muted);
}

.instruction-head .toolbar {
  flex: none;
}

.btn.danger-ghost {
  color: var(--status-error, #c0392b);
}

.btn.danger-ghost:hover:not(:disabled) {
  border-color: var(--status-error, #c0392b);
  background: rgba(192, 57, 43, 0.08);
}

.btn.warn-btn {
  border-color: rgba(217, 160, 0, 0.65);
  background: rgba(245, 197, 66, 0.18);
  color: #8a5f00;
  font-weight: 700;
}

.btn.warn-btn:hover:not(:disabled) {
  background: rgba(245, 197, 66, 0.3);
}

.field {
  display: grid;
  gap: 4px;
  margin-bottom: 10px;
}

.steps-workspace {
  display: grid;
  grid-template-columns: minmax(170px, 210px) minmax(0, 1fr);
  gap: 12px;
  align-items: start;
}

.step-tabs {
  display: grid;
  gap: 8px;
  min-width: 0;
}

.step-tabs-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.step-tab-list {
  display: grid;
  gap: 4px;
  max-height: 54vh;
  overflow: auto;
  align-content: start;
  padding-right: 2px;
}

.step-tab {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 6px 8px;
  border: 1px solid var(--border-subtle);
  border-left: 3px solid transparent;
  border-radius: 7px;
  background: var(--surface-panel-2);
  color: var(--text-default);
  text-align: left;
  cursor: pointer;
  min-width: 0;
}

.step-tab:hover {
  background: var(--surface-hover);
}

.step-tab.active {
  border-color: var(--border-default);
  border-left-color: var(--accent-action);
  background: var(--surface-panel);
}

.step-tab.dirty {
  border-color: rgba(217, 160, 0, 0.55);
  border-left-color: #e0a800;
  background: rgba(245, 197, 66, 0.12);
}

.step-tab.dirty.active {
  border-color: rgba(217, 160, 0, 0.75);
  border-left-color: #d9a000;
  background: rgba(245, 197, 66, 0.18);
}

.step-tab-text strong {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.step-tab-text {
  display: grid;
  gap: 1px;
  min-width: 0;
}

.step-tab-text strong,
.step-tab-text small {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.step-tab-text strong {
  color: var(--text-strong);
  font-size: var(--font-size-xs);
}

.step-tab-text small {
  color: var(--text-muted);
  font-size: 10px;
}

.step-detail {
  display: grid;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--border-default);
  border-radius: 8px;
  background: var(--surface-subtle);
  min-width: 0;
  transition: border-color 0.15s ease, box-shadow 0.15s ease, background 0.15s ease;
}

.step-detail.dirty {
  border-color: rgba(217, 160, 0, 0.65);
  box-shadow: 0 0 0 2px rgba(224, 168, 0, 0.16);
  background: rgba(245, 197, 66, 0.07);
}

.step-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.step-name-chip {
  font-size: var(--font-size-xs);
  font-weight: 700;
  color: #8a5f00;
  background: rgba(245, 197, 66, 0.16);
  border: 1px solid rgba(217, 160, 0, 0.4);
  border-radius: 999px;
  padding: 1px 10px;
  max-width: 240px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.step-rename-row {
  display: grid;
  grid-template-columns: minmax(220px, 360px);
}

.step-name-field {
  margin-bottom: 0;
}

.step-fields {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 10px;
  align-items: end;
}

.step-fields .field {
  margin-bottom: 0;
}

.step-index {
  flex: none;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--accent);
  color: #fff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
  font-weight: 700;
}

.params-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 14px;
}

.param-field {
  display: grid;
  gap: 4px;
  min-width: 110px;
}

.json-param-input {
  min-width: 180px;
  font-family: var(--font-mono);
  font-size: var(--font-size-2xs);
  resize: vertical;
}

.compile-result {
  margin-top: 16px;
  padding: 12px;
  border: 1px solid var(--border-default);
  border-radius: 8px;
  display: grid;
  gap: 8px;
}

.compile-result details summary {
  cursor: pointer;
  font-size: var(--font-size-xs);
  font-weight: 600;
  color: var(--text-muted);
}

.empty-state.sm {
  padding: 12px;
}

@media (max-width: 960px) {
  .workspace {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 700px) {
  .steps-workspace {
    grid-template-columns: 1fr;
  }

  .step-tab-list {
    max-height: 200px;
  }
}

.step-tab.context-row {
  cursor: context-menu;
}

.instruction-info-modal {
  width: min(520px, 100%);
}

.info-modal-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.info-modal-head h3 {
  margin: 0;
}

.modal-close {
  flex: none;
  width: 30px;
  height: 30px;
  border: 1px solid var(--border-subtle);
  border-radius: 8px;
  background: var(--surface-panel-2);
  color: var(--text-muted);
  font-size: 18px;
  line-height: 1;
  cursor: pointer;
}

.modal-close:hover {
  color: var(--text-strong);
  border-color: var(--border-default);
}

.info-modal-tip {
  margin: 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--surface-subtle);
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  line-height: 1.6;
}

.info-desc-input {
  resize: vertical;
  min-height: 64px;
  font-family: inherit;
}

.flip-x-icon {
  transform: rotate(180deg);
}
</style>
