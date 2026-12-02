import { useEffect, useState } from 'react'
import { ApiError } from '../../api'
import {
  fetchDietSummaries,
  type DietDailySummary,
  type DietFlag,
  type DietWeeklyNote,
} from '../../adminApi'
import { formatDayDate } from '../../utils'

const RANGES = [4, 8, 12] as const

const NUTRIENT_LABELS: Record<DietFlag['nutrient'], string> = {
  energy_kcal: 'Calories',
  protein_g: 'Protein',
  fibre_g: 'Fibre',
  saturated_fat_g: 'Sat fat',
  carbs_g: 'Carbs',
  added_sugar_g: 'Added sugar',
}

const WEEKLY_STATUS: Record<DietWeeklyNote['status'], string> = {
  pending: 'Pending',
  sent: 'Sent',
  shadow: 'Shadow (not sent)',
  skipped_window_closed: 'Skipped – window closed',
  failed: 'Failed',
}

const DAILY_STATUS: Record<DietDailySummary['status'], string> = {
  pending: 'Pending',
  sent: 'Sent',
  skipped_no_logs: 'Skipped – no logs',
  skipped_window_closed: 'Skipped – window closed',
  failed: 'Failed',
}

function flagLabel(flag: DietFlag): string {
  if (flag.direction === 'below_bmr') return 'Below BMR'
  const name = NUTRIENT_LABELS[flag.nutrient] ?? flag.nutrient
  return `${name} ${flag.direction}`
}

function Flags({ flags }: { flags: DietFlag[] | null }) {
  if (!flags || flags.length === 0) return null
  return (
    <div className="client-diet-summaries__flags">
      {flags.map((flag, i) => (
        <span key={i} className="client-diet-summaries__flag">
          {flagLabel(flag)}
        </span>
      ))}
    </div>
  )
}

function weekLabel(weekStart: string): string {
  const d = new Date(`${weekStart}T00:00:00`)
  return `Week of ${d.toLocaleDateString('en-IN', { day: 'numeric', month: 'short' })}`
}

// Coach-only: the weekly diet voice notes (and the Sunday script and fact
// sheet behind each) plus the daily 22:00 texts sent to her.
export function ClientDietSummaries({
  adminKey,
  userId,
  onUnauthorized,
}: {
  adminKey: string
  userId: string
  onUnauthorized: () => void
}) {
  const [range, setRange] = useState<number>(4)
  const [data, setData] = useState<{ weekly: DietWeeklyNote[]; daily: DietDailySummary[] } | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    setError(null)
    fetchDietSummaries(adminKey, userId, range)
      .then((result) => !cancelled && setData(result))
      .catch((err) => {
        if (cancelled) return
        if (err instanceof ApiError && err.status === 401) onUnauthorized()
        else setError(err instanceof Error ? err.message : 'Could not load the diet notes.')
      })
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [adminKey, userId, range])

  return (
    <div className="card admin__section client-diet-summaries">
      <div className="client-food__head">
        <h3 className="monitor__section-title">Weekly diet notes</h3>
        <div className="client-weight__ranges" role="tablist" aria-label="Weeks shown">
          {RANGES.map((option) => (
            <button
              key={option}
              role="tab"
              aria-selected={range === option}
              className={`client-weight__range${range === option ? ' client-weight__range--on' : ''}`}
              onClick={() => setRange(option)}
            >
              {option} wk
            </button>
          ))}
        </div>
      </div>
      {error && <div className="error-banner">{error}</div>}
      {!data && !error && <p className="admin__muted">Loading…</p>}
      {data && (
        <>
          {data.weekly.length === 0 ? (
            <p className="admin__muted">No weekly notes yet.</p>
          ) : (
            data.weekly.map((note) => <WeeklyNote key={note.id} note={note} />)
          )}
          <details className="client-diet-summaries__daily">
            <summary>Daily texts ({data.daily.length})</summary>
            {data.daily.length === 0 ? (
              <p className="admin__muted">No daily texts yet.</p>
            ) : (
              data.daily.map((day) => (
                <div key={day.id} className="client-diet-summaries__day">
                  <div className="client-diet-summaries__row">
                    <strong>{formatDayDate(day.summary_date)}</strong>
                    <span className={`client-diet-summaries__chip client-diet-summaries__chip--${day.status}`}>
                      {DAILY_STATUS[day.status] ?? day.status}
                    </span>
                  </div>
                  {day.text && <p className="client-diet-summaries__text">{day.text}</p>}
                  {day.error && <p className="admin__muted">{day.error}</p>}
                  <Flags flags={day.flags} />
                </div>
              ))
            )}
          </details>
        </>
      )}
    </div>
  )
}

function WeeklyNote({ note }: { note: DietWeeklyNote }) {
  return (
    <div className="client-diet-summaries__week">
      <div className="client-diet-summaries__row">
        <strong>{weekLabel(note.week_start)}</strong>
        <span className={`client-diet-summaries__chip client-diet-summaries__chip--${note.status}`}>
          {WEEKLY_STATUS[note.status] ?? note.status}
        </span>
        <span className="admin__muted">{note.mode === 'live' ? 'Live' : 'Shadow mode'}</span>
        {note.full_days !== null && <span className="admin__muted">{note.full_days} of 7 full days</span>}
      </div>
      <Flags flags={note.flags} />
      {note.error && <p className="admin__muted">{note.error}</p>}
      {note.audio_url && <audio controls preload="none" src={note.audio_url} />}
      {note.script && (
        <details>
          <summary>Script</summary>
          <p className="client-diet-summaries__text">{note.script}</p>
        </details>
      )}
      {note.fact_sheet && (
        <details>
          <summary>Fact sheet</summary>
          <p className="client-diet-summaries__text">{note.fact_sheet}</p>
        </details>
      )}
    </div>
  )
}
