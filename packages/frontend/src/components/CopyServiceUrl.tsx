import { Icon } from '../ui/icon'
import { useToast } from '../ui/toastContext'

type CopyServiceUrlProps = {
  id: string
  port: number | undefined
  iconOnly?: boolean
}

export function CopyServiceUrl({ id, port, iconOnly }: CopyServiceUrlProps) {
  const toast = useToast()

  async function copy() {
    if (port == null) return
    const url = new URL(`http://${window.location.hostname}:${port}/services/${encodeURIComponent(id)}`).href
    try {
      await navigator.clipboard.writeText(url)
      toast('Service URL copied')
      return
    } catch {
      // The Clipboard API is unavailable on ordinary HTTP origins.
    }

    const previousFocus = document.activeElement
    const input = document.createElement('textarea')
    input.value = url
    input.readOnly = true
    input.style.position = 'fixed'
    input.style.opacity = '0'
    document.body.append(input)
    let copied = false
    try {
      input.select()
      copied = document.execCommand('copy')
    } catch {
      // The browser can block both clipboard methods.
    } finally {
      input.remove()
      if (previousFocus instanceof HTMLElement) previousFocus.focus()
    }
    if (copied) toast('Service URL copied')
    else window.prompt('Copy the service URL', url)
  }

  return (
    <button
      type="button"
      className={iconOnly ? 'icon-btn' : 'btn notch'}
      title={iconOnly ? 'Copy URL' : undefined}
      aria-label={iconOnly ? `Copy URL for ${id}` : undefined}
      disabled={port == null}
      onClick={() => void copy()}
    >
      <Icon name="copy" />{!iconOnly && 'Copy URL'}
    </button>
  )
}
