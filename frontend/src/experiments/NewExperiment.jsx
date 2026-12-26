import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api'
import { Button, Card, ErrorBox, Field } from '../components/ui'
import { useEnv } from '../env'
import { useApi } from '../hooks'

const blankVariant = (key, bp, isControl = false) => ({ key, allocationBp: bp, isControl })

export default function NewExperiment() {
  const { env } = useEnv()
  const nav = useNavigate()
  const flags = useApi('/api/flags', { query: { environment: env } }, [env])
  const metrics = useApi('/api/metrics', { query: { environment: env } }, [env])
  const layers = useApi('/api/layers', { query: { environment: env } }, [env])
  const [f, setF] = useState({
    key: '', flag: '', layer: '', trafficPct: 50, hypothesis: '', primaryMetric: '', secondaryMetrics: [],
    mode: 'ab', stickyHours: 24, srmAction: 'ALERT',
    test: { type: 'sequential', alpha: 0.05, cuped: true, mde: 0.05, prePeriodDays: 14, plannedSampleSize: '', correction: 'holm' },
  })
  const [variants, setVariants] = useState([blankVariant('control', 5000, true), blankVariant('treatment', 5000)])
  const [guardrails, setGuardrails] = useState([])
  const [error, setError] = useState(null)
  const set = (k, v) => setF((x) => ({ ...x, [k]: v }))
  const setTest = (k, v) => setF((x) => ({ ...x, test: { ...x.test, [k]: v } }))
  const total = variants.reduce((a, v) => a + Number(v.allocationBp || 0), 0)

  const submit = async (start) => {
    setError(null)
    const test = { ...f.test, alpha: Number(f.test.alpha), mde: Number(f.test.mde), prePeriodDays: Number(f.test.prePeriodDays) }
    if (test.plannedSampleSize) test.plannedSampleSize = Number(test.plannedSampleSize); else delete test.plannedSampleSize
    const body = {
      ...f, environment: env, trafficPct: Number(f.trafficPct), stickyHours: Number(f.stickyHours), test,
      variants: variants.map((v) => ({ ...v, allocationBp: Number(v.allocationBp) })),
      guardrails: guardrails.map((g) => ({ ...g, maxRelativeDrop: Number(g.maxRelativeDrop), minSamples: Number(g.minSamples) })),
    }
    try {
      const e = await api('/api/experiments', { method: 'POST', body })
      if (start) await api(`/api/experiments/${e.id}/start`, { method: 'POST', query: { reason: 'started from the dashboard' } })
      nav(`/experiments/${e.id}`)
    } catch (err) { setError(err) }
  }

  const metricOptions = (metrics.data || []).map((m) => <option key={m.key} value={m.key}>{m.key} ({m.kind.toLowerCase()})</option>)
  return (
    <div className="page narrow">
      <h1>New experiment <span className="muted">· {env}</span></h1>
      <Card title="Basics">
        <div className="grid2">
          <Field label="Key"><input value={f.key} onChange={(e) => set('key', e.target.value)} placeholder="checkout-v3" /></Field>
          <Field label="Flag">
            <select value={f.flag} onChange={(e) => set('flag', e.target.value)}>
              <option value="">choose a flag…</option>
              {(flags.data || []).map((x) => <option key={x.key}>{x.key}</option>)}
            </select>
          </Field>
          <Field label="Layer" hint="Experiments in one layer never share a user. Type a new name to create a layer.">
            <input list="layers" value={f.layer} onChange={(e) => set('layer', e.target.value)} />
            <datalist id="layers">{(layers.data || []).map((l) => <option key={l.key} value={l.key} />)}</datalist>
          </Field>
          <Field label="Traffic (% of the layer)"><input type="number" min="0.01" max="100" value={f.trafficPct} onChange={(e) => set('trafficPct', e.target.value)} /></Field>
        </div>
        <Field label="Hypothesis"><textarea rows={2} value={f.hypothesis} onChange={(e) => set('hypothesis', e.target.value)} /></Field>
      </Card>

      <Card title={`Variants (allocation in basis points, total ${total} / 10000)`}>
        {total !== 10000 && <div className="alert amber">Allocations must sum to 10,000 (100%). The API answers 422 otherwise.</div>}
        {variants.map((v, i) => (
          <div className="row" key={i}>
            <Field label="Key"><input value={v.key} onChange={(e) => setVariants(variants.map((x, j) => (j === i ? { ...x, key: e.target.value } : x)))} /></Field>
            <Field label="Allocation (bp)"><input type="number" value={v.allocationBp} onChange={(e) => setVariants(variants.map((x, j) => (j === i ? { ...x, allocationBp: e.target.value } : x)))} /></Field>
            <label className="check"><input type="radio" checked={v.isControl} onChange={() => setVariants(variants.map((x, j) => ({ ...x, isControl: j === i })))} /> control</label>
            {variants.length > 2 && <Button small onClick={() => setVariants(variants.filter((_, j) => j !== i))}>Remove</Button>}
          </div>
        ))}
        <Button small onClick={() => setVariants([...variants, blankVariant(`variant-${variants.length}`, 0)])}>Add variant</Button>
      </Card>

      <Card title="Metrics and guardrails">
        <div className="grid2">
          <Field label="Primary metric"><select value={f.primaryMetric} onChange={(e) => set('primaryMetric', e.target.value)}><option value="">choose…</option>{metricOptions}</select></Field>
          <Field label="Secondary metrics" hint="Holm or BH corrected">
            <select multiple value={f.secondaryMetrics} onChange={(e) => set('secondaryMetrics', [...e.target.selectedOptions].map((o) => o.value))}>{metricOptions}</select>
          </Field>
        </div>
        {guardrails.map((g, i) => (
          <div className="row" key={i}>
            <Field label="Guardrail metric"><select value={g.metric} onChange={(e) => setGuardrails(guardrails.map((x, j) => (j === i ? { ...x, metric: e.target.value } : x)))}><option value="">choose…</option>{metricOptions}</select></Field>
            <Field label="Max relative drop"><input type="number" step="0.01" value={g.maxRelativeDrop} onChange={(e) => setGuardrails(guardrails.map((x, j) => (j === i ? { ...x, maxRelativeDrop: e.target.value } : x)))} /></Field>
            <Field label="Min samples / arm"><input type="number" value={g.minSamples} onChange={(e) => setGuardrails(guardrails.map((x, j) => (j === i ? { ...x, minSamples: e.target.value } : x)))} /></Field>
            <Field label="Action"><select value={g.action} onChange={(e) => setGuardrails(guardrails.map((x, j) => (j === i ? { ...x, action: e.target.value } : x)))}><option>ALERT</option><option>AUTO_STOP</option></select></Field>
            <Button small onClick={() => setGuardrails(guardrails.filter((_, j) => j !== i))}>Remove</Button>
          </div>
        ))}
        <Button small onClick={() => setGuardrails([...guardrails, { metric: '', maxRelativeDrop: 0.05, minSamples: 1000, action: 'AUTO_STOP' }])}>Add guardrail</Button>
      </Card>

      <Card title="Statistics">
        <div className="grid3">
          <Field label="Mode"><select value={f.mode} onChange={(e) => set('mode', e.target.value)}><option value="ab">A/B test</option><option value="bandit">Multi-armed bandit (Thompson sampling)</option></select></Field>
          <Field label="Test type" hint="Sequential: look any time. Fixed: decide only at the planned sample size.">
            <select value={f.test.type} onChange={(e) => setTest('type', e.target.value)}><option value="sequential">sequential (mSPRT)</option><option value="fixed">fixed horizon</option></select></Field>
          <Field label="Alpha"><input type="number" step="0.01" value={f.test.alpha} onChange={(e) => setTest('alpha', e.target.value)} /></Field>
          <Field label="Minimum detectable effect (relative)" hint="Sets the mixing variance τ² of the sequential test"><input type="number" step="0.01" value={f.test.mde} onChange={(e) => setTest('mde', e.target.value)} /></Field>
          <Field label="Planned sample size / arm (fixed)"><input type="number" value={f.test.plannedSampleSize} onChange={(e) => setTest('plannedSampleSize', e.target.value)} /></Field>
          <Field label="Correction"><select value={f.test.correction} onChange={(e) => setTest('correction', e.target.value)}><option value="holm">Holm-Bonferroni</option><option value="bh">Benjamini-Hochberg</option></select></Field>
          <label className="check"><input type="checkbox" checked={f.test.cuped} onChange={(e) => setTest('cuped', e.target.checked)} /> CUPED variance reduction</label>
          <Field label="Pre-period days"><input type="number" value={f.test.prePeriodDays} onChange={(e) => setTest('prePeriodDays', e.target.value)} /></Field>
          <Field label="On sample ratio mismatch"><select value={f.srmAction} onChange={(e) => set('srmAction', e.target.value)}><option value="ALERT">alert</option><option value="PAUSE">pause</option></select></Field>
        </div>
      </Card>
      <ErrorBox error={error} />
      <div className="row">
        <Button onClick={() => submit(false)}>Save as draft</Button>
        <Button tone="primary" onClick={() => submit(true)}>Create and start</Button>
      </div>
    </div>
  )
}
