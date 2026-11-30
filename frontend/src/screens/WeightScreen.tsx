import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Icon } from '../components/Icon'
import { MaintainGauge, ProgressBar, StatusChip, WeekChange, WeightTrendChart } from '../components/Weight'
import { fetchWeight } from '../api'
import { formatFoodDay, TEXT } from '../foodText'
import { useAppState } from '../state/AppStateContext'
import type { WeightOverview, WeightRange } from '../types'
import { kg } from '../weight'

const RANGES: WeightRange[] = [4, 8, 12, 'all']

// Weight Trend (/food/weight): range tabs, today's reading with this week's
// average and vs last week, a chart of weekly averages with calorie-change
// markers, then her status — a gauge for maintain, start → target for
// lose / gain — labelled with last Sunday's decision.
export function WeightScreen() {
  const { userId } = useAppState()
  const navigate = useNavigate()
  const [weight, setWeight] = useState<WeightOverview | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [range, setRange] = useState<WeightRange>(8)
  // The range the shown data is for; the old chart stays up while another loads.
  const [loadedRange, setLoadedRange] = useState<WeightRange | null>(null)

  useEffect(() => {
    if (!userId) return
    let current = true
    fetchWeight(userId, range)
      .then((data) => {
        if (!current) return
        setWeight(data)
        setLoadedRange(range)
        setError(null)
      })
      .catch(() => current && setError(TEXT.failed))
    return () => {
      current = false
    }
  }, [userId, range])

  const chart = weight?.chart
  const today = weight?.today.weight_kg ?? null

  return (
    <div className="screen food-screen weight-screen">
      <button className="back-link" onClick={() => navigate('/food')}>
        <Icon name="chevronLeft" size={18} />
        {TEXT.back}
      </button>
      <h1 className="screen-title food-screen__title">{TEXT.weightTrend}</h1>

      <div className="weight-range" role="tablist" aria-label={TEXT.whichWeeks}>
        {RANGES.map((option) => (
          <button
            key={option}
            role="tab"
            aria-selected={range === option}
            className={`weight-range__option${range === option ? ' weight-range__option--on' : ''}`}
            onClick={() => setRange(option)}
          >
            {option === 'all' ? TEXT.allWeeks : TEXT.weeks(option)}
          </button>
        ))}
      </div>

      {error && <div className="error-banner">{error}</div>}
      {!weight && !error && <div className="spinner" />}

      {weight && (
        <>
          <section className="card weight-top">
            <div className="weight-top__main">
              <span className="weight-top__icon" aria-hidden>
                <Icon name="scale" size={26} />
              </span>
              <div>
                {today !== null ? (
                  <p className="weight-top__today">
                    {today.toFixed(1)}
                    <span> kg</span>
                  </p>
                ) : (
                  <p className="weight-card__prompt">
                    <Icon name="whatsapp" size={18} />
                    {TEXT.sendWeightToday}
                  </p>
                )}
                <p className="weight-top__label">{TEXT.todaysWeight}</p>
                {weight.this_week.average_kg !== null && (
                  <p className="weight-card__avg">
                    {TEXT.thisWeekAverage}: <strong>{kg(weight.this_week.average_kg)}</strong>
                  </p>
                )}
              </div>
            </div>
            <WeekChange weight={weight} large />
          </section>

          <section className={`card weight-trend${loadedRange !== range ? ' weight-trend--loading' : ''}`}>
            <h2 className="weight-section-title">
              <Icon name="chart" size={22} />
              {TEXT.weeklyAverages}
            </h2>
            {chart && chart.unlocked && chart.weeks.length > 0 ? (
              <WeightTrendChart weeks={chart.weeks} changes={weight.calorie_changes} />
            ) : (
              <p className="weight-trend__empty">
                {chart?.unlocked
                  ? TEXT.noWeeksInRange
                  : chart && chart.readings_needed > 0
                    ? TEXT.recordMoreDays(chart.readings_needed)
                    : chart?.unlocks_on
                      ? TEXT.firstWeekOn(formatFoodDay(chart.unlocks_on))
                      : TEXT.firstWeekPending}
              </p>
            )}
          </section>

          <section className="card weight-status-card">
            <h2 className="weight-section-title">
              <Icon name="target" size={22} />
              {weight.goal === 'maintain' ? TEXT.yourStatus : TEXT.yourProgress}
            </h2>
            {weight.goal === 'maintain' ? <MaintainGauge weight={weight} /> : <ProgressBar weight={weight} />}
            <div className="weight-status-card__chip">
              <StatusChip weight={weight} />
            </div>
          </section>
        </>
      )}
    </div>
  )
}
