<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import {
  checkRuntimePath,
  getRuntimeSettings,
  resetRuntimeSettings,
  updateRuntimeSettings,
} from '@/api/runtimeSettings'
import type { PathCheckResult, RuntimeSetting, RuntimeSettingsResponse } from '@/api/runtimeSettings'
import { confirmAction } from '@/composables/useConfirm'
import { useToastStore } from '@/stores/toast'
import { errorMessage } from '@/utils/errors'

const toast = useToastStore()

type FormValue = string | boolean | string[]

const loading = ref(false)
const saving = ref(false)
const errorText = ref('')
const data = ref<RuntimeSettingsResponse | null>(null)
const form = reactive<Record<string, FormValue>>({})
const dirtyMap = reactive<Record<string, boolean>>({})
const checks = reactive<Record<string, PathCheckResult | null>>({})
const checkingKey = ref<string | null>(null)

// ---- 绝对路径脱敏 --------------------------------------------------------
// 默认把项目根前缀替换为「项目目录」令牌、把项目外的本机路径折叠为盘符+末段，
// 避免界面与截图裸露完整本机路径；用户可全局关闭或逐字段临时显示编辑。
const MASK_STORAGE_KEY = 'isaacsim-settings-mask-paths'
const maskPaths = ref(true)
try {
  maskPaths.value = window.localStorage.getItem(MASK_STORAGE_KEY) !== '0'
} catch {
  maskPaths.value = true
}
const revealedPaths = reactive<Record<string, boolean>>({})

function toggleMask(event: Event): void {
  maskPaths.value = (event.target as HTMLInputElement).checked
  try {
    window.localStorage.setItem(MASK_STORAGE_KEY, maskPaths.value ? '1' : '0')
  } catch {
    /* 隐私偏好仅存 localStorage，失败时本次会话仍生效 */
  }
}

function revealPath(key: string): void {
  revealedPaths[key] = true
}

function concealPath(key: string): void {
  revealedPaths[key] = false
}

interface MaskedPath {
  token: string
  text: string
  underRoot: boolean
  isAbsolute: boolean
}

function normalizeForCompare(value: string): string {
  return data.value?.platform.is_windows ? value.replace(/\//g, '\\').toLowerCase() : value
}

function maskPath(rawValue: unknown): MaskedPath {
  const raw = typeof rawValue === 'string' ? rawValue : ''
  if (!raw) return { token: '', text: '（空，将使用默认值）', underRoot: false, isAbsolute: false }
  const root = data.value?.project_root ?? ''
  if (root) {
    const normalizedRaw = normalizeForCompare(raw)
    const normalizedRoot = normalizeForCompare(root)
    if (normalizedRaw === normalizedRoot) {
      return { token: '项目目录', text: '', underRoot: true, isAbsolute: true }
    }
    const prefix = normalizedRoot.endsWith('\\') || normalizedRoot.endsWith('/')
      ? normalizedRoot
      : `${normalizedRoot}${data.value?.platform.path_sep === ';' ? '\\' : '/'}`
    if (normalizedRaw.startsWith(prefix)) {
      return {
        token: '项目目录',
        text: raw.slice(root.length).replace(/^[\\/]+/, ''),
        underRoot: true,
        isAbsolute: true,
      }
    }
  }
  const winMatch = raw.match(/^([A-Za-z]:)[\\/](.*)$/)
  if (winMatch) {
    const drive = winMatch[1] ?? ''
    const rest = winMatch[2] ?? ''
    const parts = rest.split(/[\\/]+/).filter(Boolean)
    const leaf = parts[parts.length - 1] ?? ''
    return {
      token: '本机路径',
      text: parts.length > 1 ? `${drive}\\…\\${leaf}` : raw,
      underRoot: false,
      isAbsolute: true,
    }
  }
  if (raw.startsWith('/')) {
    const parts = raw.split('/').filter(Boolean)
    const leaf = parts[parts.length - 1] ?? ''
    return {
      token: '本机路径',
      text: parts.length > 1 ? `/…/${leaf}` : raw,
      underRoot: false,
      isAbsolute: true,
    }
  }
  return { token: '', text: raw, underRoot: false, isAbsolute: false }
}

const maskedSingleMap = computed<Record<string, MaskedPath>>(() => {
  const out: Record<string, MaskedPath> = {}
  for (const setting of data.value?.settings ?? []) {
    if (setting.type === 'path') out[setting.key] = maskPath(form[setting.key])
  }
  return out
})

const maskedListMap = computed<Record<string, MaskedPath[]>>(() => {
  const out: Record<string, MaskedPath[]> = {}
  for (const setting of data.value?.settings ?? []) {
    if (setting.type === 'path_list') {
      const value = form[setting.key]
      const list = Array.isArray(value) ? value : []
      out[setting.key] = list.map((item) => maskPath(item))
    }
  }
  return out
})

function isMasked(setting: RuntimeSetting): boolean {
  return (
    maskPaths.value &&
    !revealedPaths[setting.key] &&
    (setting.type === 'path' || setting.type === 'path_list')
  )
}

const settingsByKey = computed<Record<string, RuntimeSetting>>(() => {
  const map: Record<string, RuntimeSetting> = {}
  for (const item of data.value?.settings ?? []) map[item.key] = item
  return map
})

const dirtyKeys = computed<string[]>(() => Object.keys(dirtyMap).filter((key) => dirtyMap[key]))
const hasDirty = computed(() => dirtyKeys.value.length > 0)

const restartDirtyKeys = computed(() =>
  dirtyKeys.value.filter((key) => settingsByKey.value[key]?.restart_required),
)

function isWide(setting: RuntimeSetting): boolean {
  // 所有路径类控件都需要横向空间，统一占满整行，避免长路径在半栏中被截断。
  return setting.type === 'path_list' || setting.type === 'path'
}

function strValue(key: string): string {
  const value = form[key]
  return typeof value === 'string' ? value : ''
}

function boolValue(key: string): boolean {
  return form[key] === true
}

function listText(key: string): string {
  const value = form[key]
  return Array.isArray(value) ? value.join('\n') : ''
}

function markDirty(key: string): void {
  dirtyMap[key] = true
}

function onTextInput(key: string, event: Event): void {
  form[key] = (event.target as HTMLInputElement | HTMLTextAreaElement).value
  markDirty(key)
}

function onNumberInput(key: string, event: Event): void {
  form[key] = (event.target as HTMLInputElement).value
  markDirty(key)
}

function onBoolChange(key: string, event: Event): void {
  form[key] = (event.target as HTMLInputElement).checked
  markDirty(key)
}

function onListInput(key: string, event: Event): void {
  const text = (event.target as HTMLTextAreaElement).value
  form[key] = text
    .split(/[\n,，;；]+/)
    .map((item) => item.trim())
    .filter(Boolean)
  // textarea 需要原始换行文本，单独缓存展示值。
  listDrafts[key] = text
  markDirty(key)
}

const listDrafts = reactive<Record<string, string>>({})

function initForm(payload: RuntimeSettingsResponse): void {
  for (const key of Object.keys(form)) delete form[key]
  for (const key of Object.keys(dirtyMap)) delete dirtyMap[key]
  for (const key of Object.keys(listDrafts)) delete listDrafts[key]
  for (const setting of payload.settings) {
    if (setting.type === 'boolean') {
      form[setting.key] = setting.value === true
    } else if (setting.type === 'path_list') {
      const list = Array.isArray(setting.value) ? setting.value.map(String) : []
      form[setting.key] = list
      listDrafts[setting.key] = list.join('\n')
    } else {
      form[setting.key] = setting.value === null || setting.value === undefined
        ? ''
        : String(setting.value)
    }
  }
}

async function load(): Promise<void> {
  loading.value = true
  errorText.value = ''
  try {
    const payload = await getRuntimeSettings()
    data.value = payload
    initForm(payload)
    const isaac = payload.settings.find((item) => item.key === 'isaac_root')
    if (isaac && typeof isaac.value === 'string') void runCheck(isaac.key, isaac.value, 'isaac_root', true)
  } catch (error) {
    errorText.value = errorMessage(error)
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void load()
})

// ---- 路径检查 -------------------------------------------------------------

async function runCheck(
  key: string,
  value?: string,
  kind?: RuntimeSetting['check'],
  silent = false,
): Promise<void> {
  const setting = settingsByKey.value[key]
  const checkKind = kind ?? setting?.check ?? 'path'
  const pathValue = value ?? strValue(key)
  if (!checkKind) return
  checkingKey.value = key
  try {
    const result = await checkRuntimePath(pathValue, checkKind)
    checks[key] = result
    if (!silent) {
      if (result.exists) toast.success(result.message)
      else toast.warn(result.message)
    }
  } catch (error) {
    if (!silent) toast.error(errorMessage(error))
  } finally {
    checkingKey.value = null
  }
}

// ---- 保存 / 重置 ----------------------------------------------------------

function buildValues(): Record<string, unknown> | null {
  const values: Record<string, unknown> = {}
  for (const key of dirtyKeys.value) {
    const setting = settingsByKey.value[key]
    if (!setting) continue
    const raw = form[key]
    if (setting.type === 'number') {
      const text = typeof raw === 'string' ? raw.trim() : ''
      if (text === '' || !Number.isFinite(Number(text))) {
        toast.error(`「${setting.label}」必须是数字`)
        return null
      }
      const num = Number(text)
      if (setting.integer && !Number.isInteger(num)) {
        toast.error(`「${setting.label}」必须是整数`)
        return null
      }
      if (setting.min !== null && setting.min !== undefined && num < setting.min) {
        toast.error(`「${setting.label}」不能小于 ${setting.min}`)
        return null
      }
      if (setting.max !== null && setting.max !== undefined && num > setting.max) {
        toast.error(`「${setting.label}」不能大于 ${setting.max}`)
        return null
      }
      values[key] = num
    } else if (setting.type === 'boolean') {
      values[key] = raw === true
    } else if (setting.type === 'path_list') {
      values[key] = Array.isArray(raw) ? raw : []
    } else {
      values[key] = typeof raw === 'string' ? raw.trim() : ''
      if (setting.required && !values[key]) {
        toast.error(`「${setting.label}」不能为空`)
        return null
      }
    }
  }
  return values
}

async function save(): Promise<void> {
  const values = buildValues()
  if (values === null || Object.keys(values).length === 0) return
  saving.value = true
  try {
    const payload = await updateRuntimeSettings(values)
    data.value = payload
    initForm(payload)
    checks.isaac_root = null
    const isaac = payload.settings.find((item) => item.key === 'isaac_root')
    if (isaac && typeof isaac.value === 'string') {
      void runCheck('isaac_root', isaac.value, 'isaac_root', true)
    }
    if (restartDirtyKeys.value.length > 0) {
      toast.success(
        `已保存并对其他配置实时生效；「${restartDirtyKeys.value
          .map((key) => settingsByKey.value[key]?.label ?? key)
          .join('、')}」需重启服务后生效`,
      )
    } else {
      toast.success('配置已保存并实时生效')
    }
  } catch (error) {
    toast.error(errorMessage(error))
  } finally {
    saving.value = false
  }
}

async function resetAll(): Promise<void> {
  const ok = await confirmAction({
    title: '恢复全部运行参数默认值',
    message: '将清除网页保存的全部覆盖（含持久化文件中的记录）；启动脚本注入的环境变量不受影响。确定继续？',
    confirmText: '恢复默认',
  })
  if (!ok) return
  saving.value = true
  try {
    const payload = await resetRuntimeSettings()
    data.value = payload
    initForm(payload)
    toast.success('已恢复默认值')
  } catch (error) {
    toast.error(errorMessage(error))
  } finally {
    saving.value = false
  }
}

async function resetOne(setting: RuntimeSetting): Promise<void> {
  const ok = await confirmAction({
    title: `恢复「${setting.label}」`,
    message: '清除该配置的网页覆盖，恢复为默认值或启动环境变量。',
    confirmText: '恢复',
  })
  if (!ok) return
  try {
    const payload = await resetRuntimeSettings([setting.key])
    data.value = payload
    initForm(payload)
    toast.success(`已恢复：${setting.label}`)
  } catch (error) {
    toast.error(errorMessage(error))
  }
}

function sourceTagClass(source: RuntimeSetting['source']): string {
  if (source === 'runtime') return 'ok'
  if (source === 'saved') return 'info'
  if (source === 'env') return 'warn'
  return ''
}

function sourceLabel(source: RuntimeSetting['source']): string {
  switch (source) {
    case 'runtime':
      return '本次已改'
    case 'saved':
      return '网页保存'
    case 'env':
      return '启动环境'
    default:
      return '默认值'
  }
}
</script>

<template>
  <article class="panel runtime-panel">
    <div class="panel-head runtime-head">
      <div class="runtime-title-group">
        <h2>运行参数配置</h2>
        <div v-if="data" class="platform-badges">
          <span class="tag ok">平台自动判断：{{ data.platform.label }}</span>
          <span class="tag">路径分隔符 {{ data.platform.path_sep === ';' ? 'Windows (;)' : 'Linux (:)' }}</span>
        </div>
      </div>
      <div class="toolbar runtime-toolbar">
        <label class="mask-switch" title="把项目根目录前缀与本机路径折叠显示；关闭后显示完整路径，偏好保存在本浏览器">
          <input type="checkbox" :checked="maskPaths" @change="toggleMask" />
          <span>隐藏绝对路径</span>
        </label>
        <span class="toolbar-divider" aria-hidden="true" />
        <button type="button" class="btn sm" :disabled="loading || saving" @click="load">刷新</button>
        <button type="button" class="btn sm" :disabled="saving" @click="resetAll">全部恢复默认</button>
        <button
          type="button"
          class="btn sm primary"
          :disabled="saving || !hasDirty"
          @click="save"
        >
          {{ saving ? '保存中…' : hasDirty ? `保存修改（${dirtyKeys.length}）` : '保存修改' }}
        </button>
      </div>
    </div>

    <div class="panel-pad">
      <div v-if="loading" class="empty-state">运行参数加载中…</div>
      <div v-else-if="errorText" class="empty-state">
        <span class="field-error">加载失败：{{ errorText }}</span>
        <button type="button" class="btn sm" @click="load">重试</button>
      </div>

      <template v-else-if="data">
        <p class="runtime-intro">
          保存后即时写入当前服务进程并持久化到
          <code class="inline-code">data/runtime-settings.json</code>；标注「重启生效」的监听地址、端口与数据库连接需重启服务。
          启动脚本显式注入的环境变量优先级最高。
        </p>

        <section v-for="group in data.groups" :key="group.key" class="setting-group">
          <header class="group-head">
            <h3>{{ group.title }}</h3>
            <p>{{ group.description }}</p>
          </header>

          <div class="form-grid">
            <div
              v-for="setting in data.settings.filter((item) => item.group === group.key)"
              :key="setting.key"
              class="setting-item"
              :class="{ 'span-2': isWide(setting) }"
            >
              <div class="setting-label-row">
                <label class="field-label" :for="`rs-${setting.key}`">
                  {{ setting.label }}<span v-if="setting.required" class="req">*</span>
                </label>
                <div class="setting-tags">
                  <span class="tag" :class="sourceTagClass(setting.source)">
                    {{ sourceLabel(setting.source) }}
                  </span>
                  <span class="tag" :class="setting.restart_required ? 'warn' : 'ok'">
                    {{ setting.restart_required ? '重启生效' : '实时生效' }}
                  </span>
                  <button
                    v-if="setting.saved || setting.source === 'runtime'"
                    type="button"
                    class="link-btn"
                    :disabled="saving"
                    @click="resetOne(setting)"
                  >
                    恢复
                  </button>
                </div>
              </div>

              <!-- 布尔 -->
              <label v-if="setting.type === 'boolean'" class="check-row">
                <input
                  :id="`rs-${setting.key}`"
                  type="checkbox"
                  :checked="boolValue(setting.key)"
                  @change="onBoolChange(setting.key, $event)"
                />
                <span>{{ boolValue(setting.key) ? '已启用' : '已关闭' }}</span>
              </label>

              <!-- 路径列表：脱敏态 -->
              <div v-else-if="setting.type === 'path_list' && isMasked(setting)" class="masked-list">
                <div
                  v-for="(entry, index) in maskedListMap[setting.key] ?? []"
                  :key="`${setting.key}-mask-${index}`"
                  class="masked-path-row"
                >
                  <span v-if="entry.token" class="masked-token" :class="{ outside: !entry.underRoot }">
                    {{ entry.token }}
                  </span>
                  <code class="masked-text" :title="entry.isAbsolute ? '已隐藏完整路径，点击下方“显示并编辑”查看' : entry.text">
                    {{ entry.text || '（项目根目录）' }}
                  </code>
                </div>
                <button type="button" class="btn sm mask-reveal-btn" @click="revealPath(setting.key)">
                  显示并编辑
                </button>
              </div>

              <!-- 路径列表：编辑态 -->
              <template v-else-if="setting.type === 'path_list'">
                <textarea
                  :id="`rs-${setting.key}`"
                  class="field-textarea code"
                  rows="4"
                  :value="listDrafts[setting.key] ?? listText(setting.key)"
                  placeholder="每行一个目录"
                  @input="onListInput(setting.key, $event)"
                />
                <button
                  v-if="maskPaths"
                  type="button"
                  class="link-btn conceal-btn"
                  @click="concealPath(setting.key)"
                >
                  重新隐藏路径
                </button>
              </template>

              <!-- 数字 -->
              <input
                v-else-if="setting.type === 'number'"
                :id="`rs-${setting.key}`"
                class="field-input code"
                type="number"
                :value="strValue(setting.key)"
                :min="setting.min ?? undefined"
                :max="setting.max ?? undefined"
                :step="setting.step ?? undefined"
                @input="onNumberInput(setting.key, $event)"
              />

              <!-- 单路径：脱敏态 -->
              <div v-else-if="setting.type === 'path' && isMasked(setting)" class="masked-field">
                <span
                  v-if="maskedSingleMap[setting.key]?.token"
                  class="masked-token"
                  :class="{ outside: !maskedSingleMap[setting.key]?.underRoot }"
                >
                  {{ maskedSingleMap[setting.key]?.token }}
                </span>
                <code class="masked-text" :title="maskedSingleMap[setting.key]?.isAbsolute ? '已隐藏完整路径，点击右侧“显示/编辑”查看' : maskedSingleMap[setting.key]?.text">
                  {{ maskedSingleMap[setting.key]?.text || '（项目根目录）' }}
                </code>
                <div class="masked-actions">
                  <button
                    v-if="setting.check"
                    type="button"
                    class="btn"
                    :disabled="checkingKey === setting.key"
                    @click="runCheck(setting.key)"
                  >
                    {{ checkingKey === setting.key ? '检查中…' : '检查' }}
                  </button>
                  <button type="button" class="btn" @click="revealPath(setting.key)">显示/编辑</button>
                </div>
              </div>

              <!-- 文本 / 路径编辑态 -->
              <div v-else class="input-with-action">
                <input
                  :id="`rs-${setting.key}`"
                  class="field-input code"
                  type="text"
                  :value="strValue(setting.key)"
                  :placeholder="String(setting.default ?? '')"
                  @input="onTextInput(setting.key, $event)"
                />
                <button
                  v-if="setting.type === 'path' && maskPaths && revealedPaths[setting.key]"
                  type="button"
                  class="btn"
                  title="重新以脱敏形式显示"
                  @click="concealPath(setting.key)"
                >
                  脱敏
                </button>
                <button
                  v-if="setting.check"
                  type="button"
                  class="btn"
                  :disabled="checkingKey === setting.key"
                  @click="runCheck(setting.key)"
                >
                  {{ checkingKey === setting.key ? '检查中…' : '检查' }}
                </button>
              </div>

              <div class="setting-meta">
                <code class="inline-code env-name">{{ setting.env }}</code>
                <span v-if="setting.help" class="field-hint">{{ setting.help }}</span>
              </div>

              <div v-if="checks[setting.key]" class="path-check" :class="checks[setting.key]?.exists ? 'ok' : 'bad'">
                <span>{{ checks[setting.key]?.message }}</span>
                <div v-if="checks[setting.key]?.markers.length" class="marker-list">
                  <span
                    v-for="marker in checks[setting.key]?.markers"
                    :key="marker.name"
                    class="tag"
                    :class="marker.exists ? 'ok' : 'bad'"
                  >
                    {{ marker.exists ? '✓' : '✗' }} {{ marker.name }}
                  </span>
                </div>
              </div>
            </div>
          </div>
        </section>
      </template>
    </div>
  </article>
</template>

<style scoped>
.runtime-panel {
  overflow: visible;
}

.runtime-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.runtime-toolbar {
  align-items: center;
}

.toolbar-divider {
  width: 1px;
  align-self: stretch;
  margin: 2px 2px;
  background: var(--border-default);
}

.mask-switch {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: var(--font-size-2xs);
  font-weight: 600;
  color: var(--text-muted);
  cursor: pointer;
  user-select: none;
  white-space: nowrap;
}

.mask-switch input {
  width: 14px;
  height: 14px;
  margin: 0;
  accent-color: var(--accent-action);
  cursor: pointer;
}

.mask-switch:hover {
  color: var(--text-strong);
}

.runtime-title-group {
  display: grid;
  gap: 8px;
  min-width: 0;
}

.platform-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.runtime-intro {
  margin: 0 0 16px;
  padding: 10px 14px;
  border: 1px solid var(--border-default);
  border-left: 3px solid var(--accent-action);
  border-radius: var(--radius-sm);
  background: var(--surface-subtle);
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  line-height: 1.8;
}

.setting-group {
  padding: 14px 0;
  border-top: 1px solid var(--border-default);
}

.setting-group:first-of-type {
  border-top: 0;
  padding-top: 4px;
}

.group-head {
  margin-bottom: 12px;
}

.group-head {
  position: relative;
  padding-left: 11px;
}

.group-head::before {
  content: '';
  position: absolute;
  left: 0;
  top: 3px;
  bottom: 3px;
  width: 3px;
  border-radius: 2px;
  background: var(--accent-action);
  opacity: 0.75;
}

.group-head h3 {
  margin: 0 0 4px;
  font-size: var(--font-size-sm);
  color: var(--text-strong);
}

.group-head p {
  margin: 0;
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  line-height: 1.6;
}

.form-grid {
  gap: 16px 20px;
}

.setting-item {
  display: grid;
  gap: 7px;
  align-content: start;
  min-width: 0;
}

.setting-label-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.setting-tags {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
}

.link-btn {
  border: 0;
  background: transparent;
  padding: 2px 6px;
  color: var(--accent-action);
  font-size: var(--font-size-2xs);
  font-weight: 600;
  cursor: pointer;
  border-radius: 4px;
}

.link-btn:hover {
  background: color-mix(in srgb, var(--accent-action) 10%, transparent);
}

.input-with-action {
  display: flex;
  gap: 8px;
}

.input-with-action .field-input {
  flex: 1;
  min-width: 0;
}

/* ---- 脱敏路径展示 ---- */
.masked-field {
  display: flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
  padding: 7px 11px;
  border: 1px dashed var(--border-control, var(--border-default));
  border-radius: var(--radius-sm);
  background: var(--surface-input, var(--surface-panel-2));
}

.masked-text {
  flex: 1;
  min-width: 0;
  font-family: var(--font-mono);
  font-size: var(--font-size-2xs);
  color: var(--text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.masked-token {
  flex: none;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.03em;
  color: var(--accent-action);
  background: color-mix(in srgb, var(--accent-action) 12%, transparent);
  border: 1px solid color-mix(in srgb, var(--accent-action) 28%, transparent);
}

.masked-token.outside {
  color: var(--text-muted);
  background: var(--surface-panel-2);
  border-color: var(--border-default);
}

.masked-actions {
  flex: none;
  display: inline-flex;
  gap: 6px;
}

.masked-list {
  display: grid;
  gap: 7px;
  padding: 10px 11px;
  border: 1px dashed var(--border-control, var(--border-default));
  border-radius: var(--radius-sm);
  background: var(--surface-input, var(--surface-panel-2));
}

.masked-path-row {
  display: flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
}

.mask-reveal-btn {
  justify-self: start;
}

.conceal-btn {
  justify-self: start;
  padding-left: 0;
}

.setting-meta {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.env-name {
  align-self: flex-start;
  font-size: 10px;
}

.path-check {
  display: grid;
  gap: 6px;
  padding: 7px 10px;
  border-radius: var(--radius-sm);
  font-size: var(--font-size-2xs);
  line-height: 1.5;
}

.path-check.ok {
  background: color-mix(in srgb, var(--status-ok, #1a7f37) 10%, transparent);
  color: var(--status-ok, #1a7f37);
}

.path-check.bad {
  background: color-mix(in srgb, var(--status-danger, #cf222e) 10%, transparent);
  color: var(--status-danger, #cf222e);
}

.marker-list {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

@media (max-width: 720px) {
  .runtime-head .toolbar {
    width: 100%;
    flex-wrap: wrap;
  }

  .toolbar-divider {
    display: none;
  }

  .masked-field {
    flex-wrap: wrap;
  }

  .masked-text {
    flex-basis: calc(100% - 80px);
  }

  .masked-actions {
    width: 100%;
  }
}
</style>
