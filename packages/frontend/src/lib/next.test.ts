import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { safeNext } from './next'

beforeEach(() => {
  vi.stubGlobal('location', { origin: 'http://hestia.test:8081' })
})
afterEach(() => {
  vi.unstubAllGlobals()
})

describe('safeNext', () => {
  it('falls back to /services without a target', () => {
    expect(safeNext(null)).toBe('/services')
    expect(safeNext('')).toBe('/services')
  })

  it('keeps a dashboard page with its query and hash', () => {
    expect(safeNext('/services')).toBe('/services')
    expect(safeNext('/services/my-app?x=1#top')).toBe('/services/my-app?x=1#top')
    expect(safeNext('/activity')).toBe('/activity')
    expect(safeNext('/config/my-app')).toBe('/config/my-app')
    expect(safeNext('http://hestia.test:8081/config')).toBe('/config')
  })

  it.each([
    ['another origin', 'http://evil.test/services'],
    ['a scheme-relative URL', '//evil.test/services'],
    ['a backslash host', '/\\evil.test/services'],
    ['an encoded slash host', '/%2F%2Fevil.test'],
    ['a javascript: URL', 'javascript:alert(1)'],
    ['the login page', '/login'],
    ['an unknown page', '/elsewhere'],
    ['a look-alike prefix', '/servicesx'],
    ['a look-alike suffix', '/activity-log'],
  ])('refuses %s', (_name, next) => {
    expect(safeNext(next)).toBe('/services')
  })
})
