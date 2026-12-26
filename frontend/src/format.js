export const pct = (x, digits = 1) => (x === null || x === undefined || Number.isNaN(x) ? '—' : `${(x * 100).toFixed(digits)}%`)
export const signedPct = (x, digits = 1) => (x === null || x === undefined ? '—' : `${x > 0 ? '+' : ''}${(x * 100).toFixed(digits)}%`)
export const num = (x, digits = 2) => {
  if (x === null || x === undefined || Number.isNaN(x)) return '—'
  const a = Math.abs(x)
  if (a !== 0 && (a < 0.001 || a >= 1e6)) return x.toExponential(2)
  return x.toLocaleString(undefined, { maximumFractionDigits: digits })
}
export const int = (x) => (x === null || x === undefined ? '—' : Math.round(x).toLocaleString())
export const pval = (p) => (p === null || p === undefined ? '—' : p < 0.0001 ? '<0.0001' : p.toFixed(4))
export const when = (iso) => (iso ? new Date(iso).toLocaleString() : '—')
export const ago = (iso) => {
  if (!iso) return '—'
  const s = Math.round((Date.now() - new Date(iso).getTime()) / 1000)
  if (s < 60) return `${s}s ago`
  if (s < 3600) return `${Math.round(s / 60)} min ago`
  if (s < 86400) return `${Math.round(s / 3600)} h ago`
  return `${Math.round(s / 86400)} d ago`
}
export const json = (v) => JSON.stringify(v)
