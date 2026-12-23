import type { InputSpec } from '@/api/types'

export type InputDraftKind = 'enum' | 'bool' | 'number' | 'json' | 'string'

export interface InputDraft {
  kind: InputDraftKind
  raw: string
  bool: boolean
  enumIndex: number
}

export type InputDrafts = Record<string, InputDraft>

function detectKind(spec: InputSpec): InputDraftKind {
  if (Array.isArray(spec.enum) && spec.enum.length > 0) return 'enum'
  if (spec.type === 'bool') return 'bool'
  if (spec.type === 'number') return 'number'
  if (spec.type === 'list' || spec.type === 'object') return 'json'
  return 'string'
}

export function createInputDrafts(inputs: Record<string, InputSpec>): InputDrafts {
  const drafts: InputDrafts = {}
  for (const [name, spec] of Object.entries(inputs || {})) {
    const kind = detectKind(spec)
    const draft: InputDraft = { kind, raw: '', bool: false, enumIndex: 0 }
    if (kind === 'bool') {
      draft.bool = spec.default === true
    } else if (kind === 'enum') {
      const options = (spec.enum || []) as unknown[]
      const index = options.findIndex((option) => String(option) === String(spec.default))
      draft.enumIndex = index >= 0 ? index : 0
    } else if (kind === 'json') {
      draft.raw =
        spec.default === undefined || spec.default === null ? '' : JSON.stringify(spec.default)
    } else if (spec.default !== undefined && spec.default !== null) {
      draft.raw = String(spec.default)
    }
    drafts[name] = draft
  }
  return drafts
}

export interface CollectInputsResult {
  values: Record<string, unknown>
  errors: string[]
}

export function collectTaskInputs(
  inputs: Record<string, InputSpec>,
  drafts: InputDrafts,
): CollectInputsResult {
  const values: Record<string, unknown> = {}
  const errors: string[] = []
  for (const [name, spec] of Object.entries(inputs || {})) {
    const draft = drafts[name] ?? createInputDrafts({ [name]: spec })[name]
    if (!draft) continue
    const required = Boolean(spec.required)
    if (draft.kind === 'bool') {
      values[name] = draft.bool
      continue
    }
    if (draft.kind === 'enum') {
      const options = (spec.enum || []) as unknown[]
      const option = options[draft.enumIndex]
      if (option === undefined) {
        if (required) errors.push(`输入 ${name} 为必填项`)
        continue
      }
      values[name] = option
      continue
    }
    const raw = draft.raw.trim()
    if (raw === '') {
      if (required) errors.push(`输入 ${name} 为必填项`)
      continue
    }
    if (draft.kind === 'number') {
      const value = Number(raw)
      if (!Number.isFinite(value)) {
        errors.push(`输入 ${name} 需要数字`)
        continue
      }
      if (spec.min !== undefined && spec.min !== null && value < spec.min) {
        errors.push(`输入 ${name} 不能小于 ${spec.min}`)
        continue
      }
      if (spec.max !== undefined && spec.max !== null && value > spec.max) {
        errors.push(`输入 ${name} 不能大于 ${spec.max}`)
        continue
      }
      values[name] = value
      continue
    }
    if (draft.kind === 'json') {
      try {
        const parsed: unknown = JSON.parse(raw)
        if (spec.type === 'list' && !Array.isArray(parsed)) {
          errors.push(`输入 ${name} 需要 JSON 数组`)
          continue
        }
        if (
          spec.type === 'object' &&
          (!parsed || typeof parsed !== 'object' || Array.isArray(parsed))
        ) {
          errors.push(`输入 ${name} 需要 JSON 对象`)
          continue
        }
        values[name] = parsed
      } catch {
        errors.push(`输入 ${name} 需要合法 JSON`)
      }
      continue
    }
    values[name] = draft.raw
  }
  return { values, errors }
}
