# Databricks notebook source
# MAGIC %md
# MAGIC # Send today's recovery card (Pushover)
# MAGIC
# MAGIC Reads today's row from `gold_recovery_score`, renders the recovery card (score ring +
# MAGIC driver rows + suggested workout) and sends it as a Pushover push notification.
# MAGIC
# MAGIC Runs as the `notify` task of `garmin-daily`, right after the medallion refresh.
# MAGIC Setup (Pushover account and secrets): `docs/setup.md`, "Daily push notification".
# MAGIC
# MAGIC | Secret (scope `garmin`) | Value |
# MAGIC |-------------------------|-------|
# MAGIC | `pushover_token` | the Pushover application's API token |
# MAGIC | `pushover_user` | your Pushover user key |

# COMMAND ----------

# MAGIC %pip install matplotlib requests --quiet

# COMMAND ----------

dbutils.library.restartPython()

# COMMAND ----------

dbutils.widgets.text("src", "", "Bundle src/ path")
dbutils.widgets.text("table", "workspace.garmin.gold_recovery_score", "Score table")
dbutils.widgets.text("secret_scope", "garmin", "Secret scope")
dbutils.widgets.text("timezone", "America/Chicago", "Local timezone")

src = dbutils.widgets.get("src")
table = dbutils.widgets.get("table")
scope = dbutils.widgets.get("secret_scope")
timezone = dbutils.widgets.get("timezone")

# COMMAND ----------

import sys
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

if src:
    sys.path.insert(0, src)

from garmin_lakehouse.card import render_card
from garmin_lakehouse.notify import send_card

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
# MAGIC ## Render and send

# COMMAND ----------

card = render_card(day, Path(tempfile.mkdtemp()) / f"recovery_{today}.png")
send_card(
    day,
    card,
    token=dbutils.secrets.get(scope, "pushover_token"),
    user=dbutils.secrets.get(scope, "pushover_user"),
)
print(f"sent recovery card for {today} ({day.get('recovery_band') or 'calibrating'})")
