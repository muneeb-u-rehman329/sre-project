import { useState } from 'react'
import { NavLink, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { login, session } from './api'
import { Button, ErrorBox } from './components/ui'
import { EnvProvider, useEnv } from './env'
import { useApi } from './hooks'
import { ago } from './format'
import FlagsPage from './flags/FlagsPage'
import FlagDetail from './flags/FlagDetail'
import ExperimentsPage from './experiments/ExperimentsPage'
import NewExperiment from './experiments/NewExperiment'
import ResultsPage from './results/ResultsPage'
import LayersPage from './layers/LayersPage'
import SimulationsPage from './simulations/SimulationsPage'
import AuditPage from './audit/AuditPage'
import KeysPage from './audit/KeysPage'
import LivePage from './live/LivePage'

function Login() {
  const [email, setEmail] = useState('admin@acme.test')
  const [password, setPassword] = useState('trialrun')
  const [error, setError] = useState(null)
  const nav = useNavigate()
  const submit = async (e) => {
    e.preventDefault()
    try { await login(email, password); nav('/experiments') } catch (err) { setError(err) }
  }
  return (
    <div className="login">
      <form onSubmit={submit} className="card">
        <h1>TrialRun</h1>
        <p className="muted">Feature flags and experiments you can trust.</p>
        <label className="field"><span>Email</span><input value={email} onChange={(e) => setEmail(e.target.value)} /></label>
        <label className="field"><span>Password</span>
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} /></label>
        <ErrorBox error={error} />
        <Button type="submit" tone="primary">Sign in</Button>
        <p className="muted small">Demo users: admin@acme.test (admin, prod approver), ed@acme.test (editor),
          viewer@acme.test (viewer), pay@acme.test (payments team). Password: trialrun</p>
      </form>
    </div>
  )
}

function Notifications() {
  const { data } = useApi('/api/notifications', { poll: 15000 })
  const [open, setOpen] = useState(false)
  const recent = (data || []).slice(0, 15)
  return (
    <div className="notif">
      <button className="btn ghost" onClick={() => setOpen(!open)}>Alerts {recent.length ? `(${recent.length})` : ''}</button>
      {open && (
        <div className="notif-panel card">
          {recent.length === 0 && <p className="muted">No alerts.</p>}
          {recent.map((n) => (
            <div key={n.id} className="notif-item">
              <strong>{n.kind.replaceAll('_', ' ')}</strong> <span className="muted">{ago(n.at)}</span>
              <div>{n.message}</div>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

function Shell({ children }) {
  const { env, setEnv } = useEnv()
  const user = session.user
  const nav = useNavigate()
  const links = [
    ['/experiments', 'Experiments'], ['/live', 'Live data'], ['/flags', 'Flags'], ['/layers', 'Layers'],
    ['/simulations', 'Simulations'], ['/audit', 'Audit log'], ['/keys', 'API keys'],
  ]
  return (
    <div className="shell">
      <aside className="side">
        <div className="brand">TrialRun</div>
        <nav>{links.map(([to, label]) => <NavLink key={to} to={to}>{label}</NavLink>)}</nav>
        <div className="side-foot">
          <a href="/guide.html" target="_blank" rel="noreferrer">Project guide</a>
          <a href="/docs" target="_blank" rel="noreferrer">API docs</a>
          <a href="http://localhost:3001" target="_blank" rel="noreferrer">Grafana</a>
        </div>
      </aside>
      <div className="main">
        <header className="top">
          <div className="env-switch">
            {['prod', 'staging', 'dev'].map((e) => (
              <button key={e} className={e === env ? 'on' : ''} onClick={() => setEnv(e)}>{e}</button>
            ))}
          </div>
          <div className="top-right">
            <Notifications />
            <span className="muted">{user?.email} · {user?.role}{user?.prodApprover ? ' · prod approver' : ''} · team {user?.team}</span>
            <button className="btn ghost" onClick={() => { session.clear(); nav('/login') }}>Sign out</button>
          </div>
        </header>
        <main className="content">{children}</main>
      </div>
    </div>
  )
}

function Private({ children }) {
  const loc = useLocation()
  if (!session.token) return <Navigate to="/login" state={{ from: loc }} replace />
  return <Shell>{children}</Shell>
}

export default function App() {
  return (
    <EnvProvider>
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route path="/flags" element={<Private><FlagsPage /></Private>} />
        <Route path="/flags/:key" element={<Private><FlagDetail /></Private>} />
        <Route path="/experiments" element={<Private><ExperimentsPage /></Private>} />
        <Route path="/experiments/new" element={<Private><NewExperiment /></Private>} />
        <Route path="/experiments/:id" element={<Private><ResultsPage /></Private>} />
        <Route path="/live" element={<Private><LivePage /></Private>} />
        <Route path="/layers" element={<Private><LayersPage /></Private>} />
        <Route path="/simulations" element={<Private><SimulationsPage /></Private>} />
        <Route path="/audit" element={<Private><AuditPage /></Private>} />
        <Route path="/keys" element={<Private><KeysPage /></Private>} />
        <Route path="*" element={<Navigate to="/experiments" replace />} />
      </Routes>
    </EnvProvider>
  )
}
