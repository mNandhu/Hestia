import { expect, it } from 'vitest'
import { serviceUrl } from './serviceUrl'

it('prefers the service name, then its own port, then the shared path', () => {
  const all = { port: 8080, ownPort: 7670, domain: 'hestia.example' }
  expect(serviceUrl('comfyui', 'hestia', all)).toBe('http://comfyui.hestia.example:8080/')
  expect(serviceUrl('comfyui', 'hestia', { ...all, domain: null })).toBe('http://hestia:7670/')
  expect(serviceUrl('comfyui', 'hestia', { port: 8080 })).toBe('http://hestia:8080/services/comfyui')
  expect(serviceUrl('comfyui', 'hestia', {})).toBeNull()
})
