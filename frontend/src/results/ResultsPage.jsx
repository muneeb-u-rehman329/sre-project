import { useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api } from '../api'
import { Badge, Button, Card, Empty, ErrorBox, Field, JsonView, Stat } from '../components/ui'
import { ago, int, num, pct, pval, signedPct, when } from '../format'
import { useApi } from '../hooks'
import { BanditChart, EffectChart, HistoryChart } from './charts'

const DECISIONS = {
  investigate_srm: ['Investigate the sample ratio mismatch', 'red'],
  stop_guardrail_breached: ['Stop: a guardrail is breached', 'red'],
  keep_control: ['Keep control', 'amber'],
  keep_running: ['Keep running', 'blue'],
  no_significant_difference: ['No significant difference', 'gray'],
  waiting_for_data: ['Waiting for the first computation', 'gray'],
}

function decisionLabel(d) {
  if (!d) return ['—', 'gray']
  if (d.startsWith('ship:')) return [`Ship ${d.slice(5)}`, 'green']
  if (d.startsWith('leading:')) return [`Bandit: ${d.slice(8)} is leading`, 'purple']
  return DECISIONS[d] || [d, 'gray']
}

function SrmPanel({ srm, status }) {
  if (!srm) return null
  const bad = srm.ok === false
  const variants = Object.keys(srm.observed || {})
  const total = variants.reduce((a, v) => a + (srm.observed[v] || 0), 0)
  return (
    <Card title="Sample ratio check" className={bad ? 'card-red' : ''}
          actions={<Badge tone={bad ? 'red' : 'green'}>{bad ? 'SRM DETECTED' : 'OK'}</Badge>}>
      <div className="stats">
        <Stat label="χ² p-value" value={pval(srm.pValue)} hint="alert below 0.001" tone={bad ? 'red' : ''} />
        <Stat label="χ²" value={num(srm.chi2, 2)} />
        <Stat label="Exposed users" value={int(total)} />
      </div>
      <table className="table compact">
        <thead><tr><th>Variant</th><th>Observed</th><th>Expected</th><th>Share</th></tr></thead>
        <tbody>
          {variants.map((v) => (
            <tr key={v}><td>{v}</td><td>{int(srm.observed[v])}</td><td>{int(srm.expected?.[v])}</td><td>{pct(srm.observed[v] / (total || 1), 2)}</td></tr>
          ))}
        </tbody>
      </table>
      {srm.skipped && <p className="muted small">{String(srm.skipped)}</p>}
      {srm.breakdown?.length > 0 && (
        <>
          <h4>Where did users go missing? Segments ranked by mismatch</h4>
          <table className="table compact">
            <thead><tr><th>Segment</th><th>Users</th><th>p-value</th><th>Observed share</th><th>Expected share</th></tr></thead>
            <tbody>
              {srm.breakdown.map((b, i) => (
                <tr key={i} className={b.pValue < 0.001 ? 'row-bad' : ''}>
                  <td><strong>{b.dimension}</strong> = {b.value}</td><td>{int(b.users)}</td><td>{pval(b.pValue)}</td>
                  <td className="small">{Object.entries(b.observedShare || {}).map(([k, v]) => `${k} ${pct(v, 1)}`).join(' · ')}</td>
                  <td className="small">{Object.entries(b.expectedShare || {}).map(([k, v]) => `${k} ${pct(v, 1)}`).join(' · ')}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      {status === 'SRM_DETECTED' && <p className="muted small">Results stay hidden until the cause is fixed: every metric is untrustworthy when the split is wrong.</p>}
    </Card>
  )
}

function MetricCard({ m, bandit, testType }) {
  const [view, setView] = useState('both')
  const increase = m.direction !== 'decrease'
  return (
    <Card title={<>{m.metric} <span className="muted small">{m.kind.toLowerCase()} · {m.role.toLowerCase()} · {increase ? 'higher is better' : 'lower is better'}</span></>}
          actions={!bandit && (
            <div className="seg">
              {['both', 'frequentist', 'bayesian'].map((v) => <button key={v} className={view === v ? 'on' : ''} onClick={() => setView(v)}>{v}</button>)}
            </div>
          )}>
      <table className="table compact">
        <thead><tr><th>Variant</th><th>Users</th><th>Mean</th></tr></thead>
        <tbody>{m.variants.map((v) => <tr key={v.variant}><td>{v.variant}{v.isControl ? ' (control)' : ''}</td><td>{int(v.n)}</td><td>{num(v.mean, 4)}</td></tr>)}</tbody>
      </table>
      {!bandit && <EffectChart comparisons={m.comparisons} higherIsBetter={increase} />}
      <div className={view === 'both' && !bandit ? 'grid2' : ''}>
        {(view !== 'bayesian' && !bandit) && (
          <div>
            <h4>Frequentist <span className="muted small">{m.method}</span></h4>
            <table className="table compact">
              <thead><tr><th>Variant</th><th>Relative effect</th><th>{testType === 'sequential' ? 'Confidence sequence' : '95% CI'}</th><th>p</th><th>p adj.</th><th>CUPED</th></tr></thead>
              <tbody>
                {m.comparisons.map((c) => (
                  <tr key={c.variant} className={c.significant ? 'row-sig' : ''}>
                    <td>{c.variant} {c.significant && <Badge tone="green">significant</Badge>}</td>
                    <td>{signedPct(c.relativeEffect, 2)}</td>
                    <td>{c.ci ? `[${signedPct(c.ci[0], 2)}, ${signedPct(c.ci[1], 2)}]` : '—'}</td>
                    <td>{pval(c.pValue)}</td>
                    <td>{pval(c.pValueAdjusted)}</td>
                    <td title={`Var raw ${num(c.varRaw, 4)} → adjusted ${num(c.varAdjusted, 4)}. The users needed for the same power scale with the variance.`}>
                      {c.varianceReduction != null ? (
                        <>−{pct(c.varianceReduction, 1)} var
                          {c.varianceReduction > 0.005 && <div className="muted small">≈ {pct(c.varianceReduction, 0)} fewer users needed</div>}</>
                      ) : '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {m.comparisons[0]?.sequential && (
              <p className="muted small">Always-valid p-value after {m.comparisons[0].sequential.looks} looks (mSPRT, τ² = {num(m.comparisons[0].sequential.tau2, 6)}). Safe to read at any time.</p>
            )}
          </div>
        )}
        {(view !== 'frequentist' || bandit) && (
          <div>
            <h4>Bayesian <span className="muted small">{m.comparisons[0]?.bayes?.model}</span></h4>
            <table className="table compact">
              <thead><tr><th>Variant</th><th>P(better than control)</th><th>Effect (posterior)</th><th>95% credible</th><th>Expected loss</th></tr></thead>
              <tbody>
                {m.comparisons.map((c) => (
                  <tr key={c.variant}>
                    <td>{c.variant}</td>
                    <td><strong>{pct(c.bayes?.prob_treatment_better, 1)}</strong></td>
                    <td>{c.bayes?.rel_effect_mean != null ? signedPct(c.bayes.rel_effect_mean, 2) : num(c.bayes?.effect_mean, 4)}</td>
                    <td>{c.bayes?.rel_ci_low != null ? `[${signedPct(c.bayes.rel_ci_low, 2)}, ${signedPct(c.bayes.rel_ci_high, 2)}]`
                      : c.bayes ? `[${num(c.bayes.ci_low, 4)}, ${num(c.bayes.ci_high, 4)}]` : '—'}</td>
                    <td>{num(c.bayes?.expected_loss_treatment, 5)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="muted small">Rule: ship when P(better) &gt; 95%. The posterior is valid at any time, but peeking still inflates the error rate (see Simulations).</p>
          </div>
        )}
      </div>
    </Card>
  )
}

function Guardrails({ items }) {
  if (!items?.length) return null
  return (
    <Card title="Guardrails">
      <table className="table compact">
        <thead><tr><th>Metric</th><th>Variant</th><th>Status</th><th>Relative effect</th><th>Harm lower bound</th><th>Limit</th><th>Users (c / t)</th><th>Action</th></tr></thead>
        <tbody>
          {items.map((g, i) => (
            <tr key={i} className={g.breached ? 'row-bad' : ''}>
              <td>{g.metric}</td><td>{g.variant}</td><td><Badge>{g.status}</Badge></td>
              <td>{signedPct(g.relativeEffect, 2)}</td><td>{signedPct(g.harmLowerBound, 2)}</td>
              <td>{pct(g.limit, 1)} worse</td><td>{int(g.nControl)} / {int(g.nTreatment)} (min {int(g.minSamples)})</td><td>{g.action}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="muted small">One-sided sequential test at a stricter level (α = {items[0]?.alpha}). A guardrail can fire only after min samples per arm.</p>
    </Card>
  )
}

function DataQuality({ dq, computedAt, dataCutoff }) {
  if (!dq) return null
  return (
    <Card title="Data quality">
      <div className="stats">
        <Stat label="Unique events" value={int(dq.uniqueEvents)} hint="duplicates removed by event id" />
        <Stat label="Late events excluded" value={int(dq.lateExcluded)} hint="arrived more than the late limit after they happened" />
        <Stat label="After data cutoff" value={int(dq.afterCutoff)} />
        <Stat label="Data up to" value={dataCutoff ? ago(dataCutoff) : '—'} hint={`computed ${ago(computedAt)}`} />
      </div>
      {dq.unknownVariants && <p className="alert amber">Exposures for unknown variants: {JSON.stringify(dq.unknownVariants)}</p>}
    </Card>
  )
}

function Assignment({ id }) {
  const [uid, setUid] = useState('u-42')
  const [res, setRes] = useState(null)
  const [error, setError] = useState(null)
  const look = async () => {
    setError(null)
    try { setRes(await api(`/api/experiments/${id}/assignment`, { query: { user_id: uid } })) } catch (e) { setError(e) }
  }
  return (
    <Card title="Assignment lookup">
      <p className="muted small">Assignment is a pure function of hash(salt + user id), shown next to what the exposure log recorded.</p>
      <div className="row">
        <Field label="User id"><input value={uid} onChange={(e) => setUid(e.target.value)} /></Field>
        <Button onClick={look}>Look up</Button>
      </div>
      <ErrorBox error={error} />
      {res && (
        <div className="grid2">
          <div><h4>Computed now</h4><JsonView value={res.computed} /></div>
          <div><h4>Recorded (first exposure)</h4><JsonView value={res.recorded} /></div>
        </div>
      )}
    </Card>
  )
}

export default function ResultsPage() {
  const { id } = useParams()
  const exp = useApi(`/api/experiments/${id}`, { poll: 10000 })
  const res = useApi(`/api/experiments/${id}/results`, { poll: 10000 })
  const hist = useApi(`/api/experiments/${id}/results/history`, { poll: 20000 })
  const [error, setError] = useState(null)
  const [flash, setFlash] = useState(null)
  const [traffic, setTraffic] = useState('')

  const act = async (action) => {
    setError(null)
    const reason = window.prompt(`Reason to ${action} this experiment:`, '')
    if (reason === null) return
    try {
      await api(`/api/experiments/${id}/${action}`, { method: 'POST', query: { reason } })
      setFlash(`${action} done`)
      exp.reload(); res.reload()
    } catch (e) { setError(e) }
  }
  const compute = async () => {
    setError(null)
    try {
      await api(`/api/experiments/${id}/compute`, { method: 'POST' })
      setFlash('Computation requested — results refresh in a few seconds.')
      setTimeout(() => { res.reload(); hist.reload() }, 4000)
    } catch (e) { setError(e) }
  }
  const ramp = async () => {
    setError(null)
    try {
      await api(`/api/experiments/${id}`, { method: 'PATCH', body: { trafficPct: Number(traffic), reason: 'traffic ramp' } })
      setFlash(`Traffic set to ${traffic}% (users already in stay in)`)
      exp.reload()
    } catch (e) { setError(e) }
  }

  const e = exp.data
  const r = res.data
  const [label, tone] = decisionLabel(r?.decision)
  const firstTreatment = e?.variants.find((v) => !v.isControl)?.key
  const isBandit = e?.mode === 'bandit'
  return (
    <div className="page">
      <p><Link to="/experiments">← Experiments</Link></p>
      <ErrorBox error={exp.error || res.error || error} />
      {flash && <div className="alert green" onClick={() => setFlash(null)}>{flash}</div>}
      {e && (
        <>
          <div className="page-head">
            <div>
              <h1>{e.key} <span className="muted small">{e.id}</span> <Badge>{e.status}</Badge> <Badge>{e.health || 'HEALTHY'}</Badge> {isBandit && <Badge tone="purple">bandit</Badge>}</h1>
              <p className="muted">{e.hypothesis}</p>
            </div>
            <div className="row">
              {e.status === 'DRAFT' && <Button tone="primary" onClick={() => act('start')}>Start</Button>}
              {e.status === 'RUNNING' && <Button onClick={() => act('pause')}>Pause</Button>}
              {e.status === 'PAUSED' && <Button onClick={() => act('resume')}>Resume</Button>}
              {['RUNNING', 'PAUSED'].includes(e.status) && <Button tone="danger" onClick={() => act('stop')}>Stop</Button>}
              <Button onClick={compute}>Compute now</Button>
            </div>
          </div>
          <div className="stats">
            <Stat label="Recommendation" value={<Badge tone={tone}>{label}</Badge>} hint={r?.isFinal ? 'final result (frozen)' : r?.computedAt ? `updated ${ago(r.computedAt)}` : ''} />
            <Stat label="Flag · layer" value={`${e.flag} · ${e.layer}`} hint={e.bucketRange ? `buckets ${e.bucketRange[0]}–${e.bucketRange[1]}${e.bucketRangeActive ? '' : ' (released)'}` : ''} />
            <Stat label="Traffic" value={`${e.trafficPct}%`} hint={e.variants.map((v) => `${v.key} ${(v.allocationBp / 100).toFixed(1)}%`).join(' · ')} />
            <Stat label="Test" value={`${e.test.type}${e.test.cuped ? ' + CUPED' : ''}`} hint={`α ${e.test.alpha} · MDE ${pct(e.test.mde, 0)} · ${e.test.correction}`} />
            <Stat label="Started" value={ago(e.startAt)} hint={when(e.startAt)} />
          </div>
          {r?.warnings?.length > 0 && <div className="alert amber">{r.warnings.map((w, i) => <div key={i}>{w}</div>)}</div>}
          {r?.hiddenReason && <div className="alert red"><strong>Results hidden.</strong> {r.hiddenReason}</div>}
          <SrmPanel srm={r?.health?.srm} status={e.health} />
          {isBandit && r?.bandit && (
            <Card title="Bandit allocation (Thompson sampling, 5% floor)">
              <p className="alert amber">{r.bandit.note}</p>
              <table className="table compact">
                <thead><tr><th>Variant</th><th>P(best)</th><th>Allocation</th><th>Users</th><th>Conversions</th><th>Posterior mean</th></tr></thead>
                <tbody>
                  {Object.keys(r.bandit.probBest).map((v) => (
                    <tr key={v}><td>{v}</td><td>{pct(r.bandit.probBest[v], 1)}</td><td>{pct((r.bandit.allocationBp?.[v] ?? 0) / 10000, 1)}</td>
                      <td>{int(r.bandit.users?.[v])}</td><td>{int(r.bandit.conversions?.[v])}</td><td>{pct(r.bandit.posteriorMean?.[v], 2)}</td></tr>
                  ))}
                </tbody>
              </table>
              <p className="muted small">Estimated regret so far: {num(r.bandit.estimatedRegret, 1)} conversions.</p>
              <BanditChart history={hist.data || []} variants={e.variants.map((v) => v.key)} />
            </Card>
          )}
          {r && r.metrics.length === 0 && !r.hiddenReason && <Card><Empty>No results yet. The stats service computes every running experiment on a schedule; press “Compute now” to run it immediately.</Empty></Card>}
          {r?.metrics.map((m) => <MetricCard key={m.metric} m={m} bandit={isBandit} testType={r.testType} />)}
          <Guardrails items={r?.health?.guardrails} />
          {!isBandit && hist.data?.length > 0 && firstTreatment && (
            <Card title={`Primary metric over time (${firstTreatment} vs control)`}>
              <HistoryChart history={hist.data} variant={firstTreatment} />
            </Card>
          )}
          <DataQuality dq={r?.health?.dataQuality} computedAt={r?.computedAt} dataCutoff={r?.dataCutoff} />
          <div className="grid2">
            <Assignment id={id} />
            <Card title="Ramp traffic">
              <p className="muted small">Widening the bucket range at its edge keeps every user who is already in.</p>
              <div className="row">
                <Field label="Traffic %"><input type="number" value={traffic} placeholder={String(e.trafficPct)} onChange={(ev) => setTraffic(ev.target.value)} /></Field>
                <Button onClick={ramp} disabled={!traffic}>Apply</Button>
              </div>
            </Card>
          </div>
        </>
      )}
    </div>
  )
}
