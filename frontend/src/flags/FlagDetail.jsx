import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api } from '../api'
import { Badge, Button, Card, ErrorBox, Field, JsonView } from '../components/ui'
import { useEnv } from '../env'
import { ago, json } from '../format'
import { useApi } from '../hooks'

const RULE_HELP = `Rules are checked in order; the first match wins. Operators: eq, in, gt, pct; combine with all / any.
Example:
[
  {"id": "staff", "conditions": {"op": "in", "attr": "email_domain", "value": ["acme.test"]}, "serve": {"value": true}},
  {"id": "pk-pro", "conditions": {"all": [{"op": "eq", "attr": "country", "value": "PK"},
                                         {"op": "eq", "attr": "plan", "value": "pro"}]},
   "serve": {"rollout": {"percent": 25}}}
]`

function RolloutForm({ flag, env, onDone }) {
  const [steps, setSteps] = useState('1@0, 10@2, 50@5, 100@10')
  const [value, setValue] = useState('true')
  const [gated, setGated] = useState(true)
  const [error, setError] = useState(null)
  const submit = async () => {
    setError(null)
    try {
      const parsed = steps.split(',').map((s) => s.trim()).filter(Boolean).map((s) => {
        const [p, m] = s.split('@')
        return { percent: Number(p), afterMinutes: Number(m || 0) }
      })
      let v
      try { v = JSON.parse(value) } catch { v = value }
      await api('/api/rollouts', { method: 'POST', body: { flag, environment: env, value: v, gated, steps: parsed } })
      onDone()
    } catch (e) { setError(e) }
  }
  return (
    <Card title="Schedule a gradual rollout">
      <div className="row">
        <Field label="Steps (percent@minutes from now)" hint="e.g. 1@0, 10@1440, 50@4320, 100@10080 for days 0, 1, 3, 7">
          <input value={steps} onChange={(e) => setSteps(e.target.value)} />
        </Field>
        <Field label="Value served (JSON)"><input value={value} onChange={(e) => setValue(e.target.value)} /></Field>
        <label className="check"><input type="checkbox" checked={gated} onChange={(e) => setGated(e.target.checked)} /> Gated on guardrails</label>
        <Button tone="primary" onClick={submit}>Create schedule</Button>
      </div>
      <ErrorBox error={error} />
    </Card>
  )
}

export default function FlagDetail() {
  const { key } = useParams()
  const { env } = useEnv()
  const flag = useApi(`/api/flags/${key}`, { query: { environment: env }, poll: 5000 }, [env])
  const audit = useApi('/api/audit', { query: { entity: 'flag', limit: 400 }, poll: 10000 }, [env])
  const [rules, setRules] = useState('')
  const [reason, setReason] = useState('')
  const [error, setError] = useState(null)
  const [saved, setSaved] = useState(null)

  useEffect(() => {
    if (flag.data && rules === '') setRules(JSON.stringify(flag.data.rules.map(({ id, conditions, serve }) => ({ id, conditions, serve })), null, 2))
  }, [flag.data]) // eslint-disable-line react-hooks/exhaustive-deps

  const saveRules = async () => {
    setError(null); setSaved(null)
    try {
      const body = JSON.parse(rules)
      const r = await api(`/api/flags/${key}/rules`, { method: 'PUT', query: { environment: env, reason }, body })
      setSaved(`Saved — flag version ${r.version}`)
      flag.reload()
    } catch (e) { setError(e instanceof SyntaxError ? { message: `Rules are not valid JSON: ${e.message}` } : e) }
  }

  const f = flag.data
  const history = (audit.data || []).filter((a) => a.after?.key === key || a.before?.key === key || a.entityId === key || a.after?.flag === key)
  return (
    <div className="page">
      <p><Link to="/flags">← Flags</Link></p>
      <ErrorBox error={flag.error} />
      {f && (
        <>
          <h1>{f.key} <span className="muted">· {env}</span> {f.killed ? <Badge>killed</Badge> : <Badge>{f.enabled ? 'on' : 'off'}</Badge>}</h1>
          <p className="muted">{f.description}</p>
          <div className="grid3">
            <Card title="Default value"><code>{json(f.defaultValue)}</code></Card>
            <Card title="Version">v{f.version} · {ago(f.updatedAt)}</Card>
            <Card title="Evaluation order">killed → targeting rules → experiment → default</Card>
          </div>
          <Card title="Targeting rules" actions={<Button tone="primary" onClick={saveRules}>Save rules</Button>}>
            <pre className="help">{RULE_HELP}</pre>
            <textarea className="code" rows={14} value={rules} onChange={(e) => setRules(e.target.value)} />
            <Field label="Reason (written to the audit log)"><input value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
            {saved && <div className="alert green">{saved}</div>}
            <ErrorBox error={error} />
          </Card>
          <RolloutForm flag={key} env={env} onDone={() => setSaved('Rollout schedule created')} />
          <Card title="Change history">
            <table className="table">
              <thead><tr><th>When</th><th>Who</th><th>Action</th><th>Reason</th><th>After</th></tr></thead>
              <tbody>
                {history.slice(0, 30).map((a) => (
                  <tr key={a.id}><td className="nowrap">{ago(a.at)}</td><td>{a.actor}</td><td>{a.action}</td><td>{a.reason}</td>
                    <td><JsonView value={a.after} /></td></tr>
                ))}
              </tbody>
            </table>
          </Card>
        </>
      )}
    </div>
  )
}
