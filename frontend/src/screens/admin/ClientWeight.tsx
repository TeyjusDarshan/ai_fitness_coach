import { Fragment, useEffect, useState } from 'react'
import { ApiError } from '../../api'
import {
  acceptTargetChange,
  fetchClientWeight,
  rejectTargetChange,
  type CoachTargetChange,
  type CoachWeight,
  type CoachWeightReading,
  type CoachWeightWeek,
  type NutritionTargets,
} from '../../adminApi'
import type { WeightOverview, WeightRange } from '../../types'
import { formatDayDate } from '../../utils'

type Loaded = Extract<CoachWeight, { setup_done: true }>

const RANGES: WeightRange[] = [4, 8, 12, 'all']

const GOAL_TEXT = { lose: 'Lose', gain: 'Gain', maintain: 'Maintain' }

// weight_weeks.outcome, in the coach's words.
const OUTCOME_LABELS: Record<string, string> = {
  not_enough_data: 'Not enough readings',
  baseline: 'Baseline week',
  cool_down: 'Settling after a change',
  change_pending: 'Change waiting for you',
  target_reached: 'Target reached',
  too_fast: 'Too fast',
  on_track: 'On track',
  period_week: 'Period week',
  logs_low: 'Food logs too few',
  logs_over: 'Eating above target',
  logs_under: 'Eating below target',
  logs_off: 'Eating off target',
  wait: 'Waiting a week',
  lower_calories: 'Lower calories',
  raise_calories: 'Raise calories',
  at_floor: 'At the calorie floor',
}

const CLASS_LABELS: Record<string, string> = {
  slow: 'slow',
  stalled: 'stalled',
  drift_up: 'drifting up',
  drift_down: 'drifting down',
}

const WEEK_STATUS: Record<CoachWeightWeek['status'], string> = {
  pending: 'Sending',
  sent: 'Sent',
  shadow: 'Shadow (not sent)',
  skipped_window_closed: 'Not sent: window closed',
  skipped_late: 'Not sent: too late',
  failed: 'Failed',
}

const CHANGE_SOURCE = { weekly_rule: 'Weekly rule', coach_manual: 'Coach edit', goal_switch: 'Goal switch' }

const SOURCE_LABELS: Record<CoachWeightReading['source'], string> = {
  whatsapp_text: 'WhatsApp text',
  whatsapp_voice: 'WhatsApp voice',
  coach: 'Coach',
  setup: 'Diet setup',
}

const GOOD_OUTCOMES = ['on_track', 'target_reached']
const CHANGE_OUTCOMES = ['too_fast', 'lower_calories', 'raise_calories', 'target_reached', 'change_pending', 'at_floor']

function num(value: number | string | null | undefined): number | null {
  if (value === null || value === undefined || value === '') return null
  const n = Number(value)
  return Number.isFinite(n) ? n : null
}

function kg(value: number | string | null | undefined, digits = 1): string {
  const n = num(value)
  return n === null ? '—' : `${n.toFixed(digits)} kg`
}

function signedKg(value: number | string | null | undefined): string {
  const n = num(value)
  if (n === null) return '—'
  return `${n > 0 ? '+' : n < 0 ? '−' : '±'}${Math.abs(n).toFixed(2)} kg`
}

function kcal(value: number | null | undefined): string {
  return value === null || value === undefined ? '—' : `${Math.round(value).toLocaleString('en-IN')} kcal`
}

function outcomeText(outcome: string, classification: string | null): string {
  const base = OUTCOME_LABELS[outcome] ?? outcome
  return classification && CLASS_LABELS[classification] ? `${base} (${CLASS_LABELS[classification]})` : base
}

function dateOf(timestamp: string): string {
  return formatDayDate(timestamp.slice(0, 10))
}

// Coach-only: her weight from WhatsApp check-ins and what the weekly calorie
// rules made of each week. Calorie changes the rules suggest wait here for
// Accept / Reject; accepting sets her targets (and tells her on WhatsApp if
// her reply window is open).
export function ClientWeight({
  adminKey,
  userId,
  reloadKey,
  onTargetsChanged,
  onUnauthorized,
}: {
  adminKey: string
  userId: string
  // Bumped when the coach edits her targets, so the change history reloads.
  reloadKey: number
  onTargetsChanged: (targets: NutritionTargets) => void
  onUnauthorized: () => void
}) {
  const [range, setRange] = useState<WeightRange>(8)
  const [data, setData] = useState<CoachWeight | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [reload, setReload] = useState(0)
  // What happened to the last accepted / rejected suggestion.
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    setError(null)
    fetchClientWeight(adminKey, userId, range)
      .then((result) => !cancelled && setData(result))
      .catch((err) => {
        if (cancelled) return
        if (err instanceof ApiError && err.status === 401) onUnauthorized()
        else setError(err instanceof Error ? err.message : 'Could not load her weight.')
      })
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [adminKey, userId, range, reloadKey, reload])

  return (
    <div className="card admin__section client-weight">
      <div className="client-food__head">
        <h3 className="monitor__section-title">Weight</h3>
        {data?.setup_done && (
          <div className="client-weight__ranges" role="tablist" aria-label="Weeks shown">
            {RANGES.map((option) => (
              <button
                key={option}
                role="tab"
                aria-selected={range === option}
                className={`client-weight__range${range === option ? ' client-weight__range--on' : ''}`}
                onClick={() => setRange(option)}
              >
                {option === 'all' ? 'All' : `${option} wk`}
              </button>
            ))}
          </div>
        )}
      </div>
      {error && <div className="error-banner">{error}</div>}
      {notice && <div className="admin__hint">{notice}</div>}
      {!data && !error && <p className="admin__muted">Loading…</p>}
      {data && !data.setup_done && (
        <p className="admin__muted">Weight tracking starts once she finishes her diet setup in the app.</p>
      )}
      {data?.setup_done && (
        <WeightBody
          data={data}
          adminKey={adminKey}
          onDecided={(targets, message) => {
            if (targets) onTargetsChanged(targets)
            setNotice(message)
            setReload((n) => n + 1)
          }}
          onUnauthorized={onUnauthorized}
        />
      )}
    </div>
  )
}

function WeightBody({
  data,
  adminKey,
  onDecided,
  onUnauthorized,
}: {
  data: Loaded
  adminKey: string
  onDecided: (targets: NutritionTargets | null, message: string | null) => void
  onUnauthorized: () => void
}) {
  const pending = data.changes.filter((c) => c.status === 'pending')
  const history = data.changes.filter((c) => c.status !== 'pending')
  const mode = data.weeks[0]?.mode
  return (
    <>
      <Summary data={data} />
      {mode === 'shadow' && (
        <p className="admin__muted client-weight__note">
          Shadow mode: the weekly rules run and are stored below, but she gets no weekly message and no calorie
          change is suggested.
        </p>
      )}
      {pending.map((change) => (
        <PendingChange
          key={change.id}
          change={change}
          week={data.weeks.find((w) => w.id === change.week_id) ?? null}
          adminKey={adminKey}
          onDecided={onDecided}
          onUnauthorized={onUnauthorized}
        />
      ))}

      <div className="monitor__label">Weekly averages</div>
      {data.chart.weeks.length > 0 || data.readings.length > 0 ? (
        <CoachWeightChart data={data} />
      ) : (
        <p className="admin__muted">No readings in this period.</p>
      )}
      {!data.chart.unlocked && (
        <p className="admin__muted">
          Her first week isn&apos;t closed with 4+ readings yet
          {data.chart.readings_needed > 0 ? ` (${data.chart.readings_needed} more this week)` : ''}.
        </p>
      )}

      <div className="monitor__label">Weekly decisions</div>
      <WeeksTable weeks={data.weeks} />

      {history.length > 0 && (
        <>
          <div className="monitor__label">Calorie changes</div>
          <ChangesTable changes={history} />
        </>
      )}

      <details className="client-weight__readings">
        <summary>Readings in this period ({data.readings.length})</summary>
        {data.readings.length === 0 ? (
          <p className="admin__muted">None.</p>
        ) : (
          <div className="costs__scroll">
            <table className="costs__table">
              <thead>
                <tr>
                  <th>Day</th>
                  <th className="costs__num">Weight</th>
                  <th>From</th>
                  <th>She sent</th>
                </tr>
              </thead>
              <tbody>
                {[...data.readings].reverse().map((r) => (
                  <tr key={r.date}>
                    <td>{formatDayDate(r.date)}</td>
                    <td className="costs__num">{kg(r.weight_kg)}</td>
                    <td>{SOURCE_LABELS[r.source] ?? r.source}</td>
                    <td className="client-weight__raw">{r.raw ?? ''}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </details>
    </>
  )
}

// Her goal, today's reading, this week vs last, and last Sunday's decision.
function Summary({ data }: { data: WeightOverview }) {
  const goal =
    data.goal === 'maintain' && data.band
      ? `Maintain ${kg(data.band.center_kg)} (${kg(data.band.lower_kg)}–${kg(data.band.upper_kg)})`
      : `${GOAL_TEXT[data.goal]}: ${kg(data.start_weight_kg)} → ${kg(data.target_weight_kg)}`
  const change = data.change_vs_last_week_kg
  return (
    <dl className="client-weight__summary">
      <div>
        <dt>Goal</dt>
        <dd>{goal}</dd>
      </div>
      <div>
        <dt>Today</dt>
        <dd>{data.today.weight_kg === null ? 'Not sent yet' : kg(data.today.weight_kg)}</dd>
      </div>
      <div>
        <dt>This week so far</dt>
        <dd>
          {kg(data.this_week.average_kg, 2)}
          <span className="admin__muted"> · {data.this_week.readings} readings</span>
        </dd>
      </div>
      <div>
        <dt>Last week</dt>
        <dd>
          {kg(data.last_week.average_kg, 2)}
          <span className="admin__muted"> · {data.last_week.readings} readings</span>
        </dd>
      </div>
      <div>
        <dt>Change</dt>
        <dd className={data.toward_goal ? 'client-weight__toward' : undefined}>
          {change === null ? '—' : signedKg(change)}
          {data.toward_goal !== null && (
            <span className="admin__muted"> · {data.toward_goal ? 'toward goal' : 'away from goal'}</span>
          )}
        </dd>
      </div>
      <div>
        <dt>Last decision</dt>
        <dd>
          {data.status ? (
            <>
              {outcomeText(data.status.outcome, data.status.classification)}
              <span className="admin__muted"> · week of {formatDayDate(data.status.week_start)}</span>
            </>
          ) : (
            'No week closed yet'
          )}
        </dd>
      </div>
    </dl>
  )
}

function targetsLine(targets: Partial<NutritionTargets> | null): string {
  if (!targets) return '—'
  const parts = [
    targets.protein_g != null && `protein ${targets.protein_g} g`,
    targets.carbs_g != null && `carbs ${targets.carbs_g} g`,
    targets.fat_g != null && `fat ${targets.fat_g} g`,
    targets.fibre_g != null && `fibre ${targets.fibre_g} g`,
  ].filter(Boolean)
  return parts.join(' · ')
}

// A calorie change the weekly rules suggest, waiting for the coach.
function PendingChange({
  change,
  week,
  adminKey,
  onDecided,
  onUnauthorized,
}: {
  change: CoachTargetChange
  week: CoachWeightWeek | null
  adminKey: string
  onDecided: (targets: NutritionTargets | null, message: string | null) => void
  onUnauthorized: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const from = change.from_targets?.energy_kcal ?? null
  const to = change.to_targets.energy_kcal ?? null
  const delta = from !== null && to !== null ? to - from : null

  async function decide(accept: boolean) {
    setBusy(true)
    setError(null)
    try {
      if (accept) {
        const result = await acceptTargetChange(adminKey, change.id)
        onDecided(
          result.targets,
          result.notified
            ? `Accepted: her calories are now ${kcal(result.targets.energy_kcal)}. She was told on WhatsApp.`
            : `Accepted: her calories are now ${kcal(result.targets.energy_kcal)}. Her WhatsApp window is closed, so she wasn't told; the app shows the new targets.`,
        )
      } else {
        await rejectTargetChange(adminKey, change.id)
        onDecided(null, 'Rejected: her targets stay as they are.')
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return onUnauthorized()
      setError(err instanceof Error ? err.message : 'Could not save that.')
      if (err instanceof ApiError && err.status === 409) onDecided(null, null)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="coach-ai__item client-weight__pending">
      <div className="coach-ai__item-head">
        <span className="coach-ai__name">
          {change.new_goal ? `Switch to ${GOAL_TEXT[change.new_goal].toLowerCase()}` : 'Calorie change'}
          {change.new_goal_kg !== null && ` at ${kg(change.new_goal_kg)}`}
        </span>
        <span className="admin__muted">
          {CHANGE_SOURCE[change.source]} · {dateOf(change.created_at)}
        </span>
      </div>
      <div className="coach-ai__change">
        <span>{kcal(from)}</span>
        <span className="coach-ai__arrow">→</span>
        <span className="coach-ai__proposed">
          {kcal(to)}
          {delta !== null && ` (${delta > 0 ? '+' : ''}${delta})`}
        </span>
      </div>
      <p className="admin__muted">New macros: {targetsLine(change.to_targets)}</p>
      {change.reason && <p className="coach-ai__reason">{change.reason}</p>}
      {week && (
        <p className="admin__muted">
          Week of {formatDayDate(week.week_start)}: average {kg(week.avg_kg, 2)}, {signedKg(week.change_kg)} vs expected{' '}
          {signedKg(week.expected_kg)}, {outcomeText(week.outcome, week.classification)}.
        </p>
      )}
      {error && <div className="admin__hint admin__hint--error">{error}</div>}
      <div className="coach-ai__actions">
        <button className="btn-link" disabled={busy} onClick={() => void decide(false)}>
          Reject
        </button>
        <button className="btn-primary coach-ai__accept" disabled={busy} onClick={() => void decide(true)}>
          {busy ? 'Saving…' : 'Accept'}
        </button>
      </div>
    </div>
  )
}

// Every closed week (newest first): the numbers the rules used and what
// they decided. A row opens to the reason and the message she was sent.
function WeeksTable({ weeks }: { weeks: CoachWeightWeek[] }) {
  const [open, setOpen] = useState<number | null>(null)
  if (weeks.length === 0) return <p className="admin__muted">No week closed yet (weeks close Sunday 19:00 her time).</p>
  return (
    <div className="costs__scroll">
      <table className="costs__table client-weight__weeks">
        <thead>
          <tr>
            <th>Week of</th>
            <th className="costs__num">Average</th>
            <th className="costs__num">Change</th>
            <th className="costs__num">Expected</th>
            <th className="costs__num">Food logged</th>
            <th className="costs__num">Avg kcal</th>
            <th>Decision</th>
            <th className="costs__num">Proposed</th>
          </tr>
        </thead>
        <tbody>
          {weeks.map((w) => {
            const expanded = open === w.id
            const coverage = num(w.log_coverage)
            const tone = GOOD_OUTCOMES.includes(w.outcome) ? 'good' : CHANGE_OUTCOMES.includes(w.outcome) ? 'change' : 'plain'
            return (
              <Fragment key={w.id}>
                <tr className={`costs__row${expanded ? ' costs__row--open' : ''}`} onClick={() => setOpen(expanded ? null : w.id)}>
                  <td>
                    <button type="button" className="costs__client" aria-expanded={expanded}>
                      <span className="costs__caret" aria-hidden>
                        {expanded ? '▾' : '▸'}
                      </span>
                      <span className="costs__name">{formatDayDate(w.week_start)}</span>
                    </button>
                    {w.period_week && <span className="monitor__chip monitor__chip--period">Period</span>}
                  </td>
                  <td className="costs__num">
                    {kg(w.avg_kg, 2)}
                    <span className="admin__muted"> ({w.readings})</span>
                  </td>
                  <td className="costs__num">{signedKg(w.change_kg)}</td>
                  <td className="costs__num">{signedKg(w.expected_kg)}</td>
                  <td className="costs__num">{coverage === null ? '—' : `${Math.round(coverage * 100)}%`}</td>
                  <td className="costs__num">
                    {w.avg_logged_kcal ?? '—'}
                    {w.target_kcal ? <span className="admin__muted"> / {w.target_kcal}</span> : null}
                  </td>
                  <td>
                    <span className={`client-weight__outcome client-weight__outcome--${tone}`}>
                      {outcomeText(w.outcome, w.classification)}
                    </span>
                  </td>
                  <td className="costs__num">
                    {w.proposed_kcal ? `${w.proposed_kcal}${w.kcal_delta ? ` (${w.kcal_delta > 0 ? '+' : ''}${w.kcal_delta})` : ''}` : '—'}
                  </td>
                </tr>
                {expanded && (
                  <tr className="costs__detail">
                    <td colSpan={8}>
                      <dl className="client-weight__detail">
                        <div>
                          <dt>Why</dt>
                          <dd>{w.reason || '—'}</dd>
                        </div>
                        <div>
                          <dt>Streak</dt>
                          <dd>{w.streak}</dd>
                        </div>
                        <div>
                          <dt>Weekly message</dt>
                          <dd>
                            {WEEK_STATUS[w.status] ?? w.status}
                            {w.sent_at ? ` · ${dateOf(w.sent_at)}` : ''}
                            {w.error ? ` · ${w.error}` : ''}
                          </dd>
                        </div>
                      </dl>
                      {w.message_text && <p className="client-weight__message">{w.message_text}</p>}
                    </td>
                  </tr>
                )}
              </Fragment>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

const CHANGE_STATUS = { accepted: 'Accepted', rejected: 'Rejected', superseded: 'Superseded', pending: 'Pending' }

function ChangesTable({ changes }: { changes: CoachTargetChange[] }) {
  return (
    <div className="costs__scroll">
      <table className="costs__table">
        <thead>
          <tr>
            <th>Date</th>
            <th>Source</th>
            <th className="costs__num">Calories</th>
            <th>Status</th>
            <th>Reason</th>
          </tr>
        </thead>
        <tbody>
          {changes.map((c) => (
            <tr key={c.id}>
              <td>{dateOf(c.decided_at ?? c.created_at)}</td>
              <td>{CHANGE_SOURCE[c.source]}</td>
              <td className="costs__num">
                {kcal(c.from_targets?.energy_kcal ?? null)} → {kcal(c.to_targets.energy_kcal ?? null)}
              </td>
              <td>
                {CHANGE_STATUS[c.status]}
                {c.status === 'accepted' && (
                  <span className="admin__muted"> · {c.notified_at ? 'told her' : 'not told (window closed)'}</span>
                )}
              </td>
              <td className="client-weight__raw">{c.reason ?? ''}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function addDays(iso: string, days: number): string {
  const d = new Date(`${iso}T00:00:00Z`)
  d.setUTCDate(d.getUTCDate() + days)
  return d.toISOString().slice(0, 10)
}

function dayNumber(iso: string): number {
  return Date.parse(`${iso}T00:00:00Z`) / 86_400_000
}

const W = 640
const H = 240
const PAD = { left: 40, right: 16, top: 26, bottom: 26 }

// Weekly averages (bold, plotted mid-week), daily readings (faint dots),
// the expected pace from the first week shown (dashed; lose / gain), her
// target or maintain band, and dashed markers where calories changed.
function CoachWeightChart({ data }: { data: Loaded }) {
  const weeks = data.chart.weeks
  const readings = data.readings
  const rowByWeek = new Map(data.weeks.map((w) => [w.week_start, w]))

  // Time axis in days: from the first week (or reading) to the end of this week.
  const firstDay = weeks[0]?.week_start ?? readings[0]?.date ?? data.this_week.week_start
  const t0 = dayNumber(firstDay)
  const t1 = dayNumber(addDays(data.this_week.week_start, 6))
  const span = Math.max(6, t1 - t0)

  // Expected pace: from the first shown week's average, each week moving by
  // that week's expected change (the rules' `expected_kg`).
  const expected: { t: number; kg: number }[] = []
  if (weeks.length > 0 && data.goal !== 'maintain') {
    let value = weeks[0].average_kg
    let step = num(rowByWeek.get(weeks[0].week_start)?.expected_kg) ?? 0
    expected.push({ t: dayNumber(weeks[0].week_start) + 3, kg: value })
    for (const w of weeks.slice(1)) {
      step = num(rowByWeek.get(w.week_start)?.expected_kg) ?? step
      value += step
      expected.push({ t: dayNumber(w.week_start) + 3, kg: value })
    }
  }

  const values = [
    ...weeks.map((w) => w.average_kg),
    ...readings.map((r) => r.weight_kg),
    ...expected.map((e) => e.kg),
    ...(data.target_weight_kg !== null ? [data.target_weight_kg] : []),
    ...(data.band ? [data.band.lower_kg, data.band.upper_kg] : []),
  ]
  const lo = Math.floor(Math.min(...values) - 0.5)
  const hi = Math.ceil(Math.max(...values) + 0.5)
  const step = hi - lo > 8 ? 2 : 1
  const innerW = W - PAD.left - PAD.right
  const innerH = H - PAD.top - PAD.bottom
  const x = (t: number) => PAD.left + ((t - t0) / span) * innerW
  const y = (v: number) => PAD.top + ((hi - v) / (hi - lo)) * innerH
  const ticks: number[] = []
  for (let v = lo; v <= hi; v += step) ticks.push(v)

  const weekPoints = weeks.map((w) => [x(dayNumber(w.week_start) + 3), y(w.average_kg)] as const)
  const path = (pts: readonly (readonly [number, number])[]) => pts.map(([px, py], i) => `${i ? 'L' : 'M'} ${px} ${py}`).join(' ')
  const monthLabels = weeks.length > 0 ? [weeks[0], weeks[Math.floor((weeks.length - 1) / 2)], weeks.at(-1)!] : []

  return (
    <div className="client-weight__chart">
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Weekly average weight with daily readings and expected pace">
        {data.band && (
          <rect
            className="client-weight__band"
            x={PAD.left}
            width={innerW}
            y={y(data.band.upper_kg)}
            height={y(data.band.lower_kg) - y(data.band.upper_kg)}
          />
        )}
        {ticks.map((t) => (
          <g key={t}>
            <line className="weight-chart__grid" x1={PAD.left} x2={W - PAD.right} y1={y(t)} y2={y(t)} />
            <text className="weight-chart__tick" x={PAD.left - 8} y={y(t) + 4} textAnchor="end">
              {t}
            </text>
          </g>
        ))}
        {data.target_weight_kg !== null && data.target_weight_kg >= lo && data.target_weight_kg <= hi && (
          <g className="client-weight__target">
            <line x1={PAD.left} x2={W - PAD.right} y1={y(data.target_weight_kg)} y2={y(data.target_weight_kg)} />
            <text x={W - PAD.right} y={y(data.target_weight_kg) - 5} textAnchor="end">
              Target {kg(data.target_weight_kg)}
            </text>
          </g>
        )}
        {data.calorie_changes.map((c) => {
          const t = dayNumber(c.date)
          if (t < t0 || t > t1) return null
          return (
            <g key={c.date} className="weight-chart__marker">
              <line x1={x(t)} x2={x(t)} y1={PAD.top - 6} y2={PAD.top + innerH} />
              <text x={x(t)} y={PAD.top - 10} textAnchor="middle">
                {c.to_kcal ?? ''} kcal
              </text>
            </g>
          )
        })}
        {readings.map((r) => (
          <circle key={r.date} className="client-weight__reading" cx={x(dayNumber(r.date))} cy={y(r.weight_kg)} r={2.5}>
            <title>
              {formatDayDate(r.date)}: {kg(r.weight_kg)}
            </title>
          </circle>
        ))}
        {expected.length > 1 && <path className="client-weight__expected" d={path(expected.map((e) => [x(e.t), y(e.kg)] as const))} />}
        {weekPoints.length > 1 && <path className="weight-chart__line" d={path(weekPoints)} />}
        {weekPoints.map(([px, py], i) => (
          <circle key={weeks[i].week_start} className="weight-chart__point" cx={px} cy={py} r={3.5}>
            <title>
              Week of {formatDayDate(weeks[i].week_start)}: {kg(weeks[i].average_kg, 2)} ({weeks[i].readings} readings)
            </title>
          </circle>
        ))}
        {monthLabels.map((w, i) => (
          <text
            key={`${w.week_start}-${i}`}
            className="weight-chart__tick"
            x={x(dayNumber(w.week_start) + 3)}
            y={H - 6}
            textAnchor={i === 0 ? 'start' : i === monthLabels.length - 1 ? 'end' : 'middle'}
          >
            {formatDayDate(w.week_start)}
          </text>
        ))}
      </svg>
      <div className="client-weight__legend">
        <span className="client-weight__key client-weight__key--avg">Weekly average</span>
        <span className="client-weight__key client-weight__key--reading">Daily reading</span>
        {expected.length > 1 && <span className="client-weight__key client-weight__key--expected">Expected pace</span>}
        {data.band && <span className="client-weight__key client-weight__key--band">Maintain band</span>}
      </div>
    </div>
  )
}
