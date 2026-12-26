import { Link } from 'react-router-dom'
import { Badge, Card, Empty, ErrorBox } from '../components/ui'
import { useEnv } from '../env'
import { useApi } from '../hooks'
import { COLORS } from '../results/charts'

// Each layer splits users into 10,000 buckets; experiments in one layer own
// non-overlapping ranges, so a user can be in at most one of them.
export default function LayersPage() {
  const { env } = useEnv()
  const { data, error } = useApi('/api/layers', { query: { environment: env }, poll: 15000 }, [env])
  return (
    <div className="page">
      <h1>Layers <span className="muted">· {env}</span></h1>
      <p className="muted">bucket = murmur3_32(layer_salt + ":" + user_id) mod 10000. Ranges never overlap inside a layer; layers are independent of each other.</p>
      <ErrorBox error={error} />
      {data?.length === 0 && <Empty>No layers yet: they are created with the first experiment that names them.</Empty>}
      {data?.map((l) => {
        const active = l.allocations.filter((a) => a.active)
        const used = active.reduce((s, a) => s + (a.to - a.from + 1), 0)
        return (
          <Card key={l.key} title={<>{l.key} <span className="muted small">{used} of {l.bucketCount} buckets in use</span></>}>
            <div className="layerbar">
              {active.map((a, i) => (
                <Link key={a.id} to={`/experiments/${a.id}`} className="seg-range"
                      style={{ left: `${(a.from / l.bucketCount) * 100}%`, width: `${((a.to - a.from + 1) / l.bucketCount) * 100}%`, background: COLORS[i % COLORS.length] }}
                      title={`${a.experiment}: buckets ${a.from}–${a.to}`}>
                  {a.experiment}
                </Link>
              ))}
            </div>
            <div className="layerscale"><span>0</span><span>2500</span><span>5000</span><span>7500</span><span>9999</span></div>
            <table className="table compact">
              <thead><tr><th>Experiment</th><th>Status</th><th>Buckets</th><th>Range</th></tr></thead>
              <tbody>
                {l.allocations.map((a) => (
                  <tr key={a.id} className={a.active ? '' : 'muted'}>
                    <td><Link to={`/experiments/${a.id}`}>{a.experiment}</Link></td><td><Badge>{a.status}</Badge></td>
                    <td>{a.to - a.from + 1}</td><td>[{a.from}, {a.to}] {a.active ? '' : '(released)'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>
        )
      })}
    </div>
  )
}
