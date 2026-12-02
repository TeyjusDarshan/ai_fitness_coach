import { useEffect, useState } from 'react'
import {
  fetchPlanReviews,
  undoSuggestion,
  type PlanReviewChangeEntry,
  type PlanReviewExercise,
  type PlanReviewRow,
} from '../../adminApi'
import { ApiError } from '../../api'

const TRIGGER_LABELS: Record<string, string> = {
  last_missed: 'Last workout missed',
  answers_done: 'Her answers are in',
  timeout: 'Waited 10 hours',
  no_questions: 'No questions asked',
  backfill: 'Plan closed elsewhere',
}

const DELIVERY_LABELS: Record<string, string> = {
  pending: 'Waiting to send',
  sending: 'Sending',
  sent: 'Sent on WhatsApp',
  in_app: 'In the app only',
  skipped_shadow: 'Not sent (shadow)',
  failed: 'Delivery failed',
}

// session_exercises.progression_reason, in the coach's words.
const ENGINE_LABELS: Record<string, string> = {
  injury: 'Injury: painful joint loaded',
  missed: 'Carried forward (missed)',
  hard: 'Felt too hard',
  easy: 'Felt easy',
  advanced: 'Held two weeks, moved up',
  held: 'Held, not yet two weeks',
  period: 'Carried forward (period)',
}

const AI_STATUS_LABELS: Record<string, string> = {
  auto_applied: 'Applied automatically',
  accepted: 'Accepted',
  pending: 'Would apply (shadow)',
  rejected: 'Rejected',
  undone: 'Undone',
  superseded: 'Replaced by a newer run',
}

function amount(e: PlanReviewExercise | null): string {
  if (!e) return '—'
  if (e.skipped) return `${e.name} (skipped)`
  return `${e.name} ${e.sets ?? '?'} × ${(e.reps ?? '?').replace(/,/g, ', ')}`
}

function formatTime(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' }) : '—'
}

// The weekly plan review of one client, newest first: what the progression
// engine and the AI Coach changed for the new week, the voice note she gets,
// and an Undo on every AI change that was applied.
export function WeeklyReview({
  adminKey,
  userId,
  onUnauthorized,
}: {
  adminKey: string
  userId: string
  onUnauthorized: () => void
}) {
  const [reviews, setReviews] = useState<PlanReviewRow[] | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    fetchPlanReviews(adminKey, userId, 5)
      .then((result) => !cancelled && setReviews(result.reviews))
      .catch((err) => {
        if (cancelled) return
        if (err instanceof ApiError && err.status === 401) onUnauthorized()
        else setError(err instanceof Error ? err.message : 'Could not load the weekly reviews.')
      })
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [adminKey, userId])

  function setAiStatus(suggestionId: number, status: string) {
    setReviews(
      (prev) =>
        prev &&
        prev.map((review) => ({
          ...review,
          changes: review.changes.map((c) =>
            c.kind === 'strength' && c.ai?.suggestion_id === suggestionId ? { ...c, ai: { ...c.ai, status } } : c,
          ),
        })),
    )
  }

  return (
    <div className="card admin__section">
      <h2 className="admin__section-title">Weekly review</h2>
      {error && <div className="admin__hint admin__hint--error">{error}</div>}
      {!reviews && !error && <p className="admin__muted">Loading…</p>}
      {reviews && reviews.length === 0 && <p className="admin__muted">No weekly review yet.</p>}
      {reviews?.map((review) => (
        <ReviewItem
          key={review.id}
          review={review}
          adminKey={adminKey}
          onUnauthorized={onUnauthorized}
          onUndone={setAiStatus}
        />
      ))}
    </div>
  )
}

function ReviewItem({
  review,
  adminKey,
  onUnauthorized,
  onUndone,
}: {
  review: PlanReviewRow
  adminKey: string
  onUnauthorized: () => void
  onUndone: (suggestionId: number, status: string) => void
}) {
  const marked = new Set(review.highlights.map((h) => h.session_exercise_id).filter((id) => id != null))
  const changed = review.changes.filter((c) => c.changed)
  return (
    <div className="weekly-review__item">
      <div className="weekly-review__head">
        <strong>{formatTime(review.created_at)}</strong>
        <span className="monitor__chip">{TRIGGER_LABELS[review.trigger] ?? review.trigger}</span>
        {review.mode === 'shadow' && <span className="monitor__chip monitor__chip--skipped">Shadow</span>}
        <span className={`monitor__chip${review.status === 'failed' ? ' monitor__chip--severe' : ''}`}>
          {review.status}
        </span>
      </div>
      {review.error && <div className="admin__hint admin__hint--error">{review.error}</div>}

      {review.note_text && <p className="weekly-review__note">{review.note_text}</p>}
      {review.audio_url && <audio controls preload="none" src={review.audio_url} />}
      <div className="admin__muted">
        {DELIVERY_LABELS[review.delivery_status] ?? review.delivery_status}
        {review.delivered_at && ` · ${formatTime(review.delivered_at)}`}
        {' · '}
        {review.seen_at ? `Seen ${formatTime(review.seen_at)}` : 'Not seen in the app'}
      </div>

      {review.highlights.length > 0 && (
        <ul className="weekly-review__highlights">
          {review.highlights.map((h) => (
            <li key={h.rank}>
              <strong>{h.exercise_name}</strong>
              {h.before_exercise_name && ` (was ${h.before_exercise_name})`}
              {h.detail && `: ${h.detail}`}
              {h.reason_en && ` — ${h.reason_en}`}
              {h.quote && ` “${h.quote}”`}
            </li>
          ))}
        </ul>
      )}

      {changed.length === 0 && <p className="admin__muted">No exercise changed.</p>}
      {changed.map((change, i) => (
        <ChangeRow
          key={change.kind === 'strength' ? change.session_exercise_id : `cardio-${change.session_id}-${i}`}
          change={change}
          marked={change.kind === 'strength' && marked.has(change.session_exercise_id)}
          adminKey={adminKey}
          onUnauthorized={onUnauthorized}
          onUndone={onUndone}
        />
      ))}
    </div>
  )
}

function ChangeRow({
  change,
  marked,
  adminKey,
  onUnauthorized,
  onUndone,
}: {
  change: PlanReviewChangeEntry
  marked: boolean
  adminKey: string
  onUnauthorized: () => void
  onUndone: (suggestionId: number, status: string) => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  if (change.kind === 'cardio') {
    const { before, after } = change
    return (
      <div className="weekly-review__change">
        <span>
          Day {change.day_number} cardio: {before.rounds} × {before.work_seconds} s → {after.rounds} × {after.work_seconds} s
        </span>
      </div>
    )
  }

  const ai = change.ai
  const canUndo = ai !== null && ai.action !== 'keep' && (ai.status === 'auto_applied' || ai.status === 'accepted')

  async function undo() {
    if (!ai) return
    setBusy(true)
    setError(null)
    try {
      await undoSuggestion(adminKey, ai.suggestion_id)
      onUndone(ai.suggestion_id, 'undone')
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onUnauthorized()
      else setError(err instanceof Error ? err.message : 'Could not undo that.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className={`weekly-review__change${marked ? ' weekly-review__change--marked' : ''}`}>
      <div className="weekly-review__line">
        <strong>Day {change.day_number}</strong>
        {marked && <span className="monitor__chip monitor__chip--moderate">In her note</span>}
      </div>
      <div className="weekly-review__line">
        <span>{amount(change.before)}</span>
        <span className="coach-ai__arrow">→</span>
        <span>
          {amount(change.engine)}
          <span className="admin__muted"> ({ENGINE_LABELS[change.engine.reason ?? ''] ?? 'engine'})</span>
        </span>
        <span className="coach-ai__arrow">→</span>
        <strong>{amount(change.after)}</strong>
      </div>
      {ai && ai.action !== 'keep' && (
        <>
          <div className="weekly-review__line">
            <span className={`coach-ai__badge coach-ai__badge--${ai.action}`}>{ai.action}</span>
            <span className="admin__muted">{AI_STATUS_LABELS[ai.status] ?? ai.status}</span>
          </div>
          {ai.reason && <p className="coach-ai__reason">{ai.reason}</p>}
          {ai.evidence.length > 0 && (
            <ul className="coach-ai__evidence">
              {ai.evidence.map((e, i) => (
                <li key={i}>
                  <span className="coach-ai__quote">
                    {e.verified ? `“${e.quote}”` : e.quote}
                    {e.date ? <span className="admin__muted"> · {e.date}</span> : null}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      {canUndo && (
        <div className="coach-ai__actions">
          <button className="btn-link" disabled={busy} onClick={() => void undo()}>
            {busy ? 'Undoing…' : 'Undo'}
          </button>
        </div>
      )}
      {error && <div className="admin__hint admin__hint--error">{error}</div>}
    </div>
  )
}
