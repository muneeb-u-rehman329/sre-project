import { useState } from 'react'
import {
  Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ReferenceArea, ReferenceLine, ResponsiveContainer,
  Scatter, ScatterChart, Tooltip, XAxis, YAxis,
} from 'recharts'
import { api } from '../api'
import { Button, Card, ErrorBox, Field, Stat } from '../components/ui'
import { int, num, pct } from '../format'

function useSim(kind) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const [took, setTook] = useState(null)
  const run = async (body) => {
    setError(null); setBusy(true)
    const t0 = performance.now()
    try { setData(await api(`/api/simulations/${kind}`, { method: 'POST', body })); setTook((performance.now() - t0) / 1000) } catch (e) { setError(e) } finally { setBusy(false) }
  }
  return { data, error, busy, took, run }
}

const rangeText = (r) => (r ? `${pct(r[0], 1)} – ${pct(r[1], 1)}` : '')

function AA() {
  const sim = useSim('aa')
  const [form, setForm] = useState({ runs: 1000, nPerArm: 2000, dist: 'normal', days: 20, perDay: 400 })
  const d = sim.data
  const rates = d && [
    { name: 'Fixed t-test, one look', rate: d.fixed.rate * 100, range: d.fixed.expected_range },
    { name: 'Naive t-test, daily peeking', rate: d.naivePeeking.rate * 100 },
    { name: 'Sequential (mSPRT), daily peeking', rate: d.sequentialPeeking.rate * 100 },
  ]
  const expectedPerBin = d ? d.fixed.runs / d.fixed.histogram.length : 0
  return (
    <Card title="A/A tests: is the engine honest?">
      <p className="muted">Both groups come from the same distribution, so every “significant” result is a false positive. Expect about 5%, and 36–64 of 1,000 runs.</p>
      <div className="row">
        <Field label="Runs"><input type="number" value={form.runs} onChange={(e) => setForm({ ...form, runs: e.target.value })} /></Field>
        <Field label="Users per arm"><input type="number" value={form.nPerArm} onChange={(e) => setForm({ ...form, nPerArm: e.target.value })} /></Field>
        <Field label="Distribution"><select value={form.dist} onChange={(e) => setForm({ ...form, dist: e.target.value })}><option value="normal">normal</option><option value="revenue">skewed revenue</option><option value="conversion">5% conversion</option></select></Field>
        <Field label="Peeking days"><input type="number" value={form.days} onChange={(e) => setForm({ ...form, days: e.target.value })} /></Field>
        <Field label="Users per arm per day"><input type="number" value={form.perDay} onChange={(e) => setForm({ ...form, perDay: e.target.value })} /></Field>
        <Button tone="primary" disabled={sim.busy} onClick={() => sim.run({ runs: Number(form.runs), nPerArm: Number(form.nPerArm), dist: form.dist, days: Number(form.days), perDay: Number(form.perDay) })}>
          {sim.busy ? 'Running…' : 'Run'}
        </Button>
      </div>
      <ErrorBox error={sim.error} />
      {d && (
        <>
          <div className="stats">
            <Stat label="Fixed, one look" value={`${int(d.fixed.false_positives)} / ${int(d.fixed.runs)} = ${pct(d.fixed.rate, 1)}`} hint={`95% range ${rangeText(d.fixed.expected_range)}`} tone={d.fixed.within_expected ? 'green' : 'red'} />
            <Stat label="Naive peeking" value={pct(d.naivePeeking.rate, 1)} hint={`${d.naivePeeking.false_positives} of ${d.naivePeeking.runs} ever crossed p < 0.05`} tone="red" />
            <Stat label="Sequential peeking" value={pct(d.sequentialPeeking.rate, 1)} hint="always-valid p-value: at or below 5%" tone={d.sequentialPeeking.rate <= 0.06 ? 'green' : 'red'} />
            <Stat label="Took" value={`${num(sim.took, 1)} s`} />
          </div>
          <div className="grid3">
            <div>
              <h4>False-positive rate</h4>
              <ResponsiveContainer width="100%" height={240}>
                <BarChart data={rates} margin={{ top: 10, right: 10 }}>
                  <CartesianGrid strokeDasharray="3 3" />
                  <XAxis dataKey="name" tick={{ fontSize: 11 }} interval={0} />
                  <YAxis tickFormatter={(v) => `${v}%`} />
                  <Tooltip formatter={(v) => `${Number(v).toFixed(1)}%`} />
                  <ReferenceArea y1={d.fixed.expected_range[0] * 100} y2={d.fixed.expected_range[1] * 100} fill="#16a34a" fillOpacity={0.12} />
                  <ReferenceLine y={5} stroke="#16a34a" strokeDasharray="4 4" label={{ value: 'α = 5%', position: 'right', fontSize: 11 }} />
                  <Bar dataKey="rate" fill="#2563eb" isAnimationActive={false} />
                </BarChart>
              </ResponsiveContainer>
            </div>
            <div>
              <h4>p-value histogram (should be flat)</h4>
              <ResponsiveContainer width="100%" height={240}>
                <BarChart data={d.fixed.histogram.map((b) => ({ bin: b.from.toFixed(2), count: b.count }))} margin={{ top: 10, right: 10 }}>
                  <CartesianGrid strokeDasharray="3 3" />
                  <XAxis dataKey="bin" tick={{ fontSize: 10 }} />
                  <YAxis />
                  <Tooltip />
                  <ReferenceLine y={expectedPerBin} stroke="#dc2626" strokeDasharray="4 4" />
                  <Bar dataKey="count" fill="#9333ea" isAnimationActive={false} />
                </BarChart>
              </ResponsiveContainer>
            </div>
            <div>
              <h4>QQ plot against uniform</h4>
              <ResponsiveContainer width="100%" height={240}>
                <ScatterChart margin={{ top: 10, right: 10 }}>
                  <CartesianGrid strokeDasharray="3 3" />
                  <XAxis type="number" dataKey="expected" domain={[0, 1]} name="expected" />
                  <YAxis type="number" dataKey="observed" domain={[0, 1]} name="observed" />
                  <ReferenceLine segment={[{ x: 0, y: 0 }, { x: 1, y: 1 }]} stroke="#dc2626" />
                  <Scatter data={d.fixed.qq} fill="#2563eb" isAnimationActive={false} />
                </ScatterChart>
              </ResponsiveContainer>
            </div>
          </div>
        </>
      )}
    </Card>
  )
}

function Cuped() {
  const sim = useSim('cuped')
  const d = sim.data
  return (
    <Card title="CUPED: measured variance reduction" actions={<Button tone="primary" disabled={sim.busy} onClick={() => sim.run({ runs: 200 })}>{sim.busy ? 'Running…' : 'Run'}</Button>}>
      <p className="muted">Pre-period value X correlates with the outcome Y at ρ. Theory: variance falls by ρ²; required sample size falls by the same share.</p>
      <ErrorBox error={sim.error} />
      {d && (
        <div className="grid2">
          <table className="table compact">
            <thead><tr><th>ρ</th><th>Theory (ρ²)</th><th>Measured</th><th>± sd</th><th>Fewer users needed</th></tr></thead>
            <tbody>{d.sweep.map((r) => (
              <tr key={r.rho}><td>{r.rho}</td><td>{pct(r.theory_reduction, 0)}</td><td><strong>{pct(r.measured_reduction, 1)}</strong></td><td>{pct(r.measured_sd, 1)}</td><td>{pct(r.sample_size_saving, 1)}</td></tr>
            ))}</tbody>
          </table>
          <ResponsiveContainer width="100%" height={220}>
            <BarChart data={d.sweep.map((r) => ({ rho: `ρ=${r.rho}`, theory: r.theory_reduction * 100, measured: r.measured_reduction * 100 }))}>
              <CartesianGrid strokeDasharray="3 3" /><XAxis dataKey="rho" /><YAxis tickFormatter={(v) => `${v}%`} /><Tooltip formatter={(v) => `${Number(v).toFixed(1)}%`} /><Legend />
              <Bar dataKey="theory" fill="#94a3b8" isAnimationActive={false} /><Bar dataKey="measured" fill="#16a34a" isAnimationActive={false} />
            </BarChart>
          </ResponsiveContainer>
          <p>A/A false-positive rate with CUPED on: <strong>{pct(d.aa.rate, 1)}</strong> ({d.aa.false_positives} of {d.aa.runs}; expected {rangeText(d.aa.expected_range)}). CUPED does not inflate errors.</p>
        </div>
      )}
    </Card>
  )
}

function Bayes() {
  const sim = useSim('bayes')
  const d = sim.data
  return (
    <Card title="Bayesian vs frequentist" actions={<Button tone="primary" disabled={sim.busy} onClick={() => sim.run({ runs: 1000, days: 20, perDay: 400 })}>{sim.busy ? 'Running…' : 'Run'}</Button>}>
      <ErrorBox error={sim.error} />
      {d && (
        <div className="stats">
          <Stat label="Decision agreement" value={pct(d.agreement.agreement_rate, 1)} hint={`${d.agreement.experiments} experiments: both ship ${d.agreement.both_ship}, both hold ${d.agreement.both_hold}`} />
          <Stat label="Only frequentist ships" value={int(d.agreement.only_frequentist)} />
          <Stat label="Only Bayesian ships" value={int(d.agreement.only_bayesian)} />
          <Stat label="“Stop when P(win) > 95%” with daily peeking" value={pct(d.bayesPeeking.rate, 1)} hint="false positives in A/A: the Bayesian rule does not fix peeking by itself" tone="red" />
        </div>
      )}
    </Card>
  )
}

function Bandit() {
  const sim = useSim('bandit')
  const d = sim.data
  const rows = d ? d.thompson.best_arm_share.map(([users, share], i) => ({ users, thompson: share * 100, fixed: (d.fixed.best_arm_share[i]?.[1] ?? 1 / 3) * 100 })) : []
  return (
    <Card title="Multi-armed bandit: Thompson sampling vs fixed split" actions={<Button tone="primary" disabled={sim.busy} onClick={() => sim.run({})}>{sim.busy ? 'Running…' : 'Run'}</Button>}>
      <p className="muted">3 arms converting at 5.0%, 5.5% and 6.5%, 100,000 users, 5% floor per arm.</p>
      <ErrorBox error={sim.error} />
      {d && (
        <>
          <div className="stats">
            <Stat label="Fixed 33/33/33 conversions" value={int(d.fixed.conversions)} hint={`regret ${num(d.fixed.expected_regret, 0)}`} />
            <Stat label="Thompson conversions" value={int(d.thompson.conversions)} hint={`regret ${num(d.thompson.expected_regret, 0)}`} tone="green" />
            <Stat label="Extra conversions" value={`+${int(d.extra_conversions)}`} />
          </div>
          <ResponsiveContainer width="100%" height={260}>
            <LineChart data={rows} margin={{ top: 10, right: 10 }}>
              <CartesianGrid strokeDasharray="3 3" />
              <XAxis dataKey="users" tickFormatter={(v) => `${Math.round(v / 1000)}k`} />
              <YAxis domain={[0, 100]} tickFormatter={(v) => `${v}%`} />
              <Tooltip formatter={(v) => `${Number(v).toFixed(1)}%`} labelFormatter={(v) => `${int(v)} users`} />
              <Legend />
              <Line dataKey="thompson" name="Thompson: share to best arm" stroke="#16a34a" dot={false} isAnimationActive={false} />
              <Line dataKey="fixed" name="Fixed split" stroke="#94a3b8" dot={false} isAnimationActive={false} />
            </LineChart>
          </ResponsiveContainer>
        </>
      )}
    </Card>
  )
}

function PowerAndSrm() {
  const power = useSim('power')
  const srm = useSim('srm')
  return (
    <div className="grid2">
      <Card title="Power check" actions={<Button tone="primary" disabled={power.busy} onClick={() => power.run({ runs: 500 })}>{power.busy ? 'Running…' : 'Run'}</Button>}>
        <p className="muted">A real 5% lift is injected; the test should detect it at the planned power.</p>
        <ErrorBox error={power.error} />
        {power.data && <div className="stats">
          <Stat label="Detected" value={pct(power.data.rate, 1)} hint={`${power.data.detected} of ${power.data.runs}`} />
          <Stat label="Expected power" value={pct(power.data.expected_power, 1)} hint={`n = ${int(power.data.n_per_arm)} per arm`} />
        </div>}
      </Card>
      <Card title="SRM false alarms" actions={<Button tone="primary" disabled={srm.busy} onClick={() => srm.run({ runs: 1000 })}>{srm.busy ? 'Running…' : 'Run'}</Button>}>
        <p className="muted">1,000 healthy experiments: the χ² check at p &lt; 0.001 should alert on about 0.1%.</p>
        <ErrorBox error={srm.error} />
        {srm.data && <div className="stats">
          <Stat label="Alerts" value={`${srm.data.alerts} / ${srm.data.runs}`} hint={`rate ${pct(srm.data.rate, 2)} · expected ${rangeText(srm.data.expected_range)}`} />
        </div>}
      </Card>
    </div>
  )
}

export default function SimulationsPage() {
  return (
    <div className="page">
      <h1>Simulations</h1>
      <p className="muted">The evidence behind the numbers: our own statistics code, run on synthetic data where the truth is known.</p>
      <AA />
      <Cuped />
      <Bayes />
      <Bandit />
      <PowerAndSrm />
    </div>
  )
}
