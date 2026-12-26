import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { Badge, Button, Card, Empty, ErrorBox, Stat } from '../components/ui'
import { useEnv } from '../env'
import { useApi } from '../hooks'
import { ago, int, num } from '../format'
import { COLORS } from '../results/charts'

// What each event means, in plain words (the simulated app sends these).
const MEANING = {
  exposure: 'was shown a variant of an experiment',
  session: 'a visit started',
  page_load: 'page loaded (value = milliseconds)',
  click: 'clicked something',
  search: 'ran a search',
  purchase: 'bought something (value = amount)',
  signup: 'created an account',
  error: 'hit an error',
}

const pad = (n, w = 2) => String(n).padStart(w, '0')
const clock = (ms) => {
  if (!ms) return '—'
  const d = new Date(ms)
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}.${pad(d.getMilliseconds(), 3)}`
}
const dateTime = (ms) => (ms ? new Date(ms).toLocaleString() : '—')
const delay = (ms) => (ms < 1000 ? `${ms} ms` : ms < 3600_000 ? `${(ms / 1000).toFixed(1)} s` : `${(ms / 3600_000).toFixed(1)} h`)

function TypeBadge({ type }) {
  return <Badge tone={type === 'exposure' ? 'purple' : 'blue'}>{type}</Badge>
}

function RateChart({ series }) {
  const data = (series || []).map((p) => ({ ...p, label: clock(p.t).slice(0, 8) }))
  return (
    <ResponsiveContainer width="100%" height={230}>
      <AreaChart data={data} margin={{ top: 6, right: 8, left: 0, bottom: 0 }}>
        <CartesianGrid strokeDasharray="3 3" vertical={false} />
        <XAxis dataKey="label" minTickGap={40} tick={{ fontSize: 11 }} />
        <YAxis tick={{ fontSize: 11 }} width={48} />
        <Tooltip formatter={(v, k) => [int(v), k === 'exposure' ? 'exposures/s' : 'metric events/s']} />
        <Area type="monotone" dataKey="metric" stackId="a" stroke={COLORS[0]} fill={COLORS[0]} fillOpacity={0.25}
          isAnimationActive={false} />
        <Area type="monotone" dataKey="exposure" stackId="a" stroke={COLORS[3]} fill={COLORS[3]} fillOpacity={0.25}
          isAnimationActive={false} />
      </AreaChart>
    </ResponsiveContainer>
  )
}

function Bars({ title, rows }) {
  const total = (rows || []).reduce((a, r) => a + r.users, 0)
  return (
    <div className="bars">
      <h4>{title}</h4>
      {(rows || []).map((r) => (
        <div key={r.value} className="bar-row">
          <span className="bar-label">{r.value}</span>
          <span className="bar-track"><span className="bar-fill" style={{ width: `${total ? (100 * r.users) / total : 0}%` }} /></span>
          <span className="bar-num">{int(r.users)} <span className="muted">({total ? Math.round((100 * r.users) / total) : 0}%)</span></span>
        </div>
      ))}
    </div>
  )
}

function ExperimentUsers({ experiments }) {
  if (!experiments?.length) return <Empty>No experiments in this environment.</Empty>
  return (
    <table className="table compact">
      <thead><tr><th>Experiment</th><th>Layer</th><th>Status</th><th>Users per variant</th><th className="right">Users</th><th>Counted</th></tr></thead>
      <tbody>
        {experiments.map((e) => (
          <tr key={e.id} className={e.srmOk === false ? 'row-bad' : ''}>
            <td><Link to={`/experiments/${e.id}`}>{e.id} {e.key}</Link>{e.mode === 'bandit' && <> <Badge tone="purple">bandit</Badge></>}</td>
            <td>{e.layer} <span className="muted">{e.trafficPct}%</span></td>
            <td><Badge>{e.status}</Badge>{e.srmOk === false && <> <Badge tone="red">SRM</Badge></>}</td>
            <td className="small">
              {e.variants.map((v) => (
                <div key={v.key}>{v.key}: <strong>{int(v.users)}</strong>
                  {e.users ? <span className="muted"> ({((100 * (v.users || 0)) / e.users).toFixed(1)}%, planned {(v.allocationBp / 100).toFixed(0)}%)</span> : null}
                </div>
              ))}
            </td>
            <td className="right"><strong>{int(e.users)}</strong></td>
            <td className="muted small nowrap">{e.computedAt ? ago(e.computedAt) : 'not yet'}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function EventsTable({ rows, onUser, showUser = true, historyBefore }) {
  if (!rows?.length) return <Empty>No events match.</Empty>
  return (
    <div className="scroll-x">
      <table className="table compact events">
        <thead>
          <tr><th>Happened</th>{showUser && <th>User</th>}<th>Type</th><th>Event</th><th>Variant</th>
            <th className="right">Value</th><th>Platform</th><th>Country</th><th>SDK</th><th>Arrived after</th><th></th></tr>
        </thead>
        <tbody>
          {rows.map((e) => (
            <tr key={e.eventId}>
              <td className="nowrap code">{showUser ? clock(e.eventTimeMs) : dateTime(e.eventTimeMs)}</td>
              {showUser && <td><button className="linkish" onClick={() => onUser(e.userId)}>{e.userId}</button></td>}
              <td><TypeBadge type={e.type} /></td>
              <td title={MEANING[e.type === 'exposure' ? 'exposure' : e.name] || ''}>{e.name}</td>
              <td>{e.variant || <span className="muted">—</span>}</td>
              <td className="right">{e.type === 'exposure' ? <span className="muted">—</span> : num(e.value)}</td>
              <td>{e.platform}</td><td>{e.country}</td><td>{e.sdkVersion}</td>
              <td className="nowrap">{delay(e.delayMs)}</td>
              <td className="nowrap">
                {e.late && <Badge tone="red">late: not counted</Badge>}
                {historyBefore && e.eventTimeMs < historyBefore && <Badge tone="gray">history</Badge>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function UserLookup({ userId, setUser, env, historyBefore }) {
  const [draft, setDraft] = useState(userId || 'u-42')
  const { data: u, error, loading, reload } = useApi(userId ? `/api/live/users/${encodeURIComponent(userId)}` : null,
    { query: { environment: env }, enabled: !!userId }, [userId, env])
  useEffect(() => { if (userId) setDraft(userId) }, [userId])
  const go = (id) => { setDraft(id); setUser(id) }
  return (
    <Card title="Look up a user" actions={userId && <Button small onClick={reload}>Refresh</Button>}>
      <p className="muted small">Every simulated user is called u-0 … u-99999. Type an id, or click a user in the table above.</p>
      <form className="row" onSubmit={(e) => { e.preventDefault(); go(draft.trim()) }}>
        <input value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="u-42" />
        <Button type="submit" tone="primary">Show</Button>
        <Button onClick={() => go(`u-${Math.floor(Math.random() * 100000)}`)}>Random user</Button>
      </form>
      <ErrorBox error={error} />
      {userId && loading && !u && <p className="muted">Loading {userId}…</p>}
      {u && !u.found && <Empty>No events for {u.userId} in this environment.</Empty>}
      {u?.found && (
        <div className="user-view">
          <div className="stats">
            <Stat label="User" value={u.userId} hint={`${u.traits.platform} · ${u.traits.country} · SDK ${u.traits.sdkVersion}`} />
            <Stat label="Visits" value={int(u.visits)} hint={`first ${dateTime(u.firstSeenMs)}`} />
            <Stat label="Events" value={int(u.events)} hint={`last ${dateTime(u.lastSeenMs)}`} />
            <Stat label="Duplicates removed" value={int(u.duplicateCopies)} hint="copies of the same event id, counted once" />
            <Stat label="Late events" value={int(u.lateEvents)} hint="arrived over 48 h late: not counted in results" />
          </div>
          <div className="grid2">
            <div>
              <h4>Experiments this user is in</h4>
              {u.experiments.length === 0 ? <p className="muted">None of your team's experiments has shown this user anything.</p> : (
                <table className="table compact">
                  <thead><tr><th>Experiment</th><th>Variant</th><th>First shown</th><th className="right">Times shown</th></tr></thead>
                  <tbody>{u.experiments.map((x) => (
                    <tr key={x.experiment}><td>{x.experiment}</td><td><strong>{x.variant}</strong></td>
                      <td className="nowrap">{dateTime(x.firstExposureMs)}</td><td className="right">{int(x.exposures)}</td></tr>
                  ))}</tbody>
                </table>
              )}
              <p className="muted small">One experiment per layer at most: layers never share users.</p>
            </div>
            <div>
              <h4>What this user did, in total</h4>
              <table className="table compact">
                <thead><tr><th>Event</th><th>Meaning</th><th className="right">Count</th><th className="right">Sum of values</th></tr></thead>
                <tbody>{u.totals.filter((t) => t.type === 'metric').map((t) => (
                  <tr key={t.name}><td>{t.name}</td><td className="muted small">{MEANING[t.name] || ''}</td>
                    <td className="right">{int(t.count)}</td><td className="right">{num(t.sum)}</td></tr>
                ))}</tbody>
              </table>
            </div>
          </div>
          <h4>Timeline (newest first{u.timeline.length < u.events ? `, latest ${u.timeline.length} of ${int(u.events)}` : ''})</h4>
          <EventsTable rows={u.timeline} showUser={false} historyBefore={historyBefore} />
          {u.truncated && <p className="muted small">This user has more than 50,000 events; only the first 50,000 were read.</p>}
        </div>
      )}
    </Card>
  )
}

export default function LivePage() {
  const { env } = useEnv()
  const [paused, setPaused] = useState(false)
  const [type, setType] = useState('')
  const [name, setName] = useState('')
  const [params, setParams] = useSearchParams()
  const userId = params.get('user') || ''
  const setUser = (id) => setParams(id ? { user: id } : {}, { replace: true })

  const summary = useApi('/api/live/summary', { query: { environment: env }, poll: paused ? null : 3000 }, [env, paused])
  const events = useApi('/api/live/events', { query: { environment: env, limit: 40, type, name }, poll: paused ? null : 2000 },
    [env, paused, type, name])
  const s = summary.data
  const r = s?.rates
  const pop = s?.population
  const historyBefore = s?.experimentsStartAt ? new Date(s.experimentsStartAt).getTime() : null
  const names = [...new Set((r?.byName || []).map((x) => x.name))].filter((n) => !type || (r.byName.find((x) => x.name === n)?.type === type))

  const pick = (id) => { setUser(id); setTimeout(() => document.getElementById('user-lookup')?.scrollIntoView({ behavior: 'smooth' }), 50) }

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Live data {!paused && <span className="live-dot" title="updating" />}</h1>
          <p className="muted">The raw events your simulated users are sending, read straight from ClickHouse.
            {paused ? ' Paused.' : ' Updates every 2–3 seconds.'}</p>
        </div>
        <Button onClick={() => setPaused(!paused)}>{paused ? 'Resume updates' : 'Pause updates'}</Button>
      </div>
      <ErrorBox error={summary.error} />

      <div className="stats">
        <Stat label="Events per second (last 60 s)" value={r ? int(r.perSecond.total) : '…'}
          hint={r ? `${int(r.perSecond.exposure)} exposures + ${int(r.perSecond.metric)} metric events` : ''} />
        <Stat label="Users active, last 5 min" value={pop ? int(pop.activeLast5Min) : '…'} hint="had at least one visit" />
        <Stat label="Users active, last hour" value={pop ? int(pop.activeLastHour) : '…'} hint="out of 100,000 simulated users" />
        <Stat label="Users seen in total" value={pop ? int(pop.users) : '…'} hint="u-0 … u-99999, history included" />
        <Stat label="Events stored" value={pop ? int(pop.eventsStored) : '…'}
          hint={pop ? `since ${dateTime(pop.firstEventMs)}; user counts updated ${ago(new Date(pop.computedAtMs).toISOString())}` : ''} />
      </div>

      <div className="grid2">
        <Card title="Events per second, last 2 minutes">
          <RateChart series={r?.series} />
          <p className="muted small"><span className="key" style={{ background: COLORS[0] }} /> metric events (what users did)
            <span className="key" style={{ background: COLORS[3], marginLeft: 12 }} /> exposures (which variant they saw).
            Each point is the average over 5 seconds, because events arrive in batches of up to 1,000.
            The newest seconds are left out because they are still arriving.</p>
        </Card>
        <Card title="What users are doing (last 60 s)">
          {!r?.byName?.length ? <Empty>No events in the last minute. Is the loadgen container running?</Empty> : (
            <table className="table compact">
              <thead><tr><th>Event</th><th>Type</th><th>Meaning</th><th className="right">Per second</th></tr></thead>
              <tbody>{r.byName.map((x) => (
                <tr key={`${x.type}:${x.name}`} className="clickable" onClick={() => { setType(x.type); setName(x.name) }}>
                  <td>{x.name}</td><td><TypeBadge type={x.type} /></td>
                  <td className="muted small">{x.type === 'exposure' ? `user was shown a variant of ${x.name}` : MEANING[x.name] || ''}</td>
                  <td className="right">{num(x.perSecond, 1)}</td>
                </tr>
              ))}</tbody>
            </table>
          )}
        </Card>
      </div>

      <div className="grid2">
        <Card title="Who the active users are (last hour)">
          {pop ? (
            <div className="grid3 tight">
              <Bars title="Platform" rows={pop.segments.platform} />
              <Bars title="Country" rows={pop.segments.country} />
              <Bars title="SDK version" rows={pop.segments.sdkVersion} />
            </div>
          ) : <p className="muted">Loading…</p>}
          <p className="muted small">The simulation gives each user fixed traits: web 50% / iOS 30% / Android 20%,
            US 40% / PK 30% / DE 30%, SDK 2.4.0 60% / 2.3.1 40%. These bars are measured from the stored events.</p>
        </Card>
        <Card title="Users in each experiment">
          <ExperimentUsers experiments={s?.experiments} />
          <p className="muted small">Users per variant from the latest computation (every 60 s). A red row is a sample ratio
            mismatch: the split is not the planned one.</p>
        </Card>
      </div>

      <Card title="Newest events" actions={
        <div className="row">
          <div className="seg">
            {[['', 'All'], ['exposure', 'Exposures'], ['metric', 'Metric events']].map(([k, label]) => (
              <button key={k} className={type === k ? 'on' : ''} onClick={() => { setType(k); setName('') }}>{label}</button>
            ))}
          </div>
          <select value={name} onChange={(e) => setName(e.target.value)}>
            <option value="">every event</option>
            {names.map((n) => <option key={n} value={n}>{n}</option>)}
          </select>
        </div>
      }>
        <ErrorBox error={events.error} />
        <EventsTable rows={events.data} onUser={pick} historyBefore={historyBefore} />
        <p className="muted small">Times are in your local time. "Arrived after" is how long the event took to reach the
          platform. Click a user to see everything they did.</p>
      </Card>

      <div id="user-lookup">
        <UserLookup key={env} userId={userId} setUser={setUser} env={env} historyBefore={historyBefore} />
      </div>
    </div>
  )
}
