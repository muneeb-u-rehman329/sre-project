// Thin client for the management API. The dashboard authenticates with a login
// token (JWT); SDKs use environment-scoped keys instead.
const TOKEN = 'trialrun.token'
const USER = 'trialrun.user'

export class ApiError extends Error {
  constructor(status, body) {
    super(body?.error || `HTTP ${status}`)
    this.status = status
    this.details = body?.details
  }
}

export const session = {
  get token() { return localStorage.getItem(TOKEN) },
  get user() { try { return JSON.parse(localStorage.getItem(USER)) } catch { return null } },
  save(token, user) { localStorage.setItem(TOKEN, token); localStorage.setItem(USER, JSON.stringify(user)) },
  clear() { localStorage.removeItem(TOKEN); localStorage.removeItem(USER) },
}

export async function api(path, { method = 'GET', body, query } = {}) {
  const url = new URL(path, window.location.origin)
  Object.entries(query || {}).forEach(([k, v]) => v !== undefined && v !== null && v !== '' && url.searchParams.set(k, v))
  const headers = { Accept: 'application/json' }
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  if (session.token) headers.Authorization = `Bearer ${session.token}`
  const res = await fetch(url, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) })
  const text = await res.text()
  let data = null
  try { data = text ? JSON.parse(text) : null } catch { data = { error: text } }
  if (res.status === 401 && session.token && path !== '/api/auth/login') {
    session.clear()
    window.location.assign('/login')
  }
  if (!res.ok) throw new ApiError(res.status, data)
  return data
}

export async function login(email, password) {
  const r = await api('/api/auth/login', { method: 'POST', body: { email, password } })
  session.save(r.token, r.user)
  return r.user
}
