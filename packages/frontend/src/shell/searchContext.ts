import { createContext, use } from 'react'

// The top bar's search box filters the Services list (the page reads it; `/` focuses it).
export const SearchContext = createContext<[string, (q: string) => void]>(['', () => {}])

export const useSearch = () => use(SearchContext)
