import { describe, expect, it } from 'vitest'

import { escapeRegExp, highlightParts } from '@/utils/highlight'

describe('escapeRegExp', () => {
  it('escapes regex metacharacters', () => {
    expect(escapeRegExp('a.b')).toBe('a\\.b')
    expect(escapeRegExp('(x)')).toBe('\\(x\\)')
    expect(escapeRegExp('a+b*c?')).toBe('a\\+b\\*c\\?')
  })
})

describe('highlightParts', () => {
  it('splits a plain match', () => {
    expect(highlightParts('arm.set_gripper', 'gripper')).toEqual([
      { text: 'arm.set_', match: false },
      { text: 'gripper', match: true },
    ])
  })

  it('matches case-insensitively and preserves original text', () => {
    expect(highlightParts('SetGripper', 'set')).toEqual([
      { text: 'Set', match: true },
      { text: 'Gripper', match: false },
    ])
  })

  it('treats regex special characters in query as literals', () => {
    expect(highlightParts('a.b and aXb', 'a.b')).toEqual([
      { text: 'a.b', match: true },
      { text: ' and aXb', match: false },
    ])
    expect(highlightParts('call (now)', '(')).toEqual([
      { text: 'call ', match: false },
      { text: '(', match: true },
      { text: 'now)', match: false },
    ])
  })

  it('returns the whole text when query is empty or whitespace', () => {
    expect(highlightParts('abc', '')).toEqual([{ text: 'abc', match: false }])
    expect(highlightParts('abc', '   ')).toEqual([{ text: 'abc', match: false }])
  })

  it('returns an empty array for empty text', () => {
    expect(highlightParts('', 'a')).toEqual([])
    expect(highlightParts('', '')).toEqual([])
  })

  it('splits multiple non-overlapping matches', () => {
    expect(highlightParts('abaBa', 'a')).toEqual([
      { text: 'a', match: true },
      { text: 'b', match: false },
      { text: 'a', match: true },
      { text: 'B', match: false },
      { text: 'a', match: true },
    ])
  })

  it('returns a single non-match segment when nothing matches', () => {
    expect(highlightParts('hello', 'xyz')).toEqual([{ text: 'hello', match: false }])
  })
})
