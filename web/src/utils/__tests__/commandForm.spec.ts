import { describe, expect, it } from 'vitest'

import type { CommandCatalogItem } from '@/api/types'
import {
  buildCommandFromForm,
  describeCommandFields,
  fieldKey,
  initialFormValues,
  parseNumber,
  parseNumberList,
  parseStringList,
} from '@/utils/commandForm'

function makeSpec(overrides: Partial<CommandCatalogItem> = {}): CommandCatalogItem {
  return {
    kind: 'arm.move',
    category: 'arm',
    description: '',
    capabilities: [],
    read_only: false,
    animated: false,
    control: true,
    interrupt: false,
    default_timeout_s: 10,
    required: [],
    fields: {},
    params: {},
    ...overrides,
  }
}

describe('commandForm', () => {
  it('expands top-level fields, params fields and missing required placeholders', () => {
    const spec = makeSpec({
      fields: { target: { type: 'string', description: '目标' } },
      params: { pose: { type: 'string', enum: ['home', 'ready'] } },
      required: ['target', 'missing_required'],
    })
    const fields = describeCommandFields(spec)
    expect(fields.map((item) => `${item.scope}:${item.name}`)).toEqual([
      'top:target',
      'params:pose',
      'top:missing_required',
    ])
    expect(fields[0]?.required).toBe(true)
    expect(fields[1]?.required).toBe(false)
    expect(fields[2]?.required).toBe(true)
    expect(fields[2]?.def.type).toBe('string')
  })

  it('builds initial form values with sensible defaults', () => {
    const spec = makeSpec({
      animated: true,
      fields: {
        duration: { type: 'number' },
        flag: { type: 'bool' },
        speed: { type: 'number', default: 2.5 },
        mode: { type: 'string', enum: ['fast', 'slow'], default: 'slow' },
        nested: { type: 'object', default: { a: 1 } },
      },
      params: {
        pose: { type: 'string' },
        frames: { type: 'integer' },
      },
    })
    const values = initialFormValues(spec)
    expect(values).toEqual({
      [fieldKey('top', 'duration')]: '1',
      [fieldKey('top', 'flag')]: false,
      [fieldKey('top', 'speed')]: '2.5',
      [fieldKey('top', 'mode')]: 'slow',
      [fieldKey('top', 'nested')]: '{"a":1}',
      [fieldKey('params', 'pose')]: 'home',
      [fieldKey('params', 'frames')]: '1',
    })
  })

  it('builds a command from top-level fields, params, extra params and timeout', () => {
    const spec = makeSpec({
      fields: {
        target: { type: 'string' },
        speed: { type: 'number', default: 1 },
        flag: { type: 'bool' },
      },
      params: {
        pose: { type: 'string', enum: ['home', 'ready'] },
        frames: { type: 'integer', minimum: 1, maximum: 100 },
      },
      required: ['target'],
    })
    const values = initialFormValues(spec)
    values[fieldKey('top', 'target')] = 'left'
    values[fieldKey('top', 'flag')] = true
    values[fieldKey('params', 'pose')] = 'ready'
    values[fieldKey('params', 'frames')] = '5'

    const result = buildCommandFromForm(spec, values, {
      timeoutS: '7.5',
      extraParams: '{"joints":[0,0,0]}',
    })
    expect(result.errors).toEqual([])
    expect(result.command).toEqual({
      kind: 'arm.move',
      target: 'left',
      speed: 1,
      flag: true,
      timeout_s: 7.5,
      params: { joints: [0, 0, 0], pose: 'ready', frames: 5 },
    })
  })

  it('omits optional empty fields and nested params when unused', () => {
    const spec = makeSpec({
      fields: { target: { type: 'string' }, speed: { type: 'number' } },
      params: { pose: { type: 'string' } },
    })
    const values = {
      [fieldKey('top', 'target')]: '  ',
      [fieldKey('top', 'speed')]: '',
      [fieldKey('params', 'pose')]: '',
    }
    const result = buildCommandFromForm(spec, values)
    expect(result.errors).toEqual([])
    expect(result.command).toEqual({ kind: 'arm.move' })
  })

  it('reports required, type, range, vector and json errors', () => {
    const spec = makeSpec({
      fields: {
        target: { type: 'string' },
        speed: { type: 'number' },
        frames: { type: 'integer', minimum: 1, maximum: 10 },
        position: { type: 'vector3' },
        quat: { type: 'quaternion' },
        payload: { type: 'object' },
        names: { type: 'string[]' },
        flag: { type: 'bool' },
      },
      required: ['target'],
    })
    const result = buildCommandFromForm(
      spec,
      {
        [fieldKey('top', 'target')]: '',
        [fieldKey('top', 'speed')]: 'abc',
        [fieldKey('top', 'frames')]: '1.5',
        [fieldKey('top', 'position')]: '1,2',
        [fieldKey('top', 'quat')]: '0,0,0,2',
        [fieldKey('top', 'payload')]: '{bad',
        [fieldKey('top', 'names')]: '["ok", 2]',
        [fieldKey('top', 'flag')]: 'maybe',
      },
      { timeoutS: '0', extraParams: '[1,2]' },
    )
    expect(result.command).toBeNull()
    expect(result.errors).toEqual(
      expect.arrayContaining([
        '附加 params 必须是 JSON 对象',
        'target 为必填项',
        'speed 需要数字',
        'frames 需要整数',
        'position 需要 3 元数字数组',
        'quat 必须是单位四元数 wxyz',
        'payload 需要合法 JSON 对象',
        'names 需要字符串数组',
        'flag 需要布尔值',
        'timeout_s 必须大于 0',
      ]),
    )
  })

  it('enforces numeric bounds and accepts quaternion / vector lists', () => {
    const spec = makeSpec({
      fields: {
        frames: { type: 'integer', minimum: 2, maximum: 4 },
        quat: { type: 'quaternion' },
        position: { type: 'vector3' },
        speed: { type: 'number', minimum: 0, maximum: 5 },
      },
    })
    const ok = buildCommandFromForm(spec, {
      [fieldKey('top', 'frames')]: '3',
      [fieldKey('top', 'quat')]: '[1, 0, 0, 0]',
      [fieldKey('top', 'position')]: '[1, 2, 3]',
      [fieldKey('top', 'speed')]: '2.5',
    })
    expect(ok.errors).toEqual([])
    expect(ok.command).toEqual({
      kind: 'arm.move',
      frames: 3,
      quat: [1, 0, 0, 0],
      position: [1, 2, 3],
      speed: 2.5,
    })

    const tooSmall = buildCommandFromForm(spec, {
      [fieldKey('top', 'frames')]: '1',
      [fieldKey('top', 'speed')]: '6',
    })
    expect(tooSmall.errors).toEqual(
      expect.arrayContaining(['frames 不能小于 2', 'speed 不能大于 5']),
    )
  })

  it('reports invalid extra params JSON', () => {
    const spec = makeSpec({ fields: {} })
    const result = buildCommandFromForm(spec, {}, { extraParams: '{bad json' })
    expect(result.command).toBeNull()
    expect(result.errors).toEqual(['附加 params 不是合法 JSON'])
  })

  it('parses helper values', () => {
    expect(parseNumber(' 1.5 ')).toBe(1.5)
    expect(parseNumber('')).toBeNull()
    expect(parseNumber('abc')).toBeNull()
    expect(parseNumberList('1, 2 3')).toEqual([1, 2, 3])
    expect(parseNumberList('[4, 5]')).toEqual([4, 5])
    expect(parseNumberList('1, x')).toBeNull()
    expect(parseNumberList('')).toBeNull()
    expect(parseStringList('a, b , c')).toEqual(['a', 'b', 'c'])
    expect(parseStringList('["a","b"]')).toEqual(['a', 'b'])
    expect(parseStringList('["a",1]')).toBeNull()
    expect(parseStringList('   ')).toBeNull()
  })
})
