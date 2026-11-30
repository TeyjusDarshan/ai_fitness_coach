// Fake GET /api/users/<id>/weight for the diet mock page (mock-food.tsx),
// shaped like diet/weight/service.py `view`. Pick a client with
// ?weight=lose|gain|maintain|new|notoday (remembered for the tab).
import type { WeightClassification, WeightGoal, WeightOutcome, WeightOverview } from './types'

type Scenario = 'lose' | 'gain' | 'maintain' | 'new' | 'notoday'
const SCENARIOS: Scenario[] = ['lose', 'gain', 'maintain', 'new', 'notoday']
const KEY = 'fc_weight_demo'

function scenario(): Scenario {
  const asked = new URLSearchParams(window.location.search).get('weight') as Scenario | null
  try {
    if (asked && SCENARIOS.includes(asked)) sessionStorage.setItem(KEY, asked)
    const kept = sessionStorage.getItem(KEY) as Scenario | null
    if (kept && SCENARIOS.includes(kept)) return kept
  } catch {
    if (asked && SCENARIOS.includes(asked)) return asked
  }
  return 'lose'
}

function addDays(iso: string, days: number): string {
  const d = new Date(`${iso}T00:00:00Z`)
  d.setUTCDate(d.getUTCDate() + days)
  return d.toISOString().slice(0, 10)
}

function mondayOf(iso: string): string {
  return addDays(iso, -((new Date(`${iso}T00:00:00Z`).getUTCDay() + 6) % 7))
}

interface Client {
  goal: WeightGoal
  start: number
  target: number | null
  today: number | null
  thisWeek: [number | null, number]
  // Closed weekly averages, oldest first, ending last week.
  averages: number[]
  // Weeks back from this one where calories changed.
  changes: { weeksAgo: number; from: number; to: number }[]
  status: { outcome: WeightOutcome; classification: WeightClassification | null } | null
}

const CLIENTS: Record<Scenario, Client> = {
  lose: {
    goal: 'lose',
    start: 73.0,
    target: 68.0,
    today: 70.2,
    thisWeek: [70.3, 4],
    averages: [73.0, 72.8, 72.5, 72.3, 72.2, 71.9, 71.8, 71.8, 71.7, 71.4, 71.1, 70.9, 70.8, 70.6, 70.4],
    changes: [{ weeksAgo: 7, from: 1600, to: 1500 }],
    status: { outcome: 'on_track', classification: null },
  },
  notoday: {
    goal: 'lose',
    start: 73.0,
    target: 68.0,
    today: null,
    thisWeek: [70.3, 3],
    averages: [72.2, 71.9, 71.8, 71.8, 71.7, 71.5, 71.4, 71.3],
    changes: [],
    status: { outcome: 'wait', classification: 'slow' },
  },
  gain: {
    goal: 'gain',
    start: 48.0,
    target: 52.0,
    today: 49.9,
    thisWeek: [49.8, 4],
    averages: [48.2, 48.3, 48.5, 48.5, 48.6, 48.9, 49.1, 49.2, 49.4, 49.6],
    changes: [{ weeksAgo: 5, from: 1850, to: 2000 }],
    status: { outcome: 'on_track', classification: null },
  },
  maintain: {
    goal: 'maintain',
    start: 62.0,
    target: null,
    today: 62.6,
    thisWeek: [62.4, 5],
    averages: [62.1, 62.0, 62.3, 62.2, 62.4, 62.6, 62.5, 62.3, 62.4, 62.2, 62.3, 62.5],
    changes: [],
    status: { outcome: 'on_track', classification: null },
  },
  new: {
    goal: 'lose',
    start: 73.4,
    target: 68.0,
    today: 73.1,
    thisWeek: [73.2, 3],
    averages: [],
    changes: [],
    status: null,
  },
}

export function mockWeight(today: string, weeks: string | null): WeightOverview {
  const c = CLIENTS[scenario()]
  const monday = mondayOf(today)
  const all = c.averages.map((average_kg, i) => ({
    week_start: addDays(monday, -7 * (c.averages.length - i)),
    average_kg,
    readings: 5 + (i % 3),
  }))
  const range = weeks === 'all' || weeks === null ? null : Number(weeks)
  const shown = range ? all.slice(-range) : all
  const since = shown[0]?.week_start ?? monday
  const lastAvg = c.averages.at(-1) ?? null
  const thisAvg = c.thisWeek[0]
  const change = thisAvg !== null && lastAvg !== null ? Math.round((thisAvg - lastAvg) * 100) / 100 : null
  const band =
    c.goal === 'maintain'
      ? { center_kg: c.start, lower_kg: Math.round(c.start * 0.975 * 10) / 10, upper_kg: Math.round(c.start * 1.025 * 10) / 10 }
      : null
  const toward =
    c.goal === 'maintain'
      ? thisAvg !== null && band !== null && band.lower_kg <= thisAvg && thisAvg <= band.upper_kg
      : change === null
        ? null
        : c.goal === 'lose'
          ? change < 0
          : change > 0
  return {
    goal: c.goal,
    start_weight_kg: c.start,
    target_weight_kg: c.target,
    band,
    today: { date: today, weight_kg: c.today },
    this_week: { week_start: monday, average_kg: thisAvg, readings: c.thisWeek[1] },
    last_week: { week_start: addDays(monday, -7), average_kg: lastAvg, readings: lastAvg === null ? 0 : 5 },
    change_vs_last_week_kg: change,
    toward_goal: toward,
    status: c.status && { week_start: addDays(monday, -7), ...c.status },
    chart: {
      unlocked: all.length > 0,
      readings_needed: all.length > 0 ? 0 : Math.max(0, 4 - c.thisWeek[1]),
      unlocks_on: all.length > 0 ? null : addDays(monday, 6),
      weeks: shown,
    },
    calorie_changes: c.changes
      .map((ch) => ({ date: addDays(monday, -7 * ch.weeksAgo + 1), from_kcal: ch.from, to_kcal: ch.to }))
      .filter((ch) => ch.date >= since),
    timezone: 'Asia/Kolkata',
  }
}
