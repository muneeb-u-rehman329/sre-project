import { Link } from 'react-router-dom'
import { Badge, Card, Empty, ErrorBox } from '../components/ui'
import { useEnv } from '../env'
import { ago } from '../format'
import { useApi } from '../hooks'

export default function ExperimentsPage() {
  const { env } = useEnv()
  const { data, error } = useApi('/api/experiments', { query: { environment: env }, poll: 10000 }, [env])
  const running = (data || []).filter((e) => e.status === 'RUNNING').length
  const unhealthy = (data || []).filter((e) => e.health && e.health !== 'HEALTHY').length
  return (
    <div className="page">
      <div className="page-head">
        <h1>Experiments <span className="muted">· {env}</span></h1>
        <Link className="btn primary" to="/experiments/new">New experiment</Link>
      </div>
      <p className="muted">{data?.length ?? 0} experiments · {running} running · {unhealthy} need attention</p>
      <ErrorBox error={error} />
      <Card>
        {data?.length === 0 && <Empty>No experiments in {env}.</Empty>}
        {data?.length > 0 && (
          <table className="table">
            <thead><tr><th>Experiment</th><th>Status</th><th>Health</th><th>Layer · buckets</th><th>Traffic</th><th>Variants</th><th>Test</th><th>Started</th></tr></thead>
            <tbody>
              {data.map((e) => (
                <tr key={e.id}>
                  <td><Link to={`/experiments/${e.id}`}><strong>{e.key}</strong></Link> <span className="muted small">{e.id}</span>
                    <div className="muted small">flag {e.flag} · primary {e.primaryMetric}</div></td>
                  <td><Badge>{e.status}</Badge>{e.mode === 'bandit' && <> <Badge tone="purple">bandit</Badge></>}</td>
                  <td><Badge>{e.health || 'HEALTHY'}</Badge></td>
                  <td>{e.layer} <span className="muted small">{e.bucketRange ? `[${e.bucketRange[0]}, ${e.bucketRange[1]}]` : ''}</span></td>
                  <td>{e.trafficPct}%</td>
                  <td className="small">{e.variants.map((v) => `${v.key} ${(v.allocationBp / 100).toFixed(1)}%`).join(' · ')}</td>
                  <td className="small">{e.test.type}{e.test.cuped ? ' · CUPED' : ''}</td>
                  <td className="muted small">{ago(e.startAt)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  )
}
