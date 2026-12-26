import { Fragment, useState } from 'react'
import { api } from '../api'
import { Badge, Button, Card, ErrorBox, JsonView } from '../components/ui'
import { when } from '../format'
import { useApi } from '../hooks'

const ENTITIES = ['', 'flag', 'experiment', 'metric', 'layer', 'rollout', 'api_key', 'guardrail']

export default function AuditPage() {
  const [entity, setEntity] = useState('')
  const [open, setOpen] = useState(null)
  const { data, error } = useApi('/api/audit', { query: { entity, limit: 300 }, poll: 10000 }, [entity])
  const [verify, setVerify] = useState(null)
  const [verr, setVerr] = useState(null)
  const check = async () => {
    setVerr(null)
    try { setVerify(await api('/api/audit/verify')) } catch (e) { setVerr(e) }
  }
  return (
    <div className="page">
      <div className="page-head">
        <h1>Audit log</h1>
        <div className="row">
          <select value={entity} onChange={(e) => setEntity(e.target.value)}>
            {ENTITIES.map((x) => <option key={x} value={x}>{x || 'all entities'}</option>)}
          </select>
          <Button tone="primary" onClick={check}>Verify hash chain</Button>
        </div>
      </div>
      <p className="muted">Append-only: every row stores SHA-256(previous hash + row data), and the database roles cannot UPDATE or DELETE this table.</p>
      <ErrorBox error={error || verr} />
      {verify && (
        <div className={`alert ${verify.ok ? 'green' : 'red'}`}>
          {verify.ok ? `Chain intact: ${verify.checked} entries verified. Head ${String(verify.head).slice(0, 16)}…`
            : `Chain broken at entry ${verify.brokenAt}: ${verify.problem}`}
        </div>
      )}
      <Card>
        <table className="table">
          <thead><tr><th>#</th><th>When</th><th>Actor</th><th>Entity</th><th>Action</th><th>Env</th><th>Reason</th><th>Hash</th></tr></thead>
          <tbody>
            {data?.map((a) => (
              <Fragment key={a.id}>
                <tr onClick={() => setOpen(open === a.id ? null : a.id)} className="clickable">
                  <td>{a.id}</td><td className="nowrap">{when(a.at)}</td>
                  <td>{a.actor.startsWith('system') ? <Badge tone="purple">{a.actor}</Badge> : a.actor}</td>
                  <td>{a.entity} <span className="muted small">{a.entityId}</span></td><td>{a.action}</td><td>{a.environment}</td>
                  <td>{a.reason}</td><td><code className="small">{a.hash?.slice(0, 10)}</code></td>
                </tr>
                {open === a.id && (
                  <tr><td colSpan={8}><div className="grid2"><div><h4>Before</h4><JsonView value={a.before} /></div><div><h4>After</h4><JsonView value={a.after} /></div></div></td></tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
      </Card>
    </div>
  )
}
