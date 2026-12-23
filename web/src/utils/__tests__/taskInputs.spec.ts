import { describe, expect, it } from 'vitest'

import type { InputSpec } from '@/api/types'
import { collectTaskInputs, createInputDrafts } from '@/utils/taskInputs'

describe('taskInputs', () => {
  const specs: Record<string, InputSpec> = {
    mode: { type: 'string', enum: ['fast', 'slow'], default: 'slow' },
    enabled: { type: 'bool', default: true },
    count: { type: 'number', default: 3, min: 1, max: 5 },
    label: { type: 'string', default: 'hello' },
    points: { type: 'list', default: [1, 2] },
    config: { type: 'object' },
  }

  it('creates drafts matching each input kind and default', () => {
    const drafts = createInputDrafts(specs)
    expect(drafts['mode']).toEqual({ kind: 'enum', raw: '', bool: false, enumIndex: 1 })
    expect(drafts['enabled']).toEqual({ kind: 'bool', raw: '', bool: true, enumIndex: 0 })
    expect(drafts['count']).toEqual({ kind: 'number', raw: '3', bool: false, enumIndex: 0 })
    expect(drafts['label']).toEqual({ kind: 'string', raw: 'hello', bool: false, enumIndex: 0 })
    expect(drafts['points']).toEqual({ kind: 'json', raw: '[1,2]', bool: false, enumIndex: 0 })
    expect(drafts['config']).toEqual({ kind: 'json', raw: '', bool: false, enumIndex: 0 })
  })

  it('collects typed input values', () => {
    const drafts = createInputDrafts(specs)
    const mode = drafts['mode']
    if (mode) mode.enumIndex = 0
    const count = drafts['count']
    if (count) count.raw = '4'
    const config = drafts['config']
    if (config) config.raw = '{"a":1}'
    const result = collectTaskInputs(specs, drafts)
    expect(result.errors).toEqual([])
    expect(result.values).toEqual({
      mode: 'fast',
      enabled: true,
      count: 4,
      label: 'hello',
      points: [1, 2],
      config: { a: 1 },
    })
  })

  it('enforces required, numeric bounds and json shape', () => {
    const strict: Record<string, InputSpec> = {
      name: { type: 'string', required: true },
      count: { type: 'number', min: 1, max: 5 },
      points: { type: 'list' },
      config: { type: 'object' },
    }
    const drafts = createInputDrafts(strict)
    const count = drafts['count']
    if (count) count.raw = '9'
    const points = drafts['points']
    if (points) points.raw = '{"not":"list"}'
    const config = drafts['config']
    if (config) config.raw = '{bad'
    const result = collectTaskInputs(strict, drafts)
    expect(result.values).toEqual({})
    expect(result.errors).toEqual(
      expect.arrayContaining([
        '输入 name 为必填项',
        '输入 count 不能大于 5',
        '输入 points 需要 JSON 数组',
        '输入 config 需要合法 JSON',
      ]),
    )
  })

  it('rejects non-numeric values and out-of-range minimums', () => {
    const specs2: Record<string, InputSpec> = {
      count: { type: 'number', min: 2 },
    }
    const drafts = createInputDrafts(specs2)
    const count = drafts['count']
    if (!count) throw new Error('missing draft')
    count.raw = 'abc'
    expect(collectTaskInputs(specs2, drafts).errors).toEqual(['输入 count 需要数字'])
    count.raw = '1'
    expect(collectTaskInputs(specs2, drafts).errors).toEqual(['输入 count 不能小于 2'])
  })

  it('reports missing required enum and tolerates absent drafts', () => {
    const enumSpec: Record<string, InputSpec> = {
      mode: { type: 'string', enum: [], required: true },
      label: { type: 'string', required: true },
    }
    const result = collectTaskInputs(enumSpec, {})
    expect(result.errors).toEqual(
      expect.arrayContaining(['输入 mode 为必填项', '输入 label 为必填项']),
    )
  })
})
