import { describe, expect, it } from 'vitest'

import {
  formatBytes,
  formatDuration,
  formatFps,
  formatMbps,
  formatMs,
  formatRelativeAge,
  formatTime,
  isTerminalStatus,
  issueText,
  statusTone,
  stringify,
} from '@/utils/format'

describe('format utils', () => {
  it('detects terminal statuses and maps tones', () => {
    expect(isTerminalStatus('succeeded')).toBe(true)
    expect(isTerminalStatus('failed')).toBe(true)
    expect(isTerminalStatus('running')).toBe(false)
    expect(isTerminalStatus(null)).toBe(false)

    expect(statusTone('succeeded')).toBe('ok')
    expect(statusTone('failed')).toBe('bad')
    expect(statusTone('running')).toBe('warn')
    expect(statusTone('weird')).toBe('')
    expect(statusTone(undefined)).toBe('')
  })

  it('formats timestamps and durations', () => {
    expect(formatTime(0)).toBe('—')
    expect(formatTime(null)).toBe('—')
    expect(formatTime(1700000000)).toContain('2023')
    expect(formatTime(1700000000000)).toContain('2023')

    expect(formatDuration(10, 12.5)).toBe('2.50 s')
    expect(formatDuration(10, 10.25)).toBe('250 ms')
    expect(formatDuration(10, 10)).toBe('0 ms')
    expect(formatDuration(10, null)).toBe('—')
    expect(formatDuration(null, 12)).toBe('—')
    expect(formatDuration(12, 10)).toBe('—')
  })

  it('formats byte, bandwidth, latency and fps values', () => {
    expect(formatBytes(null)).toBe('—')
    expect(formatBytes(512)).toBe('512 B')
    expect(formatBytes(2048)).toBe('2.0 KB')
    expect(formatBytes(3 * 1024 * 1024)).toBe('3.00 MB')
    expect(formatMbps(null)).toBe('—')
    expect(formatMbps(2.5)).toBe('2.50 Mbps')
    expect(formatMbps(0.25)).toBe('250 kbps')
    expect(formatMs(null)).toBe('—')
    expect(formatMs(5.56)).toBe('5.6 ms')
    expect(formatMs(12.4)).toBe('12 ms')
    expect(formatFps(null)).toBe('—')
    expect(formatFps(29.97)).toBe('30.0 fps')
  })

  it('formats relative ages', () => {
    expect(formatRelativeAge(null)).toBe('—')
    expect(formatRelativeAge(-3)).toBe('0s 前')
    expect(formatRelativeAge(42)).toBe('42s 前')
    expect(formatRelativeAge(180)).toBe('3m 前')
    expect(formatRelativeAge(7200)).toBe('2h 前')
  })

  it('stringifies values safely and renders issues', () => {
    expect(stringify(null)).toBe('')
    expect(stringify('raw')).toBe('raw')
    expect(stringify({ a: 1 })).toBe('{\n  "a": 1\n}')
    const circular: Record<string, unknown> = {}
    circular['self'] = circular
    expect(typeof stringify(circular)).toBe('string')

    expect(issueText({ message: 'bad', path: 'steps.0' })).toBe('bad [steps.0]')
    expect(issueText({ code: 'E_CODE' })).toBe('E_CODE')
    expect(issueText({})).toBe('{}')
  })
})
