"""Databricks job entry point: send today's recovery card as a Pushover notification.

Not wired into databricks.yml yet. To turn it on, add a `notify` task that runs
after `medallion` (see docs/setup.md, "Daily push notification"), with
`matplotlib` and `requests` as environment dependencies.

Secrets read from the scope (default `garmin`):

    pushover_token   the Pushover application's API token
    pushover_user    your Pushover user key
"""

from __future__ import annotations

import argparse
import logging
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--src", required=True, help="workspace path of the bundle's src/")
    parser.add_argument("--table", default="workspace.garmin.gold_recovery_score")
    parser.add_argument("--secret-scope", default="garmin")
    parser.add_argument("--timezone", default="America/Chicago")
    args, _ = parser.parse_known_args()

    sys.path.insert(0, args.src)
    from databricks.sdk.runtime import dbutils
    from pyspark.sql import SparkSession

    from garmin_lakehouse.card import render_card
    from garmin_lakehouse.notify import send_card

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    log = logging.getLogger("notify_job")

    spark = SparkSession.builder.getOrCreate()
    today = datetime.now(ZoneInfo(args.timezone)).date()
    # Garmin dates a night's sleep and HRV by the morning you wake up, so this
    # morning's card is today's row.
    rows = (
        spark.read.table(args.table)
        .where(f"calendar_date = DATE'{today.isoformat()}'")
        .limit(1)
        .collect()
    )
    if not rows:
        log.warning("no recovery row for %s yet (watch not synced?); nothing sent", today)
        return 0
    day = rows[0].asDict()

    card = render_card(day, Path(tempfile.mkdtemp()) / f"recovery_{today}.png")
    send_card(
        day,
        card,
        token=dbutils.secrets.get(args.secret_scope, "pushover_token"),
        user=dbutils.secrets.get(args.secret_scope, "pushover_user"),
    )
    log.info("sent recovery card for %s (%s)", today, day.get("recovery_band") or "calibrating")
    return 0


if __name__ == "__main__":
    # Any SystemExit, even SystemExit(0), fails a Databricks task.
    exit_code = main()
    if exit_code:
        raise SystemExit(exit_code)
