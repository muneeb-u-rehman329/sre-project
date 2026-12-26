import {
  Area, Bar, BarChart, CartesianGrid, ComposedChart, Legend, Line, LineChart, ReferenceLine,
  ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts'
import { signedPct } from '../format'

export const COLORS = ['#2563eb', '#16a34a', '#d97706', '#9333ea', '#dc2626', '#0891b2']

// Forest plot: relative effect and its interval per treatment, with the zero line.
export function EffectChart({ comparisons, higherIsBetter = true }) {
  const rows = comparisons
    .filter((c) => c.ci && c.ci[0] !== null && c.ci[1] !== null)
    .map((c) => ({ variant: c.variant, range: [c.ci[0] * 100, c.ci[1] * 100], effect: (c.relativeEffect ?? 0) * 100,
      good: (c.relativeEffect ?? 0) > 0 === higherIsBetter, significant: c.significant }))
  if (!rows.length) return null
  const ext = Math.max(1, ...rows.flatMap((r) => [Math.abs(r.range[0]), Math.abs(r.range[1])])) * 1.15
  const Shape = (props) => {
    const { x, y, width, height, payload } = props
    const lo = payload.range[0]
    const hi = payload.range[1]
    const px = hi === lo ? x : x + (width * (payload.effect - lo)) / (hi - lo)
    const color = payload.significant ? (payload.good ? '#16a34a' : '#dc2626') : '#64748b'
    return (
      <g>
        <rect x={x} y={y + height * 0.3} width={Math.max(width, 1)} height={height * 0.4} rx={3} fill={color} opacity={0.35} />
        <rect x={px - 2} y={y + height * 0.15} width={4} height={height * 0.7} fill={color} />
      </g>
    )
  }
  return (
    <ResponsiveContainer width="100%" height={40 + rows.length * 44}>
      <BarChart data={rows} layout="vertical" margin={{ left: 10, right: 24, top: 8, bottom: 8 }}>
        <CartesianGrid horizontal={false} strokeDasharray="3 3" />
        <XAxis type="number" domain={[-ext, ext]} tickFormatter={(v) => `${v.toFixed(1)}%`} />
        <YAxis type="category" dataKey="variant" width={110} />
        <ReferenceLine x={0} stroke="#0f172a" />
        <Tooltip formatter={(v, n, p) => [`${signedPct(p.payload.effect / 100, 2)}  [${p.payload.range.map((x) => x.toFixed(2)).join('%, ')}%]`, 'relative effect']} />
        <Bar dataKey="range" shape={<Shape />} isAnimationActive={false} />
      </BarChart>
    </ResponsiveContainer>
  )
}

// Relative effect over computation runs with its interval (a confidence sequence
// for sequential tests), plus the p-value on a log scale.
export function HistoryChart({ history, variant }) {
  const rows = history.map((h) => {
    const v = h.variants.find((x) => x.variant === variant) || {}
    return {
      t: new Date(h.computedAt).toLocaleTimeString(),
      effect: v.relativeEffect != null ? v.relativeEffect * 100 : null,
      band: v.ci && v.ci[0] != null ? [v.ci[0] * 100, v.ci[1] * 100] : null,
      p: v.pValue != null ? Math.max(v.pValue, 1e-6) : null,
      probBetter: v.probBetter != null ? v.probBetter * 100 : null,
    }
  })
  if (!rows.length) return null
  return (
    <div className="grid2">
      <ResponsiveContainer width="100%" height={220}>
        <ComposedChart data={rows} margin={{ left: 0, right: 10, top: 10 }}>
          <CartesianGrid strokeDasharray="3 3" />
          <XAxis dataKey="t" minTickGap={30} />
          <YAxis tickFormatter={(v) => `${v.toFixed(0)}%`} />
          <Tooltip formatter={(v) => (Array.isArray(v) ? v.map((x) => `${x.toFixed(2)}%`).join(' … ') : `${Number(v).toFixed(2)}%`)} />
          <ReferenceLine y={0} stroke="#0f172a" />
          <Area dataKey="band" stroke="none" fill="#2563eb" fillOpacity={0.15} name="interval" isAnimationActive={false} />
          <Line dataKey="effect" stroke="#2563eb" dot={false} name="relative effect" isAnimationActive={false} />
        </ComposedChart>
      </ResponsiveContainer>
      <ResponsiveContainer width="100%" height={220}>
        <LineChart data={rows} margin={{ left: 0, right: 10, top: 10 }}>
          <CartesianGrid strokeDasharray="3 3" />
          <XAxis dataKey="t" minTickGap={30} />
          <YAxis yAxisId="p" scale="log" domain={[1e-6, 1]} tickFormatter={(v) => v.toExponential(0)} allowDataOverflow />
          <YAxis yAxisId="b" orientation="right" domain={[0, 100]} tickFormatter={(v) => `${v}%`} />
          <Tooltip />
          <Legend />
          <ReferenceLine yAxisId="p" y={0.05} stroke="#dc2626" strokeDasharray="4 4" />
          <Line yAxisId="p" dataKey="p" stroke="#9333ea" dot={false} name="p-value" isAnimationActive={false} />
          <Line yAxisId="b" dataKey="probBetter" stroke="#16a34a" dot={false} name="P(treatment better)" isAnimationActive={false} />
        </LineChart>
      </ResponsiveContainer>
    </div>
  )
}

export function BanditChart({ history, variants }) {
  const rows = history.filter((h) => h.bandit).map((h) => ({
    t: new Date(h.computedAt).toLocaleTimeString(),
    ...Object.fromEntries(variants.map((v) => [v, (h.bandit[v] ?? 0) / 100])),
  }))
  if (!rows.length) return <p className="muted">Allocations appear after the first computation run.</p>
  return (
    <ResponsiveContainer width="100%" height={240}>
      <ComposedChart data={rows} margin={{ left: 0, right: 10, top: 10 }}>
        <CartesianGrid strokeDasharray="3 3" />
        <XAxis dataKey="t" minTickGap={30} />
        <YAxis domain={[0, 100]} tickFormatter={(v) => `${v}%`} />
        <Tooltip formatter={(v) => `${Number(v).toFixed(1)}%`} />
        <Legend />
        {variants.map((v, i) => (
          <Area key={v} type="stepAfter" dataKey={v} stackId="a" stroke={COLORS[i % COLORS.length]}
                fill={COLORS[i % COLORS.length]} fillOpacity={0.5} isAnimationActive={false} />
        ))}
      </ComposedChart>
    </ResponsiveContainer>
  )
}
