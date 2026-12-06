import { useState, type ReactNode } from 'react'
import { SearchContext } from './searchContext'

export function SearchProvider({ children }: { children: ReactNode }) {
  const state = useState('')
  return <SearchContext value={state}>{children}</SearchContext>
}
