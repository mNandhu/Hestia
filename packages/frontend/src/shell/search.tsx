import { createContext, use, useState, type ReactNode } from 'react'

// The top bar's search box filters the Services list (the page reads it; `/` focuses it).
const SearchContext = createContext<[string, (q: string) => void]>(['', () => {}])

export function SearchProvider({ children }: { children: ReactNode }) {
  const state = useState('')
  return <SearchContext value={state}>{children}</SearchContext>
}
export const useSearch = () => use(SearchContext)
