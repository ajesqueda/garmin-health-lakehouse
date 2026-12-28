# Databricks notebook source
# MAGIC %md
# MAGIC # Send today's recovery card (Pushover)
# MAGIC
# MAGIC Reads today's row from `gold_recovery_score`, renders the recovery card (score ring +
# MAGIC driver rows + suggested workout) and sends it as a Pushover push notification.
# MAGIC
# MAGIC A model hosted in this workspace (`ai_query`) writes one or two sentences on *why* the
# MAGIC score is what it is. Its text is checked against the numbers first, and a template
# MAGIC takes over if it's wrong, slow or unavailable (`garmin_lakehouse/coach.py`). The note
# MAGIC is saved to `gold_coach_note`. It runs here, not as its own task, to avoid starting
# MAGIC serverless compute a third time on Free Edition's quota.
# MAGIC
# MAGIC Runs as the `notify` task of `garmin-daily`, right after the medallion refresh.
# MAGIC Setup (Pushover account and secrets): `docs/setup.md`, "Daily push notification".
# MAGIC
# MAGIC | Secret (scope `garmin`) | Value |
# MAGIC |-------------------------|-------|
# MAGIC | `pushover_token` | the Pushover application's API token |
# MAGIC | `pushover_user` | your Pushover user key |
# MAGIC | `widget_github_token` | optional: write access to the private widget repo |

# COMMAND ----------

# MAGIC %pip install matplotlib requests --quiet

# COMMAND ----------

dbutils.library.restartPython()

# COMMAND ----------

dbutils.widgets.text("src", "", "Bundle src/ path")
dbutils.widgets.text("table", "workspace.garmin.gold_recovery_score", "Score table")
dbutils.widgets.text("secret_scope", "garmin", "Secret scope")
dbutils.widgets.text("timezone", "America/Chicago", "Local timezone")
dbutils.widgets.text("widget_repo", "", "Private GitHub repo for the phone widget (empty = off)")
dbutils.widgets.text("push_mode", "daily", "daily, or alerts (red days and big drops only)")
dbutils.widgets.text("coach_table", "workspace.garmin.gold_coach_note", "Coach note table")
dbutils.widgets.text("coach_model", "databricks-meta-llama-3-3-70b-instruct", "Model endpoint")

src = dbutils.widgets.get("src")
table = dbutils.widgets.get("table")
scope = dbutils.widgets.get("secret_scope")
timezone = dbutils.widgets.get("timezone")
widget_repo = dbutils.widgets.get("widget_repo")
push_mode = dbutils.widgets.get("push_mode")
coach_table = dbutils.widgets.get("coach_table")
coach_model = dbutils.widgets.get("coach_model")

# COMMAND ----------

import sys
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

if src:
    sys.path.insert(0, src)

from garmin_lakehouse.alerts import alert_reason, should_push
from garmin_lakehouse.card import render_card
from garmin_lakehouse.coach import coach_note, with_timeout
from garmin_lakehouse.notify import send_card
from garmin_lakehouse.widget import publish, widget_payload

# COMMAND ----------

# MAGIC %md
# MAGIC ## Today's row
# MAGIC Garmin dates a night's sleep and HRV by the morning you wake up, so this morning's
# MAGIC card is today's row (in local time, since serverless clocks run on UTC).

# COMMAND ----------

today = datetime.now(ZoneInfo(timezone)).date()
rows = spark.read.table(table).where(f"calendar_date = DATE'{today.isoformat()}'").limit(1).collect()
if not rows:
    dbutils.notebook.exit(f"no recovery row for {today} yet (watch not synced?); nothing sent")
day = rows[0].asDict()  # not displayed: run output shouldn't hold health readings

# COMMAND ----------

# MAGIC %md
# MAGIC ## The coach note
# MAGIC Nothing here may stop the card: a model failure ends in the template, and a failed save
# MAGIC is only logged. Run output shows where the note came from, never the note itself.

# COMMAND ----------


def ask(prompt: str) -> str:
    return spark.sql(
        "SELECT ai_query(:model, :prompt, "
        "modelParameters => named_struct('max_tokens', 150, 'temperature', 0.2)) AS note",
        args={"model": coach_model, "prompt": prompt},
    ).first()["note"]


def save_note(note) -> None:
    spark.sql(f"""CREATE TABLE IF NOT EXISTS {coach_table} (
        calendar_date DATE, note STRING, source STRING, model STRING,
        rejected STRING, created_at TIMESTAMP)
        COMMENT 'Why each day scored what it did: checked model text, or a template'""")
    spark.sql(
        f"""MERGE INTO {coach_table} t
        USING (SELECT DATE(:day) AS calendar_date, :note AS note, :source AS source,
                      :model AS model, :rejected AS rejected,
                      current_timestamp() AS created_at) s
        ON t.calendar_date = s.calendar_date
        WHEN MATCHED THEN UPDATE SET *
        WHEN NOT MATCHED THEN INSERT *""",
        args={"day": today.isoformat(), "note": note.text, "source": note.source,
              "model": coach_model, "rejected": "; ".join(note.rejected)},
    )


recent_scores = []  # the last 7 days, also used to spot a big drop below
try:
    earlier = spark.sql(
        f"SELECT recovery_score FROM {table} WHERE calendar_date < DATE(:day) "
        "AND calendar_date >= DATE(:day) - INTERVAL 7 DAYS AND recovery_score IS NOT NULL "
        "ORDER BY calendar_date DESC",
        args={"day": today.isoformat()},
    ).collect()
    recent_scores = [r["recovery_score"] for r in earlier]
    note = coach_note(day, with_timeout(ask, 60), recent_scores)
except Exception as exc:
    note = None
    print(f"no coach note: {type(exc).__name__}")

if note:
    day["coach_note"] = note.text
    print(f"coach note from: {note.source}; rejected: {note.rejected or 'nothing'}")
    try:
        save_note(note)
    except Exception as exc:
        print(f"coach note not saved: {type(exc).__name__}")

# COMMAND ----------

# MAGIC %md
# MAGIC ## The home screen widget
# MAGIC Publishes the same readings as one JSON file in a private GitHub repo, which the iPhone
# MAGIC widget reads (`widget/recovery-widget.js`). It runs before the push, so a Pushover
# MAGIC problem can't leave the widget on yesterday, and its own failure is only logged.

# COMMAND ----------

widget_updated = False
if widget_repo:
    try:
        publish(
            widget_payload(day, datetime.now(ZoneInfo(timezone))),
            widget_repo,
            dbutils.secrets.get(scope, "widget_github_token"),
        )
        widget_updated = True
        print("widget data published")
    except Exception as exc:
        # PublishError texts are ours; anything else could quote a request.
        detail = f": {exc}" if type(exc).__name__ == "PublishError" else ""
        print(f"widget not updated: {type(exc).__name__}{detail}")

# COMMAND ----------

# MAGIC %md
# MAGIC ## Render and send
# MAGIC A red day or a big drop pings; other cards arrive quietly. With `push_mode` = `alerts`
# MAGIC a quiet card is skipped, unless the widget wasn't updated (`garmin_lakehouse/alerts.py`).

# COMMAND ----------

alert = alert_reason(day, recent_scores)
if not should_push(push_mode, alert, widget_updated):
    dbutils.notebook.exit("widget updated; no push needed in alerts mode")

card = render_card(day, Path(tempfile.mkdtemp()) / f"recovery_{today}.png")
send_card(
    day,
    card,
    token=dbutils.secrets.get(scope, "pushover_token"),
    user=dbutils.secrets.get(scope, "pushover_user"),
    alert=alert,
)
print(f"sent the recovery card for {today}")  # no score or band in the run log
