import type { CommandCatalogItem, CommandFieldDef } from '@/api/types'

export interface FieldDescriptor {
  name: string
  scope: 'top' | 'params'
  def: CommandFieldDef
  required: boolean
}

export type FormValue = string | boolean
export type FormValues = Record<string, FormValue>

export function fieldKey(scope: 'top' | 'params', name: string): string {
  return `${scope}:${name}`
}

/**
 * 字段展示名：优先使用 YAML 目录下发的中文 label，并在括号内保留稳定英文字段名，
 * 例如「夹爪开合度（value）」；缺少 label（如单测构造的 spec）时回退英文字段名。
 */
export function fieldLabel(field: FieldDescriptor): string {
  const label = field.def.label?.trim()
  return label ? `${label}（${field.name}）` : field.name
}

/** 字段输入提示：中文说明 + 单位 + 取值范围/枚举/默认值。 */
export function fieldHint(field: FieldDescriptor): string {
  const def = field.def
  const parts: string[] = []
  if (def.description?.trim()) parts.push(def.description.trim())
  const constraints: string[] = []
  if (def.unit) constraints.push(`单位：${def.unit}`)
  if (def.minimum !== undefined || def.maximum !== undefined) {
    constraints.push(`范围：${def.minimum ?? '−∞'} ~ ${def.maximum ?? '+∞'}`)
  }
  if (Array.isArray(def.enum) && def.enum.length > 0) {
    constraints.push(`可选：${def.enum.join(' / ')}`)
  }
  if (def.default !== undefined && def.default !== null && def.default !== '') {
    constraints.push(`默认：${String(def.default)}`)
  }
  if (constraints.length) parts.push(constraints.join('；'))
  return parts.join(' ')
}

/** 将目录条目展开为表单字段（顶层字段 + params 专用字段）。 */
export function describeCommandFields(spec: CommandCatalogItem): FieldDescriptor[] {
  const fields: FieldDescriptor[] = []
  for (const [name, def] of Object.entries(spec.fields || {})) {
    fields.push({ name, scope: 'top', def, required: spec.required.includes(name) })
  }
  for (const [name, def] of Object.entries(spec.params || {})) {
    fields.push({ name, scope: 'params', def, required: spec.required.includes(name) })
  }
  const known = new Set(fields.map((item) => item.name))
  for (const name of spec.required) {
    if (!known.has(name)) {
      fields.push({
        name,
        scope: 'top',
        def: { type: 'string', description: '必填参数' },
        required: true,
      })
    }
  }
  return fields
}

function defaultValueFor(spec: CommandCatalogItem, field: FieldDescriptor): unknown {
  if (field.def.default !== undefined && field.def.default !== null) return field.def.default
  if (field.name === 'duration' && spec.animated) return 1
  if (field.name === 'pose' && field.scope === 'params') return 'home'
  if (field.name === 'frames' && field.scope === 'params') return 1
  if (field.def.type === 'bool') return false
  if (Array.isArray(field.def.enum) && field.def.enum.length > 0) return field.def.enum[0]
  return ''
}

export function initialFormValues(spec: CommandCatalogItem): FormValues {
  const values: FormValues = {}
  for (const field of describeCommandFields(spec)) {
    const key = fieldKey(field.scope, field.name)
    const value = defaultValueFor(spec, field)
    if (field.def.type === 'bool' || typeof value === 'boolean') {
      values[key] = Boolean(value)
    } else if (value !== null && value !== undefined && typeof value === 'object') {
      values[key] = JSON.stringify(value)
    } else {
      values[key] = value === null || value === undefined ? '' : String(value)
    }
  }
  return values
}

export function parseNumber(raw: string): number | null {
  const text = raw.trim()
  if (!text) return null
  const value = Number(text)
  return Number.isFinite(value) ? value : null
}

export function parseNumberList(raw: string): number[] | null {
  const text = raw.trim()
  if (!text) return null
  let parts: unknown[] | null = null
  if (text.startsWith('[')) {
    try {
      const parsed: unknown = JSON.parse(text)
      if (Array.isArray(parsed)) parts = parsed
    } catch {
      return null
    }
  } else {
    parts = text.split(/[,\s]+/).filter(Boolean)
  }
  if (!parts || parts.length === 0) return null
  const numbers: number[] = []
  for (const part of parts) {
    if (part === '' || part === null || part === undefined) return null
    const value = typeof part === 'number' ? part : Number(part)
    if (!Number.isFinite(value)) return null
    numbers.push(value)
  }
  return numbers
}

export function parseStringList(raw: string): string[] | null {
  const text = raw.trim()
  if (!text) return null
  if (text.startsWith('[')) {
    try {
      const parsed: unknown = JSON.parse(text)
      if (Array.isArray(parsed) && parsed.every((item) => typeof item === 'string')) {
        return parsed as string[]
      }
      return null
    } catch {
      return null
    }
  }
  const parts = text
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean)
  return parts.length > 0 ? parts : null
}

function resolveEnumValue(raw: string, options: unknown[]): unknown {
  const text = raw.trim()
  for (const option of options) {
    if (String(option) === text) return option
  }
  return text
}

function parseFieldValue(
  field: FieldDescriptor,
  raw: FormValue,
): { value: unknown; error?: string } {
  const type = field.def.type || 'string'
  if (type === 'bool') {
    if (typeof raw === 'boolean') return { value: raw }
    const text = String(raw).trim().toLowerCase()
    if (['true', '1', 'yes', 'on'].includes(text)) return { value: true }
    if (['false', '0', 'no', 'off'].includes(text)) return { value: false }
    return { value: false, error: `${fieldLabel(field)} 需要布尔值` }
  }
  const text = typeof raw === 'string' ? raw.trim() : String(raw)
  if (text === '') return { value: undefined }
  if (Array.isArray(field.def.enum) && field.def.enum.length > 0 && type !== 'string') {
    return { value: resolveEnumValue(text, field.def.enum) }
  }
  if (Array.isArray(field.def.enum) && field.def.enum.length > 0 && type === 'string') {
    return { value: resolveEnumValue(text, field.def.enum) }
  }
  switch (type) {
    case 'number':
    case 'integer': {
      const number = parseNumber(text)
      if (number === null) return { value: undefined, error: `${fieldLabel(field)} 需要数字` }
      if (type === 'integer' && !Number.isInteger(number)) {
        return { value: undefined, error: `${fieldLabel(field)} 需要整数` }
      }
      if (field.def.minimum !== undefined && number < field.def.minimum) {
        return { value: undefined, error: `${fieldLabel(field)} 不能小于 ${field.def.minimum}` }
      }
      if (field.def.maximum !== undefined && number > field.def.maximum) {
        return { value: undefined, error: `${fieldLabel(field)} 不能大于 ${field.def.maximum}` }
      }
      return { value: number }
    }
    case 'vector2':
    case 'vector3':
    case 'quaternion':
    case 'number[]': {
      const list = parseNumberList(text)
      const expected =
        type === 'vector2' ? 2 : type === 'vector3' ? 3 : type === 'quaternion' ? 4 : null
      if (!list) return { value: undefined, error: `${fieldLabel(field)} 需要数字数组` }
      if (expected !== null && list.length !== expected) {
        return { value: undefined, error: `${fieldLabel(field)} 需要 ${expected} 元数字数组` }
      }
      if (type === 'quaternion') {
        const norm = Math.sqrt(list.reduce((acc, item) => acc + item * item, 0))
        if (Math.abs(norm - 1) > 1e-3) {
          return { value: undefined, error: `${fieldLabel(field)} 必须是单位四元数 wxyz` }
        }
      }
      return { value: list }
    }
    case 'string[]': {
      const list = parseStringList(text)
      if (!list) return { value: undefined, error: `${fieldLabel(field)} 需要字符串数组` }
      return { value: list }
    }
    case 'object': {
      try {
        const parsed: unknown = JSON.parse(text)
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          return { value: undefined, error: `${fieldLabel(field)} 需要 JSON 对象` }
        }
        return { value: parsed }
      } catch {
        return { value: undefined, error: `${fieldLabel(field)} 需要合法 JSON 对象` }
      }
    }
    default:
      return { value: text }
  }
}

export interface BuildCommandOptions {
  timeoutS?: string
  extraParams?: string
}

export interface BuildCommandResult {
  command: Record<string, unknown> | null
  errors: string[]
}

/** 将目录表单解析为原子命令 JSON；任何字段非法时返回 errors 而不产生命令。 */
export function buildCommandFromForm(
  spec: CommandCatalogItem,
  values: FormValues,
  options: BuildCommandOptions = {},
): BuildCommandResult {
  const errors: string[] = []
  const command: Record<string, unknown> = { kind: spec.kind }
  const params: Record<string, unknown> = {}

  if (options.extraParams && options.extraParams.trim()) {
    try {
      const parsed: unknown = JSON.parse(options.extraParams)
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        errors.push('附加 params 必须是 JSON 对象')
      } else {
        Object.assign(params, parsed as Record<string, unknown>)
      }
    } catch {
      errors.push('附加 params 不是合法 JSON')
    }
  }

  for (const field of describeCommandFields(spec)) {
    const key = fieldKey(field.scope, field.name)
    const raw = values[key] ?? (field.def.type === 'bool' ? false : '')
    const parsed = parseFieldValue(field, raw)
    if (parsed.error) {
      errors.push(parsed.error)
      continue
    }
    if (parsed.value === undefined) {
      if (field.required) errors.push(`${fieldLabel(field)} 为必填项`)
      continue
    }
    if (field.scope === 'top') {
      command[field.name] = parsed.value
    } else {
      params[field.name] = parsed.value
    }
  }

  if (options.timeoutS && options.timeoutS.trim()) {
    const timeout = parseNumber(options.timeoutS)
    if (timeout === null || timeout <= 0) {
      errors.push('timeout_s 必须大于 0')
    } else {
      command.timeout_s = timeout
    }
  }

  if (Object.keys(params).length > 0) command.params = params
  return { command: errors.length > 0 ? null : command, errors }
}
