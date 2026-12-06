import { createContext, use } from 'react'

export type DialogButton<T> = { label: string; value: T; primary?: boolean; quiet?: boolean }
/** `text`: plain text; `*words*` are shown bold once typed out. */
export type DialogOptions<T> = { text: string; buttons: DialogButton<T>[] }
export type Ask = <T>(o: DialogOptions<T>) => Promise<T | null>

export const DialogContext = createContext<Ask>(() => Promise.resolve(null))


/** `const ask = useDialog(); const choice = await ask({ text, buttons })` (null when cancelled). */
export const useDialog = () => use(DialogContext)
