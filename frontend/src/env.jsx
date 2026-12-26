import { createContext, useContext, useState } from 'react'

const EnvContext = createContext({ env: 'prod', setEnv: () => {} })

export function EnvProvider({ children }) {
  const [env, setEnvState] = useState(localStorage.getItem('trialrun.env') || 'prod')
  const setEnv = (e) => { localStorage.setItem('trialrun.env', e); setEnvState(e) }
  return <EnvContext.Provider value={{ env, setEnv }}>{children}</EnvContext.Provider>
}

export const useEnv = () => useContext(EnvContext)
