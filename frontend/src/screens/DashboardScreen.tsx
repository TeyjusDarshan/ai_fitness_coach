import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { CornerLeaves } from '../components/Garden'
import { GardenCard, PlanReviewCard, TodayCard, WorkoutRow } from '../components/DashboardCards'
import { Icon } from '../components/Icon'
import { fetchPlanReview, markPlanReviewSeen } from '../api'
import type { PlanReview } from '../types'
import { PeriodPrompt } from '../components/PeriodPrompt'
import { useAppState } from '../state/AppStateContext'
import { useStartWorkout } from '../state/useStartWorkout'

export function DashboardScreen() {
  const { userId, displayName, dashboard, loading, error, refreshDashboard, logout } = useAppState()
  const { start, error: startError, periodPrompt } = useStartWorkout()
  const navigate = useNavigate()
  const [review, setReview] = useState<PlanReview | null>(null)
  const markedSeen = useRef(false)

  // Her weekly review, shown once. Never blocks the dashboard: a failure just hides it.
  useEffect(() => {
    if (!userId) return
    let cancelled = false
    fetchPlanReview(userId)
      .then(({ review: found }) => {
        if (cancelled || !found || found.seen_at) return
        setReview(found)
        if (!markedSeen.current) {
          markedSeen.current = true
          markPlanReviewSeen(found.id).catch(() => {})
        }
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [userId])

  // Coming back to the dashboard (e.g. after a workout) reloads it; right
  // after start-up it's already fresh, so no second load.
  useEffect(() => {
    refreshDashboard({ skipIfFresh: true }).catch(() => {
      // surfaced via `error`
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  if (loading && !dashboard) {
    return (
      <div className="screen">
        <div className="spinner" />
      </div>
    )
  }

  if (error && !dashboard) {
    return (
      <div className="screen">
        <div className="error-banner">{error}</div>
        <button className="btn-secondary" onClick={() => void logout()}>
          Sign out
        </button>
      </div>
    )
  }

  if (!dashboard) return null

  // The hero card: today's workout (scheduled, in progress or completed),
  // or on a rest day the next scheduled one.
  const today = dashboard.workouts.find((w) => w.is_today)
  const featured = today ?? dashboard.workouts.find((w) => w.is_next)
  const nextUpcoming = dashboard.workouts.find((w) => w.status === 'scheduled' && w !== featured)
  const sessionMinutes = dashboard.session_duration_minutes

  const subtitle = dashboard.next_plan_pending
    ? 'Great week — your next one is on its way.'
    : !today
    ? 'Rest day today — enjoy the break.'
    : today.status === 'completed'
      ? 'Great job today!'
      : "Ready for today's workout?"

  return (
    <div className="screen home-screen">
      <header className="home-header">
        <h1 className="home-header__greeting">
          Hi {displayName ?? ''} <span aria-hidden>👋</span>
        </h1>
        <p className="home-header__subtitle">{subtitle}</p>
      </header>

      {startError && <div className="error-banner">{startError}</div>}

      <TodayCard
        workout={featured}
        isToday={!!today}
        weekNumber={dashboard.week_number ?? 1}
        sessionMinutes={sessionMinutes}
        coachNotes={dashboard.coach_notes}
        planPending={dashboard.next_plan_pending}
        onStart={() => featured && void start(featured)}
      />

      {review && <PlanReviewCard review={review} />}

      <GardenCard xp={dashboard.points ?? 0} userId={userId ?? ''} onOpen={() => navigate('/garden')} />

      <div className="home-section">
        <h2 className="home-section__title">Upcoming Workouts</h2>
        <Link className="home-section__link" to="/workouts">
          See All <Icon name="arrowRight" size={18} />
        </Link>
      </div>
      {nextUpcoming ? (
        <WorkoutRow workout={nextUpcoming} sessionMinutes={sessionMinutes} />
      ) : (
        <p className="home-section__empty">Nothing else scheduled this week.</p>
      )}

      <CornerLeaves className="corner-leaves--page" />
      <PeriodPrompt {...periodPrompt} />
    </div>
  )
}
