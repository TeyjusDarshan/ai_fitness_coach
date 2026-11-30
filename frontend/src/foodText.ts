// Every word on the client's diet and weight screens. The one-time setup
// keeps its own strings (DietSetupScreen).

// Dates on the food screens: "Thu, 20 Nov".
const DAY_FORMAT = new Intl.DateTimeFormat('en-IN', { day: 'numeric', month: 'short', weekday: 'short' })

export function formatFoodDay(iso: string): string {
  const [year, month, day] = iso.split('-').map(Number)
  return DAY_FORMAT.format(new Date(year, month - 1, day))
}

export const TEXT = {
  // Shared
  back: 'Back',
  failed: 'Something went wrong. Please try again.',
  remove: 'Remove',
  removeThing: (name: string) => `Remove ${name}`,
  less: (name: string) => `Less ${name}`,
  more: (name: string) => `More ${name}`,
  about: 'about ',
  proteinG: (grams: number) => `${grams} g protein`,

  // Your Food
  title: 'Your Food',
  allDays: 'All days',
  whichDays: 'Which days',
  today: 'Today',
  pastDays: (n: number) => `Past ${n} Day Logs`,
  dailyGoal: 'Daily Goal',
  calories: 'Calories',
  protein: 'Protein',
  fibre: 'Fibre',
  carbs: 'Carbs',
  fat: 'Fat',
  beingChecked: 'Being checked',
  workingOutOne: 'Working out one recording…',
  couldNotUnderstandOne: "We couldn't understand one recording.",
  // A meal she said she skipped.
  skippedMeal: 'Skipped',
  skippedMeals: (meals: string) => `Skipped: ${meals}`,
  emptyToday:
    'Nothing logged today yet. Tap the mic and say what you ate, the way you would tell a friend: “moonu idli, oru karandi sambar, oru tumbler coffee”.',
  emptyDay: 'Nothing was logged on this day.',
  overview: 'Nutrition Overview',
  overviewSub: (n: number) => `What you ate over the last ${n} days. Tap a day to see what you ate that day.`,
  noLogsYet: 'No logs yet',
  average: (text: string) => `Avg. ${text}`,
  recommended: (text: string) => `Recommended: ${text}`,
  nothingLogged: 'nothing logged',
  record: 'Record what you ate',
  stopRecording: 'Stop recording',
  tapToRecord: 'Tap to record',
  listening: (clock: string) => `Listening ${clock} · tap to stop`,
  sending: 'Sending…',
  sendFailed: "We couldn't send your recording.",
  tryAgain: 'Try again',
  micBlocked: "We couldn't use the microphone. Allow microphone access in your browser settings and try again.",
  noMic: "This browser can't record sound. Open the app in Chrome or Safari.",

  // Review (/food/log/:id)
  backToFood: 'Back to food',
  workingOut: 'Working out what you ate…',
  workingOutHint: "This takes a few seconds. You can go back if you like; we'll save it for you.",
  tryThatAgain: "Let's try that again",
  recordAgain: 'Record again',
  heard: "Here's what we heard",
  heardLead: 'Check the amounts. Tap a dish to see what went into it.',
  nothingLeft: 'Nothing left in this recording.',
  newDish: 'New dish. Your coach will check it.',
  guessed: 'We guessed the amount',
  done: 'Done',

  // Dish (/food/item/:id)
  aboutGrams: (grams: number) => ` · about ${grams} g`,
  couldNotWorkOut: "We couldn't work out the ingredients of this dish. Your coach will check it.",
  noIngredients: 'No ingredients are listed for this dish.',
  assumedLead: 'This is what we think went into your portion. Change anything that is different in your cooking.',
  putBack: 'Put back',
  removed: 'Removed',
  amountOf: (name: string) => `Amount of ${name}`,
  changedFrom: (text: string) => `was ${text}`,
  youChanged: (dish: string) => `You changed what went into this ${dish}.`,
  resetting: 'Resetting…',
  backToEstimate: 'Back to our estimate',

  // Weight (Food card and /food/weight). Weight comes only from WhatsApp.
  weight: 'Weight',
  seeDetails: 'See details',
  vsLastWeek: 'vs last week',
  thisWeekAverage: "This week's average",
  lastWeekAverage: "Last week's average",
  todaysWeight: "Today's weight",
  sendWeightToday: "Send today's weight on WhatsApp",
  startWeight: 'Start',
  targetWeight: 'Target',
  keepingWeight: (kg: string) => `Weight you're keeping: ${kg}`,
  weightTrend: 'Weight Trend',
  weeks: (n: number) => `${n} weeks`,
  allWeeks: 'All',
  whichWeeks: 'How many weeks',
  weeklyAverages: 'Weekly average weight',
  recordMoreDays: (n: number) =>
    `Send your weight for ${n} more ${n === 1 ? 'day' : 'days'} and your first weekly average will show here.`,
  firstWeekPending: 'Your first weekly average will show here once this week ends.',
  firstWeekOn: (day: string) => `Your first weekly average will show here on ${day}.`,
  noWeeksInRange: 'No weekly averages in this period.',
  yourStatus: 'Your Status',
  yourProgress: 'Your Progress',
  lowerLimit: 'Lower limit',
  upperLimit: 'Upper limit',
  calorieChange: (kcal: string) => `${kcal} kcal`,
  // Last Sunday's decision (weight_weeks.outcome), in her words.
  weightStatus: {
    onTrack: 'On track',
    steady: 'Steady',
    targetReached: 'You reached your target!',
    tooFastLose: 'Losing too fast',
    tooFastGain: 'Gaining too fast',
    slow: 'Slow, same plan',
    stalled: 'No change this week, same plan',
    driftUp: 'Slowly rising',
    driftDown: 'Slowly falling',
    samePlan: 'Same plan continues',
    coachLooking: 'Your coach is looking at your food plan',
    not_enough_data: 'Not enough weight readings',
    baseline: 'First week',
    cool_down: 'New plan, your body takes about 2 weeks to adjust',
    period_week: 'Period week, same plan',
    logs_low: 'Too few food logs',
    logs_over: 'Eating a little above your target',
    logs_under: 'Eating a little below your target',
    logs_off: 'Eating a little off your target',
  },

  // Outside the food screens
  dietTab: 'Diet',
}
