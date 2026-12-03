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

// Spend split by what it was for (admin_cost_controller.CATEGORIES).
export interface CostCategories {
  workout: number
  diet_checkin: number
  meal_planning: number
  weight_checkin: number
  other: number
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
  by_category: CostCategories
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
  by_category: CostCategories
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

// --- Diet agent (coach view) ------------------------------------------------

export type DietAgentMode = 'shadow' | 'live'
export type DietAgentFactTopic = 'health' | 'dislike' | 'preference' | 'diet_rule' | 'routine' | 'event' | 'other'

export interface DietAgentFact {
  id: number
  topic: DietAgentFactTopic
  fact: string
  // Her exact words (null for coach facts).
  quote: string | null
  source: 'agent' | 'compaction' | 'coach'
  expires_on: string | null
  superseded_by: number | null
  removed_at: string | null
  created_at: string
  status: 'active' | 'removed' | 'superseded' | 'expired'
}

export interface DietAgentFlag {
  id: number
  reason: string
  shadow: boolean
  status: 'open' | 'resolved'
  resolved_at: string | null
  created_at: string
}

export interface DietAgentStep {
  tool: string
  input?: unknown
  output?: unknown
  shadow?: boolean
}

export interface DietAgentRun {
  id: number
  started_at: string
  finished_at: string | null
  status: 'running' | 'done' | 'failed'
  trigger: string
  // dispatcher (the turn, carries its messages), logger or planner; null before the split
  agent: 'dispatcher' | 'logger' | 'planner' | null
  mode: DietAgentMode
  model: string | null
  cost_usd: number
  tokens: { input: number; output: number; cache_read: number; cache_creation: number }
  final_text: string | null
  error: string | null
  steps: DietAgentStep[]
}

export interface DietAgentPlanCheck {
  nutrient: string
  value: number
  target: number | null
  min: number | null
  max: number | null
  ok: boolean
  message: string | null
}

export interface DietAgentPlanItem {
  meal: string
  source: 'planned' | 'option'
  name: string
  tamil_name?: string | null
  grams: number
  change: 'same' | 'more' | 'less' | 'new' | 'removed'
  household?: string | null
}

export interface DietAgentPlan {
  id: number
  plan_date: string
  kind: 'full' | 'partial' | 'scratch'
  status: 'draft' | 'sent'
  shadow: boolean
  checks: DietAgentPlanCheck[] | null
  after_totals: Record<string, number> | null
  items: DietAgentPlanItem[]
  pdf_path: string | null
  sent_at: string | null
}

export interface DietAgentQuestion {
  id: number
  plan_date: string
  status: 'pending' | 'sent' | 'shadow' | 'skipped_window_closed' | 'failed'
  error: string | null
  sent_at: string | null
  created_at: string
}

export interface DietAgentMessage {
  id: number
  direction: 'in' | 'out'
  kind: string
  text: string | null
  english_text: string | null
  shadow: boolean
  created_at: string
}

export interface DietAgentView {
  mode: DietAgentMode
  usd_inr_rate: number
  facts: DietAgentFact[]
  summary: { version: number; summary: string; created_at: string } | null
  flags: DietAgentFlag[]
  runs: DietAgentRun[]
  plans: DietAgentPlan[]
  questions: DietAgentQuestion[]
  // Oldest first.
  messages: DietAgentMessage[]
}

export function fetchDietAgent(adminKey: string, userId: string): Promise<DietAgentView> {
  return adminRequest(adminKey, `/admin/users/${encodeURIComponent(userId)}/diet-agent`)
}

export function addDietAgentFact(
  adminKey: string,
  userId: string,
  fact: { topic: DietAgentFactTopic; fact: string; expires_on?: string | null },
): Promise<{ fact: DietAgentFact }> {
  return adminRequest(adminKey, `/admin/users/${encodeURIComponent(userId)}/client-facts`, {
    method: 'POST',
    body: JSON.stringify(fact),
  })
}

export function removeDietAgentFact(adminKey: string, factId: number): Promise<{ id: number; removed_at: string }> {
  return adminRequest(adminKey, `/admin/client-facts/${factId}`, { method: 'DELETE' })
}

export function resolveDietAgentFlag(
  adminKey: string,
  flagId: number,
): Promise<{ id: number; status: 'resolved'; resolved_at: string }> {
  return adminRequest(adminKey, `/admin/coach-flags/${flagId}/resolve`, { method: 'POST' })
}

// A short-lived link to a saved plan's PDF (404 before it was rendered).
export function fetchMealPlanPdfUrl(adminKey: string, planId: number): Promise<{ url: string }> {
  return adminRequest(adminKey, `/admin/meal-plans/${planId}/pdf`)
}
