import { useState } from 'react'

export function Card({ title, actions, children, className = '' }) {
  return (
    <section className={`card ${className}`}>
      {(title || actions) && (
        <header className="card-head">
          {title && <h3>{title}</h3>}
          {actions && <div className="card-actions">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  )
}

const TONES = {
  RUNNING: 'blue', DRAFT: 'gray', PAUSED: 'amber', STOPPED: 'gray', COMPLETED: 'green',
  HEALTHY: 'green', SRM_DETECTED: 'red', GUARDRAIL_BREACHED: 'red', OK: 'green', BREACHED: 'red',
  INSUFFICIENT: 'gray', ACTIVE: 'blue', BLOCKED: 'red', DONE: 'green', killed: 'red', on: 'green', off: 'gray',
}
export function Badge({ children, tone }) {
  return <span className={`badge ${tone || TONES[children] || 'gray'}`}>{String(children).replaceAll('_', ' ')}</span>
}

export function Stat({ label, value, hint, tone }) {
  return (
    <div className={`stat ${tone || ''}`}>
      <div className="stat-label">{label}</div>
      <div className="stat-value">{value}</div>
      {hint && <div className="stat-hint">{hint}</div>}
    </div>
  )
}

export function ErrorBox({ error }) {
  if (!error) return null
  return (
    <div className="alert red">
      <strong>{error.status ? `${error.status}: ` : ''}{error.message}</strong>
      {Array.isArray(error.details) && (
        <ul>{error.details.map((d, i) => <li key={i}>{typeof d === 'string' ? d : `${(d.loc || []).join('.')}: ${d.msg}`}</li>)}</ul>
      )}
      {error.details && !Array.isArray(error.details) && <pre>{JSON.stringify(error.details, null, 2)}</pre>}
    </div>
  )
}

export function Button({ onClick, children, tone = 'default', disabled, confirm, type = 'button', small }) {
  const [busy, setBusy] = useState(false)
  const click = async (e) => {
    if (confirm && !window.confirm(confirm)) return
    if (!onClick) return
    setBusy(true)
    try { await onClick(e) } finally { setBusy(false) }
  }
  return (
    <button type={type} className={`btn ${tone} ${small ? 'small' : ''}`} disabled={disabled || busy} onClick={click}>
      {busy ? '…' : children}
    </button>
  )
}

export function Empty({ children }) {
  return <div className="empty">{children}</div>
}

export function Field({ label, children, hint }) {
  return (
    <label className="field">
      <span>{label}</span>
      {children}
      {hint && <small>{hint}</small>}
    </label>
  )
}

export function JsonView({ value }) {
  if (value === null || value === undefined) return <span className="muted">—</span>
  return <pre className="json">{JSON.stringify(value, null, 2)}</pre>
}
