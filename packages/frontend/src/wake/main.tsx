import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { HerProvider } from '../pixel/Peek'
import { applyStoredTheme } from '../shell/theme'
import { Wake } from './Wake'
import '../app.css'
import './wake.css'

applyStoredTheme()

// The proxy fills this in with the service id when it serves the page.
const id = document.querySelector<HTMLMetaElement>('meta[name="hestia-service"]')?.content ?? ''

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <HerProvider>
      <Wake id={id} />
    </HerProvider>
  </StrictMode>,
)
