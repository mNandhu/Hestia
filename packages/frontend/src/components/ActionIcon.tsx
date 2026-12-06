import type { Action } from '../lib/state'
import { Loader } from '../pixel/sprites'
import { Icon, type IconName } from '../ui/icon'

const ICON: Record<Action, IconName> = { start: 'play', stop: 'stop', restart: 'restart' }

/** The action's icon, or the loader while it runs. */
export function ActionIcon({ action, busy }: { action: Action; busy: boolean }) {
  return busy ? <Loader cell={3} reverse={action === 'stop'} /> : <Icon name={ICON[action]} />
}
