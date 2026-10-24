import { createContext, useContext } from 'react'

/**
 * Whether the GPU worker (the laptop, when hosted) is connected. New songs and lyrics wait for it,
 * and the UI says so rather than looking stuck. Always true when everything runs on one machine.
 */
export const WorkerOnlineContext = createContext(true)

export const useWorkerOnline = () => useContext(WorkerOnlineContext)

export const WAITING_LABEL = 'Waiting for laptop'
