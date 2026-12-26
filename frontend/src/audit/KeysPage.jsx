import { useState } from 'react'
import { api } from '../api'
import { Badge, Button, Card, ErrorBox, Field } from '../components/ui'
import { ago } from '../format'
import { useApi } from '../hooks'

export default function KeysPage() {
  const { data, error, reload } = useApi('/api/keys')
  const [kind, setKind] = useState('SERVER')
  const [env, setEnv] = useState('prod')
  const [name, setName] = useState('')
  const [created, setCreated] = useState(null)
  const [err, setErr] = useState(null)
  const create = async () => {
    setErr(null)
    try { setCreated(await api('/api/keys', { method: 'POST', body: { kind, environment: env, name } })); reload() } catch (e) { setErr(e) }
  }
  return (
    <div className="page">
      <h1>API keys</h1>
      <p className="muted">Keys are scoped to one environment. SERVER keys read signed configs; CLIENT keys are public and can only evaluate and send events; MANAGEMENT keys use this API.</p>
      <ErrorBox error={error || err} />
      {created && <div className="alert green">New key (shown once): <code>{created.key}</code></div>}
      <Card title="Create a key">
        <div className="row">
          <Field label="Kind"><select value={kind} onChange={(e) => setKind(e.target.value)}><option>SERVER</option><option>CLIENT</option><option>MANAGEMENT</option></select></Field>
          <Field label="Environment"><select value={env} onChange={(e) => setEnv(e.target.value)}><option>prod</option><option>staging</option><option>dev</option></select></Field>
          <Field label="Name"><input value={name} onChange={(e) => setName(e.target.value)} /></Field>
          <Button tone="primary" onClick={create}>Create</Button>
        </div>
      </Card>
      <Card>
        <table className="table">
          <thead><tr><th>Name</th><th>Kind</th><th>Environment</th><th>Prefix</th><th>Created</th><th>State</th></tr></thead>
          <tbody>{data?.map((k) => (
            <tr key={k.id}><td>{k.name}</td><td>{k.kind}</td><td>{k.environment}</td><td><code>{k.prefix}…</code></td><td>{ago(k.createdAt)}</td>
              <td>{k.revoked ? <Badge tone="red">revoked</Badge> : <Badge tone="green">active</Badge>}</td></tr>
          ))}</tbody>
        </table>
      </Card>
    </div>
  )
}
