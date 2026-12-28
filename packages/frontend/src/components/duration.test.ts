import { describe, expect, it } from 'vitest'
import { joinSeconds, splitSeconds, spokenSeconds } from './duration'

describe('durations', () => {
  it.each([
    ['1800', '30', 'min'], ['3600', '1', 'h'], ['5400', '90', 'min'], ['90', '90', 's'], ['2.50', '2.50', 's'],
    ['', '', 's'], ['abc', 'abc', 's'], ['0', '0', 's'], ['-60', '-60', 's'],
  ])('shows %j as %j %s and gives it back', (value, text, unit) => {
    expect(splitSeconds(value)).toEqual({ text, unit })
    expect(joinSeconds(text, unit as 's')).toBe(value)
  })

  it('converts fractions without float noise, and leaves bad text for the form to refuse', () => {
    expect(joinSeconds('7.5', 'min')).toBe('450')
    expect(joinSeconds('1.1', 'h')).toBe('3960')
    expect(joinSeconds('x', 'min')).toBe('x')
    expect(joinSeconds('', 'h')).toBe('')
  })

  it('reads out loud', () => {
    expect(spokenSeconds('60')).toBe('1 minute')
    expect(spokenSeconds('90')).toBe('90 seconds')
    expect(spokenSeconds('')).toBeNull()
    expect(spokenSeconds('abc')).toBeNull()
  })
})
