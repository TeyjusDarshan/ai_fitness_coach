import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ApiError, assessDietSetup, completeDietSetup } from '../api'
import { Icon } from '../components/Icon'
import { WheelPicker } from '../components/WheelPicker'
import { useAppState } from '../state/AppStateContext'
import type { BmiCategory, DietGoal, DietSetupAssessment, DietSetupResult } from '../types'

const range = (from: number, to: number) => Array.from({ length: to - from + 1 }, (_, i) => from + i)
const HEIGHTS = range(120, 220)
const WEIGHTS = range(30, 200)
const AGES = range(15, 90)

// Every word she sees here.
const TEXT = {
  title: 'Your Food Plan',
  intro: 'Three questions to work out your daily food goal.',
  height: 'How tall are you?',
  weight: 'How much do you weigh?',
  age: 'How old are you?',
  cm: 'cm',
  kg: 'kg',
  years: 'years',
  next: 'Next',
  back: 'Back',
  calculate: 'Calculate',
  working: 'Working it out…',
  yourBmi: 'Your BMI',
  category: { underweight: 'Underweight', healthy: 'Healthy weight', overweight: 'Overweight' } as Record<BmiCategory, string>,
  recommend: {
    lose: 'We think you may need to lose weight. Is that right?',
    gain: 'We think you may need to gain weight. Is that right?',
    maintain: 'We think you can keep your current weight. Is that right?',
  } as Record<DietGoal, string>,
  yes: 'Yes, that’s right',
  no: 'No',
  choose: 'Choose your goal',
  goal: { lose: 'Lose weight', gain: 'Gain weight', maintain: 'Keep my weight' } as Record<DietGoal, string>,
  daily: 'Your daily goal',
  why: {
    lose: (kcal: number) => `${kcal} calories a day below what you need, to lose weight safely.`,
    gain: (kcal: number) => `${kcal} calories a day above what you need, to gain weight healthily.`,
    maintain: () => 'What you need each day to stay at this weight.',
  } as Record<DietGoal, (kcal: number) => string>,
  kcal: 'kcal',
  protein: 'Protein',
  carbs: 'Carbs',
  fat: 'Fat',
  fibre: 'Fibre',
  start: 'Start tracking',
  targetQuestion: 'What is your target weight?',
  suggested: (kg: number) => `We suggest: ${kg} kg`,
  suggestedWhy: 'A first target you can reach at a healthy pace. You can change it if you like.',
  target: (kg: number) => `Target: ${kg} kg`,
  pace: (kg: number, duration: string, when: string) => `About ${kg} kg a week · ${duration} (${when})`,
  weeks: (n: number) => `about ${n} weeks`,
  months: (n: number) => `about ${n} months`,
  slow: 'This will be slow for your body. Talk to your coach about the right pace.',
  failed: 'Something went wrong. Please try again.',
}

type Step = 'height' | 'weight' | 'age' | 'confirm' | 'choose' | 'target' | 'result'

const MONTH_YEAR = new Intl.DateTimeFormat('en-IN', { month: 'long', year: 'numeric' })

// "about 8 weeks" up to 12 weeks, else months; with the month she gets there.
function timeline(result: DietSetupResult): string | null {
  if (result.weeks === null || result.target_date === null || result.weekly_change_kg === null) return null
  const duration = result.weeks <= 12 ? TEXT.weeks(result.weeks) : TEXT.months(Math.round(result.weeks / 4.345))
  const [year, month, day] = result.target_date.split('-').map(Number)
  return TEXT.pace(result.weekly_change_kg, duration, MONTH_YEAR.format(new Date(year, month - 1, day)))
}
const QUESTION_STEPS: Step[] = ['height', 'weight', 'age']

// The one-time diet setup, shown the first time she opens Diet: height,
// weight and age on scroll wheels -> her BMI and the goal we recommend, which
// she confirms or changes -> her daily goals -> the tracking screen.
export function DietSetupScreen() {
  const navigate = useNavigate()
  const { userId, markDietSetupDone } = useAppState()
  const [step, setStep] = useState<Step>('height')
  const [height, setHeight] = useState(155)
  const [weight, setWeight] = useState(60)
  const [age, setAge] = useState(35)
  const [assessment, setAssessment] = useState<DietSetupAssessment | null>(null)
  const [result, setResult] = useState<DietSetupResult | null>(null)
  // Losing or gaining: the goal, where she picked it, and her target weight.
  const [goal, setGoal] = useState<'lose' | 'gain'>('lose')
  const [pickedOn, setPickedOn] = useState<'confirm' | 'choose'>('confirm')
  const [targetWeight, setTargetWeight] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const inputs = { height_cm: height, weight_kg: weight, age }

  const finish = () => {
    markDietSetupDone()
    navigate('/food', { replace: true })
  }

  const run = async (work: () => Promise<void>) => {
    if (!userId || busy) return
    setBusy(true)
    setError(null)
    try {
      await work()
    } catch (err) {
      // Already done (another tab, a double tap): straight to tracking.
      if (err instanceof ApiError && err.status === 409) finish()
      else setError(TEXT.failed)
    } finally {
      setBusy(false)
    }
  }

  const calculate = () =>
    run(async () => {
      setAssessment(await assessDietSetup(userId!, inputs))
      setStep('confirm')
    })

  const save = (chosen: DietGoal, target: number | null) =>
    run(async () => {
      setResult(await completeDietSetup(userId!, { ...inputs, goal: chosen, target_weight_kg: target }))
      setStep('result')
    })

  // Maintaining saves straight away; losing or gaining asks her target first.
  const pick = (chosen: DietGoal) => {
    const range = chosen === 'maintain' ? undefined : assessment?.target_weights[chosen]
    if (chosen === 'maintain' || !range) return save(chosen, null)
    setGoal(chosen)
    setPickedOn(step === 'choose' ? 'choose' : 'confirm')
    setTargetWeight(range.suggested)
    setStep('target')
  }
  const targetRange = assessment?.target_weights[goal]

  const back = () => {
    setError(null)
    if (step === 'height') navigate('/')
    else if (step === 'weight') setStep('height')
    else if (step === 'age') setStep('weight')
    else if (step === 'confirm') setStep('age')
    else if (step === 'choose') setStep('confirm')
    else if (step === 'target') setStep(pickedOn)
  }

  const questionIndex = QUESTION_STEPS.indexOf(step)
  const wheel = {
    height: { question: TEXT.height, values: HEIGHTS, value: height, set: setHeight, unit: TEXT.cm },
    weight: { question: TEXT.weight, values: WEIGHTS, value: weight, set: setWeight, unit: TEXT.kg },
    age: { question: TEXT.age, values: AGES, value: age, set: setAge, unit: TEXT.years },
  }[step as 'height' | 'weight' | 'age']

  return (
    <div className="screen diet-setup">
      {step !== 'result' && (
        <button className="back-link" onClick={back} disabled={busy}>
          <Icon name="chevronLeft" size={18} />
          {TEXT.back}
        </button>
      )}
      <h1 className="screen-title diet-setup__title">{TEXT.title}</h1>

      {wheel && (
        <>
          <div className="diet-setup__dots" aria-hidden="true">
            {QUESTION_STEPS.map((s, i) => (
              <span key={s} className={`diet-setup__dot${i <= questionIndex ? ' diet-setup__dot--on' : ''}`} />
            ))}
          </div>
          {step === 'height' && <p className="diet-setup__intro">{TEXT.intro}</p>}
          <h2 className="diet-setup__question">{wheel.question}</h2>
          <WheelPicker
            key={step}
            label={wheel.question}
            values={wheel.values}
            value={wheel.value}
            onChange={wheel.set}
            unit={wheel.unit}
          />
          <button
            className="btn-primary diet-setup__action"
            disabled={busy}
            onClick={() => (step === 'age' ? calculate() : setStep(step === 'height' ? 'weight' : 'age'))}
          >
            {step === 'age' ? (busy ? TEXT.working : TEXT.calculate) : TEXT.next}
          </button>
        </>
      )}

      {(step === 'confirm' || step === 'choose') && assessment && (
        <div className="card diet-setup__card">
          <p className="diet-setup__label">{TEXT.yourBmi}</p>
          <p className="diet-setup__bmi">
            {assessment.bmi.toFixed(1)}
            <span className={`diet-setup__category diet-setup__category--${assessment.bmi_category}`}>
              {TEXT.category[assessment.bmi_category]}
            </span>
          </p>
          {step === 'confirm' ? (
            <>
              <p className="diet-setup__recommend">{TEXT.recommend[assessment.recommended_goal]}</p>
              <div className="diet-setup__choices diet-setup__choices--row">
                <button className="btn-secondary" disabled={busy} onClick={() => setStep('choose')}>
                  {TEXT.no}
                </button>
                <button className="btn-primary" disabled={busy} onClick={() => pick(assessment.recommended_goal)}>
                  {busy ? TEXT.working : TEXT.yes}
                </button>
              </div>
            </>
          ) : (
            <>
              <p className="diet-setup__recommend">{TEXT.choose}</p>
              <div className="diet-setup__choices">
                {assessment.allowed_goals.map((goal) => (
                  <button key={goal} className="diet-setup__goal" disabled={busy} onClick={() => pick(goal)}>
                    {TEXT.goal[goal]}
                    <Icon name="chevronRight" size={18} />
                  </button>
                ))}
              </div>
            </>
          )}
        </div>
      )}

      {step === 'target' && targetRange && (
        <>
          <h2 className="diet-setup__question">{TEXT.targetQuestion}</h2>
          <WheelPicker
            key={goal}
            label={TEXT.targetQuestion}
            values={range(targetRange.min, targetRange.max)}
            value={targetWeight}
            onChange={setTargetWeight}
            unit={TEXT.kg}
          />
          <p className="diet-setup__suggested">
            <strong>{TEXT.suggested(targetRange.suggested)}</strong>
            <span>{TEXT.suggestedWhy}</span>
          </p>
          <button className="btn-primary diet-setup__action" disabled={busy} onClick={() => save(goal, targetWeight)}>
            {busy ? TEXT.working : TEXT.calculate}
          </button>
        </>
      )}

      {step === 'result' && result && (
        <>
          <div className="card diet-setup__card">
            <p className="diet-setup__label">{TEXT.daily}</p>
            <p className="diet-setup__kcal">
              {result.targets.energy_kcal.toLocaleString('en-IN')}
              <span>{TEXT.kcal}</span>
            </p>
            <p className="diet-setup__why">{TEXT.why[result.goal](Math.abs(result.adjustment_kcal))}</p>
            {result.target_weight_kg !== null && (
              <div className="diet-setup__target">
                <strong>{TEXT.target(result.target_weight_kg)}</strong>
                <span>{timeline(result) ?? TEXT.slow}</span>
              </div>
            )}
            <div className="diet-setup__macros">
              {(
                [
                  [TEXT.protein, result.targets.protein_g],
                  [TEXT.carbs, result.targets.carbs_g],
                  [TEXT.fat, result.targets.fat_g],
                  [TEXT.fibre, result.targets.fibre_g],
                ] as const
              ).map(([label, grams]) => (
                <div key={label} className="diet-setup__macro">
                  <span className="diet-setup__macro-value">{grams} g</span>
                  <span className="diet-setup__macro-label">{label}</span>
                </div>
              ))}
            </div>
          </div>
          <button className="btn-primary diet-setup__action" onClick={finish}>
            {TEXT.start}
          </button>
        </>
      )}

      {error && <div className="error-banner">{error}</div>}
    </div>
  )
}
