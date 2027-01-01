<p align="center">
  <img src="docs/assets/pipeline.svg?v=8697014c" width="100%" alt="The medallion pipeline: landing JSON flows into bronze, five silver tables, gold_daily_recovery and gold_recovery_score, and ends as a recovery card on the phone">
</p>

# garmin-health-lakehouse

A bronze → silver → gold lakehouse on **Databricks** over my own Garmin Connect health
data: sleep, HRV, resting heart rate, breathing, stress, readiness and workouts. Every
morning at 7 AM it pulls the night's data, refreshes the medallion, scores how recovered
I am against my own last week, and **sends the result to my phone** with a suggested
workout.

<p align="center">
  <b>Lakeflow declarative pipeline</b> · Auto Loader · Auto CDC (SCD 2) · Asset Bundles ·
  PySpark · AI Functions · Pushover · 303 tests on synthetic data · no health data in git
</p>

<p align="center">
  <a href="#every-morning-on-my-phone">On my phone</a> ·
  <a href="#how-a-morning-runs">How a morning runs</a> ·
  <a href="#the-medallion">The medallion</a> ·
  <a href="#recovery-score">Recovery score</a> ·
  <a href="#the-coach-note">Coach note</a> ·
  <a href="#results">Results</a> ·
  <a href="#how-to-run">How to run</a>
</p>

## Every morning on my phone

<table>
<tr>
<td width="44%" valign="top">
  <img src="docs/assets/phone.svg?v=1c49c566" width="100%" alt="A phone lock screen at 7:05 with the notification Recovery 74% Green and the recovery card below it (synthetic numbers)">
</td>
<td valign="top">

**The notification.** The title is the score and its band; the body lists the four
drivers and a suggested workout. Green and yellow days arrive quietly, red days ping.

**The card.** A ring that fills to the score in the band's color, then one row per
driver. An arrow means the value moved away from **my own 7-day baseline**: green when
that's good (HRV up, resting HR down), red when it isn't. No arrow means normal.

**The bands.**
- 🟢 **67–99** recovered, ready for a hard day
- 🟡 **34–66** maintaining, moderate strain
- 🔴 **1–33** rest is what the body needs

**The coach note** says *why* in a sentence: a model hosted in Databricks words it, and
code checks it against the numbers first ([how](#the-coach-note)).

**The widget** shows the same card on the home or lock screen. Old data turns grey and
says its date, so yesterday never passes for today
([setup](docs/setup.md#iphone-widget)).

**The suggestion** comes from the band and the acute:chronic training-load ratio, so a
green day after a big ramp in load still says "quality over volume".

<sub>The picture uses synthetic numbers. Real cards are rendered in Databricks from
`gold_recovery_score` and go straight to Pushover; they never touch this repo.</sub>

</td>
</tr>
</table>

## How a morning runs

<p align="center">
  <img src="docs/assets/daily.svg?v=86c0b7bd" width="100%" alt="One morning: the job starts at 7:00, the medallion refreshes at about 7:02, the card reaches the phone at about 7:05, and a keep-alive check runs at 9:07">
</p>

```mermaid
flowchart LR
  subgraph job["Databricks job garmin-daily · 7:00 AM Central"]
    ingest["<b>ingest</b><br/>Garmin → landing JSON<br/>(last 7 days, recent 2 re-pulled)"]
    medallion["<b>medallion</b><br/>bronze → silver → gold → score"]
    notify["<b>notify</b><br/>coach note → card → Pushover"]
    ingest --> medallion --> notify
  end
  notify --> phone(["📱 recovery card"])
  notify -- "latest.json,<br/>private GitHub repo" --> widget(["📱 home screen widget"])
  check{"<b>9:07 keep-alive</b><br/>launchd on my Mac"}
  check -- "today's run succeeded, is still<br/>running, or only notify failed" --> ok["log OK"]
  check -- "no run today, or a<br/>data task failed" --> start["start the job once"] --> ingest
  check -- "a manual run already failed" --> leave["leave it, log why"]
  check -- "Databricks is blocked, or the<br/>watch synced too late" --> mac["<b>Mac fallback</b><br/>same scoring code, local Spark"]
  mac -- "card + widget" --> phone
  mac -- "still no fresh data" --> alert(["🔔 alert on the phone"])
```

<details>
<summary><b>Why there's a keep-alive at all</b></summary>

On Databricks Free Edition the scheduler twice stopped starting the morning run without
pausing the job or logging anything, both times 4–5 days after the workspace was last
used interactively. `scripts/ensure_daily_run.py` runs on the laptop at 9:07, looks at
today's runs and starts one only when the data is actually stale: a run where only the
phone card failed counts as done, so the data isn't re-ingested and the card can't
arrive twice. Setup: [docs/setup.md](docs/setup.md#keep-the-daily-run-going-free-edition).

</details>

## Problem

My watch collects a lot of health data, but it's locked in an app as separate screens.
To answer "how recovered am I today compared with my normal?" those signals have to be
joined day by day and compared against my own recent baseline. That's a data
engineering problem before it's an ML problem: the data needs reliable daily ingestion,
deduplication, typing and history.

## The medallion

| Layer | Tables | What it does |
|-------|--------|--------------|
| **Landing** | UC Volume `landing/<endpoint>/<date>.json` | one file per endpoint per day, written atomically by the 7 AM ingest |
| 🥉 **Bronze** | `bronze_garmin_raw` | Auto Loader, append-only streaming table, payload kept as raw JSON, Change Data Feed on |
| 🥈 **Silver** | `silver_daily_summary`, `silver_sleep`, `silver_hrv`, `silver_training_readiness` | typed rows; Auto CDC with **SCD type 2** keyed on the day, so a late sync opens a new version only when a value really changes |
| 🥈 **Silver** | `silver_activities` | one row per workout; **SCD type 1** keyed on `activity_id` (a re-fetch overwrites it) |
| 🥇 **Gold** | `gold_daily_recovery`, `gold_recovery_score` | materialized views: one row per day, last night vs the previous 7, training load, the score and the suggestion |
| 🥇 **Gold** | `gold_coach_note` | table written by the `notify` task: each day's checked note and its source |

<details>
<summary><b>The pipeline in text, with the table types</b></summary>

```
Garmin Connect ──(garminconnect, 7 AM job)──▶ UC Volume: landing/<endpoint>/<date>.json
                                                 │  Auto Loader (incremental: new files only)
                                                 ▼
 BRONZE  bronze_garmin_raw          STREAMING TABLE, append-only, Change Data Feed on;
                                    one row per file, payload kept as raw JSON text
                                                 │  stream → parse (temporary views)
                                                 ▼  Auto CDC (create_auto_cdc_flow)
 SILVER  silver_daily_summary  silver_sleep  silver_hrv  silver_training_readiness
                                    STREAMING TABLES, SCD TYPE 2 keyed on calendar_date,
                                    ordered by fetched_at; a new version only when a
                                    value changes. silver_activities: SCD type 1.
                                                 │  current rows (__END_AT IS NULL)
                                                 ▼
 GOLD    gold_daily_recovery        MATERIALIZED VIEW, one row per day: today's signals
                                    vs my previous 7-day baseline + acute:chronic load
```

</details>

<details>
<summary><b>Design decisions</b> (raw bronze, re-fetches, CDC without a change feed, stream-safe parsing)</summary>

- **Bronze never parses the payload.** Garmin's API is unofficial and changes without
  notice. Storing raw JSON text means a renamed field can't break ingestion. Only
  silver's field map (`FIELDS` in `transforms.py`) needs updating.
- **One file per endpoint per day, re-fetched for recent days.** Garmin keeps updating
  "today" and "last night" as the watch syncs. The last 2 days are re-pulled each run,
  and bronze keeps every version. Days with no data get a `null` marker file so they
  aren't requested forever.
- **Incremental, not full scans.** Garmin's API has no change feed, so the source can't
  provide CDC. The pipeline builds its own instead:
  - Auto Loader only reads landing files it hasn't seen before.
  - Bronze is an append-only streaming table with Change Data Feed enabled.
  - Silver uses **Auto CDC with SCD type 2**: every re-fetch is upserted by key and
    ordered by `fetched_at`.
  - `track_history_except_column_list=["fetched_at"]` makes an identical re-fetch a
    no-op, so a new version (with `__START_AT`/`__END_AT`) only opens when Garmin
    actually revises a value, for example last night's sleep after a late sync.
  - Gold reads only the current rows.
- **Parsing is stream-safe.** `parse_*` functions use no windows or aggregations. A
  local test runs each one on a real Spark stream, and another test proves the old
  `row_number()` dedup would be rejected on a stream.
- **Baselines exclude the current day.** "HRV 20% below baseline" compares last night
  with the 7 nights before it, not with a window that includes itself.
- **Logic is separate from orchestration.** `pipelines/garmin_pipeline.py` (a
  Databricks notebook in source format, so it opens as a notebook in the UI) only
  declares tables, flows and expectations. All transformations are plain PySpark functions that are
  unit-tested locally on synthetic data.
- **No credentials or health data in git.** Garmin credentials live in a Databricks
  secret scope, real data lives only in Databricks, and tests use synthetic payloads.

</details>

<details>
<summary><b>Gold columns</b> (<code>gold_daily_recovery</code>)</summary>

| Group | Columns |
|-------|---------|
| Sleep | `sleep_score`, `sleep_hours`, `deep_sleep_pct`, `rem_sleep_pct`, `avg_sleep_stress`, `sleep_score_avg_7d`, `sleep_hours_baseline_7d`, `sleep_hours_delta` |
| HRV | `hrv_last_night`, `hrv_weekly_avg`, `hrv_status`, `hrv_baseline_7d`, `hrv_vs_baseline_pct` |
| Heart rate | `resting_hr`, `resting_hr_baseline_7d`, `resting_hr_delta` |
| Breathing | `avg_respiration`, `respiration_baseline_7d`, `respiration_delta` |
| Daily load | `avg_stress`, `total_steps`, `body_battery_high/low/charged`, `readiness_score`, `readiness_level` |
| Training | `training_load`, `activity_minutes`, `activity_count`, `acute_load_7d`, `chronic_load_weekly_28d`, `acute_chronic_ratio` |
| Trust | `baseline_days`: how many of the previous 7 days back the baselines |

</details>

## Recovery score

<details open>
<summary><b>How the score is built</b></summary>

`gold_recovery_score` turns each gold row into a **1–99% recovery score**, banded
green (67–99), yellow (34–66) or red (1–33). Every driver is compared against your own
previous 7 days:

| Driver | Weight |
|--------|--------|
| HRV vs baseline | 45% |
| Sleep performance (hours slept ÷ hours needed) | 25% |
| Resting HR vs baseline | 20% |
| Respiratory rate change | 10% |

A day needs last night's HRV or sleep to get a score. Without both (watch not worn
overnight) the card says **not enough data** instead: resting heart rate alone once scored
a day 4% and red. `score_status` records `scored`, `calibrating` or `not_enough_data`.

Each row also carries a suggested workout, chosen from the band and the acute:chronic
training-load ratio. `card.py` renders the result as a dark recovery card: a score ring
plus a row per driver with arrows vs baseline. `notify.py` (run by the `notebooks/notify_recovery.py`
notebook) sends the card as a Pushover push notification: the `notify` task runs every
morning right after the medallion refresh (setup in [docs/setup.md](docs/setup.md)).
Red days and scores 20 or more points below your 7-day average ping; the rest arrive quietly
(`alerts.py`). With `push_mode: alerts` only those mornings send a card, plus any morning
the widget couldn't be updated.
Sleep performance is measured against `garmin.sleep_need_hours` (8 by default).

The score is a transparent formula on purpose. It's easy to explain, and it's the
benchmark the open-source model in [#6](https://github.com/ajesqueda/garmin-health-lakehouse/issues/6)
has to beat.

</details>

## The coach note

One or two sentences on why today's score is what it is, for example (synthetic numbers):

> Your HRV was 12.4% above your 7-day baseline, which lifted your score, but resting
> heart rate 2.2 bpm above baseline held it back.

**Python calculates, the model only explains.** The score, the band and the suggested
workout are fixed before the model is asked, and nothing it writes can change them.

```mermaid
flowchart LR
  row["today's gold row"] --> facts["<b>facts()</b><br/>rounded, in words,<br/>reasons ranked"]
  facts --> model["<b>Llama 3.3 70B</b><br/>ai_query, inside the workspace"]
  model --> check{"<b>check_note()</b>"}
  check -- "passes" --> card(["card + gold_coach_note"])
  check -- "rejected: one retry,<br/>told what was wrong" --> model
  check -- "rejected twice, slow<br/>or unavailable" --> template["template"] --> card
```

<details>
<summary><b>What gets a note rejected</b></summary>

- a number that isn't in the facts for the measure it's attached to
- the wrong direction ("HRV below baseline" when it was above, or any direction for a
  measure in its normal range)
- "helped" where the measure hurt the score, or the other way round
- the wrong band color, or a word for size the code can't verify ("slightly")
- training advice or a health conclusion
- more than two sentences or 260 characters

It's a strict filter, not proof that a sentence is true: when in doubt it rejects, and the
template takes over. `gold_coach_note` keeps each day's note, where it came from and the
rejection reasons.

</details>

<details>
<summary><b>What replaying 20 real days changed</b></summary>

The first version passed 16 of 20 days. Reading the output showed problems a pass rate
hides:

- All 4 rejections were correct notes: the checker didn't know "you scored 75%" was about
  the score.
- Nothing checked "helped" and "hurt", and the prompt listed measures in their normal range
  as reasons, so some accepted notes blamed the wrong thing. Now a measure needs to be out
  of its range and to have moved the score by 2 points.
- On an ordinary day there's nothing to explain, so the model isn't called.

After the fixes the model wrote 16 of the 20 notes, all accepted the first time, and the
other 4 were ordinary days. That's the same 20 days the rules were tuned on, so it's a
sanity check rather than an accuracy figure.

</details>

## Results

First production run on Databricks Free Edition (serverless), 2026-10-27:

| Layer | Rows | Notes |
|-------|------|-------|
| Landing (Volume) | 60 files | 5 endpoints × 7 days, plus re-fetched versions of the 2 most recent days |
| `bronze_garmin_raw` | 60 | every file, payload kept as raw JSON |
| Silver | 7–11 per table | 11 activities; 7–8 days for sleep, HRV, readiness and daily summary |
| `gold_daily_recovery` | 8 days | baselines fill in as history builds (`baseline_days` 0 → 7) |

**Field coverage:** every mapped silver column was populated on 100% of days that had
data. The JSON paths in `FIELDS` held up against real Garmin payloads.

**End-to-end runtime:** about 3 minutes for ingest plus the pipeline refresh, on serverless
compute.

<details>
<summary><b>Seven problems the real runs exposed, and the fix for each</b></summary>

1. **`garminconnect` needs Python 3.12.** Serverless environment 2 runs 3.11, so the
   job now pins environment version 4.
2. **MFA blocks password logins.** An unattended morning job can't type a code, so the job
   uses saved tokens from a one-time interactive login (`scripts/create_garmin_tokens.py`).
3. **Serverless clocks run on UTC.** At 7 PM in Kansas the job thought it was already
   tomorrow. "Today" is now computed in `America/Chicago`.
4. **`raise SystemExit(0)` fails a Databricks task.** Databricks treats any
   `SystemExit` as a failure, so the entry point only raises on a real error.
5. **Saved tokens went stale after 3 days (Oct 31).** Garmin rotates the refresh token
   on every refresh, but the job kept logging in from the original copy in the secret
   and never saved the new one. Ingest started failing with `Failed to retrieve social
   profile`, and after three failed days the Free Edition scheduler stopped starting runs
   at all. The job now writes the rotated tokens to a separate `auth` Volume after every
   login and reads them first the next day (`login_with_token_store`); the secret is only
   the seed and the fallback after regenerating. See
   [docs/setup.md](docs/setup.md#troubleshooting-the-daily-job-stopped).
6. **The schedule went quiet while everything was healthy (Nov 16–18).** Runs succeeded
   Nov 11–15, then the scheduler stopped starting them, again without a pause event.
   Both silent stops came 4–5 days after the workspace was last used interactively,
   which points at Free Edition idling an unused workspace. A redeploy and one manual run
   recovered it and filled the gap. Since then `scripts/ensure_daily_run.py` runs on the
   laptop each morning and starts the job if the scheduler skipped it.
7. **Databricks blocked all compute for 8 days (Nov 24 – Dec 1).** Every trigger failed
   with "Triggering new runs … is currently disabled temporarily" and the SQL warehouse
   wouldn't start: a Free Edition fair-usage block, not this code. When it lifted, one
   run with `days: 14` backfilled the whole gap. The keep-alive saw it on day one but
   only wrote to a log file, so an alert is next.

</details>

## How to run

**Locally (tests only, no Garmin account needed):**

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/ruff check . && .venv/bin/pytest
```

The tests start a local Spark session, so they need Java 17 or newer.

**On Databricks Free Edition:** see [docs/setup.md](docs/setup.md). In short:

```bash
databricks auth login --host https://<workspace>.cloud.databricks.com --profile free
databricks secrets create-scope garmin --profile free
databricks secrets put-secret garmin email --profile free
databricks secrets put-secret garmin password --profile free   # or a `tokens` secret
databricks bundle deploy
databricks bundle run garmin_daily
```

## Predict tomorrow with a Markov chain

`health_markov` is a small command-line tool that learns from your own history which
day tends to follow which. You give it two numbers from this morning, hours slept and
overnight HRV, and it places today in one of four states:

|                  | HRV at/above your median | HRV below your median |
|------------------|--------------------------|-----------------------|
| slept ≥ 7 h      | well rested              | slept well, HRV low   |
| slept < 7 h      | short sleep, HRV ok      | run down              |

It counts how often each state was followed by each other state in
`gold_daily_recovery` (read live through the Databricks CLI), turns the counts into a
transition matrix P, and reports the odds for tomorrow (or k days ahead, `Pᵏ`) plus the
long-run share of days in each state (P's eigenvector for λ = 1).

```bash
databricks auth login --profile free      # if the CLI login has expired
PYTHONPATH=src .venv/bin/python -m garmin_lakehouse.health_markov --sleep 6.5 --hrv 42
PYTHONPATH=src .venv/bin/python -m garmin_lakehouse.health_markov --sleep 8 --hrv 55 --days 3
```

<details>
<summary><b>Example output and the choices behind it</b></summary>

The output looks like this (made-up history of 21 days, not real data):

```
Today: 6.5 h sleep, HRV 42 ms -> run down
  (cuts: sleep 7 h, HRV 50 ms = your median)

In 1 day:
   28.6%  well rested
   28.6%  slept well, HRV low
   28.6%  run down
   14.3%  short sleep, HRV ok

Long run, share of days:
   35.9%  well rested
   25.8%  short sleep, HRV ok
   22.1%  slept well, HRV low
   16.1%  run down

Based on 20 day-to-day transitions; 3 of them start from 'run down'.
Few examples from this state, so these odds lean on smoothing and will firm up as more days come in.
```

Some choices worth knowing:

- **Your median, not a fixed number, decides "low HRV".** HRV varies a lot from person
  to person, so 45 ms can be high for one person and low for another. Override with
  `--hrv-cut`, and the sleep line with `--sleep-cut`.
- **Gaps break the chain.** Only consecutive calendar days with both values count, so a
  missing day never turns a two-day move into a one-day move.
- **Add-one smoothing.** With a few weeks of data, many moves simply haven't happened
  yet. Adding 1 to every count keeps them possible instead of exactly 0, and the tool
  says how many examples its answer rests on.
- **It's a Markov chain.** It assumes tomorrow depends only on today, not on the whole
  week. That's a simplification: training load, illness or travel aren't in it.

The matrix math (steady states, matrix powers, how fast a chain forgets where it
started) is worked through from scratch in
[ml-from-scratch/markov](https://github.com/ajesqueda/ml-from-scratch/tree/main/markov).

</details>

## Layout

```
databricks.yml                 bundle: schema, volumes, pipeline, 7 AM job (3 tasks)
pipelines/garmin_pipeline.py   notebook: Lakeflow tables, Auto CDC flows, expectations
notebooks/ingest_garmin.py     job task 1: reads secrets, pulls Garmin data
notebooks/notify_recovery.py   job task 3: renders today's card and sends it
src/garmin_lakehouse/
  ingest.py                    Garmin -> landing JSON (idempotent, rate-limit aware)
  transforms.py                bronze parse, stream-safe silver parse, gold features
  recovery.py                  the 1-99 score, its band and the suggested workout
  card.py                      the recovery card (PNG) and the notification text
  alerts.py                    red-day and big-drop alerts, and which mornings push
  mac_fallback.py              today's card made on the Mac when Databricks can't
  notify.py                    Pushover sender: retries only when the card wasn't taken
  health_markov.py             CLI: sleep + HRV -> state -> Markov odds for tomorrow
scripts/
  create_garmin_tokens.py      one-time local login that saves reusable tokens
  ensure_daily_run.py          9:07 check: start the job if it was skipped, alert if that fails
  install_mac_check.sh         installs the 9:07 check (and the fallback) on a Mac
  make_readme_assets.py        draws the animated SVGs in this README
docs/assets/                   pipeline.svg, phone.svg, daily.svg
tests/                         pytest + local Spark on synthetic data
```

## Status

- ✅ **Phase 1, medallion pipeline:** running daily since 2026-10-27; at 7:00 AM Central
  since 2026-12-01 (at 6 AM, last night's HRV often hadn't synced yet)
- ✅ **Phase 2, recovery score v1:** a transparent formula, live in `gold_recovery_score`
  ([#5](https://github.com/ajesqueda/garmin-health-lakehouse/issues/5))
- ✅ **Phase 3, daily card on the phone:** Pushover notification with the card and a
  suggested workout, live since 2026-12-01 ([#7](https://github.com/ajesqueda/garmin-health-lakehouse/issues/7),
  [#8](https://github.com/ajesqueda/garmin-health-lakehouse/issues/8))
- ⏳ **Next:** an open-source model that has to beat the formula
  ([#6](https://github.com/ajesqueda/garmin-health-lakehouse/issues/6))
