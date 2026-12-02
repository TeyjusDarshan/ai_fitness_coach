import type { PlanReviewChange } from './types'

// Why the progression engine changed an exercise, in her words.
const ENGINE_REASONS: Record<string, string> = {
  injury: 'easier on your sore joint',
  hard: 'it felt too hard last week',
  easy: 'it felt easy last week',
  advanced: "you're ready for the next step",
  missed: 'carried over from last week',
  held: 'same as last week',
  period: 'carried over from last week',
}

// What the AI Coach did, used when it gave no reason of its own.
const AI_ACTIONS: Record<string, string> = {
  progress: 'a step up',
  regress: 'an easier option',
  adjust: 'sets and reps adjusted',
  skip: 'skipped this week',
}

function amount(sets: number | null, reps: string | null): string {
  if (sets == null && !reps) return ''
  return `${sets ?? '?'} × ${reps ?? '?'}`
}

/** "Squat → Box squat — easier on your sore joint", or the same exercise with new sets and reps. */
export function describeChange(change: PlanReviewChange): string {
  const { before, after } = change
  const reason = change.ai?.reason || (change.ai && AI_ACTIONS[change.ai.action]) || ENGINE_REASONS[change.reason ?? '']
  const because = reason ? ` — ${reason}` : ''
  if (after.skipped) return `${before?.name ?? after.name} — skipped this week${because}`
  if (before && before.name !== after.name) return `${before.name} → ${after.name}${because}`
  const from = before ? amount(before.sets, before.reps) : ''
  const to = amount(after.sets, after.reps)
  return `${after.name}: ${from ? `${from} → ` : ''}${to}${because}`
}
