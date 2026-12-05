import { createBrowserRouter, Navigate } from 'react-router'
import Activity from './pages/Activity'
import Config from './pages/Config'
import Login from './pages/Login'
import NotFound from './pages/NotFound'
import Service from './pages/Service'
import Services from './pages/Services'
import { AppShell } from './shell/AppShell'

export const router = createBrowserRouter([
  { path: '/login', Component: Login },
  {
    Component: AppShell,
    children: [
      { index: true, element: <Navigate to="/services" replace /> },
      { path: 'services', Component: Services },
      { path: 'services/:id', Component: Service },
      { path: 'activity', Component: Activity },
      { path: 'config', Component: Config },
      { path: 'config/:id', Component: Config },
      { path: '*', Component: NotFound },
    ],
  },
])
