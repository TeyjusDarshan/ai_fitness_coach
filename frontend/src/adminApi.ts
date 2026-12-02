import { ApiError } from './api'
import type { CardioPlan, ExerciseEntry, WeightGoal, WeightOverview, WeightRange, WorkoutKind } from './types'

// Coach-only endpoints, authorized by the X-Admin-Key header rather than the
// passkey session cookie. Deliberately separate from api.ts's request(): a
// 401 here means a wrong admin key, not an expired sign-in, so it must not
// trigger the signed-out redirect.

export type Category = 'primary' | 'secondary'

export interface SlotTemplate {
  slot: string
  movement_type: string
  dominant: boolean
  orientation: string | null
}

export interface DayTemplate {
  day_number: number
  day_label: string
  split_name: string
  is_rest_day: boolean
  primary: SlotTemplate[]
  secondary: SlotTemplate[]
}

export interface PlanTemplate {
  plan_type: string
  label: string
  schedule: DayTemplate[]
}

export interface LibraryExercise {
  id: number
  name: string
  movement_type: string
  orientation: string
  dominant: boolean
  equipment: string[]
  loaded_joints: string[]
  min_reps: number | null
  max_reps: number | null
  // A hold measured in seconds, so min/max_reps are seconds.
  is_time_based: boolean
  avoid_if: string
}

export interface PlanBuilderOptions {
  templates: Record<string, PlanTemplate>
  // Per plan type, the rest days that become cardio days.
  cardio_days?: Record<string, number[]>
  exercises: LibraryExercise[]
}

// The preprocessor's output (see agents/mock_data_v1.py). Every field is
// LLM-extracted, so the UI treats all of it as optional.
export interface ClientProfile {
  user_id: string
  demographics?: { age?: number | null; sex?: string | null; height_cm?: number | null; weight_kg?: number | null }
  goals?: { primary_goal?: string | null; secondary_goals?: string[] | null }
  experience?: { training_experience_level?: string | null; current_activity_level?: string | null }
  health?: {
    medical_clearance_obtained?: boolean | null
    conditions?: { name?: string; location?: string; severity?: string; notes?: string }[] | null
    past_injuries?: { type?: string; side?: string; status?: string }[] | null
    pain_flags?: string[] | null
    movements_to_avoid?: string[] | null
  }
  availability?: { days_per_week?: number | null; session_duration_minutes?: number | null }
  equipment_access?: { available_equipment?: string[] | null }
  [key: string]: unknown
}

export interface ProfileResult {
  user_id: string
  name: string
  gender?: string | null
  whatsapp_number?: string | null
  timezone?: string | null
  profile: ClientProfile
  user_created: boolean
}

export interface PlanEntry {
  exercise_id: number
  sets: number
  reps: number
  note: string | null
}

export interface InitialPlanRequest {
  plan_type: string
  // YYYY-MM-DD: day 1's scheduled date; day N is scheduled N-1 days later.
  start_date: string
  coach_notes: string | null
  days: { day_number: number; primary: PlanEntry[]; secondary: PlanEntry[] }[]
}

export interface InitialPlanResult {
  user_id: string
  plan_id: number
  enrollment: { url: string; expires_at: string } | null
}

const ADMIN_KEY_STORAGE = 'fc_admin_key'

export function readStoredAdminKey(): string {
  try {
    return sessionStorage.getItem(ADMIN_KEY_STORAGE) ?? ''
  } catch {
    return ''
  }
}

export function storeAdminKey(key: string | null) {
  try {
    if (key) sessionStorage.setItem(ADMIN_KEY_STORAGE, key)
    else sessionStorage.removeItem(ADMIN_KEY_STORAGE)
  } catch {
    // storage unavailable (private mode); the key just isn't remembered
  }
}

async function adminRequest<T>(adminKey: string, path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api${path}`, {
    ...init,
    headers: { 'Content-Type': 'application/json', 'X-Admin-Key': adminKey },
  })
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
  return res.json()
}

export function fetchPlanBuilderOptions(adminKey: string): Promise<PlanBuilderOptions> {
  return adminRequest(adminKey, '/admin/plan-builder')
}

export function generateProfile(
  adminKey: string,
  userId: string,
  name: string,
  gender: string,
  rawUserText: string,
  whatsappNumber: string,
  timezone: string,
): Promise<ProfileResult> {
  return adminRequest(adminKey, '/admin/users/profile', {
    method: 'POST',
    body: JSON.stringify({
      user_id: userId,
      name,
      gender,
      raw_user_text: rawUserText,
      whatsapp_number: whatsappNumber,
      timezone,
    }),
  })
}

export function createInitialPlan(
  adminKey: string,
  userId: string,
  plan: InitialPlanRequest,
): Promise<InitialPlanResult> {
  return adminRequest(adminKey, `/admin/users/${encodeURIComponent(userId)}/initial-plan`, {
    method: 'POST',
    body: JSON.stringify(plan),
  })
}

// ---------- client monitor ----------

export interface ClientSummary {
  user_id: string
  name: string | null
  gender: string | null
  updated_at: string | null
  has_passkey: boolean
}

export interface MonitorWorkout {
  session_id: number
  plan_id: number
  day_number: number
  name: string | null
  scheduled_date: string
  started_at: string | null
  completed_at: string | null
  status: 'completed' | 'missed' | 'scheduled'
  date: string
  is_period: boolean
  has_feedback: boolean
  duration_seconds: number | null
  analysis: string | null
  analysis_audio_url: string | null
  kind?: WorkoutKind
  // Set on a cardio workout: its level, rating and circuit.
  cardio?: CardioPlan
  exercises: ExerciseEntry[]
}

export interface ClientMonitor {
  client: {
    user_id: string
    name: string | null
    gender: string | null
    // Diet tracking is switched on for this client (off by default).
    diet_enabled: boolean
    // Country code + number; how her WhatsApp messages are matched to her.
    whatsapp_number: string | null
    // Her IANA time zone: meal reminders go out at her local 11:00 / 15:00 / 20:00.
    timezone: string
    // Who last changed it: the coach, or she confirmed it in the app after travelling.
    timezone_set_by: 'coach' | 'client' | null
    timezone_updated_at: string | null
    profile: {
      age: number | null
      sex: string | null
      primary_goal: string | null
      experience_level: string | null
      days_per_week: number | null
    }
    joint_pain: { joint: string; pain_level: string }[]
    period_days: string[]
    sign_in: { passkeys: number; last_used_at: string | null }
  }
  workouts: { scheduled: MonitorWorkout[]; past: MonitorWorkout[] }
  // The client's unfinished week, if any — where coach notes are edited.
  current_plan: { id: number; coach_notes: string | null } | null
}

export function fetchClients(adminKey: string): Promise<ClientSummary[]> {
  return adminRequest(adminKey, '/admin/users')
}

export function fetchClientMonitor(adminKey: string, userId: string): Promise<ClientMonitor> {
  return adminRequest(adminKey, `/admin/users/${encodeURIComponent(userId)}/monitor`)
}

// A short-lived link to the client's recorded voice feedback for a session.
export function fetchFeedbackAudioUrl(adminKey: string, sessionId: number): Promise<{ url: string }> {
  return adminRequest(adminKey, `/admin/sessions/${sessionId}/feedback-audio`)
}

// Replace the coach notes on the client's current week (blank clears them).
export function saveCoachNotes(
  adminKey: string,
  userId: string,
  coachNotes: string,
): Promise<{ id: number; coach_notes: string | null }> {
  return adminRequest(adminKey, `/admin/users/${encodeURIComponent(userId)}/coach-notes`, {
    method: 'PATCH',
    body: JSON.stringify({ coach_notes: coachNotes }),
  })
}

// Delete the client's current week and progress it again from the previous
// one, on the same dates. Refused (409) once a workout in it was started.
export function regeneratePlan(adminKey: string, userId: string): Promise<{ plan_id: number }> {
  return adminRequest(adminKey, `/admin/users/${encodeURIComponent(userId)}/regenerate-plan`, {
    method: 'POST',
  })
}

// The fields of an exercise entry that change when the coach swaps it.
export type SwappedExercise = Pick<
  ExerciseEntry,
  'exercise_id' | 'name' | 'movement_type' | 'orientation' | 'dominant' | 'is_time_based' | 'equipment' | 'video_url' | 'rep_range'
>

// Change an upcoming workout's sets, per-set targets (reps, or seconds for a
// timed exercise) and coach note (blank clears it) for one exercise, and
// optionally swap it for another library exercise (`exerciseId`; the targets
// are then for the new one). Returns the stored values, plus the new
// exercise's display fields when it was swapped.
export function editPrescription(
  adminKey: string,
  sessionExerciseId: number,
  sets: number,
  reps: number[],
  note: string,
  exerciseId?: number,
): Promise<{ id: number; sets: number; reps: string; note: string | null; exercise?: SwappedExercise }> {
  return adminRequest(adminKey, `/admin/session-exercises/${sessionExerciseId}`, {
    method: 'PATCH',
    body: JSON.stringify({ sets, reps, note, exercise_id: exerciseId }),
  })
}

// A short-lived link to the client's voice note on one exercise of a session.
export function fetchExerciseFeedbackAudioUrl(adminKey: string, sessionExerciseId: number): Promise<{ url: string }> {
  return adminRequest(adminKey, `/admin/session-exercises/${sessionExerciseId}/feedback-audio`)
}

// ---------- AI Coach suggestions ----------

export type SuggestionAction = 'keep' | 'adjust' | 'progress' | 'regress' | 'skip'
export type SuggestionStatus = 'pending' | 'accepted' | 'rejected' | 'no_change' | 'superseded'

export interface SuggestionEvidence {
  source: string
  quote: string
  // Runs before 2026-11-26 carry session_id; newer ones the date the quote is about.
  session_id?: number | null
  date?: string | null
  // Checked word for word against the agent's input (all newer quotes are).
  verified: boolean
}

export interface SuggestionPrescription {
  exercise_id: number
  name: string
  sets: number | null
  reps: string | null
  rep_range: string | null
  is_time_based: boolean
}

export interface ExerciseSuggestion {
  id: number
  session_exercise_id: number
  action: SuggestionAction
  status: SuggestionStatus
  reason: string
  evidence: SuggestionEvidence[]
  current: SuggestionPrescription
  // Null for keep and skip.
  proposed: SuggestionPrescription | null
}

export interface SuggestionRun {
  run: { id: number; overview: string | null; model: string | null; created_at: string | null } | null
  suggestions: ExerciseSuggestion[]
}

// What changed on the exercise when a suggestion was accepted.
export interface AppliedExerciseChange {
  id: number
  sets?: number
  reps?: string
  skipped?: boolean
  skip_reason?: string | null
  exercise?: SwappedExercise
}

// One version of a client's ≤500-word summary (backend/client_summary).
export interface ClientSummary {
  version: number
  text: string
  created_at: string
  covers_from: string | null
  covers_until: string
  word_count: number | null
  model: string | null
  rebuilt: boolean
}

export function fetchClientSummary(adminKey: string, userId: string): Promise<{ summary: ClientSummary | null }> {
  return adminRequest(adminKey, `/admin/users/${encodeURIComponent(userId)}/summary`)
}

// Update the summary from the previous version plus what arrived since
// (rebuild: start again from her whole history). Takes 10–30 s.
export function requestClientSummary(
  adminKey: string,
  userId: string,
  rebuild = false,
): Promise<{ summary: ClientSummary; nothing_new: boolean }> {
  return adminRequest(adminKey, `/admin/users/${encodeURIComponent(userId)}/summary`, {
    method: 'POST',
    body: JSON.stringify({ rebuild }),
  })
}

// The latest AI Coach suggestions for a workout (run is null if never asked).
export function fetchSuggestions(adminKey: string, sessionId: number): Promise<SuggestionRun> {
  return adminRequest(adminKey, `/admin/sessions/${sessionId}/suggestions`)
}

// Ask the AI Coach to review an upcoming workout (takes up to a minute).
export function requestSuggestions(adminKey: string, sessionId: number): Promise<SuggestionRun> {
  return adminRequest(adminKey, `/admin/sessions/${sessionId}/suggestions`, { method: 'POST' })
}

export function acceptSuggestion(
  adminKey: string,
  suggestionId: number,
): Promise<{ id: number; status: 'accepted'; exercise: AppliedExerciseChange }> {
  return adminRequest(adminKey, `/admin/exercise-suggestions/${suggestionId}/accept`, { method: 'POST' })
}

export function rejectSuggestion(adminKey: string, suggestionId: number): Promise<{ id: number; status: 'rejected' }> {
  return adminRequest(adminKey, `/admin/exercise-suggestions/${suggestionId}/reject`, { method: 'POST' })
}

// Bring back an exercise skipped for an upcoming workout.
export function restoreSkippedExercise(
  adminKey: string,
  sessionExerciseId: number,
): Promise<{ id: number; skipped: false; skip_reason: null }> {
  return adminRequest(adminKey, `/admin/session-exercises/${sessionExerciseId}`, {
    method: 'PATCH',
    body: JSON.stringify({ skipped: false }),
  })
}

// ---------- AI costs ----------

export interface FeatureCost {
  provider: 'anthropic' | 'sarvam' | 'elevenlabs'
  feature: string
  calls: number
  inr: number
}

export interface ClientCost {
  user_id: string
  name: string | null
  total_inr: number
  claude_inr: number
  sarvam_inr: number
  elevenlabs_inr: number
  calls: number
  // Workouts with any AI spend, and the average spend on each.
  workouts: number
  per_workout_inr: number | null
  last_at: string | null
  by_feature: FeatureCost[]
}

// Diet tracking's spend on one model (Claude model, or Sarvam's speech-to-text).
export interface ModelCost {
  provider: 'anthropic' | 'sarvam'
  model: string
  calls: number
  inr: number
}

// Diet tracking on its own: what it cost, and what the food recordings did
// to the shared food tables.
export interface FoodUsage {
  total_inr: number
  claude_inr: number
  sarvam_inr: number
  per_voice_note_inr: number | null
  by_model: ModelCost[]
  // Food recordings worked out (successfully or not), and how many failed.
  voice_notes: number
  failed: number
}

export interface ClientFoodUsage extends FoodUsage {
  user_id: string
  name: string | null
}

export interface CostSummary {
  days: number
  since: string
  include_dry_runs: boolean
  usd_inr_rate: number
  total_inr: number
  claude_inr: number
  sarvam_inr: number
  elevenlabs_inr: number
  calls: number
  active_clients: number
  per_client_inr: number | null
  by_feature: FeatureCost[]
  // Highest spend first.
  clients: ClientCost[]
  food: FoodUsage & { clients: ClientFoodUsage[] }
}

// AI spend (Claude + Sarvam + ElevenLabs, in rupees) per client over the last `days` days.
export function fetchCosts(adminKey: string, days: number, includeDryRuns: boolean): Promise<CostSummary> {
  const query = `days=${days}${includeDryRuns ? '&include_dry_runs=1' : ''}`
  return adminRequest(adminKey, `/admin/costs?${query}`)
}

// --- Food (voice diet tracking) ---

// Nutrient key -> amount (see NUTRIENT_LABELS in screens/admin/foodLabels.ts).
export type Nutrients = Record<string, number | null>

export interface CoachMealItem {
  id: number
  name: string
  meal: string | null
  quantity: number
  unit: string
  grams: number | null
  assumed: boolean
  needs_review: boolean
  edited: boolean
  quote: string | null
  nutrients: Nutrients
  ingredients: { ingredient_id: number; name: string; grams: number; default_grams: number; edited: boolean }[]
}

export interface CoachMealLog {
  id: number
  status: 'processing' | 'ready' | 'confirmed' | 'failed'
  error: string | null
  created_at: string
  transcript: string | null
  has_audio: boolean
  // Where she logged it: the app's mic, or a WhatsApp diet check-in.
  source: 'app' | 'whatsapp'
  // Meals she said she didn't eat (no dishes).
  skipped_meals: ('breakfast' | 'lunch' | 'dinner' | 'snack')[]
  // The feedback she got on WhatsApp for this check-in (null if none).
  feedback: string | null
  feedback_flags: {
    verdicts: {
      meal: 'breakfast' | 'lunch' | 'dinner' | 'snack'
      status: 'on_track' | 'off' | 'skipped' | 'unknown'
      flags: Partial<Record<'energy_kcal' | 'protein_g' | 'carbs_g' | 'fat_g' | 'fibre_g', 'short' | 'over' | 'big_over'>>
    }[]
    tip: string | null
  } | null
  feedback_audio_url: string | null
  items: CoachMealItem[]
}

// Her daily goals (the coach's, else the defaults).
export interface NutritionTargets {
  energy_kcal: number
  protein_g: number
  fibre_g: number
  carbs_g: number
  fat_g: number
}

// What she entered in her one-time diet setup and what it worked out.
export interface DietSetup {
  height_cm: number
  weight_kg: number
  age: number
  bmi: number
  bmi_category: 'underweight' | 'healthy' | 'overweight'
  recommended_goal: 'lose' | 'maintain' | 'gain'
  goal: 'lose' | 'maintain' | 'gain'
  goal_confirmed: boolean
  tdee: number
  calculated_targets: NutritionTargets
  // Losing or gaining (setups from before targets existed have none).
  target_weight_kg?: number | null
  weekly_change_kg?: number | null
  target_date?: string | null
  completed_at: string
}

export interface ClientDiet {
  targets: NutritionTargets
  // Null until she does the setup (the first time she opens Diet).
  setup: DietSetup | null
  days: { date: string; totals: Nutrients; logs: CoachMealLog[] }[]
}

// Change a client's WhatsApp number and/or time zone.
export function updateClientContact(
  adminKey: string,
  userId: string,
  contact: { whatsapp_number?: string; timezone?: string },
): Promise<{ user_id: string; whatsapp_number?: string; timezone?: string }> {
  return adminRequest(adminKey, `/admin/users/${encodeURIComponent(userId)}/contact`, {
    method: 'PATCH',
    body: JSON.stringify(contact),
  })
}

// Switch diet tracking on or off for a client. Off hides Food in her app.
export function setDietTracking(
  adminKey: string,
  userId: string,
  enabled: boolean,
): Promise<{ user_id: string; diet_enabled: boolean }> {
  return adminRequest(adminKey, `/admin/users/${encodeURIComponent(userId)}/diet-tracking`, {
    method: 'PATCH',
    body: JSON.stringify({ enabled }),
  })
}

export function fetchClientDiet(adminKey: string, userId: string, days: number): Promise<ClientDiet> {
  return adminRequest(adminKey, `/admin/users/${encodeURIComponent(userId)}/diet?days=${days}`)
}

export function fetchMealAudioUrl(adminKey: string, mealLogId: number): Promise<{ url: string }> {
  return adminRequest(adminKey, `/admin/meal-logs/${mealLogId}/audio`)
}

export function saveNutritionTargets(
  adminKey: string,
  userId: string,
  targets: Record<keyof NutritionTargets, number | null>,
): Promise<{ targets: NutritionTargets }> {
  return adminRequest(adminKey, `/admin/users/${encodeURIComponent(userId)}/nutrition-targets`, {
    method: 'PATCH',
    body: JSON.stringify(targets),
  })
}

// Weight tracking, coach view (GET /api/admin/users/<id>/weight): her own
// view plus every reading in the range, every closed week with the weekly
// rule's numbers, and every calorie change. Numeric columns may arrive as
// strings from PostgREST, hence `number | string`.
export interface CoachWeightReading {
  date: string
  weight_kg: number
  source: 'whatsapp_text' | 'whatsapp_voice' | 'coach' | 'setup'
  raw: string | null
}

type Num = number | string

export interface CoachWeightWeek {
  id: number
  week_start: string
  goal: WeightGoal
  readings: number
  avg_kg: Num | null
  previous_avg_kg: Num | null
  change_kg: Num | null
  expected_kg: Num | null
  classification: string | null
  period_week: boolean
  log_coverage: Num | null
  avg_logged_kcal: number | null
  target_kcal: number | null
  outcome: string
  kcal_delta: number | null
  proposed_kcal: number | null
  streak: number
  reason: string | null
  mode: 'shadow' | 'live'
  message_text: string | null
  status: 'pending' | 'sent' | 'shadow' | 'skipped_window_closed' | 'skipped_late' | 'failed'
  error: string | null
  sent_at: string | null
}

export interface CoachTargetChange {
  id: number
  week_id: number | null
  source: 'weekly_rule' | 'coach_manual' | 'goal_switch'
  from_targets: Partial<NutritionTargets> | null
  to_targets: Partial<NutritionTargets>
  new_goal: WeightGoal | null
  new_goal_kg: Num | null
  reason: string | null
  status: 'pending' | 'accepted' | 'rejected' | 'superseded'
  decided_at: string | null
  notified_at: string | null
  created_at: string
}

export type CoachWeight =
  | { setup_done: false; readings: []; weeks: []; changes: [] }
  | (WeightOverview & {
      setup_done: true
      readings: CoachWeightReading[]
      // Newest first.
      weeks: CoachWeightWeek[]
      // Newest first.
      changes: CoachTargetChange[]
    })

export function fetchClientWeight(adminKey: string, userId: string, weeks: WeightRange): Promise<CoachWeight> {
  return adminRequest(adminKey, `/admin/users/${encodeURIComponent(userId)}/weight?weeks=${weeks}`)
}

// Apply a pending calorie suggestion (409 once it isn't pending). `notified`
// says whether she was told on WhatsApp (only while her window is open).
export function acceptTargetChange(
  adminKey: string,
  changeId: number,
): Promise<{ id: number; status: 'accepted'; targets: NutritionTargets; notified: boolean }> {
  return adminRequest(adminKey, `/admin/nutrition-target-changes/${changeId}/accept`, { method: 'POST' })
}

export function rejectTargetChange(adminKey: string, changeId: number): Promise<{ id: number; status: 'rejected' }> {
  return adminRequest(adminKey, `/admin/nutrition-target-changes/${changeId}/reject`, { method: 'POST' })
}

// ---- Weekly plan review -------------------------------------------------

export interface PlanReviewExercise {
  exercise_id: number
  name: string
  sets: number | null
  reps: string | null
  reason?: string
  skipped?: boolean
}

export interface PlanReviewAi {
  suggestion_id: number
  action: SuggestionAction
  reason: string | null
  evidence: { source: string; quote: string; date?: string; verified?: boolean }[]
  // The suggestion's current status (auto_applied, accepted, pending, undone, ...).
  status: string
}

export type PlanReviewChangeEntry =
  | {
      kind: 'strength'
      session_id: number
      day_number: number
      session_exercise_id: number
      before: PlanReviewExercise | null
      engine: PlanReviewExercise
      after: PlanReviewExercise
      ai: PlanReviewAi | null
      loaded_joints: string[]
      changed: boolean
    }
  | {
      kind: 'cardio'
      session_id: number
      day_number: number
      before: { rounds: number; work_seconds: number }
      after: { rounds: number; work_seconds: number }
      changed: boolean
    }

export interface PlanReviewHighlight {
  rank: number
  kind: string
  session_exercise_id: number | null
  exercise_name: string
  before_exercise_name: string | null
  detail: string | null
  reason_en: string | null
  quote: string | null
  joint: string | null
}

export interface PlanReviewRow {
  id: number
  user_id: string
  source_plan_id: number
  new_plan_id: number | null
  trigger: string
  mode: 'shadow' | 'live'
  status: 'queued' | 'processing' | 'ready' | 'failed'
  changes: PlanReviewChangeEntry[]
  highlights: PlanReviewHighlight[]
  note_text: string | null
  audio_url: string | null
  delivery_status: string
  deliver_after: string | null
  deliver_by: string | null
  delivered_at: string | null
  seen_at: string | null
  error: string | null
  created_at: string
}

export function fetchPlanReviews(adminKey: string, userId: string, limit = 5): Promise<{ reviews: PlanReviewRow[] }> {
  return adminRequest(adminKey, `/admin/users/${encodeURIComponent(userId)}/plan-reviews?limit=${limit}`)
}

// Put back what an applied AI suggestion changed (409 with a reason if it can't).
export function undoSuggestion(
  adminKey: string,
  suggestionId: number,
): Promise<{ id: number; status: 'undone'; exercise: AppliedExerciseChange }> {
  return adminRequest(adminKey, `/admin/exercise-suggestions/${suggestionId}/undo`, { method: 'POST' })
}
