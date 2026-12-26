import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'
import { Badge, Button, Card, Empty, ErrorBox, Field } from '../components/ui'
import { useEnv } from '../env'
import { ago, json } from '../format'
import { useApi } from '../hooks'

function parseValue(text) {
  try { return JSON.parse(text) } catch { return text }
}

function NewFlag({ env, onCreated }) {
  const [key, setKey] = useState('')
  const [def, setDef] = useState('false')
  const [description, setDescription] = useState('')
  const [error, setError] = useState(null)
  const create = async () => {
    setError(null)
    try {
      await api('/api/flags', { method: 'POST', body: { key, environment: env, description, defaultValue: parseValue(def) } })
      setKey(''); setDescription(''); onCreated()
    } catch (e) { setError(e) }
  }
  return (
    <Card title={`New flag in ${env}`}>
      <div className="row">
        <Field label="Key"><input value={key} onChange={(e) => setKey(e.target.value)} placeholder="new-checkout" /></Field>
        <Field label="Default value (JSON)"><input value={def} onChange={(e) => setDef(e.target.value)} /></Field>
        <Field label="Description"><input value={description} onChange={(e) => setDescription(e.target.value)} /></Field>
        <Button tone="primary" onClick={create} disabled={!key}>Create</Button>
      </div>
      <ErrorBox error={error} />
    </Card>
  )
}

export default function FlagsPage() {
  const { env } = useEnv()
  const flags = useApi('/api/flags', { query: { environment: env }, poll: 5000 }, [env])
  const rollouts = useApi('/api/rollouts', { query: { environment: env }, poll: 10000 }, [env])
  const [error, setError] = useState(null)
  const [flash, setFlash] = useState(null)

  const kill = async (f, killed) => {
    setError(null)
    const reason = window.prompt(killed ? `Kill ${f.key} in ${env}? Reason:` : `Restore ${f.key}? Reason:`, killed ? 'Kill switch from dashboard' : '')
    if (reason === null) return
    try {
      const r = await api(`/api/flags/${f.key}/${killed ? 'kill' : 'unkill'}`, { method: 'POST', body: { reason, environments: [env] } })
      setFlash(`${f.key}: ${killed ? 'killed' : 'restored'} — config version ${r.configVersion}`)
      flags.reload()
    } catch (e) { setError(e) }
  }
  const toggle = async (f) => {
    setError(null)
    try {
      await api(`/api/flags/${f.key}`, { method: 'PATCH', query: { environment: env }, body: { enabled: !f.enabled, reason: 'toggled in dashboard' } })
      flags.reload()
    } catch (e) { setError(e) }
  }

  return (
    <div className="page">
      <h1>Flags <span className="muted">· {env}</span></h1>
      {flash && <div className="alert green" onClick={() => setFlash(null)}>{flash}</div>}
      <ErrorBox error={error || flags.error} />
      <Card title="All flags" actions={<span className="muted small">Kill switch goes straight to Redis, then signs a new config; SDKs see it within 5 s.</span>}>
        {flags.data?.length === 0 && <Empty>No flags in {env} yet.</Empty>}
        {flags.data?.length > 0 && (
          <table className="table">
            <thead><tr><th>Flag</th><th>State</th><th>Default</th><th>Rules</th><th>Version</th><th>Updated</th><th /></tr></thead>
            <tbody>
              {flags.data.map((f) => (
                <tr key={f.key} className={f.killed ? 'row-killed' : ''}>
                  <td><Link to={`/flags/${f.key}`}><strong>{f.key}</strong></Link><div className="muted small">{f.description}</div></td>
                  <td>{f.killed ? <Badge>killed</Badge> : <Badge>{f.enabled ? 'on' : 'off'}</Badge>}</td>
                  <td><code>{json(f.defaultValue)}</code></td>
                  <td>{f.rules.length}</td>
                  <td>v{f.version}</td>
                  <td className="muted">{ago(f.updatedAt)}</td>
                  <td className="right nowrap">
                    <Button small onClick={() => toggle(f)} disabled={f.killed}>{f.enabled ? 'Disable' : 'Enable'}</Button>{' '}
                    {f.killed
                      ? <Button small onClick={() => kill(f, false)}>Restore</Button>
                      : <Button small tone="danger" onClick={() => kill(f, true)}>Kill</Button>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
      <Card title="Rollout schedules">
        {!rollouts.data?.length && <Empty>No rollouts. Create one from a flag's page.</Empty>}
        {rollouts.data?.length > 0 && (
          <table className="table">
            <thead><tr><th>Flag</th><th>Status</th><th>Gated</th><th>Steps</th></tr></thead>
            <tbody>
              {rollouts.data.map((r) => (
                <tr key={r.id}>
                  <td><Link to={`/flags/${r.flag}`}>{r.flag}</Link></td>
                  <td><Badge>{r.status}</Badge></td>
                  <td>{r.gated ? 'yes' : 'no'}</td>
                  <td>
                    <div className="steps">
                      {r.steps.map((s, i) => (
                        <span key={i} className={`step ${s.applied ? 'done' : ''}`} title={new Date(s.at).toLocaleString()}>
                          {s.percent}% {s.applied ? '✓' : `· ${new Date(s.at).toLocaleTimeString()}`}
                        </span>
                      ))}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
      <NewFlag env={env} onCreated={flags.reload} />
    </div>
  )
}
