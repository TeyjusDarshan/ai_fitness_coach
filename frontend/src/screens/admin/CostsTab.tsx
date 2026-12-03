import { useEffect, useMemo, useState } from 'react'
import { fetchCosts, type CostCategories, type CostSummary } from '../../adminApi'
import { ApiError } from '../../api'

const RANGES = [7, 30, 90] as const
const ALL = '__all__'

// The server puts every AI feature in one of these (admin_cost_controller.CATEGORIES).
const CATEGORY_ROWS: { key: keyof CostCategories; label: string; hint?: string }[] = [
  { key: 'workout', label: 'Workout analysis & summary' },
  { key: 'diet_checkin', label: 'Diet check-in' },
  { key: 'meal_planning', label: 'Meal planning' },
  { key: 'weight_checkin', label: 'Weight check-in' },
  { key: 'other', label: 'Other', hint: 'WhatsApp message routing, onboarding' },
]

const rupees = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', minimumFractionDigits: 2 })

// Coach-only: what the AI costs, for one client or all of them, over a recent
// window — every Claude, Sarvam and ElevenLabs call recorded in ai_usage, in
// rupees, split by what it was for.
export function CostsTab({ adminKey, onUnauthorized }: { adminKey: string; onUnauthorized: () => void }) {
  const [days, setDays] = useState<number>(30)
  const [client, setClient] = useState<string>(ALL)
  const [data, setData] = useState<CostSummary | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setError(null)
    fetchCosts(adminKey, days, false)
      .then((result) => !cancelled && setData(result))
      .catch((err) => {
        if (cancelled) return
        if (err instanceof ApiError && err.status === 401) onUnauthorized()
        else setError(err instanceof Error ? err.message : 'Could not load the costs.')
      })
      .finally(() => !cancelled && setLoading(false))
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [adminKey, days])

  // Clients with spend in the period, by name (spend not tied to a client is
  // only in "All clients").
  const clients = useMemo(
    () =>
      (data?.clients ?? [])
        .filter((c) => c.user_id !== '(unattributed)')
        .sort((a, b) => (a.name ?? a.user_id).localeCompare(b.name ?? b.user_id)),
    [data],
  )
  const selected = client === ALL ? null : clients.find((c) => c.user_id === client) ?? null
  const total = selected ? selected.total_inr : data?.total_inr ?? 0
  const categories = selected ? selected.by_category : data?.by_category

  return (
    <div className="costs">
      <div className="costs__controls">
        <select
          className="login-screen__input admin__select costs__client-select"
          value={selected ? client : ALL}
          onChange={(e) => setClient(e.target.value)}
          aria-label="Client"
        >
          <option value={ALL}>All clients</option>
          {clients.map((c) => (
            <option key={c.user_id} value={c.user_id}>
              {c.name ?? c.user_id}
            </option>
          ))}
        </select>
        <div className="admin__segmented costs__range" role="tablist" aria-label="Period">
          {RANGES.map((range) => (
            <button
              key={range}
              type="button"
              role="tab"
              aria-selected={days === range}
              className={`admin__segment${days === range ? ' admin__segment--active' : ''}`}
              onClick={() => setDays(range)}
            >
              {range} days
            </button>
          ))}
        </div>
      </div>

      {error && <div className="error-banner">{error}</div>}
      {loading && !data && <p className="admin__muted">Loading…</p>}

      {data && categories && (
        <section className={`card costs__section costs__summary${loading ? ' costs__summary--loading' : ''}`}>
          <div className="costs__total">
            <div className="costs__total-value">{rupees.format(total)}</div>
            <div className="costs__stat-label">
              {selected ? selected.name ?? selected.user_id : 'All clients'}, last {data.days} days
            </div>
          </div>
          <ul className="costs__split">
            {CATEGORY_ROWS.map(({ key, label, hint }) => {
              const value = categories[key] ?? 0
              if (key === 'other' && value === 0) return null
              const share = total > 0 ? (value / total) * 100 : 0
              return (
                <li key={key} className="costs__split-row">
                  <div className="costs__split-head">
                    <span>
                      {label}
                      {hint && <span className="costs__split-hint"> · {hint}</span>}
                    </span>
                    <span className="costs__split-value">
                      {rupees.format(value)}
                      <span className="costs__split-share">{Math.round(share)}%</span>
                    </span>
                  </div>
                  <div className="costs__bar" aria-hidden>
                    <div className="costs__bar-fill" style={{ width: `${share}%` }} />
                  </div>
                </li>
              )
            })}
          </ul>
          <p className="admin__muted costs__note">
            Claude and ElevenLabs converted at ₹{data.usd_inr_rate} per $; Sarvam excludes GST.
          </p>
        </section>
      )}
    </div>
  )
}
