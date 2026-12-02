import type {
  CardioRating,
  Dashboard,
  DayCompleteSummary,
  DietDay,
  DietGoal,
  DietSetupAssessment,
  DietSetupInput,
  DietSetupResult,
  RecentDiet,
  MealItemDetail,
  MealLog,
  PastWorkoutsPage,
  PlanReview,
  SetLog,
  WeightOverview,
  WeightRange,
} from './types'

class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

let onUnauthorized: (() => void) | null = null

// Registered by AppStateProvider so an expired/revoked session anywhere in
// the app drops the user back to the sign-in screen.
export function setUnauthorizedHandler(handler: (() => void) | null) {
  onUnauthorized = handler
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api${path}`, {
    headers: { 'Content-Type': 'application/json' },
    credentials: 'same-origin',
    ...init,
  })
  if (res.status === 401) onUnauthorized?.()
  if (!res.ok) {
    let message = `Request failed (${res.status}).`
    try {
      const body = await res.json()
      message = body.error || message
    } catch {
      // non-JSON error body
    }
    throw new ApiError(res.status, message)
  }
  if (res.status === 204) return undefined as T
  return res.json()
}

export function fetchDashboard(userId: string): Promise<Dashboard> {
  return request<Dashboard>(`/users/${encodeURIComponent(userId)}/dashboard`)
}

// The note and changes of her weekly plan review (null when there is none).
export function fetchPlanReview(userId: string): Promise<{ review: PlanReview | null }> {
  return request(`/users/${encodeURIComponent(userId)}/plan-review`)
}

export function markPlanReviewSeen(reviewId: number): Promise<{ id: number; seen_at: string }> {
  return request(`/plan-reviews/${reviewId}/seen`, { method: 'POST' })
}

// Past workouts (completed or missed, every plan, newest first), a page at a
// time for the dashboard's Past Workouts "Load more".
export function fetchPastWorkouts(userId: string, offset: number, limit: number): Promise<PastWorkoutsPage> {
  return request<PastWorkoutsPage>(
    `/users/${encodeURIComponent(userId)}/past-workouts?offset=${offset}&limit=${limit}`,
  )
}

// `isPeriod` is only sent when the user answered the "on your period?" prompt;
// the server applies it on the session's first start only.
export function startSession(sessionId: number, isPeriod?: boolean): Promise<unknown> {
  return request(`/sessions/${sessionId}/start`, {
    method: 'POST',
    body: isPeriod === undefined ? undefined : JSON.stringify({ is_period: isPeriod }),
  })
}

// Multipart, so the JSON Content-Type header is dropped and the browser sets
// the boundary itself.
export function uploadFeedbackAudio(sessionId: number, recording: Blob): Promise<{ feedback_audio_path: string }> {
  const form = new FormData()
  form.append('audio', recording, 'feedback')
  return request(`/sessions/${sessionId}/feedback-audio`, { method: 'POST', body: form, headers: {} })
}

// The client's optional voice note on one exercise, from its feedback screen.
export function uploadExerciseFeedbackAudio(
  sessionId: number,
  sessionExerciseId: number,
  recording: Blob,
): Promise<{ feedback_audio_path: string }> {
  const form = new FormData()
  form.append('audio', recording, 'feedback')
  return request(`/sessions/${sessionId}/exercises/${sessionExerciseId}/feedback-audio`, {
    method: 'POST',
    body: form,
    headers: {},
  })
}

export function logSet(
  sessionId: number,
  sessionExerciseId: number,
  setNumber: number,
  completedReps: number,
): Promise<SetLog> {
  return request(`/sessions/${sessionId}/exercises/${sessionExerciseId}/sets/${setNumber}`, {
    method: 'PATCH',
    body: JSON.stringify({ completed_reps: completedReps }),
  })
}

export function logRpe(
  sessionId: number,
  sessionExerciseId: number,
  rpe: number,
): Promise<{ rpe: number }> {
  return request(`/sessions/${sessionId}/exercises/${sessionExerciseId}/rpe`, {
    method: 'PATCH',
    body: JSON.stringify({ rpe }),
  })
}

// How one step of the cardio circuit went — an exercise, or the rest after
// it (the round rest after a round's last exercise) — sent as each ends.
export interface CardioStepLog {
  round: number
  position: number
  part: 'exercise' | 'rest'
  actual_seconds: number
  paused_seconds: number
  skipped: boolean
}

export function logCardioStep(sessionId: number, step: CardioStepLog): Promise<unknown> {
  return request(`/sessions/${sessionId}/cardio-log`, { method: 'PUT', body: JSON.stringify(step) })
}

// How a cardio session felt, sent before it's completed.
export function rateCardio(sessionId: number, rating: CardioRating): Promise<{ rating: CardioRating }> {
  return request(`/sessions/${sessionId}/cardio-rating`, {
    method: 'PUT',
    body: JSON.stringify({ rating }),
  })
}

export function completeSession(sessionId: number): Promise<DayCompleteSummary> {
  return request(`/sessions/${sessionId}/complete`, { method: 'POST' })
}

// --- Food (voice diet tracking) ---

// Her day: protein and fibre against her targets, and what she logged.
export function fetchDietDay(userId: string, date: string): Promise<DietDay> {
  return request(`/users/${encodeURIComponent(userId)}/diet?date=${date}`)
}

// Her last `days` days, newest first, with each day's totals.
export function fetchRecentDiet(userId: string, days = 10): Promise<RecentDiet> {
  return request(`/users/${encodeURIComponent(userId)}/diet/days?days=${days}`)
}

// Her weight: today's reading, this week vs last, her goal, last Sunday's
// decision, and the weekly-average chart for the range (default 8 weeks).
export function fetchWeight(userId: string, weeks: WeightRange = 8): Promise<WeightOverview> {
  return request(`/users/${encodeURIComponent(userId)}/weight?weeks=${weeks}`)
}

// Her one-time diet setup: what we recommend for her height, weight and
// age (stores nothing), then her daily goals for the goal she chose (stored;
// 409 once done).
export function assessDietSetup(userId: string, body: DietSetupInput): Promise<DietSetupAssessment> {
  return request(`/users/${encodeURIComponent(userId)}/diet/setup/assess`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function completeDietSetup(
  userId: string,
  body: DietSetupInput & { goal: DietGoal; target_weight_kg: number | null },
): Promise<DietSetupResult> {
  return request(`/users/${encodeURIComponent(userId)}/diet/setup`, { method: 'POST', body: JSON.stringify(body) })
}

// A recording of what she ate. Answers straight away; the items arrive by
// polling fetchMealLog until its status leaves `processing`.
export function createMealLog(recording: Blob, day: 'today' | 'yesterday'): Promise<{ id: number }> {
  const form = new FormData()
  form.append('audio', recording, 'meal')
  form.append('day', day)
  return request('/meal-logs', { method: 'POST', body: form, headers: {} })
}

export function fetchMealLog(mealLogId: number): Promise<MealLog> {
  return request(`/meal-logs/${mealLogId}`)
}

export function confirmMealLog(mealLogId: number): Promise<unknown> {
  return request(`/meal-logs/${mealLogId}/confirm`, { method: 'POST' })
}

export function deleteMealLog(mealLogId: number): Promise<unknown> {
  return request(`/meal-logs/${mealLogId}`, { method: 'DELETE' })
}

export function fetchMealItem(itemId: number): Promise<MealItemDetail> {
  return request(`/meal-log-items/${itemId}`)
}

// A bigger or smaller portion of the same dish.
export function setMealItemQuantity(itemId: number, quantity: number): Promise<MealItemDetail> {
  return request(`/meal-log-items/${itemId}`, { method: 'PATCH', body: JSON.stringify({ quantity }) })
}

export function deleteMealItem(itemId: number): Promise<unknown> {
  return request(`/meal-log-items/${itemId}`, { method: 'DELETE' })
}

// How much of one ingredient is in this dish (0 removes it), on this entry only.
export function setMealItemIngredient(itemId: number, ingredientId: number, grams: number): Promise<MealItemDetail> {
  return request(`/meal-log-items/${itemId}/ingredients/${ingredientId}`, {
    method: 'PATCH',
    body: JSON.stringify({ grams }),
  })
}

// Every ingredient of this entry back to the estimated amount.
export function resetMealItem(itemId: number): Promise<MealItemDetail> {
  return request(`/meal-log-items/${itemId}/reset`, { method: 'POST' })
}

export { ApiError }
