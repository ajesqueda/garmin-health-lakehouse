"""Make today's card on a Mac when Databricks can't.

Free Edition sometimes blocks every new run for days, and a watch that syncs after
7:00 leaves the morning run without last night's HRV and sleep. File storage keeps
working during a block, so scripts/ensure_daily_run.py starts this instead:

    past data and the Garmin login  <- Unity Catalog volumes
    the missing days                <- Garmin
    score                           same Spark code as the pipeline, run locally
    widget, then card               same code as the notify task

The note comes from the template (the model runs on Databricks). Nothing is written
to the landing volume: the next Databricks run pulls these days itself. Keys arrive as
JSON on stdin, health data lives in a temporary folder that is deleted at the end, and
the one line printed is {"result": "sent" | "no_data" | "failed", "detail": ...},
without any reading.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from garmin_lakehouse.ingest import (
    ENDPOINTS,
    date_range,
    export_tokens,
    ingest,
    login_with_tokens,
    save_tokens,
)

MAX_DAYS = 45
CLI_TIMEOUT_S = 600

Copy = Callable[[str, str, bool], None]  # source, target, whole folder?


class FallbackError(RuntimeError):
    """A reason safe to log: never holds a key or a reading."""


def volume_copy(profile: str) -> Copy:
    def copy(source: str, target: str, folder: bool) -> None:
        args = ["databricks", "fs", "cp", source, target, "--overwrite", "--profile", profile]
        try:
            proc = subprocess.run(args + ["-r"] * folder, capture_output=True, text=True,
                                  timeout=CLI_TIMEOUT_S)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise FallbackError(f"databricks fs cp: {type(exc).__name__}") from None
        if proc.returncode != 0:
            raise FallbackError(f"profile {profile} can't copy the files (login expired, or a "
                                "token without the files permission)")
    return copy


def fetch_login(profiles: Sequence[str], remote: str, local: Path,
                copier: Callable[[str], Copy] = volume_copy) -> Copy:
    """Copy the Garmin login here with the first profile that can; return its copier."""
    errors = []
    for profile in profiles:
        copy = copier(profile)
        try:
            copy(remote, str(local), False)
            return copy
        except FallbackError as exc:
            errors.append(str(exc))
    raise FallbackError("; ".join(errors))


def days_to_pull(landing: Path, today: date) -> int:
    """Back to the newest day already landed, so a long block leaves no gap."""
    landed = [f.name[:10] for f in landing.glob("*/*.json")]
    if not landed:
        raise FallbackError("no past data in the landing volume")
    gap = (today - date.fromisoformat(max(landed))).days
    return max(2, min(gap + 2, MAX_DAYS))


def pull(landing: Path, login: Path, remote_login: str, copy: Copy, today: date,
         sign_in: Callable[[str], Any] = login_with_tokens, **ingest_options: Any) -> None:
    """Add the missing days to the local copy of landing.

    Garmin can rotate the login whenever it's used, and the daily job needs the newest
    one, so it goes back to the volume before anything else happens.
    """
    try:
        client = sign_in(login.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - the library raises many types
        raise FallbackError(f"Garmin sign-in failed ({type(exc).__name__})") from None
    saved = login.read_text(encoding="utf-8")

    def save_if_rotated() -> None:
        nonlocal saved
        current = export_tokens(client)
        if current == saved:
            return
        save_tokens(client, login)
        for attempt in (1, 2, 3):
            try:
                copy(str(login), remote_login, False)
                break
            except FallbackError:
                if attempt == 3:
                    raise FallbackError("couldn't save the rotated Garmin login back; "
                                        "the daily job may need a new one") from None
        saved = current

    save_if_rotated()
    try:
        ingest(client, landing, date_range(today, days_to_pull(landing, today)),
               today=today, **ingest_options)
    finally:
        save_if_rotated()


def score(landing: Path, sleep_need_hours: float) -> dict[str, dict[str, Any]]:
    """{day: gold_recovery_score row}, by the pipeline's own functions."""
    os.environ.setdefault("PYSPARK_PYTHON", sys.executable)
    os.environ.setdefault("SPARK_LOCAL_IP", "127.0.0.1")
    from pyspark.sql import SparkSession

    from garmin_lakehouse import recovery as R
    from garmin_lakehouse import transforms as T

    spark = (
        SparkSession.builder.master("local[2]")
        .config("spark.ui.enabled", "false")
        .config("spark.ui.showConsoleProgress", "false")
        .config("spark.driver.bindAddress", "127.0.0.1")
        .config("spark.driver.host", "127.0.0.1")
        .config("spark.sql.shuffle.partitions", "2")
        .config("spark.sql.session.timeZone", "UTC")
        .getOrCreate()
    )
    files = [(f.read_text(encoding="utf-8"), str(f)) for e in ENDPOINTS
             for f in (landing / e).glob("*.json")]
    bronze = T.bronze_from_files(
        spark.createDataFrame(files, "value string, source_file string")).cache()
    gold = T.gold_daily_recovery(
        T.silver_daily_summary(bronze), T.silver_sleep(bronze), T.silver_hrv(bronze),
        T.silver_training_readiness(bronze), T.silver_activities(bronze))
    return {str(r["calendar_date"]): r.asDict()
            for r in R.recovery_score(gold, sleep_need_hours).collect()}


def deliver(rows: dict[str, dict[str, Any]], now: datetime, repo: str, keys: dict[str, str],
            folder: Path, publish: Callable | None = None,
            send: Callable | None = None) -> tuple[str, str]:
    """Update the widget and send the card, like the notify task."""
    from garmin_lakehouse import notify, widget
    from garmin_lakehouse.alerts import alert_reason
    from garmin_lakehouse.card import render_card
    from garmin_lakehouse.coach import coach_note

    today = now.date()
    day = rows.get(today.isoformat())
    if not day or day.get("recovery_score") is None:
        return "no_data", "Garmin has no HRV or sleep for last night yet"
    recent = [s for back in range(1, 8)
              if (s := (rows.get((today - timedelta(back)).isoformat()) or {})
                  .get("recovery_score")) is not None]

    def no_model(prompt: str) -> str:
        raise RuntimeError("the model runs on Databricks")

    if note := coach_note(day, no_model, recent):
        day["coach_note"] = note.text

    detail = "widget updated, card sent"
    try:
        (publish or widget.publish)(widget.widget_payload(day, now), repo, keys["widget"])
    except widget.PublishError as exc:
        detail = f"card sent, widget not updated: {exc}"
    try:
        (send or notify.send_card)(day, render_card(day, folder / "card.png"), keys["token"],
                                   keys["user"], alert=alert_reason(day, recent))
    except notify.PushoverError as exc:
        raise FallbackError(f"card not sent: {exc}") from None
    return "sent", detail


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Make today's recovery card on this Mac")
    parser.add_argument("--profiles", default="free-pat,free", help="tried in this order")
    parser.add_argument("--volumes", default="dbfs:/Volumes/workspace/garmin")
    parser.add_argument("--widget-repo", required=True)
    parser.add_argument("--timezone", default="America/Chicago")
    parser.add_argument("--sleep-need-hours", type=float, default=8.0)
    parser.add_argument("--no-send", action="store_true", help="do everything except deliver")
    args = parser.parse_args(argv)

    now = datetime.now(ZoneInfo(args.timezone))
    try:
        keys = {} if args.no_send else json.load(sys.stdin)
        with tempfile.TemporaryDirectory(prefix="garmin-") as tmp:  # owner-only
            folder = Path(tmp)
            landing, login = folder / "landing", folder / "garmin_tokens.json"
            remote_login = f"{args.volumes}/auth/garmin_tokens.json"
            copy = fetch_login(args.profiles.split(","), remote_login, login)
            copy(f"{args.volumes}/landing", str(landing), True)
            pull(landing, login, remote_login, copy, now.date())
            rows = score(landing, args.sleep_need_hours)
            if args.no_send:
                status = (rows.get(now.date().isoformat()) or {}).get("score_status", "no row")
                result, detail = "no_data", f"not sent (--no-send); today is {status}"
            else:
                result, detail = deliver(rows, now, args.widget_repo, keys, folder)
    except FallbackError as exc:
        result, detail = "failed", str(exc)
    except Exception as exc:  # noqa: BLE001 - its text could quote a reading or a request
        result, detail = "failed", f"unexpected {type(exc).__name__}"
    print(json.dumps({"result": result, "detail": detail}))
    return 1 if result == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
