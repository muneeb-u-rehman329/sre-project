import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from './api'

// Fetch on mount and whenever deps change; optional polling interval in ms.
export function useApi(path, { query, poll, enabled = true } = {}, deps = []) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(enabled)
  const alive = useRef(true)
  const key = JSON.stringify([path, query])

  const load = useCallback(async () => {
    if (!enabled || !path) return
    try {
      const d = await api(path, { query })
      if (alive.current) { setData(d); setError(null) }
    } catch (e) {
      if (alive.current) setError(e)
    } finally {
      if (alive.current) setLoading(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, enabled])

  useEffect(() => {
    alive.current = true
    setLoading(enabled)
    load()
    const t = poll ? setInterval(load, poll) : null
    return () => { alive.current = false; if (t) clearInterval(t) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [load, poll, ...deps])

  return { data, error, loading, reload: load, setData }
}
