<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import {
  createAtomicCommand,
  createResourceOp,
  deleteAtomicCommand,
  deleteResourceOp,
  getAtomicCommandReferences,
  getResourceOpReferences,
  listAtomicCommands,
  syncBuiltinCommands,
  updateAtomicCommand,
  updateResourceOp,
} from '@/api/integrations'
import type {
  AtomicCommand,
  CommandFieldDoc,
  CommandReferences,
  OpReferences,
  ResourceOpPayload,
  StepReference,
} from '@/api/integrations'
import { ApiError } from '@/api/http'
import type { CommandFlagMeta, ResourceOpItem } from '@/api/types'
import CodeBlock from '@/components/common/CodeBlock.vue'
import InfoHint from '@/components/common/InfoHint.vue'
import JsonEditor from '@/components/common/JsonEditor.vue'
import AppIcon from '@/components/common/AppIcon.vue'
import ResourceTypeIcon from '@/components/common/ResourceTypeIcon.vue'
import ContextMenu from '@/components/common/ContextMenu.vue'
import type { ContextMenuItem } from '@/components/common/ContextMenu.vue'
import SearchableSelect from '@/components/common/SearchableSelect.vue'
import type { SearchableSelectOption } from '@/components/common/SearchableSelect.vue'
import { confirmAction } from '@/composables/useConfirm'
import { useRowContextMenu } from '@/composables/useRowContextMenu'
import { useToastStore } from '@/stores/toast'
import { errorMessage } from '@/utils/errors'
import { stringify } from '@/utils/format'

const toast = useToastStore()

const items = ref<AtomicCommand[]>([])
const resourceOps = ref<ResourceOpItem[]>([])
const loading = ref(false)
const errorText = ref('')
const hintDismissed = ref(false)
const keyword = ref('')
const categoryFilter = ref('')
const activeFilter = ref('')
const syncing = ref(false)
const flagsMeta = ref<Record<string, CommandFlagMeta>>({})
const categoryMeta = ref<Record<string, { label: string; description?: string }>>({})

// ---- 两层统一展示行 -------------------------------------------------------

interface L2DisplayRow {
  __layer: 'L2'
  key: string
  command: AtomicCommand
  /** 标志渲染来源（L2 即自身）。 */
  flagCommand: AtomicCommand
}

interface L1DisplayRow {
  __layer: 'L1'
  key: string
  op: ResourceOpItem
  /** 按 target_kind 关联到的 L2 命令，用于复用能力标志。 */
  flagCommand: AtomicCommand | null
}

type DisplayRow = L2DisplayRow | L1DisplayRow

const categoryOptions = computed<string[]>(() => {
  const set = new Set<string>()
  for (const item of items.value) {
    if (item.category) set.add(item.category)
  }
  return Array.from(set).sort()
})

function categoryLabel(category: string): string {
  return categoryMeta.value[category]?.label || category
}

/**
 * 对话框分类下拉的全量枚举：以后端 category_meta 目录为准（保持目录顺序），
 * 再补充命令数据中出现但目录缺失的历史/自定义分类，避免漏选项。
 */
const categorySelectOptions = computed<string[]>(() => {
  const keys = Object.keys(categoryMeta.value || {})
  for (const cat of categoryOptions.value) {
    if (cat && !keys.includes(cat)) keys.push(cat)
  }
  return keys
})

function flagMeta(key: string): CommandFlagMeta | undefined {
  return flagsMeta.value[key]
}

function flagLabel(key: string, fallback: string): string {
  return flagsMeta.value[key]?.label || fallback
}

type FieldScope = '顶层字段' | 'params'

/**
 * 字段层级的界面展示文案。
 * 内部作用域值 'params' 保持不变（行数据、保存 payload 都依赖它），
 * 仅在展示层映射为「参数字段」，避免改动数据逻辑。
 */
const FIELD_SCOPE_LABELS: Record<FieldScope, string> = {
  顶层字段: '顶层字段',
  params: '参数字段',
}

function fieldScopeLabel(scope: FieldScope): string {
  return FIELD_SCOPE_LABELS[scope] ?? scope
}

interface FieldEditRow {
  scope: FieldScope
  /** 字段英文名（可改，保存时以新名重建 fields/param_fields 对象）。 */
  name: string
  /** 中文名 label。 */
  label: string
  /** 类型（string/number/boolean/vector3/object…， datalist 辅助输入）。 */
  type: string
  required: boolean
  description: string
  /** 原始文档，保留 minimum/maximum/enum/default/unit 等未在表格中编辑的键。 */
  raw: CommandFieldDoc
}

/**
 * 字段类型的全量枚举（下拉分组展示，替代 datalist 自动补全）。
 * 取值与 atomic-commands.yaml 种子字段文档及 Kit 端约定保持一致。
 */
const FIELD_TYPE_GROUPS: ReadonlyArray<{ label: string; options: readonly string[] }> = [
  { label: '基础标量', options: ['string', 'integer', 'number', 'boolean', 'bool', 'enum'] },
  { label: '向量 / 几何', options: ['vector2', 'vector3', 'vector4', 'quaternion'] },
  { label: '集合 / 结构', options: ['array', 'string[]', 'number[]', 'object'] },
]

const KNOWN_FIELD_TYPES = new Set(FIELD_TYPE_GROUPS.flatMap((group) => [...group.options]))

/** 业务原子命令参数（L1）允许的类型枚举。 */
const OP_PARAM_TYPE_LABELS: Record<string, string> = {
  string: 'string · 文本',
  number: 'number · 数值',
  bool: 'bool · 布尔',
  enum: 'enum · 枚举',
  resource: 'resource · 资源引用',
}

/**
 * i 浮层中的端到端示例文案，取自真实种子：
 * robot_arm.ee_up（distance → params.delta）与 robot_arm.ee_above_object（height → 顶层 height）。
 * 用字符串常量 + {{ }} 渲染，避免 <pre> 内模板缩进带来的首行空白。
 */
const HINT_EXAMPLE_UP = [
  '// ① 编排表单：用户只填一个带单位的业务参数',
  '距离 distance = 0.1 米',
  '',
  '// ② 业务原子命令 ee_up 的 command 模板',
  '{',
  '  "kind": "arm.move_by",',
  '  "target": "${resource.id}",',
  '  "params": { "delta": [0, 0, "${params.distance}"] }',
  '}',
  '',
  '// ③ 编译后实际下发给 Kit 的命令 JSON（distance 被拼进 params.delta 数组）',
  '{',
  '  "kind": "arm.move_by",',
  '  "target": "arm_l",',
  '  "params": { "delta": [0, 0, 0.1] }',
  '}',
].join('\n')

const HINT_EXAMPLE_ABOVE = [
  '// 用户填写：目标物体 object = cube_1，离物体高度 height = 0.05 米',
  '// ee_above_object 模板："height": "${params.height}"（与 kind 同级）',
  '{',
  '  "kind": "arm.approach_object",',
  '  "target": "cube_1",',
  '  "height": 0.05',
  '}',
  '// height 是顶层字段，且在该命令的 required 列表中（缺失会被校验拦截）',
].join('\n')

/** 编辑弹窗中的可编辑字段行（顶层 + params）。 */
const fieldRows = ref<FieldEditRow[]>([])

function buildFieldRows(command: AtomicCommand): FieldEditRow[] {
  const rows: FieldEditRow[] = []
  const push = (scope: FieldScope, docs: Record<string, CommandFieldDoc> | undefined): void => {
    for (const [name, doc] of Object.entries(docs || {})) {
      rows.push({
        scope,
        name,
        label: typeof doc.label === 'string' ? doc.label : '',
        type: String(doc.type || 'string'),
        required: scope === '顶层字段' && command.required.includes(name),
        description: typeof doc.description === 'string' ? doc.description : '',
        raw: doc,
      })
    }
  }
  push('顶层字段', command.field_docs as Record<string, CommandFieldDoc> | undefined)
  push('params', command.param_docs as Record<string, CommandFieldDoc> | undefined)
  return rows
}

function addFieldRow(scope: FieldScope): void {
  fieldRows.value.push({
    scope,
    name: '',
    label: '',
    type: 'string',
    required: false,
    description: '',
    raw: { type: 'string' },
  })
}

function removeFieldRow(row: FieldEditRow): void {
  const index = fieldRows.value.indexOf(row)
  if (index >= 0) fieldRows.value.splice(index, 1)
}

/** 把可编辑表格行重建为后端需要的 fields / param_fields / required 载荷。 */
function collectFieldPatch(): {
  fields: Record<string, unknown>
  param_fields: Record<string, unknown>
  required: string[]
} {
  const fields: Record<string, unknown> = {}
  const paramFields: Record<string, unknown> = {}
  const required: string[] = []
  const usedNames = new Set<string>()
  for (const row of fieldRows.value) {
    const name = row.name.trim()
    if (!name) continue
    if (usedNames.has(`${row.scope}:${name}`)) continue
    usedNames.add(`${row.scope}:${name}`)
    const doc: Record<string, unknown> = { ...row.raw }
    doc.type = row.type.trim() || 'string'
    if (row.label.trim()) doc.label = row.label.trim()
    else delete doc.label
    if (row.description.trim()) doc.description = row.description
    else delete doc.description
    if (row.scope === '顶层字段') {
      fields[name] = doc
      if (row.required) required.push(name)
    } else {
      paramFields[name] = doc
    }
  }
  return { fields, param_fields: paramFields, required }
}

function matchL2Keyword(item: AtomicCommand, kw: string): boolean {
  const haystacks = [
    item.display_name,
    item.label ?? '',
    item.kind,
    item.category,
    categoryLabel(item.category),
    item.description,
  ]
  return haystacks.some((field) => field.toLowerCase().includes(kw))
}

function matchL1Keyword(op: ResourceOpItem, kw: string): boolean {
  const haystacks = [
    op.label,
    op.op,
    op.resource_type,
    op.resource_type_label,
    op.target_kind,
    op.description ?? '',
  ]
  return haystacks.some((field) => field.toLowerCase().includes(kw))
}

/**
 * 两层统一过滤：keyword 与分类 / 状态筛选为 AND。
 * 分类筛选是 L2 维度，选中具体分类时 L1 行不展示；
 * L1 为内置静态操作，状态筛选下仅在「仅停用」时隐藏。
 */
const displayRows = computed<DisplayRow[]>(() => {
  const kw = keyword.value.trim().toLowerCase()
  const rows: DisplayRow[] = []

  for (const item of items.value) {
    if (categoryFilter.value && item.category !== categoryFilter.value) continue
    if (activeFilter.value === 'active' && !item.is_active) continue
    if (activeFilter.value === 'inactive' && item.is_active) continue
    if (kw && !matchL2Keyword(item, kw)) continue
    rows.push({
      __layer: 'L2',
      key: `L2:${item.kind}`,
      command: item,
      flagCommand: item,
    })
  }

  for (const op of resourceOps.value) {
    if (categoryFilter.value) continue
    if (activeFilter.value === 'inactive') continue
    if (kw && !matchL1Keyword(op, kw)) continue
    const linked = items.value.find((item) => item.kind === op.target_kind) ?? null
    rows.push({
      __layer: 'L1',
      key: `L1:${op.resource_type}.${op.op}`,
      op,
      flagCommand: linked,
    })
  }

  return rows
})

const hasActiveFilter = computed(
  () =>
    Boolean(keyword.value.trim()) ||
    Boolean(categoryFilter.value) ||
    Boolean(activeFilter.value),
)

async function load(): Promise<void> {
  loading.value = true
  errorText.value = ''
  try {
    const resp = await listAtomicCommands()
    items.value = resp.items
    resourceOps.value = resp.resource_ops ?? []
    flagsMeta.value = resp.flags_meta || {}
    categoryMeta.value = resp.category_meta || {}
  } catch (error) {
    errorText.value = errorMessage(error)
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void load()
})

async function syncBuiltin(): Promise<void> {
  syncing.value = true
  try {
    const result = await syncBuiltinCommands()
    toast.success(`内置命令同步完成：新增 ${result.inserted} 个，共 ${result.total} 个`)
    await load()
  } catch (error) {
    toast.error(errorMessage(error))
  } finally {
    syncing.value = false
  }
}

// ---- 编辑弹窗 -------------------------------------------------------------

const editOpen = ref(false)
const saving = ref(false)
const editingKind = ref<string | null>(null)
/** true=新增模式（kind 可编辑）；false=编辑既有命令。 */
const creatingCommand = ref(false)
const kindInput = ref('')

interface CommandFormState {
  display_name: string
  category: string
  description: string
  default_timeout_s: number
  is_active: boolean
}

const form = reactive<CommandFormState>({
  display_name: '',
  category: '',
  description: '',
  default_timeout_s: 10,
  is_active: true,
})

/** 当前选中分类的目录说明（显示在下拉下方，辅助理解分类用途）。 */
const currentCategoryDescription = computed(
  () => (form.category ? categoryMeta.value[form.category]?.description ?? '' : ''),
)

const editingCommand = ref<AtomicCommand | null>(null)

/** 编辑命令时的引用步骤信息与「新增字段默认值回填」选项。 */
const commandRefInfo = reactive({
  stepCount: 0,
  enabled: true,
  loading: false,
  originalNames: new Set<string>(),
})

function addedCommandFields(): string[] {
  return fieldRows.value
    .filter((row) => row.name.trim())
    .map((row) => `${row.scope}:${row.name.trim()}`)
    .filter((key) => !commandRefInfo.originalNames.has(key))
    .map((key) => key.split(':').slice(1).join(':'))
}

async function loadCommandRefInfo(kind: string): Promise<void> {
  commandRefInfo.loading = true
  try {
    const refs = await getAtomicCommandReferences(kind)
    commandRefInfo.stepCount = refs.step_count
  } catch {
    // 引用分析失败不阻塞编辑，仅隐藏回填选项。
    commandRefInfo.stepCount = 0
  } finally {
    commandRefInfo.loading = false
  }
}

function openEdit(item: AtomicCommand): void {
  editingKind.value = item.kind
  editingCommand.value = item
  form.display_name = item.display_name
  form.category = item.category
  form.description = item.description
  form.default_timeout_s = item.default_timeout_s
  form.is_active = item.is_active
  fieldRows.value = buildFieldRows(item)
  commandRefInfo.originalNames = new Set(
    fieldRows.value.map((row) => `${row.scope}:${row.name.trim()}`),
  )
  commandRefInfo.stepCount = 0
  commandRefInfo.enabled = true
  editOpen.value = true
  void loadCommandRefInfo(item.kind)
}

function openCreateCommand(): void {
  creatingCommand.value = true
  editingKind.value = null
  editingCommand.value = null
  kindInput.value = ''
  form.display_name = ''
  form.category = categorySelectOptions.value[0] ?? ''
  form.description = ''
  form.default_timeout_s = 10
  form.is_active = true
  fieldRows.value = []
  commandRefInfo.originalNames = new Set()
  commandRefInfo.stepCount = 0
  commandRefInfo.enabled = true
  editOpen.value = true
}

function closeEdit(): void {
  if (saving.value) return
  editOpen.value = false
  creatingCommand.value = false
}

async function save(): Promise<void> {
  if (!form.display_name.trim()) {
    toast.error('显示名称不能为空')
    return
  }
  if (!Number.isFinite(form.default_timeout_s) || form.default_timeout_s <= 0) {
    toast.error('默认超时必须是大于 0 的数字')
    return
  }
  const emptyName = fieldRows.value.find((row) => !row.name.trim())
  if (emptyName) {
    toast.error('存在未填写字段名的行，请补全或删除该行')
    return
  }
  const fieldPatch = collectFieldPatch()
  saving.value = true
  try {
    if (creatingCommand.value) {
      const kind = kindInput.value.trim()
      if (!/^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+$/.test(kind)) {
        toast.error('标识 kind 非法：需为点分小写形式，如 custom.my_command')
        saving.value = false
        return
      }
      const created = await createAtomicCommand({
        kind,
        display_name: form.display_name.trim(),
        category: form.category.trim() || 'custom',
        description: form.description,
        default_timeout_s: form.default_timeout_s,
        is_active: form.is_active,
        fields: fieldPatch.fields,
        param_fields: fieldPatch.param_fields,
        required: fieldPatch.required,
      })
      toast.success(`底层原子命令已新增：${created.kind}`)
      editOpen.value = false
      creatingCommand.value = false
      await load()
      // 新增后直接进入编辑态，便于继续补充/保存。
      openEdit(created)
      return
    }
    if (!editingKind.value) return
    const wantBackfill = commandRefInfo.stepCount > 0 && commandRefInfo.enabled
    const updated = await updateAtomicCommand(editingKind.value, {
      display_name: form.display_name.trim(),
      category: form.category.trim(),
      description: form.description,
      default_timeout_s: form.default_timeout_s,
      is_active: form.is_active,
      fields: fieldPatch.fields,
      param_fields: fieldPatch.param_fields,
      required: fieldPatch.required,
      backfill_step_defaults: wantBackfill,
    })
    const index = items.value.findIndex((item) => item.kind === updated.kind)
    if (index >= 0) items.value[index] = updated
    const backfilled = updated.backfill
    if (wantBackfill && backfilled && backfilled.steps > 0) {
      toast.success(
        `原子命令已更新：${updated.kind}；已把默认值回填到 ${backfilled.steps} 个引用步骤`,
      )
    } else {
      toast.success(`原子命令已更新：${updated.kind}`)
    }
    editOpen.value = false
  } catch (error) {
    toast.error(errorMessage(error))
  } finally {
    saving.value = false
  }
}

// ---- 删除前引用检查 + 级联策略对话框 ---------------------------------------

interface RefDialogState {
  open: boolean
  mode: 'L2' | 'L1'
  title: string
  /** L2 命令引用明细。 */
  commandRefs: CommandReferences | null
  /** L1 操作引用明细。 */
  opRefs: OpReferences | null
  /** 待删除目标的稳定标识。 */
  kind: string
  typeId: string
  opId: string
  cascadeSteps: boolean
  cascadeOps: boolean
  submitting: boolean
}

const refDialog = reactive<RefDialogState>({
  open: false,
  mode: 'L2',
  title: '',
  commandRefs: null,
  opRefs: null,
  kind: '',
  typeId: '',
  opId: '',
  cascadeSteps: true,
  cascadeOps: true,
  submitting: false,
})

function stepRefRows(refs: CommandReferences | OpReferences | null): StepReference[] {
  return refs?.steps ?? []
}

/** 存在未勾选处理策略的引用时，确认按钮不可用。 */
const refDialogBlocked = computed(() => {
  if (refDialog.submitting) return true
  if (refDialog.mode === 'L2') {
    const refs = refDialog.commandRefs
    if (!refs) return true
    if (refs.l1_op_count > 0 && !refDialog.cascadeOps) return true
    if (refs.step_count > 0 && !refDialog.cascadeSteps) return true
  } else {
    if ((refDialog.opRefs?.step_count ?? 0) > 0 && !refDialog.cascadeSteps) return true
  }
  return false
})

function closeRefDialog(): void {
  if (refDialog.submitting) return
  refDialog.open = false
}

/** 从 409 错误体中提取后端最新引用明细（并发修改时兜底）。 */
function applyConflictReferences(error: unknown): boolean {
  if (!(error instanceof ApiError) || error.status !== 409) return false
  const detail = error.detail as { references?: CommandReferences | OpReferences } | null
  const references = detail?.references
  if (!references) return false
  if (refDialog.mode === 'L2') refDialog.commandRefs = references as CommandReferences
  else refDialog.opRefs = references as OpReferences
  return true
}

async function confirmRefDialog(): Promise<void> {
  refDialog.submitting = true
  try {
    if (refDialog.mode === 'L2') {
      const result = await deleteAtomicCommand(refDialog.kind, {
        cascadeSteps: refDialog.cascadeSteps,
        cascadeOps: refDialog.cascadeOps,
      })
      const parts = [`已删除原子命令：${result.deleted}`]
      if (result.deleted_steps) parts.push(`级联删除 ${result.deleted_steps} 个指令步骤`)
      if (result.deleted_ops?.length) parts.push(`级联删除 ${result.deleted_ops.length} 个业务原子命令`)
      toast.success(parts.join('；'))
    } else {
      const result = await deleteResourceOp(refDialog.typeId, refDialog.opId, {
        cascadeSteps: refDialog.cascadeSteps,
      })
      const parts = [`已删除业务原子命令：${result.deleted}`]
      if (result.deleted_steps) parts.push(`级联删除 ${result.deleted_steps} 个指令步骤`)
      toast.success(parts.join('；'))
    }
    refDialog.open = false
    await load()
  } catch (error) {
    if (applyConflictReferences(error)) {
      toast.error('引用状态已变化，请在对话框中确认最新引用后重试')
    } else {
      toast.error(errorMessage(error))
    }
  } finally {
    refDialog.submitting = false
  }
}

async function removeCommand(item: AtomicCommand): Promise<void> {
  let refs: CommandReferences
  try {
    refs = await getAtomicCommandReferences(item.kind)
  } catch {
    // 引用分析接口不可用时回退到简单确认 + 后端 409 保护。
    const ok = await confirmAction({
      title: '删除底层原子命令',
      message: `确定删除「${item.display_name || item.label || item.kind}」（${item.kind}）？`,
      confirmText: '删除',
      danger: true,
    })
    if (!ok) return
    try {
      await deleteAtomicCommand(item.kind)
      toast.success(`已删除原子命令：${item.kind}`)
      await load()
    } catch (deleteError) {
      toast.error(errorMessage(deleteError))
    }
    return
  }

  if (refs.step_count === 0 && refs.l1_op_count === 0) {
    const ok = await confirmAction({
      title: '删除底层原子命令',
      message: `确定删除「${item.display_name || item.label || item.kind}」（${item.kind}）？\n当前没有业务原子命令或已保存指令步骤引用它。删除后可通过「同步内置命令」找回内置命令。`,
      confirmText: '删除',
      danger: true,
    })
    if (!ok) return
    try {
      await deleteAtomicCommand(item.kind)
      toast.success(`已删除原子命令：${item.kind}`)
      await load()
    } catch (error) {
      toast.error(errorMessage(error))
    }
    return
  }

  refDialog.mode = 'L2'
  refDialog.title = `删除原子命令 ${item.kind}`
  refDialog.commandRefs = refs
  refDialog.opRefs = null
  refDialog.kind = item.kind
  refDialog.typeId = ''
  refDialog.opId = ''
  refDialog.cascadeSteps = true
  refDialog.cascadeOps = true
  refDialog.open = true
}

// ---- 行交互（双击直接编辑；右键菜单提供编辑/删除） ---------------------------

const { menu, open: openMenu, close: closeMenu, onSelect } = useRowContextMenu<DisplayRow>()

const menuItems = computed<ContextMenuItem[]>(() => {
  const row = menu.value.row
  if (!row) return []
  if (row.__layer === 'L1') {
    return [
      { key: 'edit', label: '编辑业务原子命令' },
      { key: 'delete', label: '删除业务原子命令', danger: true, dividerBefore: true },
    ]
  }
  return [
    { key: 'edit', label: '编辑命令' },
    { key: 'delete', label: '删除命令', danger: true, dividerBefore: true },
  ]
})

const onMenuSelect = onSelect((key, row) => {
  if (row.__layer === 'L1') {
    if (key === 'edit') openOpEdit(row.op)
    else if (key === 'delete') void removeOp(row.op)
    return
  }
  if (key === 'edit') openEdit(row.command)
  else if (key === 'delete') void removeCommand(row.command)
})

/** 双击表格行直接打开对应编辑对话框（L2 底层命令 / L1 业务原子命令）。 */
function openRowEdit(row: DisplayRow): void {
  if (row.__layer === 'L1') openOpEdit(row.op)
  else openEdit(row.command)
}

// ---- 工具栏「新增」合并下拉（一个入口决定创建 L2 命令还是 L1 业务原子命令） -------

const createMenu = reactive({ visible: false, x: 0, y: 0 })

const createMenuItems: ContextMenuItem[] = [
  { key: 'l2', label: '新增底层原子命令' },
  { key: 'l1', label: '新增业务原子命令' },
]

function openCreateMenu(event: MouseEvent): void {
  const rect = (event.currentTarget as HTMLElement | null)?.getBoundingClientRect()
  if (!rect) return
  // 与按钮左对齐、向下 6px；ContextMenu 自身还会按视口边界回拉。
  createMenu.x = rect.left
  createMenu.y = rect.bottom + 6
  createMenu.visible = true
}

function closeCreateMenu(): void {
  createMenu.visible = false
}

function onCreateMenuSelect(key: string): void {
  if (key === 'l2') openCreateCommand()
  else if (key === 'l1') openCreateOp()
}

// ---- L1 业务原子命令编辑/删除 ---------------------------------------------------

const opEditOpen = ref(false)
const opSaving = ref(false)
const editingOp = ref<ResourceOpItem | null>(null)
/** true=新增业务原子命令模式（所属类型 + op id 可编辑）。 */
const creatingOp = ref(false)
const opTypeInput = ref('')
const opIdInput = ref('')
/**
 * 新增 L1 业务原子命令时选择的基础 L2 原子命令 kind。
 * 选择后按该命令字段声明生成 command 模板骨架并同步到 JSON 编辑器。
 */
const opBaseKind = ref('')

/** 基础原子命令下拉选项：中文名为主、kind 为副标识，按分类给出右侧提示。 */
const baseCommandOptions = computed<SearchableSelectOption[]>(() =>
  items.value.map((cmd) => ({
    value: cmd.kind,
    label: cmd.display_name || cmd.label || cmd.kind,
    english: cmd.kind,
    hint: categoryLabel(cmd.category),
    keywords: [cmd.description, ...(cmd.required ?? [])],
  })),
)

/** 按字段声明类型给出模板占位值；target 特殊处理为资源 id 占位。 */
function placeholderValueForField(type: unknown): unknown {
  switch (String(type ?? '').toLowerCase()) {
    case 'vector2':
      return [0, 0]
    case 'vector3':
      return [0, 0, 0]
    case 'vector4':
      return [0, 0, 0, 0]
    case 'quaternion':
      // wxyz 单位四元数
      return [1, 0, 0, 0]
    case 'number[]':
    case 'integer[]':
    case 'string[]':
    case 'array':
      return []
    case 'bool':
    case 'boolean':
      return false
    case 'number':
    case 'integer':
      return 0
    default:
      return ''
  }
}

/**
 * 依据所选 L2 命令的 required + field_docs / param_docs 生成 command 模板骨架：
 * kind 固定为所选命令；target 默认 ${resource.id}；其余字段按类型给占位值，
 * 字段顺序为 kind → 顶层字段 → params 袋。仅作为新建起点，用户可继续自由编辑。
 */
function buildTemplateFromCommand(kind: string): string {
  const cmd = items.value.find((item) => item.kind === kind)
  if (!cmd) {
    return JSON.stringify({ kind, target: '${resource.id}', params: {} }, null, 2)
  }
  const tpl: Record<string, unknown> = { kind: cmd.kind }
  const topNames: string[] = []
  for (const name of [
    ...(cmd.required ?? []),
    ...Object.keys(cmd.field_docs ?? {}),
    ...Object.keys(cmd.fields ?? {}),
  ]) {
    if (name && name !== 'kind' && !topNames.includes(name)) topNames.push(name)
  }
  for (const name of topNames) {
    tpl[name] =
      name === 'target'
        ? '${resource.id}'
        : placeholderValueForField(cmd.field_docs?.[name]?.type ?? (cmd.fields?.[name] as { type?: unknown })?.type)
  }
  const paramNames = [
    ...Object.keys(cmd.param_docs ?? {}),
    ...Object.keys(cmd.param_fields ?? {}),
  ]
  if (paramNames.length > 0) {
    const params: Record<string, unknown> = {}
    for (const name of paramNames) {
      params[name] = placeholderValueForField(
        cmd.param_docs?.[name]?.type ?? (cmd.param_fields?.[name] as { type?: unknown })?.type,
      )
    }
    tpl.params = params
  } else {
    // 保留显式空袋，提示该命令支持命令专属扩展参数。
    tpl.params = {}
  }
  return JSON.stringify(tpl, null, 2)
}

/** 下拉选择基础原子命令：同步 kind 与模板骨架到 command JSON。 */
function applyBaseCommand(kind: string): void {
  opBaseKind.value = kind
  opForm.commandText = buildTemplateFromCommand(kind)
  const cmd = items.value.find((item) => item.kind === kind)
  if (cmd) {
    toast.info(`已基于「${cmd.display_name || cmd.kind}」生成模板骨架，可在下方继续编辑 JSON 与业务参数`)
  }
}

/** 可新增业务原子命令的资源类型选项（来自 L1 列表中出现过的类型，保持去重与顺序）。 */
const resourceTypeOptions = computed<Array<{ id: string; label: string }>>(() => {
  const map = new Map<string, string>()
  for (const op of resourceOps.value) {
    if (op.resource_type && !map.has(op.resource_type)) {
      map.set(op.resource_type, op.resource_type_label || op.resource_type)
    }
  }
  return [...map.entries()].map(([id, label]) => ({ id, label }))
})

interface OpParamEditRow {
  id: string
  label: string
  type: 'number' | 'string' | 'bool' | 'enum' | 'resource'
  required: boolean
  unit: string
  defaultText: string
  minText: string
  maxText: string
  enumText: string
  description: string
}

const OP_PARAM_TYPES = ['string', 'number', 'bool', 'enum', 'resource'] as const

const opForm = reactive({
  label: '',
  description: '',
  params: [] as OpParamEditRow[],
  commandText: '{}',
})

/** 编辑 L1 操作时的引用步骤信息与「新增参数默认值回填」选项。 */
const opRefInfo = reactive({
  stepCount: 0,
  enabled: true,
  loading: false,
  originalParamIds: new Set<string>(),
})

function addedOpParams(): string[] {
  return opForm.params
    .map((param) => param.id.trim())
    .filter(Boolean)
    .filter((id) => !opRefInfo.originalParamIds.has(id))
}

async function loadOpRefInfo(typeId: string, opId: string): Promise<void> {
  opRefInfo.loading = true
  try {
    const refs = await getResourceOpReferences(typeId, opId)
    opRefInfo.stepCount = refs.step_count
  } catch {
    opRefInfo.stepCount = 0
  } finally {
    opRefInfo.loading = false
  }
}

function toText(value: unknown): string {
  if (value === undefined || value === null) return ''
  return typeof value === 'string' ? value : String(value)
}

function openOpEdit(op: ResourceOpItem): void {
  editingOp.value = op
  opForm.label = op.label || ''
  opForm.description = op.description || ''
  opForm.params = op.params.map((param) => ({
    id: param.id,
    label: param.label || '',
    type: (['number', 'bool', 'enum', 'resource'].includes(param.type)
      ? param.type
      : 'string') as OpParamEditRow['type'],
    required: Boolean(param.required),
    unit: param.unit || '',
    defaultText: toText(param.default),
    minText: param.min === undefined || param.min === null ? '' : String(param.min),
    maxText: param.max === undefined || param.max === null ? '' : String(param.max),
    enumText: Array.isArray(param.enum) ? param.enum.map((value) => String(value)).join(', ') : '',
    description: param.description || '',
  }))
  opForm.commandText = stringify(op.command)
  opRefInfo.originalParamIds = new Set(op.params.map((param) => param.id))
  opRefInfo.stepCount = 0
  opRefInfo.enabled = true
  opEditOpen.value = true
  void loadOpRefInfo(op.resource_type, op.op)
}

function openCreateOp(presetType?: string): void {
  creatingOp.value = true
  editingOp.value = null
  opTypeInput.value = presetType || resourceTypeOptions.value[0]?.id || ''
  opIdInput.value = ''
  opForm.label = ''
  opForm.description = ''
  opForm.params = []
  // 默认选中第一条 L2 命令，并按其字段声明生成 command 模板骨架。
  opBaseKind.value = items.value[0]?.kind ?? ''
  opForm.commandText = buildTemplateFromCommand(opBaseKind.value)
  opRefInfo.originalParamIds = new Set()
  opRefInfo.stepCount = 0
  opRefInfo.enabled = true
  opEditOpen.value = true
}

function closeOpEdit(): void {
  if (opSaving.value) return
  opEditOpen.value = false
  creatingOp.value = false
}

function addOpParam(): void {
  opForm.params.push({
    id: '',
    label: '',
    type: 'string',
    required: false,
    unit: '',
    defaultText: '',
    minText: '',
    maxText: '',
    enumText: '',
    description: '',
  })
}

function removeOpParam(row: OpParamEditRow): void {
  const index = opForm.params.indexOf(row)
  if (index >= 0) opForm.params.splice(index, 1)
}

function parseOpDefault(text: string, type: OpParamEditRow['type']): unknown {
  if (text === '') return undefined
  if (type === 'number') {
    const value = Number(text)
    return Number.isFinite(value) ? value : text
  }
  if (type === 'bool') return text === 'true' || text === '1'
  return text
}

async function saveOp(): Promise<void> {
  const op = editingOp.value
  if (!creatingOp.value && !op) return
  if (!opForm.label.trim()) {
    toast.error('业务原子命令中文名不能为空')
    return
  }
  for (const [index, param] of opForm.params.entries()) {
    if (!param.id.trim()) {
      toast.error(`第 ${index + 1} 个参数缺少 id`)
      return
    }
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(param.id.trim())) {
      toast.error(`参数 id 非法：${param.id}（需以字母/下划线开头）`)
      return
    }
  }
  let command: Record<string, unknown>
  try {
    command = JSON.parse(opForm.commandText) as Record<string, unknown>
  } catch {
    toast.error('command 模板不是合法 JSON，请检查格式')
    return
  }
  const params = opForm.params.map((param) => {
    const item: Record<string, unknown> = { id: param.id.trim(), type: param.type }
    if (param.label.trim()) item.label = param.label.trim()
    if (param.description.trim()) item.description = param.description
    if (param.unit.trim()) item.unit = param.unit.trim()
    if (param.required) item.required = true
    const defaultValue = parseOpDefault(param.defaultText, param.type)
    if (defaultValue !== undefined) item.default = defaultValue
    if (param.minText !== '' && Number.isFinite(Number(param.minText))) {
      item.min = Number(param.minText)
    }
    if (param.maxText !== '' && Number.isFinite(Number(param.maxText))) {
      item.max = Number(param.maxText)
    }
    if (param.type === 'enum') {
      item.enum = param.enumText
        .split(',')
        .map((value) => value.trim())
        .filter(Boolean)
    }
    return item
  })
  opSaving.value = true
  try {
    if (creatingOp.value) {
      const typeId = opTypeInput.value.trim()
      const opId = opIdInput.value.trim()
      if (!typeId) {
        toast.error('请选择所属资源类型')
        opSaving.value = false
        return
      }
      if (!/^[a-z][a-z0-9_]*$/.test(opId)) {
        toast.error('操作 id 非法：需为小写字母开头的小写字母/数字/下划线组合')
        opSaving.value = false
        return
      }
      const created = await createResourceOp(typeId, {
        id: opId,
        label: opForm.label.trim(),
        description: opForm.description,
        params,
        command,
      })
      toast.success(`业务原子命令已新增：${typeId}.${created.op || opId}`)
      opEditOpen.value = false
      creatingOp.value = false
      await load()
      return
    }
    if (!op) return
    const wantBackfill = opRefInfo.stepCount > 0 && opRefInfo.enabled
    const payload: ResourceOpPayload = {
      label: opForm.label.trim(),
      description: opForm.description,
      params,
      command,
      backfill_step_defaults: wantBackfill,
    }
    const updated = await updateResourceOp(op.resource_type, op.op, payload)
    if (wantBackfill && updated.backfill && updated.backfill.steps > 0) {
      toast.success(
        `业务原子命令已更新：${op.resource_type}.${op.op}；已把参数默认值回填到 ${updated.backfill.steps} 个引用步骤`,
      )
    } else {
      toast.success(`业务原子命令已更新：${op.resource_type}.${op.op}`)
    }
    opEditOpen.value = false
    await load()
  } catch (error) {
    toast.error(errorMessage(error))
  } finally {
    opSaving.value = false
  }
}

async function removeOp(op: ResourceOpItem): Promise<void> {
  let refs: OpReferences
  try {
    refs = await getResourceOpReferences(op.resource_type, op.op)
  } catch {
    const ok = await confirmAction({
      title: '删除业务原子命令',
      message: `确定删除「${op.label || op.op}」（${op.resource_type}.${op.op}）？`,
      confirmText: '删除',
      danger: true,
    })
    if (!ok) return
    try {
      await deleteResourceOp(op.resource_type, op.op)
      toast.success('已删除业务原子命令')
      await load()
    } catch (deleteError) {
      toast.error(errorMessage(deleteError))
    }
    return
  }

  if (refs.step_count === 0) {
    const ok = await confirmAction({
      title: '删除业务原子命令',
      message: `确定删除「${op.label || op.op}」（${op.resource_type}.${op.op}）？\n没有已保存指令步骤引用它；该操作仍会从所有场景资源的赋能列表中移除。`,
      confirmText: '删除',
      danger: true,
    })
    if (!ok) return
    try {
      const result = await deleteResourceOp(op.resource_type, op.op)
      toast.success(`已删除业务原子命令，联动清理 ${result.cleaned_scenes.length} 个场景的赋能列表`)
      await load()
    } catch (error) {
      toast.error(errorMessage(error))
    }
    return
  }

  refDialog.mode = 'L1'
  refDialog.title = `删除业务原子命令 ${op.resource_type}.${op.op}`
  refDialog.commandRefs = null
  refDialog.opRefs = refs
  refDialog.kind = ''
  refDialog.typeId = op.resource_type
  refDialog.opId = op.op
  refDialog.cascadeSteps = true
  refDialog.cascadeOps = true
  refDialog.open = true
}
</script>

<template>
  <div class="commands-panel">
    <div class="commands-toolbar">
    <div class="filter-bar">
      <div class="search-box">
        <svg class="search-box-icon" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
          <circle cx="7" cy="7" r="4.5" fill="none" stroke="currentColor" stroke-width="1.5" />
          <path d="M10.5 10.5L14 14" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
        </svg>
        <input
          v-model="keyword"
          class="field-input search-input command-search-input"
          type="text"
          placeholder="搜索中文名 / 英文名 / 描述"
          aria-label="搜索命令或业务原子命令"
        />
        <button
          v-if="keyword"
          type="button"
          class="search-box-clear"
          aria-label="清空搜索"
          @click="keyword = ''"
        >
          ×
        </button>
      </div>
      <select v-model="categoryFilter" class="field-select" aria-label="按分类过滤">
        <option value="">全部分类</option>
        <option v-for="cat in categoryOptions" :key="cat" :value="cat">
          {{ categoryLabel(cat) }}（{{ cat }}）
        </option>
      </select>
      <select v-model="activeFilter" class="field-select" aria-label="按状态过滤">
        <option value="">全部状态</option>
        <option value="active">仅启用</option>
        <option value="inactive">仅停用</option>
      </select>
      <span class="result-count" :title="`当前筛选结果 ${displayRows.length} 条`">
        <strong>{{ displayRows.length }}</strong> 条结果
      </span>
      <button
        type="button"
        class="btn sm create-add-btn"
        aria-haspopup="menu"
        :aria-expanded="createMenu.visible"
        @click="openCreateMenu"
      >
        <AppIcon name="plus" :size="14" />
        新增
        <AppIcon name="chevronDown" :size="13" class="create-caret" />
      </button>
      <button type="button" class="btn" :disabled="loading" @click="load">
        <AppIcon name="refresh" :size="14" />
        刷新
      </button>
      <button type="button" class="btn primary" :disabled="syncing" @click="syncBuiltin">
        <AppIcon name="download" :size="14" />
        {{ syncing ? '同步中…' : '同步内置命令' }}
      </button>
    </div>

    <p v-if="!hintDismissed" class="panel-hint">
      <span class="panel-hint-text">
        列表包含<strong>业务原子命令</strong>（L1 语义层）与<strong>底层原子命令</strong>（L2 全集）两层；
        <strong>双击数据行</strong>可直接打开编辑对话框，也可点击<strong>鼠标右键</strong>编辑字段 / 类型 / 说明或删除；
        删除时提供<strong>级联删除步骤 / 操作</strong>策略，编辑字段默认值可一键回填引用步骤。
      </span>
      <button
        type="button"
        class="hint-close"
        aria-label="关闭操作提示"
        title="关闭提示"
        @click="hintDismissed = true"
      >×</button>
    </p>
    </div>

    <div v-if="loading" class="empty-state">原子命令加载中…</div>
    <div v-else-if="errorText" class="empty-state">
      <span class="field-error">加载失败：{{ errorText }}</span>
      <button type="button" class="btn sm" @click="load">重试</button>
    </div>
    <div v-else-if="displayRows.length === 0" class="empty-state">
      {{ hasActiveFilter ? '没有匹配的命令或业务原子命令' : '暂无原子命令或业务原子命令。' }}
    </div>
    <div v-else class="table-wrap">
      <table class="data-table commands-table">
        <thead>
          <tr>
            <th class="col-layer">层级</th>
            <th class="col-name">名称 / 标识</th>
            <th>分类 / 资源类型</th>
            <th>能力标记</th>
            <th>默认超时</th>
            <th>状态</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="row in displayRows"
            :key="row.key"
            class="context-row"
            title="双击编辑；右键打开操作菜单"
            @dblclick="openRowEdit(row)"
            @contextmenu.prevent="openMenu($event, row)"
          >
            <td class="col-layer">
              <span class="tag layer-tag" :class="row.__layer === 'L2' ? 'layer-l2' : 'layer-l1'">
                <AppIcon :name="row.__layer === 'L2' ? 'cpu' : 'workflow'" :size="12" />
                {{ row.__layer === 'L2' ? '底层原子命令' : '业务原子命令' }}
              </span>
            </td>

            <!-- L2 底层原子命令：名称与标识同一行，名称加大加粗 -->
            <td v-if="row.__layer === 'L2'" class="col-name">
              <div class="name-line">
                <span class="row-name" :title="row.command.display_name || row.command.label || row.command.kind">
                  {{ row.command.display_name || row.command.label || row.command.kind }}
                </span>
                <code class="row-id" :title="row.command.kind">{{ row.command.kind }}</code>
              </div>
              <div
                v-if="row.command.label && row.command.display_name && row.command.label !== row.command.display_name"
                class="cell-sub"
              >
                目录中文名：{{ row.command.label }}
              </div>
              <div v-if="row.command.description" class="cell-sub row-desc">{{ row.command.description }}</div>
            </td>

            <!-- L1 业务原子命令：名称 + 类型.标识 同一行 -->
            <td v-else class="col-name">
              <div class="name-line">
                <span class="row-name" :title="row.op.label || row.op.op">{{ row.op.label || row.op.op }}</span>
                <code class="row-id row-id-l1" :title="`${row.op.resource_type}.${row.op.op}`">
                  {{ row.op.resource_type }}.{{ row.op.op }}
                </code>
                <span v-if="row.op.target_kind" class="tag info target-tag">→ {{ row.op.target_kind }}</span>
              </div>
              <div v-if="row.op.description" class="cell-sub row-desc">{{ row.op.description }}</div>
            </td>

            <!-- 分类 / 资源类型 -->
            <td v-if="row.__layer === 'L2'">
              <span class="tag" :title="categoryMeta[row.command.category]?.description">
                {{ categoryLabel(row.command.category) || '—' }}
              </span>
              <div class="cell-sub cell-mono">{{ row.command.category }}</div>
            </td>
            <td v-else>
              <span class="tag layer-l1 resource-type-tag">
                <ResourceTypeIcon :type-id="row.op.resource_type" :size="13" />
                {{ row.op.resource_type_label || row.op.resource_type }}
              </span>
              <div class="cell-sub cell-mono">{{ row.op.resource_type }}</div>
            </td>

            <!-- 能力标记：L1 复用 target_kind 对应 L2 行的标志 -->
            <td>
              <div v-if="row.flagCommand" class="flag-tags">
                <span
                  v-if="row.flagCommand.read_only"
                  class="tag info"
                  :title="flagMeta('read_only')?.description"
                >{{ flagLabel('read_only', '只读') }}</span>
                <span
                  v-if="row.flagCommand.animated"
                  class="tag info"
                  :title="flagMeta('animated')?.description"
                >{{ flagLabel('animated', '动画') }}</span>
                <span
                  v-if="row.flagCommand.control"
                  class="tag warn"
                  :title="flagMeta('control')?.description"
                >{{ flagLabel('control', '控制') }}</span>
                <span
                  v-if="row.flagCommand.interrupt"
                  class="tag bad"
                  :title="flagMeta('interrupt')?.description"
                >{{ flagLabel('interrupt', '可中断') }}</span>
                <span v-if="row.flagCommand.required.length" class="tag">
                  必填 {{ row.flagCommand.required.length }}
                </span>
              </div>
              <span v-else class="cell-sub">—</span>
            </td>

            <td v-if="row.__layer === 'L2'" class="cell-mono">{{ row.command.default_timeout_s }} s</td>
            <td v-else class="cell-sub">—</td>

            <td>
              <span v-if="row.__layer === 'L2'" class="tag" :class="row.command.is_active ? 'ok' : 'bad'">
                {{ row.command.is_active ? '启用' : '停用' }}
              </span>
              <span v-else class="tag info">内置</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 新增 / 编辑底层原子命令 -->
    <div v-if="editOpen" class="modal-overlay" @click.self="closeEdit">
      <div
        class="modal-card wide commands-modal"
        role="dialog"
        aria-modal="true"
        :aria-label="creatingCommand ? '新增底层原子命令' : '编辑底层原子命令'"
      >
        <div class="modal-head">
          <div>
            <h3 class="modal-title-icon">
              <AppIcon name="cpu" :size="17" />
              {{ creatingCommand ? '新增底层原子命令' : '编辑底层原子命令' }}
            </h3>
            <div v-if="creatingCommand" class="modal-sub kind-create-row">
              <input
                v-model="kindInput"
                class="field-input xs cell-mono kind-input"
                placeholder="标识 kind，如 custom.my_command（点分小写）"
                aria-label="命令标识 kind"
              />
            </div>
            <div v-else class="modal-sub cell-mono">{{ editingKind }}</div>
          </div>
          <button type="button" class="modal-close" aria-label="关闭" @click="closeEdit">×</button>
        </div>

        <div class="modal-body">
          <div class="form-grid">
            <label class="field-label">
              显示名称 display_name<span class="req">*</span>
              <input v-model="form.display_name" class="field-input" />
            </label>
            <label class="field-label">
              分类 category
              <select v-model="form.category" class="field-select">
                <option value="">未分类（none）</option>
                <option v-for="cat in categorySelectOptions" :key="cat" :value="cat">
                  {{ categoryLabel(cat) }}（{{ cat }}）
                </option>
              </select>
              <span v-if="currentCategoryDescription" class="field-hint-line">
                {{ currentCategoryDescription }}
              </span>
            </label>
            <label class="field-label span-2">
              说明 description
              <textarea v-model="form.description" class="field-textarea" rows="3" />
            </label>
            <label class="field-label">
              默认超时（秒）default_timeout_s
              <input v-model.number="form.default_timeout_s" class="field-input" type="number" min="0.1" step="0.5" />
            </label>
            <label class="check-row">
              <input v-model="form.is_active" type="checkbox" />
              启用该命令（is_active）
            </label>
          </div>

          <div class="schema-block">
            <div class="fields-editor-head">
              <div class="fields-editor-title">
                <span class="field-label">字段定义（顶层字段 / 参数字段；字段名 / 中文名 / 类型 / 必填 / 说明，可增删改）</span>
                <InfoHint title="顶层字段 与 参数字段（params）的区别" :width="480">
                  <p>
                    一条命令 JSON 可以类比成一张快递单：印好的<strong>固定栏目</strong>（收件人、地址）是「顶层字段」；
                    包裹袋里<strong>每件货物各自不同的明细</strong>放在 <code>params</code> 袋中，也就是「参数字段」。
                  </p>

                  <div class="ih-sub">① 顶层字段（fields）：所有命令共享的「固定栏目」</div>
                  <ul>
                    <li>写在命令 JSON 的<strong>最外层</strong>，与 <code>kind</code>（做什么）、<code>target</code>（对谁做）同级，例如 <code>target</code>、<code>position</code>、<code>height</code>、<code>duration</code>。</li>
                    <li><strong>解决什么问题：</strong>调度器、超时计算、必填与类型校验、仿真器入口都在固定位置读同一批字段，形成稳定契约；勾选卡片上的「必填」后进入 <code>required</code>，缺失会在编译 / 执行前报错。</li>
                  </ul>

                  <div class="ih-sub">② 参数字段（param_fields）：params 对象里的「命令专属附件袋」</div>
                  <ul>
                    <li>嵌套在命令 JSON 的 <code>params</code> 对象内，例如 <code>arm.move_by</code> 的 <code>delta</code>（相对位移 <code>[dx, dy, dz]</code>）。</li>
                    <li><strong>解决什么问题：</strong>每种命令差异大、需要经常扩展的参数装在这里；新增命令专属参数时不必改动所有命令共享的外层结构，也不会与固定栏目撞名。</li>
                    <li>该层没有「必填」勾选：必填、默认值与取值范围由上层「业务原子命令」的参数定义，以及后端按 <code>kind</code> 的专项校验负责。</li>
                  </ul>

                  <table class="ih-table">
                    <thead>
                      <tr><th></th><th>顶层字段</th><th>参数字段</th></tr>
                    </thead>
                    <tbody>
                      <tr><td>位置</td><td>JSON 最外层，与 kind / target 同级</td><td>JSON 的 params 对象内</td></tr>
                      <tr><td>定位</td><td>跨命令共享的稳定契约</td><td>命令专属、可扩展的载荷袋</td></tr>
                      <tr><td>必填校验</td><td>卡片勾选后进入 required，统一强校验</td><td>在业务原子命令参数中声明，或由后端按 kind 专项校验</td></tr>
                      <tr><td>典型字段</td><td>target、position、height、duration</td><td>delta、format、name</td></tr>
                    </tbody>
                  </table>

                  <div class="ih-sub">③ 完整示例：用户填写的业务参数如何落到这两层</div>
                  <p>
                    「末端上移 <code>ee_up</code>」只让用户填一个带单位的参数「距离 distance（米）」，
                    模板把它拼进 <code>delta</code> 三元数组，最终成为<strong>参数字段</strong>：
                  </p>
                  <pre class="ih-code">{{ HINT_EXAMPLE_UP }}</pre>
                  <p>
                    而「到达物体上方 <code>ee_above_object</code>」的 <code>height</code>
                    被模板直接放在最外层，最终成为<strong>顶层字段</strong>（且在该命令的 required 中）：
                  </p>
                  <pre class="ih-code">{{ HINT_EXAMPLE_ABOVE }}</pre>

                  <div class="ih-sub">④ 为什么分了两层，还要再套一层「业务参数」？</div>
                  <ul>
                    <li><strong>稳定与易变分开：</strong>外层固定栏目被调度器和仿真器共同依赖，保持小而稳；命令间差异大的参数全部收进 <code>params</code> 袋，扩展时不影响全局结构。</li>
                    <li><strong>机器协议与人的表达分开：</strong>底层 JSON 面向仿真器，要求向量、四元数等严格结构；业务原子命令的参数面向编排用户，提供中文名、单位、默认值、枚举下拉、资源引用选择，再通过 <code>${params.xxx}</code> 模板映射到顶层或 params 内的任意槽位。</li>
                    <li>一个业务参数最终落在哪一层<strong>由 command 模板决定</strong>：<code>distance</code> 映射进 <code>params.delta</code>，<code>height</code> 映射为顶层 <code>height</code>。</li>
                  </ul>

                  <div class="ih-note">
                    字段名建议使用英文小驼峰；重命名只会以新名重建文档键，已引用本命令的指令步骤与模板占位不会自动改名。
                    类型必须与 Kit 端接收格式一致（如 <code>vector3</code> / <code>quaternion</code> 是数组，<code>number[]</code>、<code>string[]</code> 也为数组类型）。
                    未在此声明的键仍可直接写在 JSON 模板中，但不会有文档、校验与默认值回填。
                  </div>
                </InfoHint>
              </div>
              <button type="button" class="btn sm" @click="addFieldRow('顶层字段')">+ 顶层字段</button>
              <button type="button" class="btn sm" @click="addFieldRow('params')">+ 参数字段</button>
            </div>
            <div v-if="fieldRows.length === 0" class="cell-sub">暂无字段，可点击上方按钮新增。</div>
            <div v-else class="edit-cards">
              <div v-for="(row, index) in fieldRows" :key="index" class="edit-card">
                <div class="edit-card-head">
                  <span class="card-index">{{ index + 1 }}</span>
                  <span class="tag" :class="row.scope === 'params' ? 'layer-l1' : 'layer-l2'">{{ fieldScopeLabel(row.scope) }}</span>
                  <label v-if="row.scope === '顶层字段'" class="card-required-check" title="加入 required">
                    <input v-model="row.required" type="checkbox" />
                    必填
                  </label>
                  <span v-else class="card-scope-note">位于命令 JSON 的 params 对象内</span>
                  <span class="card-spacer" />
                  <button
                    type="button"
                    class="row-del-btn"
                    title="删除该字段"
                    aria-label="删除该字段"
                    @click="removeFieldRow(row)"
                  >×</button>
                </div>
                <div class="edit-card-grid field-grid">
                  <label class="mini-field">
                    <span>字段名<em class="req">*</em></span>
                    <input v-model="row.name" class="field-input xs cell-mono" placeholder="如 delta" />
                  </label>
                  <label class="mini-field">
                    <span>中文名</span>
                    <input v-model="row.label" class="field-input xs" placeholder="中文名" />
                  </label>
                  <label class="mini-field">
                    <span>类型</span>
                    <select v-model="row.type" class="field-select xs cell-mono">
                      <optgroup v-if="row.type && !KNOWN_FIELD_TYPES.has(row.type)" label="当前值（标准枚举之外）">
                        <option :value="row.type">{{ row.type }}</option>
                      </optgroup>
                      <optgroup
                        v-for="group in FIELD_TYPE_GROUPS"
                        :key="group.label"
                        :label="group.label"
                      >
                        <option v-for="type in group.options" :key="type" :value="type">{{ type }}</option>
                      </optgroup>
                    </select>
                  </label>
                </div>
                <label class="mini-field">
                  <span>字段说明</span>
                  <input v-model="row.description" class="field-input xs" placeholder="字段含义、取值约束等" />
                </label>
              </div>
            </div>

            <details v-if="editingCommand" class="fold" open>
              <summary>查看原始 JSON Schema（保存前的 DB 字段定义）</summary>
              <div class="schema-block">
                <div class="field-label">必填参数 required</div>
                <CodeBlock
                  :code="stringify(editingCommand.required)"
                  language="json"
                  :copyable="false"
                  max-height="160px"
                />
                <div class="field-label">字段定义 fields</div>
                <CodeBlock
                  :code="stringify(editingCommand.fields)"
                  language="json"
                  :copyable="false"
                  max-height="160px"
                />
                <div class="field-label">参数字段 param_fields</div>
                <CodeBlock
                  :code="stringify(editingCommand.param_fields)"
                  language="json"
                  :copyable="false"
                  max-height="160px"
                />
              </div>
            </details>
          </div>
        </div>

        <div
          v-if="commandRefInfo.stepCount > 0"
          class="backfill-bar"
          :class="{ active: commandRefInfo.enabled }"
        >
          <label class="backfill-check">
            <input v-model="commandRefInfo.enabled" type="checkbox" />
            <span>
              检测到 <strong>{{ commandRefInfo.stepCount }}</strong> 个已保存指令步骤引用此命令。
              保存时把字段默认值回填到这些步骤缺失的参数
              <em v-if="addedCommandFields().length">
                （本次新增字段：{{ addedCommandFields().join('、') }}；无默认值的字段会跳过）
              </em>
            </span>
          </label>
        </div>

        <div class="modal-foot">
          <span class="foot-hint">
            {{ creatingCommand
              ? 'kind 创建后不可修改，建议使用点分小写命名（如 custom.my_command）；保存后可继续补充字段。'
              : 'kind 为稳定身份，不可修改；内置命令升级时只补齐新 kind，不覆盖本页编辑。' }}
          </span>
          <button type="button" class="btn" :disabled="saving" @click="closeEdit">取消</button>
          <button type="button" class="btn primary" :disabled="saving" @click="save">
            {{ saving ? '保存中…' : creatingCommand ? '创建命令' : '保存修改' }}
          </button>
        </div>
      </div>
    </div>

    <!-- 新增 / 编辑业务原子命令（L1 资源操作） -->
    <div v-if="opEditOpen && (editingOp || creatingOp)" class="modal-overlay" @click.self="closeOpEdit">
      <div
        class="modal-card wide commands-modal op-modal"
        role="dialog"
        aria-modal="true"
        :aria-label="creatingOp ? '新增业务原子命令' : `编辑业务原子命令 ${editingOp?.label ?? ''}`"
      >
        <div class="modal-head">
          <div>
            <h3 class="modal-title-icon">
              <AppIcon name="workflow" :size="17" />
              {{ creatingOp ? '新增业务原子命令' : '编辑业务原子命令' }}
            </h3>
            <div v-if="creatingOp" class="modal-sub op-create-row">
              <label class="op-create-field">
                <span>所属资源类型</span>
                <select v-model="opTypeInput" class="field-select xs">
                  <option v-for="opt in resourceTypeOptions" :key="opt.id" :value="opt.id">
                    {{ opt.label }}（{{ opt.id }}）
                  </option>
                </select>
              </label>
              <label class="op-create-field">
                <span>操作 id</span>
                <input
                  v-model="opIdInput"
                  class="field-input xs cell-mono"
                  placeholder="如 ee_wave（小写字母开头）"
                />
              </label>
            </div>
            <div v-else-if="editingOp" class="modal-sub cell-mono">
              {{ editingOp.resource_type }}.{{ editingOp.op }}
              <span v-if="editingOp.target_kind" class="tag info target-tag">→ {{ editingOp.target_kind }}</span>
            </div>
          </div>
          <button type="button" class="modal-close" aria-label="关闭" @click="closeOpEdit">×</button>
        </div>

        <div class="modal-body">
          <div v-if="creatingOp" class="base-command-block">
            <div class="base-command-head">
              <span class="field-label">基础原子命令<span class="req">*</span></span>
              <span class="base-command-hint">
                业务原子命令基于底层原子命令；选择后自动把 <code>kind</code> 与字段模板同步到下方 command JSON，之后仍可自由编辑
              </span>
            </div>
            <SearchableSelect
              :model-value="opBaseKind"
              :options="baseCommandOptions"
              placeholder="搜索并选择底层原子命令（中文名 / kind）"
              empty-text="没有匹配的底层原子命令"
              @update:model-value="applyBaseCommand"
            />
          </div>

          <div class="form-grid">
            <label class="field-label">
              中文名 label<span class="req">*</span>
              <input v-model="opForm.label" class="field-input" />
            </label>
            <label class="field-label span-2">
              说明 description
              <textarea v-model="opForm.description" class="field-textarea" rows="2" />
            </label>
          </div>

          <div class="schema-block">
            <div class="fields-editor-head">
              <div class="fields-editor-title">
                <span class="field-label">业务参数定义（指令编排时用户填写：id / 中文名 / 类型 / 必填 / 默认值 / 约束 / 说明）</span>
                <InfoHint title="业务参数 与 command 模板如何配合" :width="440">
                  <p>
                    这里定义指令编排时最终用户填写的<strong>业务参数</strong>（如「距离（米）」「目标物体」），
                    保存后归入所属资源类型的操作目录，场景页的 watch 资源默认拥有全部操作。
                  </p>
                  <div class="ih-sub">业务参数如何变成底层原子命令</div>
                  <ul>
                    <li>下方 <strong>command 模板 JSON</strong> 决定渲染结果：<code>${参数 id}</code> 占位会被替换为指令步骤实参，未填写时使用这里的默认值。</li>
                    <li><code>${resource.id}</code> 会替换为所选 watch 资源的 id；<code>${params.xxx}</code> 可以放在模板任意位置——放在 JSON 最外层会成为原子命令的<strong>顶层字段</strong>，放在 <code>params</code> 对象内则成为<strong>参数字段</strong>（两层区别详见原子命令字段定义弹窗中的 i 说明与示例）。</li>
                    <li>参数 id 必须与模板中的占位符一一对应；新增参数后记得在模板 JSON 中引用它。</li>
                  </ul>
                  <div class="ih-sub">配置注意事项</div>
                  <ul>
                    <li><code>enum</code> 类型需在「枚举值」中列出全部可选值（英文逗号分隔），指令编辑时会以下拉形式选择。</li>
                    <li><code>number</code> 类型建议填写最小值 / 最大值 / 单位，编译期会据此校验。</li>
                    <li><code>resource</code> 类型用于引用场景中的其他 watch 资源（如目标物体），步骤中按资源 id 选择。</li>
                  </ul>
                  <div class="ih-note">
                    修改参数 id 或操作 id 后，已保存指令步骤中的旧引用不会自动迁移，需要同步更新；
                    模板 JSON 有语法错误时无法保存，可使用编辑器的「格式化」辅助检查。
                  </div>
                </InfoHint>
              </div>
              <button type="button" class="btn sm" @click="addOpParam">+ 新增参数</button>
            </div>
            <div v-if="opForm.params.length === 0" class="cell-sub">无参数，可点击「新增参数」。</div>
            <div v-else class="edit-cards">
              <div v-for="(param, index) in opForm.params" :key="index" class="edit-card">
                <div class="edit-card-head">
                  <span class="card-index">{{ index + 1 }}</span>
                  <code class="card-id-preview">{{ param.id || `参数 ${index + 1}` }}</code>
                  <label class="card-required-check" title="该参数是否必填">
                    <input v-model="param.required" type="checkbox" />
                    必填
                  </label>
                  <span class="card-spacer" />
                  <button
                    type="button"
                    class="row-del-btn"
                    title="删除该参数"
                    aria-label="删除该参数"
                    @click="removeOpParam(param)"
                  >×</button>
                </div>
                <div class="edit-card-grid param-grid">
                  <label class="mini-field">
                    <span>参数 id<em class="req">*</em></span>
                    <input v-model="param.id" class="field-input xs cell-mono" placeholder="如 height" />
                  </label>
                  <label class="mini-field">
                    <span>中文名</span>
                    <input v-model="param.label" class="field-input xs" placeholder="如 高度" />
                  </label>
                  <label class="mini-field">
                    <span>类型</span>
                    <select v-model="param.type" class="field-select xs">
                      <option v-for="type in OP_PARAM_TYPES" :key="type" :value="type">
                        {{ OP_PARAM_TYPE_LABELS[type] ?? type }}
                      </option>
                    </select>
                  </label>
                  <label class="mini-field">
                    <span>默认值</span>
                    <input v-model="param.defaultText" class="field-input xs" placeholder="默认值" />
                  </label>
                  <label class="mini-field">
                    <span>最小值 min</span>
                    <input v-model="param.minText" class="field-input xs" placeholder="如 0" />
                  </label>
                  <label class="mini-field">
                    <span>最大值 max</span>
                    <input v-model="param.maxText" class="field-input xs" placeholder="如 1" />
                  </label>
                  <label v-if="param.type === 'enum'" class="mini-field span-2">
                    <span>枚举值（逗号分隔）</span>
                    <input v-model="param.enumText" class="field-input xs" placeholder="如 low,medium,high" />
                  </label>
                  <label v-else class="mini-field span-2">
                    <span>单位 unit</span>
                    <input v-model="param.unit" class="field-input xs" placeholder="如 m、rad（可选）" />
                  </label>
                </div>
                <label class="mini-field">
                  <span>参数说明</span>
                  <input v-model="param.description" class="field-input xs" placeholder="参数含义、取值约束等" />
                </label>
              </div>
            </div>
          </div>

          <!-- command 模板 JSON：默认展开，带语法高亮与校验，可直接编辑 -->
          <details class="fold json-fold" open>
            <summary>查看 / 编辑 command 模板 JSON（编译时渲染为底层原子命令）</summary>
            <JsonEditor v-model="opForm.commandText" :height="300" />
          </details>
        </div>

        <div
          v-if="opRefInfo.stepCount > 0"
          class="backfill-bar"
          :class="{ active: opRefInfo.enabled }"
        >
          <label class="backfill-check">
            <input v-model="opRefInfo.enabled" type="checkbox" />
            <span>
              检测到 <strong>{{ opRefInfo.stepCount }}</strong> 个已保存指令步骤使用此业务原子命令。
              保存时把参数默认值回填到这些步骤缺失的参数
              <em v-if="addedOpParams().length">
                （本次新增参数：{{ addedOpParams().join('、') }}；未设置默认值的参数会跳过）
              </em>
            </span>
          </label>
        </div>

        <div class="modal-foot">
          <span class="foot-hint">
            {{ creatingOp
              ? '操作 id 与所属资源类型创建后不可修改；保存后自动写入资源类型配置并刷新列表。'
              : 'op id 与所属资源类型为稳定身份不可修改；保存后自动重写 configs 导出。' }}
          </span>
          <button type="button" class="btn" :disabled="opSaving" @click="closeOpEdit">取消</button>
          <button type="button" class="btn primary" :disabled="opSaving" @click="saveOp">
            {{ opSaving ? '保存中…' : creatingOp ? '创建业务原子命令' : '保存修改' }}
          </button>
        </div>
      </div>
    </div>

    <!-- 删除引用处理：展示引用明细，由用户选择级联删除策略 -->
    <div v-if="refDialog.open" class="modal-overlay" @click.self="closeRefDialog">
      <div class="modal-card ref-dialog" role="dialog" aria-modal="true" :aria-label="refDialog.title">
        <div class="modal-head">
          <div>
            <h3>{{ refDialog.title }}</h3>
            <div class="modal-sub">删除前引用检查：以下位置正在引用该定义，请选择处理方式</div>
          </div>
          <button type="button" class="modal-close" aria-label="关闭" @click="closeRefDialog">×</button>
        </div>

        <div class="modal-body ref-body">
          <!-- L2 专有：引用它的 L1 业务原子命令 -->
          <section v-if="refDialog.mode === 'L2' && (refDialog.commandRefs?.l1_op_count ?? 0) > 0" class="ref-section">
            <label class="ref-option" :class="{ checked: refDialog.cascadeOps }">
              <input v-model="refDialog.cascadeOps" type="checkbox" />
              <span class="ref-option-title">
                同步删除 <strong>{{ refDialog.commandRefs?.l1_op_count }}</strong> 个引用它的业务原子命令
                （删除后会自动从场景资源赋能列表摘除）
              </span>
            </label>
            <div class="ref-chip-list">
              <span
                v-for="op in refDialog.commandRefs?.l1_ops ?? []"
                :key="`${op.resource_type}.${op.op}`"
                class="ref-chip l1"
              >
                {{ op.label || op.op }}
                <code>{{ op.resource_type }}.{{ op.op }}</code>
              </span>
            </div>
          </section>

          <!-- 已保存指令步骤引用（L1/L2 共用） -->
          <section
            v-if="(stepRefRows(refDialog.commandRefs ?? refDialog.opRefs).length) > 0"
            class="ref-section"
          >
            <label class="ref-option" :class="{ checked: refDialog.cascadeSteps }">
              <input v-model="refDialog.cascadeSteps" type="checkbox" />
              <span class="ref-option-title">
                同步级联删除
                <strong>{{ stepRefRows(refDialog.commandRefs ?? refDialog.opRefs).length }}</strong>
                个引用该{{ refDialog.mode === 'L2' ? '命令 / 业务原子命令' : '业务原子命令' }}的已保存指令步骤
                （不可恢复；指令本身保留）
              </span>
            </label>
            <div class="ref-step-list">
              <div
                v-for="step in stepRefRows(refDialog.commandRefs ?? refDialog.opRefs)"
                :key="`${step.scene_id}:${step.instruction_id}:${step.step_id}`"
                class="ref-step-row"
              >
                <span class="ref-step-scene">{{ step.scene_name || step.scene_id }}</span>
                <span class="ref-step-ins">{{ step.instruction_name || step.instruction_id }}</span>
                <span class="ref-step-name">{{ step.step_name || step.step_id }}</span>
                <code class="ref-step-op">{{ step.op }}</code>
                <span v-if="step.via === 'direct'" class="ref-via direct">直选命令</span>
                <span v-else class="ref-via l1">经业务原子命令</span>
              </div>
            </div>
          </section>

          <div v-if="refDialogBlocked" class="ref-block-hint">
            存在未处理的引用：请勾选对应级联删除策略，或点击取消后先到「操作指令」页手动调整。
          </div>
        </div>

        <div class="modal-foot">
          <span class="foot-hint">取消不会做任何修改；级联删除步骤会立即写入场景数据库。</span>
          <button type="button" class="btn" :disabled="refDialog.submitting" @click="closeRefDialog">
            取消
          </button>
          <button
            type="button"
            class="btn danger"
            :disabled="refDialogBlocked"
            @click="confirmRefDialog"
          >
            {{ refDialog.submitting ? '删除中…' : '按所选策略删除' }}
          </button>
        </div>
      </div>
    </div>

    <ContextMenu
      :visible="menu.visible"
      :x="menu.x"
      :y="menu.y"
      :items="menuItems"
      @select="onMenuSelect"
      @close="closeMenu"
    />
    <ContextMenu
      :visible="createMenu.visible"
      :x="createMenu.x"
      :y="createMenu.y"
      :items="createMenuItems"
      @select="onCreateMenuSelect"
      @close="closeCreateMenu"
    />
  </div>
</template>

<style scoped>
.panel-hint {
  margin: 0 0 12px;
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  line-height: 1.7;
}

.flag-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.schema-block {
  display: grid;
  gap: 8px;
  margin-top: 10px;
}

.doc-table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--font-size-2xs);
}

.doc-table th,
.doc-table td {
  border: 1px solid var(--border-color, rgba(128, 128, 128, 0.25));
  padding: 6px 8px;
  vertical-align: top;
  text-align: left;
}

.doc-table .doc-desc {
  min-width: 220px;
  line-height: 1.6;
}

.req {
  color: var(--danger, #d33);
  margin-left: 2px;
}

/* ── 关键字搜索框（放大镜 + 清空） ── */
.search-box {
  position: relative;
  display: flex;
  flex: 1 1 220px;
  min-width: 200px;
  align-items: center;
}

.search-box .command-search-input {
  width: 100%;
  min-width: 0;
  padding-left: 32px;
  padding-right: 26px;
}

.search-box-icon {
  position: absolute;
  left: 10px;
  flex: none;
  color: var(--text-muted);
  pointer-events: none;
}

.search-box-clear {
  position: absolute;
  right: 6px;
  display: inline-flex;
  width: 18px;
  height: 18px;
  align-items: center;
  justify-content: center;
  padding: 0;
  border: 0;
  border-radius: 50%;
  background: var(--surface-active);
  color: var(--text-muted);
  font-size: 13px;
  line-height: 1;
  cursor: pointer;
}

.search-box-clear:hover {
  color: var(--text-strong);
}

/* ── 两层统一表格 ── */
.commands-table .col-layer {
  width: 84px;
  white-space: nowrap;
}

.context-row {
  cursor: context-menu;
}

.layer-tag {
  font-weight: 700;
}

.layer-tag.layer-l2 {
  background: var(--status-info-soft);
  color: var(--status-info-text);
}

.layer-tag.layer-l1 {
  background: var(--status-paused-soft);
  color: var(--status-paused-text);
}

.target-tag {
  font-family: var(--font-mono);
  font-weight: 600;
}

/* ── L1 只读详情 ── */
.op-detail-meta {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px 14px;
}

.op-detail-item {
  display: grid;
  gap: 4px;
  min-width: 0;
  font-size: var(--font-size-xs);
  color: var(--text-default);
}

.op-detail-desc {
  grid-column: 1 / -1;
}

.fold summary {
  cursor: pointer;
  font-size: var(--font-size-xs);
  font-weight: 600;
  color: var(--text-muted);
}

.json-block {
  margin: 8px 0 0;
  padding: 10px 12px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
  background: var(--surface-subtle);
  color: var(--text-default);
  font-family: var(--font-mono);
  font-size: var(--font-size-2xs);
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  max-height: 260px;
  overflow: auto;
}

/* ── 字段 / 参数可编辑表格 ── */
.fields-editor-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.fields-editor-head .field-label {
  flex: 1 1 260px;
  margin: 0;
}

/* 标题 + 配置说明 i 图标同行 */
.fields-editor-title {
  flex: 1 1 260px;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 6px;
}

.fields-editor-title .field-label {
  flex: 0 1 auto;
  min-width: 0;
}

/* 分类下拉下方的目录说明 */
.field-hint-line {
  margin-top: 2px;
  color: var(--text-muted);
  font-size: var(--font-size-2xs, 11.5px);
  line-height: 1.5;
}

/* ── 面板布局：工具栏固定在表格滚动区之外，表头吸顶 ── */
.commands-panel {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.commands-toolbar {
  flex: none;
  padding-bottom: 10px;
  background: var(--surface-panel);
}

.commands-panel > .table-wrap {
  flex: 1 1 auto;
  min-height: 220px;
}

.commands-panel > .empty-state {
  flex: 1 1 auto;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  min-height: 220px;
}

.result-count {
  flex: none;
  font-size: 12px;
  color: var(--text-muted);
  white-space: nowrap;
}

.result-count strong {
  color: var(--accent-action);
  font-size: 13px;
}

.commands-table thead th {
  position: sticky;
  top: 0;
  z-index: 2;
  box-shadow: inset 0 -1px 0 var(--border-default);
}

.panel-hint {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin: 2px 0 0;
  padding: 8px 12px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  background: var(--surface-subtle);
}

.panel-hint-text {
  flex: 1;
  min-width: 0;
}

.hint-close {
  flex: none;
  width: 20px;
  height: 20px;
  padding: 0;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-muted);
  font-size: 15px;
  line-height: 1;
  cursor: pointer;
}

.hint-close:hover {
  background: var(--surface-panel-2, rgba(128, 128, 128, 0.15));
  color: var(--text-strong);
}

/* ── 表格名称列：名称与标识同一行，字号加大 ── */
.commands-table .col-name {
  min-width: 240px;
}

.name-line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 10px;
  min-width: 0;
}

.row-name {
  font-size: 14px;
  font-weight: 700;
  letter-spacing: 0.01em;
  color: var(--text-strong);
  white-space: nowrap;
}

.row-id {
  flex: none;
  max-width: 300px;
  padding: 1px 8px;
  border: 1px solid color-mix(in srgb, var(--accent-action) 26%, transparent);
  border-radius: 6px;
  background: color-mix(in srgb, var(--accent-action) 8%, var(--surface-panel));
  color: var(--accent-action);
  font-family: var(--font-mono);
  font-size: 11.5px;
  font-weight: 600;
  line-height: 1.6;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.row-id-l1 {
  border-color: color-mix(in srgb, #7c3aed 28%, transparent);
  background: color-mix(in srgb, #7c3aed 8%, var(--surface-panel));
  color: #7c3aed;
}

.row-desc {
  max-width: 560px;
  margin-top: 5px;
}

/* ── 编辑对话框加宽，避免列挤压 ── */
.modal-card.commands-modal {
  width: min(940px, calc(100vw - 48px));
}

.modal-card.op-modal {
  width: min(960px, calc(100vw - 48px));
}

/* ── 字段 / 参数卡片编辑器（替代被压乱的多列表格） ── */
.edit-cards {
  display: grid;
  gap: 10px;
}

.edit-card {
  display: grid;
  gap: 10px;
  padding: 12px 14px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  background: var(--surface-subtle);
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.edit-card:hover {
  border-color: color-mix(in srgb, var(--accent-action) 42%, var(--border-default));
  box-shadow: 0 2px 12px rgba(15, 23, 42, 0.07);
}

.edit-card-head {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.card-index {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  border: 1px solid var(--border-default);
  border-radius: 6px;
  background: var(--surface-panel);
  color: var(--text-muted);
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 700;
}

.card-id-preview {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: var(--font-mono);
  font-size: 12px;
  font-weight: 700;
  color: var(--text-strong);
}

.card-required-check {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 5px;
  font-size: 11px;
  font-weight: 600;
  color: var(--text-muted);
  cursor: pointer;
}

.card-required-check input {
  width: 14px;
  height: 14px;
  accent-color: var(--accent-action);
}

.card-scope-note {
  flex: none;
  font-size: 11px;
  color: var(--text-muted);
}

.card-spacer {
  flex: 1;
}

.edit-card-grid {
  display: grid;
  gap: 10px 12px;
}

.field-grid {
  grid-template-columns: repeat(3, minmax(0, 1fr));
}

.param-grid {
  grid-template-columns: repeat(4, minmax(0, 1fr));
}

.mini-field {
  display: grid;
  gap: 4px;
  min-width: 0;
}

.mini-field > span {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  font-size: 11px;
  font-weight: 600;
  color: var(--text-muted);
}

.mini-field .field-input,
.mini-field .field-select {
  width: 100%;
  min-width: 0;
  padding: 5px 9px;
  font-size: 12px;
}

.mini-field.span-2 {
  grid-column: span 2;
}

.json-fold > summary {
  cursor: pointer;
  font-weight: 600;
}

.json-fold .json-editor {
  margin-top: 10px;
}

.row-del-btn {
  display: inline-flex;
  flex: none;
  width: 24px;
  height: 24px;
  align-items: center;
  justify-content: center;
  padding: 0;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
  background: var(--surface-panel);
  color: var(--text-muted);
  font-size: 15px;
  line-height: 1;
  cursor: pointer;
  transition: border-color 0.15s ease, color 0.15s ease;
}

.row-del-btn:hover {
  border-color: var(--danger, #d33);
  color: var(--danger, #d33);
}

@media (max-width: 820px) {
  .field-grid,
  .param-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 560px) {
  .field-grid,
  .param-grid {
    grid-template-columns: 1fr;
  }

  .mini-field.span-2 {
    grid-column: span 1;
  }

  .row-id {
    max-width: 180px;
  }
}

/* ── 编辑弹窗：引用步骤默认值回填条 ── */
.backfill-bar {
  margin: 0 18px 12px;
  padding: 9px 12px;
  border: 1px solid var(--border-subtle);
  border-left: 3px solid var(--border-default);
  border-radius: 8px;
  background: var(--surface-subtle);
}

.backfill-bar.active {
  border-color: rgba(217, 160, 0, 0.55);
  border-left-color: #e0a800;
  background: rgba(245, 197, 66, 0.1);
}

.backfill-check {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  margin: 0;
  cursor: pointer;
  font-size: var(--font-size-2xs);
  line-height: 1.6;
  color: var(--text-default);
}

.backfill-check input {
  margin-top: 3px;
  flex: none;
}

.backfill-check em {
  font-style: normal;
  color: var(--text-muted);
}

/* ── 删除引用处理对话框 ── */
.ref-dialog {
  width: min(720px, calc(100vw - 32px));
}

.ref-body {
  display: grid;
  gap: 14px;
}

.ref-section {
  display: grid;
  gap: 8px;
  margin: 0;
}

.ref-option {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  padding: 10px 12px;
  border: 1px solid var(--border-default);
  border-radius: 8px;
  background: var(--surface-subtle);
  cursor: pointer;
  font-size: var(--font-size-xs);
  line-height: 1.6;
}

.ref-option.checked {
  border-color: rgba(192, 57, 43, 0.45);
  background: rgba(192, 57, 43, 0.06);
}

.ref-option input {
  margin-top: 3px;
  flex: none;
}

.ref-option-title strong {
  color: var(--status-error, #c0392b);
}

.ref-chip-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding-left: 26px;
}

.ref-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 10px;
  border-radius: 999px;
  border: 1px solid var(--border-default);
  background: var(--surface-panel);
  font-size: var(--font-size-2xs);
}

.ref-chip code {
  font-family: var(--font-mono);
  color: var(--text-muted);
  font-size: 10px;
}

.ref-step-list {
  display: grid;
  gap: 4px;
  max-height: 240px;
  overflow: auto;
  padding: 4px;
  border: 1px solid var(--border-subtle);
  border-radius: 8px;
}

.ref-step-row {
  display: grid;
  grid-template-columns: minmax(90px, 1.1fr) minmax(110px, 1.2fr) minmax(90px, 1fr) auto auto;
  align-items: center;
  gap: 8px;
  padding: 5px 8px;
  border-radius: 6px;
  font-size: var(--font-size-2xs);
}

.ref-step-row:nth-child(odd) {
  background: var(--surface-subtle);
}

.ref-step-scene {
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ref-step-ins {
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ref-step-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ref-step-op {
  font-family: var(--font-mono);
  font-size: 10px;
  color: var(--accent-action, #2563eb);
}

.ref-via {
  flex: none;
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 10px;
  border: 1px solid var(--border-default);
  color: var(--text-muted);
}

.ref-via.direct {
  border-color: rgba(37, 99, 235, 0.4);
  color: #2563eb;
}

.ref-via.l1 {
  border-color: rgba(124, 58, 237, 0.4);
  color: #7c3aed;
}

.ref-block-hint {
  padding: 8px 12px;
  border-radius: 8px;
  background: rgba(217, 160, 0, 0.12);
  border: 1px solid rgba(217, 160, 0, 0.5);
  color: #8a5f00;
  font-size: var(--font-size-2xs);
  line-height: 1.6;
}

/* ── 新增态：弹窗标题图标与身份输入行 ── */
.modal-title-icon {
  display: flex;
  align-items: center;
  gap: 8px;
}

.modal-title-icon svg {
  flex: none;
  color: var(--accent-action);
}

.kind-create-row {
  margin-top: 6px;
}

.kind-input {
  width: min(440px, 100%);
  font-size: var(--font-size-xs);
}

.op-create-row {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  margin-top: 8px;
}

.op-create-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
}

.op-create-field .field-select,
.op-create-field .field-input {
  min-width: 190px;
}

/* 工具栏合并后的「新增」下拉入口略加强调，便于发现 */
.create-add-btn {
  flex: none;
  white-space: nowrap;
  border-color: var(--accent-action-border);
  color: var(--accent-action);
  background: var(--accent-action-soft);
}

.create-add-btn .create-caret {
  margin-left: -2px;
  transition: transform 0.16s ease;
}

.create-add-btn[aria-expanded='true'] .create-caret {
  transform: rotate(180deg);
}

/* 新建业务原子命令：基础原子命令选择区块 */
.base-command-block {
  display: grid;
  gap: 7px;
  margin-bottom: 14px;
  padding: 10px 12px;
  border: 1px solid var(--accent-action-border, var(--border-default));
  border-radius: 10px;
  background: var(--accent-action-soft, var(--surface-subtle));
}

.base-command-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 10px;
}

.base-command-head .field-label {
  margin: 0;
}

.base-command-hint {
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  line-height: 1.55;
}

.base-command-hint code {
  font-family: var(--font-mono, ui-monospace, Menlo, Consolas, monospace);
  font-size: 0.92em;
}

/* 下拉面板在弹窗滚动容器内需要足够层级，避免被 JSON 编辑器等后续块遮挡 */
.base-command-block :deep(.search-select-dropdown) {
  z-index: 40;
}

.resource-type-tag {
  max-width: 100%;
}

.resource-type-tag svg {
  flex: none;
}
</style>
