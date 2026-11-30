// Shared helpers for the weight card and the Weight Trend screen.
import { TA } from './foodText'
import type { WeightOverview } from './types'

export function kg(value: number): string {
  return `${value.toFixed(1)} kg`
}

export function signedKg(value: number): string {
  const rounded = Math.round(value * 10) / 10
  return `${rounded > 0 ? '+' : rounded < 0 ? '−' : '±'}${Math.abs(rounded).toFixed(1)} kg`
}

// The average the progress bar and gauge point at: this week's so far, or
// the last closed week's before she has sent any reading this week.
export function currentAverage(weight: WeightOverview): number | null {
  return weight.this_week.average_kg ?? weight.last_week.average_kg ?? weight.chart.weeks.at(-1)?.average_kg ?? null
}

// How far along start → target (0–1).
export function progressFraction(weight: WeightOverview, average: number): number {
  const target = weight.target_weight_kg
  if (target === null || target === weight.start_weight_kg) return 0
  const f = (weight.start_weight_kg - average) / (weight.start_weight_kg - target)
  return Math.min(1, Math.max(0, f))
}

// Her label for last Sunday's decision (outcome, refined by how the week
// moved and her goal), and whether it's good news (green chip).
export function statusLabel(weight: WeightOverview): { text: string; good: boolean } | null {
  const status = weight.status
  if (!status) return null
  const S = TA.weightStatus
  switch (status.outcome) {
    case 'on_track':
      return { text: weight.goal === 'maintain' ? S.steady : S.onTrack, good: true }
    case 'target_reached':
      return { text: S.targetReached, good: true }
    case 'too_fast':
      return { text: weight.goal === 'gain' ? S.tooFastGain : S.tooFastLose, good: false }
    case 'wait':
      switch (status.classification) {
        case 'slow':
          return { text: S.slow, good: false }
        case 'stalled':
          return { text: S.stalled, good: false }
        case 'drift_up':
          return { text: S.driftUp, good: false }
        case 'drift_down':
          return { text: S.driftDown, good: false }
        default:
          return { text: S.samePlan, good: false }
      }
    case 'lower_calories':
    case 'raise_calories':
    case 'change_pending':
    case 'at_floor':
      return { text: S.coachLooking, good: false }
    default:
      return { text: S[status.outcome], good: false }
  }
}

// "16 நவ." for chart labels.
const SHORT_DATE = new Intl.DateTimeFormat('ta-IN', { day: 'numeric', month: 'short' })
export function shortTamilDate(iso: string): string {
  const [y, m, d] = iso.split('-').map(Number)
  return SHORT_DATE.format(new Date(y, m - 1, d))
}
