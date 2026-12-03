# Meal reminder timer (VM)

`meal-reminders.timer` runs `python -m voice_processor.meal_reminders --due`
every 15 minutes. Each pass reminds every diet-tracking client whose own
local time (`user_profiles.timezone`) has just passed 11:00, 15:00 or 20:00
— within 45 minutes of it — and who hasn't logged the meals due by then
(see `voice_processor/meal_reminders.py`). A pass with nobody due does nothing.

## Install

1. In `meal-reminders.service`, replace `User`, `WorkingDirectory`,
   `EnvironmentFile` and the python path with the values the voice
   processor's existing service uses (`systemctl cat <its unit>`).
2. Copy and enable:

   ```sh
   sudo cp voice_processor/deploy/meal-reminders.service voice_processor/deploy/meal-reminders.timer /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now meal-reminders.timer
   ```

3. Check the next pass:

   ```sh
   systemctl list-timers meal-reminders.timer
   ```

## Try it

```sh
.venv/bin/python -m voice_processor.meal_reminders --due --dry-run               # who is due right now, and why
.venv/bin/python -m voice_processor.meal_reminders --slot lunch --dry-run        # one slot for everyone, now
.venv/bin/python -m voice_processor.meal_reminders --slot lunch --user-id <id>   # one real client
sudo systemctl start meal-reminders.service                                      # a real pass, now
journalctl -u meal-reminders.service --since today                               # what happened
```

Each reminder writes one `meal_reminders` row per client, local date and
slot (sent, skipped_logged, skipped_window_closed, failed), so a slot is never
sent twice on the same day.

# Weight tracking timer (VM)

`weight-jobs.timer` runs `python -m voice_processor.weight_jobs --due` every
15 minutes (see `voice_processor/weight_jobs.py`): it closes each client's
Mon–Sun week once her own Sunday 19:00 has passed (one `weight_weeks` row per
client and week) and, with `WEIGHT_NUDGES_ENABLED=1`, sends the weigh-in
how-to and the 10:00 nudge while her WhatsApp window is open.

Environment (in the same `.env`):

- `WEIGHT_WEEKLY_MODE` — `shadow` (default: weeks are stored for the coach,
  nothing is sent, no calorie suggestions) or `live`.
- `WEIGHT_NUDGES_ENABLED` — `1` to send the how-to and morning nudges; off by default.

Install exactly like the meal reminders, with `weight-jobs.service` /
`weight-jobs.timer`. Try it:

```sh
.venv/bin/python -m voice_processor.weight_jobs --due --dry-run               # every client's decision, nothing stored or sent
.venv/bin/python -m voice_processor.weight_jobs --due --dry-run --user-id <id>
journalctl -u weight-jobs.service --since today
```

# Diet agent worker (VM)

`diet-agent.timer` starts `diet-agent.service` every minute, which runs one
pass of `python -m diet_agent.runtime.worker --once` and exits (nothing stays
in memory between passes; a pass with nobody due takes a few seconds). The
router queues a turn for a diet-tracking client when she messages
(`diet_agent/hooks.py` → `agent_enqueue`, pushed back 90 s by each new
message, never more than 5 min after her first); each pass claims the
clients whose wait is over (3 at a time) and runs a turn for each: a Haiku
dispatcher picks the meal logger (Haiku) and/or the meal planner (Sonnet;
both estimate dishes with Sonnet), each runs its tool loop, then her
conversation is compacted when it's long and the claim is released. Each
turn is a `dispatcher` row in `agent_runs` plus one row per agent it ran
(steps, tokens, cost, status). A reply comes about 1.5–2.5 minutes after
she stops sending. systemd never starts a pass while one is still running.

Environment (in the same `.env`):

- `DIET_AGENT_ENABLED` — `1` to queue turns and run the worker. Off by
  default: each pass then exits at once with status 3 (counted as success).
- `DIET_AGENT_MODE` — `shadow` (default: the agent runs, but never writes her
  meal / weight data or sends WhatsApp; what it would have done is in
  `agent_actions`) or `live`.
- `DIET_AGENT_PROMPT_CACHE` — prompt caching for the agents' loops, on by default (`0` to turn it off)
- `DIET_AGENT_DISPATCH_MODEL`, `DIET_AGENT_LOGGER_MODEL` (default `claude-haiku-5-5`), `DIET_AGENT_PLANNER_MODEL`, `DIET_AGENT_ESTIMATOR_MODEL` (default `claude-sonnet-5-5`), `DIET_AGENT_ESTIMATOR_EFFORT` (unset: the model's default) — optional overrides.

Install exactly like the meal reminders (fix `User`, `WorkingDirectory`,
`EnvironmentFile` and the python path first):

```sh
sudo cp voice_processor/deploy/diet-agent.service voice_processor/deploy/diet-agent.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now diet-agent.timer
systemctl list-timers diet-agent.timer
journalctl -u diet-agent.service -f
```

Try it:

```sh
.venv/bin/python -m diet_agent.runtime.dry_run --user-id <id> --text "2 idli sambar saapten"   # nothing stored or sent
DIET_AGENT_ENABLED=1 .venv/bin/python -m diet_agent.runtime.worker --user-id <id>             # her turn now, outside the queue
DIET_AGENT_ENABLED=1 .venv/bin/python -m diet_agent.runtime.worker --once                     # one claim pass
```

# Diet plan question timer (VM)

`diet-plan-question.timer` runs `python -m diet_agent.plans.question_job --due`
every 15 minutes: at each diet-tracking client's local 20:00–20:45 it asks
once "Naalaikku enna saapida plan pannirukeenga?" (`meal_plan_questions`,
one per client per day) and puts the question into her conversation, so the
agent knows her next notes are tomorrow's plan. In shadow mode it records
the question without sending it; in live mode it sends only while her reply
window is open.

- `DIET_AGENT_PLAN_QUESTION_ENABLED=1` turns the job on (off by default).
- The plan PDF is drawn in pure Python (fpdf2, in `voice_processor/requirements.txt`):
  nothing to install with apt, no browser, no fonts.

```sh
sudo cp voice_processor/deploy/diet-plan-question.service voice_processor/deploy/diet-plan-question.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now diet-plan-question.timer
.venv/bin/python -m diet_agent.plans.question_job --due --dry-run   # who would be asked now; nothing stored or sent
```

Don't run it without `--due` in live mode: that asks every client at once.
