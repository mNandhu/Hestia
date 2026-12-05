import { QueryClientProvider } from '@tanstack/react-query'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { RouterProvider } from 'react-router/dom'
import { queryClient } from './api/query'
import { router } from './router'
import { Boot } from './shell/boot'
import { applyStoredTheme } from './shell/theme'
import { ToastProvider } from './ui/toast'
import './app.css'

applyStoredTheme()

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <Boot>
          <RouterProvider router={router} />
        </Boot>
      </ToastProvider>
    </QueryClientProvider>
  </StrictMode>,
)
