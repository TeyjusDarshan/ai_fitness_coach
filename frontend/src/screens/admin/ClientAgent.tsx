import { Fragment, useEffect, useState } from 'react'
import { ApiError } from '../../api'
import {
  addDietAgentFact,
  fetchDietAgent,
  fetchMealPlanPdfUrl,
  removeDietAgentFact,
  resolveDietAgentFlag,
  type DietAgentFact,
  type DietAgentFactTopic,
  type DietAgentPlan,
  type DietAgentQuestion,
  type DietAgentRun,
  type DietAgentView,
} from '../../adminApi'
import { formatDayDate } from '../../utils'

const TOPICS: DietAgentFactTopic[] = ['health', 'dislike', 'preference', 'diet_rule', 'routine', 'event', 'other']
const TOPIC_LABELS: Record<DietAgentFactTopic, string> = {
  health: 'Health',
  dislike: 'Dislike',
  preference: 'Preference',
  diet_rule: 'Diet rule',
  routine: 'Routine',
  event: 'Event',
  other: 'Other',
}
const FACT_STATUS: Record<DietAgentFact['status'], string> = {
  active: 'Active',
  removed: 'Removed',
  superseded: 'Replaced',
  expired: 'Expired',
}
const FACT_SOURCE: Record<DietAgentFact['source'], string> = {
  agent: 'agent',
  compaction: 'summary',
  coach: 'coach',
}
const KIND_LABELS: Record<DietAgentPlan['kind'], string> = {
  full: 'Full day',
  partial: 'Her plan, changed',
  scratch: 'Made from scratch',
}
const QUESTION_STATUS: Record<DietAgentQuestion['status'], string> = {
  pending: 'Sending',
  sent: 'Sent',
  shadow: 'Shadow (not sent)',
  skipped_window_closed: 'Not sent: window closed',
  failed: 'Failed',
}
const DEFAULT_RATE = 94
const MAX_FACT_CHARS = 500

function formatWhen(iso: string): string {
  return new Date(iso).toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' })
}

function rupees(usd: number, rate: number): string {
  return `₹${(usd * rate).toFixed(2)}`
}

function json(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}

// Coach-only: what the diet agent knows about her and what it has done —
// whether it really sends (shadow or live), the lasting facts it keeps (the
// coach can add and remove them), things it flagged for the coach, each
// turn with the tools it called, the plans it built (with their PDFs), the
// 8 pm questions and the recent conversation both ways.
export function ClientAgent({
  adminKey,
  userId,
  onUnauthorized,
}: {
  adminKey: string
  userId: string
  onUnauthorized: () => void
}) {
  const [data, setData] = useState<DietAgentView | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [reload, setReload] = useState(0)

  function handleError(err: unknown, fallback: string) {
    if (err instanceof ApiError && err.status === 401) onUnauthorized()
    else setError(err instanceof Error ? err.message : fallback)
  }

  useEffect(() => {
    let cancelled = false
    fetchDietAgent(adminKey, userId)
      .then((result) => {
        if (cancelled) return
        setData(result)
        setError(null)
      })
      .catch((err) => !cancelled && handleError(err, 'Could not load the diet agent.'))
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [adminKey, userId, reload])

  const refresh = () => setReload((n) => n + 1)
  const rate = data?.usd_inr_rate || DEFAULT_RATE

  return (
    <div className="card admin__section client-agent">
      <div className="client-food__head">
        <h3 className="monitor__section-title">Diet agent</h3>
        {data && (
          <span className={`monitor__chip${data.mode === 'shadow' ? ' monitor__chip--skipped' : ''}`}>
            {data.mode === 'shadow' ? 'Shadow — nothing is sent' : 'Live'}
          </span>
        )}
      </div>
      {error && <div className="error-banner">{error}</div>}
      {!data && !error && <p className="admin__muted">Loading…</p>}
      {data && (
        <>
          <Facts
            facts={data.facts}
            adminKey={adminKey}
            userId={userId}
            onChanged={refresh}
            onError={handleError}
          />
          <Flags flags={data.flags.filter((f) => f.status === 'open')} adminKey={adminKey} onChanged={refresh} onError={handleError} />
          {data.summary && (
            <details>
              <summary className="monitor__label">Conversation summary (v{data.summary.version})</summary>
              <pre className="client-summary__text">{data.summary.summary}</pre>
            </details>
          )}
          <Runs runs={data.runs} rate={rate} />
          <Plans plans={data.plans} adminKey={adminKey} onError={handleError} />
          <Questions questions={data.questions} />
          <Conversation messages={data.messages} />
        </>
      )}
    </div>
  )
}

function Facts({
  facts,
  adminKey,
  userId,
  onChanged,
  onError,
}: {
  facts: DietAgentFact[]
  adminKey: string
  userId: string
  onChanged: () => void
  onError: (err: unknown, fallback: string) => void
}) {
  const [topic, setTopic] = useState<DietAgentFactTopic>('health')
  const [text, setText] = useState('')
  const [expires, setExpires] = useState('')
  const [busy, setBusy] = useState(false)

  async function add() {
    setBusy(true)
    try {
      await addDietAgentFact(adminKey, userId, { topic, fact: text.trim(), expires_on: expires || null })
      setText('')
      setExpires('')
      onChanged()
    } catch (err) {
      onError(err, 'Could not add the fact.')
    } finally {
      setBusy(false)
    }
  }

  async function remove(fact: DietAgentFact) {
    if (!window.confirm(`Remove "${fact.fact}"? The agent will stop using it.`)) return
    try {
      await removeDietAgentFact(adminKey, fact.id)
      onChanged()
    } catch (err) {
      onError(err, 'Could not remove the fact.')
    }
  }

  return (
    <>
      <div className="monitor__label">Facts</div>
      {facts.length === 0 ? (
        <p className="admin__muted">Nothing remembered yet.</p>
      ) : (
        <div className="costs__scroll">
          <table className="costs__table">
            <thead>
              <tr>
                <th>Topic</th>
                <th>Fact</th>
                <th>Dates</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {facts.map((fact) => (
                <tr key={fact.id} style={fact.status === 'active' ? undefined : { opacity: 0.55 }}>
                  <td>{TOPIC_LABELS[fact.topic] ?? fact.topic}</td>
                  <td>
                    {fact.fact}
                    {fact.quote && <div className="admin__muted">“{fact.quote}”</div>}
                  </td>
                  <td className="admin__muted">
                    {formatDayDate(fact.created_at.slice(0, 10))} · {FACT_SOURCE[fact.source] ?? fact.source}
                    {fact.expires_on && ` · until ${formatDayDate(fact.expires_on)}`}
                    {fact.status !== 'active' && ` · ${FACT_STATUS[fact.status]}`}
                  </td>
                  <td>
                    {fact.status === 'active' && (
                      <button type="button" className="btn-link" onClick={() => void remove(fact)}>
                        Delete
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div className="monitor__row">
        <select
          className="login-screen__input"
          value={topic}
          onChange={(e) => setTopic(e.target.value as DietAgentFactTopic)}
          disabled={busy}
          aria-label="Topic"
        >
          {TOPICS.map((t) => (
            <option key={t} value={t}>
              {TOPIC_LABELS[t]}
            </option>
          ))}
        </select>
        <input
          className="login-screen__input"
          value={text}
          maxLength={MAX_FACT_CHARS}
          placeholder="A fact the agent should keep, e.g. Allergic to peanuts"
          onChange={(e) => setText(e.target.value)}
          disabled={busy}
          aria-label="Fact"
        />
        <input
          className="login-screen__input"
          type="date"
          value={expires}
          onChange={(e) => setExpires(e.target.value)}
          disabled={busy}
          aria-label="Expires on (optional)"
          title="Expires on (optional)"
        />
        <button className="btn-secondary" disabled={busy || !text.trim()} onClick={() => void add()}>
          {busy ? 'Adding…' : 'Add fact'}
        </button>
      </div>
    </>
  )
}

function Flags({
  flags,
  adminKey,
  onChanged,
  onError,
}: {
  flags: DietAgentView['flags']
  adminKey: string
  onChanged: () => void
  onError: (err: unknown, fallback: string) => void
}) {
  const [busy, setBusy] = useState<number | null>(null)

  async function resolve(id: number) {
    setBusy(id)
    try {
      await resolveDietAgentFlag(adminKey, id)
      onChanged()
    } catch (err) {
      onError(err, 'Could not resolve the flag.')
    } finally {
      setBusy(null)
    }
  }

  return (
    <>
      <div className="monitor__label">Open flags</div>
      {flags.length === 0 ? (
        <p className="admin__muted">Nothing for you right now.</p>
      ) : (
        flags.map((flag) => (
          <div key={flag.id} className="coach-ai__item">
            <div className="coach-ai__item-head">
              <span className="coach-ai__name">{flag.reason}</span>
              <span className="admin__muted">
                {formatWhen(flag.created_at)}
                {flag.shadow && ' · shadow'}
              </span>
            </div>
            <div className="coach-ai__actions">
              <button className="btn-secondary" disabled={busy === flag.id} onClick={() => void resolve(flag.id)}>
                {busy === flag.id ? 'Saving…' : 'Resolve'}
              </button>
            </div>
          </div>
        ))
      )}
    </>
  )
}

function Runs({ runs, rate }: { runs: DietAgentRun[]; rate: number }) {
  const [open, setOpen] = useState<number | null>(null)
  return (
    <>
      <div className="monitor__label">Recent turns</div>
      {runs.length === 0 ? (
        <p className="admin__muted">No turns yet.</p>
      ) : (
        <div className="costs__scroll">
          <table className="costs__table">
            <thead>
              <tr>
                <th>When</th>
                <th>Status</th>
                <th>Tools</th>
                <th className="costs__num">Cost</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((run) => {
                const expanded = open === run.id
                return (
                  <Fragment key={run.id}>
                    <tr
                      className={`costs__row${expanded ? ' costs__row--open' : ''}`}
                      onClick={() => setOpen(expanded ? null : run.id)}
                    >
                      <td>
                        <button type="button" className="costs__client" aria-expanded={expanded}>
                          <span className="costs__caret" aria-hidden>
                            {expanded ? '▾' : '▸'}
                          </span>
                          <span className="costs__name">{formatWhen(run.started_at)}</span>
                        </button>
                      </td>
                      <td>
                        {run.agent && <span>{run.agent} · </span>}
                        {run.status}
                        {run.mode === 'shadow' && <span className="admin__muted"> · shadow</span>}
                      </td>
                      <td className="admin__muted">{run.steps.map((s) => s.tool).join(', ') || '—'}</td>
                      <td className="costs__num">{rupees(run.cost_usd, rate)}</td>
                    </tr>
                    {expanded && (
                      <tr className="costs__detail">
                        <td colSpan={4}>
                          <p className="admin__muted">
                            {run.trigger} · {run.model ?? 'model —'} · {run.tokens.input.toLocaleString('en-IN')} in /{' '}
                            {run.tokens.output.toLocaleString('en-IN')} out
                            {run.tokens.cache_read > 0 && ` · ${run.tokens.cache_read.toLocaleString('en-IN')} cached`}
                          </p>
                          {run.steps.map((step, i) => (
                            <details key={i}>
                              <summary>
                                {i + 1}. {step.tool}
                                {step.shadow && <span className="admin__muted"> (shadow)</span>}
                              </summary>
                              <div className="admin__muted">Input</div>
                              <pre className="client-summary__text">{json(step.input)}</pre>
                              <div className="admin__muted">Output</div>
                              <pre className="client-summary__text">{json(step.output)}</pre>
                            </details>
                          ))}
                          {run.final_text && <pre className="client-summary__text">{run.final_text}</pre>}
                          {run.error && <div className="admin__hint admin__hint--error">{run.error}</div>}
                        </td>
                      </tr>
                    )}
                  </Fragment>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </>
  )
}

function Plans({
  plans,
  adminKey,
  onError,
}: {
  plans: DietAgentPlan[]
  adminKey: string
  onError: (err: unknown, fallback: string) => void
}) {
  async function openPdf(planId: number) {
    // Opened before the request so the browser doesn't treat it as a popup.
    const tab = window.open('', '_blank')
    try {
      const { url } = await fetchMealPlanPdfUrl(adminKey, planId)
      if (tab) tab.location.href = url
      else window.location.href = url
    } catch (err) {
      tab?.close()
      onError(err, 'Could not open the PDF.')
    }
  }

  return (
    <>
      <div className="monitor__label">Plans</div>
      {plans.length === 0 ? (
        <p className="admin__muted">No plans yet.</p>
      ) : (
        <div className="costs__scroll">
          <table className="costs__table">
            <thead>
              <tr>
                <th>Day</th>
                <th>Kind</th>
                <th>Status</th>
                <th>Failing checks</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {plans.map((plan) => {
                const failing = (plan.checks ?? []).filter((c) => !c.ok)
                return (
                  <tr key={plan.id}>
                    <td>{formatDayDate(plan.plan_date)}</td>
                    <td>
                      {KIND_LABELS[plan.kind] ?? plan.kind}
                      <span className="admin__muted"> · {plan.items.length} dishes</span>
                    </td>
                    <td>
                      {plan.status === 'sent' ? 'Sent' : 'Draft'}
                      {plan.shadow && <span className="admin__muted"> · shadow</span>}
                    </td>
                    <td className={failing.length ? undefined : 'admin__muted'}>
                      {failing.length ? failing.map((c) => c.message).join('; ') : 'All pass'}
                    </td>
                    <td>
                      {plan.pdf_path && (
                        <button type="button" className="btn-link" onClick={() => void openPdf(plan.id)}>
                          PDF
                        </button>
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </>
  )
}

function Questions({ questions }: { questions: DietAgentQuestion[] }) {
  if (questions.length === 0) return null
  return (
    <>
      <div className="monitor__label">8 pm questions</div>
      <div className="monitor__row">
        {questions.map((q) => (
          <span
            key={q.id}
            className={`monitor__chip${q.status === 'sent' ? '' : ' monitor__chip--skipped'}`}
            title={q.error ?? undefined}
          >
            {formatDayDate(q.plan_date)}: {QUESTION_STATUS[q.status] ?? q.status}
          </span>
        ))}
      </div>
    </>
  )
}

function Conversation({ messages }: { messages: DietAgentView['messages'] }) {
  return (
    <details>
      <summary className="monitor__label">Recent conversation ({messages.length})</summary>
      {messages.length === 0 ? (
        <p className="admin__muted">No messages yet.</p>
      ) : (
        <div className="costs__scroll">
          <table className="costs__table">
            <tbody>
              {messages.map((m) => (
                <tr key={m.id} style={m.shadow ? { opacity: 0.5 } : undefined}>
                  <td className="admin__muted">{formatWhen(m.created_at)}</td>
                  <td>{m.direction === 'in' ? 'Her' : m.shadow ? 'Agent (not sent)' : 'Us'}</td>
                  <td>
                    {m.kind !== 'text' && <span className="admin__muted">[{m.kind}] </span>}
                    {m.text}
                    {m.english_text && m.english_text !== m.text && (
                      <div className="admin__muted">{m.english_text}</div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </details>
  )
}
