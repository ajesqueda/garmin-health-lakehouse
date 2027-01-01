"""Make sure the daily Garmin job ran today; start it if it didn't.

On Databricks Free Edition the scheduler has twice stopped starting the morning run
without pausing the job or logging anything, both times after a few days with no
interactive use of the workspace (see docs/setup.md). This script runs later in the
morning from your own computer (launchd on a Mac, see docs/setup.md):

- a run that started today and succeeded, or is still running -> nothing to do
- no run today, or only failed ones -> start one, at most once per day
- a manual run already failed today -> leave it alone and say so (a canceled one
  doesn't count: someone stopped it, it didn't break)
- a run it started is watched to the end, for up to 15 minutes
- Databricks can't run it, or the run finished before the watch had synced (no score for
  today) -> make the card on this Mac instead (garmin_lakehouse/mac_fallback.py), if that
  has been installed (docs/setup.md)
- no fresh data after all that -> one Pushover alert to your phone. It has to come from
  here: when Databricks blocks runs, nothing inside Databricks can report it.

    python scripts/ensure_daily_run.py --profile free-pat
    python scripts/ensure_daily_run.py --profile free-pat --dry-run
    python scripts/ensure_daily_run.py --setup-alerts   # once

Standard library only. It calls the Databricks CLI, so the profile needs a login
that doesn't expire after a week: a personal access token profile.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

Cli = Callable[[list[str]], object]
# Any life-cycle state other than these means the run hasn't finished yet, including
# states added later (WAITING_FOR_RESOURCES, ...), so it is never started twice.
FINISHED = {"TERMINATED", "SKIPPED", "INTERNAL_ERROR"}
# Tasks whose failure doesn't make the day's data stale: rerunning the whole job
# for them would re-ingest for nothing and could send a second phone card.
OPTIONAL_TASKS = {"notify"}
TIMEOUT_S = 120
WATCH_S, POLL_S = 15 * 60, 30  # a normal run takes about 4 minutes

PUSHOVER_URL = "https://api.pushover.net/1/messages.json"
KEYCHAIN = "garmin-pushover"  # macOS Keychain service; one account per key below
# account -> (key in the Databricks secret scope, what a valid value looks like)
KEYS = {
    "token": ("pushover_token", re.compile(r"[A-Za-z0-9]{30}")),
    "user": ("pushover_user", re.compile(r"[A-Za-z0-9]{30}")),
    "widget": ("widget_github_token", re.compile(r"github_pat_[A-Za-z0-9_]{20,255}")),
}
# The Mac fallback's own copy of the code and its Python, next to the installed script.
FALLBACK = Path(__file__).resolve().parent / "fallback"
FALLBACK_TIMEOUT_S = 20 * 60


def databricks_cli(profile: str) -> Cli:
    def run(args: list[str]) -> object:
        try:
            proc = subprocess.run(["databricks", *args, "--profile", profile, "-o", "json"],
                                  capture_output=True, text=True, timeout=TIMEOUT_S)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"databricks {args[0]} {args[1]} didn't answer in "
                               f"{TIMEOUT_S} s") from None
        except OSError as exc:  # not installed, or not on launchd's PATH
            raise RuntimeError(f"couldn't run the databricks CLI: {exc}") from None
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip()[:300] or f"databricks {args[0]} failed")
        return json.loads(proc.stdout) if proc.stdout.strip() else {}
    return run


def _items(found: object, key: str) -> list[dict]:
    return found if isinstance(found, list) else (found or {}).get(key, [])


def find_job(cli: Cli, name: str) -> int:
    jobs = _items(cli(["jobs", "list", "--name", name]), "jobs")
    if len(jobs) != 1:
        raise RuntimeError(f"expected one job named {name!r}, found {len(jobs)}")
    return int(jobs[0]["job_id"])


def start_of_today_ms(now: datetime) -> int:
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(midnight.timestamp() * 1000)


def _data_refreshed(run: dict) -> list[str] | None:
    """Optional tasks that failed, when every other task succeeded; else None."""
    tasks = run.get("tasks") or []
    if not tasks:
        return None
    failed = [t.get("task_key") for t in tasks
              if t.get("state", {}).get("result_state") != "SUCCESS"]
    if failed and set(failed) <= OPTIONAL_TASKS:
        return failed
    return None


def decide(runs: list[dict]) -> tuple[str, str]:
    """("ok" | "running" | "start" | "leave", reason) from today's runs."""
    for r in runs:
        state = r.get("state", {})
        if state.get("result_state") == "SUCCESS":
            return "ok", f"run {r['run_id']} ({r.get('trigger')}) succeeded today"
        if failed := _data_refreshed(r):
            return "ok", (f"run {r['run_id']} refreshed the data; only {', '.join(failed)} "
                          "failed (not rerun, check its error)")
        life = state.get("life_cycle_state")
        if life and life not in FINISHED:
            return "running", f"run {r['run_id']} ({r.get('trigger')}) is in progress ({life})"
    manual = [r for r in runs if r.get("trigger") == "ONE_TIME"
              and r.get("state", {}).get("result_state") != "CANCELED"]
    if manual:
        return "leave", (f"a manual run ({manual[0]['run_id']}) already failed today; "
                         "not retrying, check the run's error")
    if runs:
        return "start", f"{len(runs)} run(s) today, none succeeded"
    return "start", "no run today: the scheduler didn't start one"


DEFAULT_DAYS = 7  # what the daily ingest pulls on its own
MAX_BACKFILL_DAYS = 45


def backfill_days(cli: Cli, job_id: int, now: datetime) -> int:
    """How many days a restart should pull: back to the last run that refreshed the data.

    The daily ingest pulls 7 days. After an outage longer than that (Databricks Free
    Edition has blocked runs for 8+ days at a time), a plain restart would leave a
    gap, so the restart reaches back to the last good run, plus 2 days of overlap.
    """
    history = _items(cli(["jobs", "list-runs", "--job-id", str(job_id), "--completed-only",
                          "--expand-tasks", "--limit", "25"]), "runs")
    good = [r for r in history if r.get("state", {}).get("result_state") == "SUCCESS"
            or _data_refreshed(r)]
    if not good:
        return 14
    last = datetime.fromtimestamp(max(r["start_time"] for r in good) / 1000, now.tzinfo)
    days = (now.date() - last.date()).days + 2
    return max(DEFAULT_DAYS, min(days, MAX_BACKFILL_DAYS))


def watch(cli: Cli, run_id: int, sleep: Callable[[float], None]) -> tuple[str, str]:
    """Follow a run this script started: ("start" | "failed", how it ended)."""
    for _ in range(WATCH_S // POLL_S):
        sleep(POLL_S)
        try:
            run = cli(["jobs", "get-run", str(run_id)])
        except RuntimeError:
            continue  # one unanswered check says nothing about the run
        state = run.get("state", {})
        if state.get("life_cycle_state") in FINISHED:
            if state.get("result_state") == "SUCCESS":
                return "start", "it succeeded"
            if failed := _data_refreshed(run):
                return "start", f"it refreshed the data; only {', '.join(failed)} failed"
            return "failed", f"it ended {state.get('result_state') or 'without a result'}"
    return "start", f"still running after {WATCH_S // 60} min"


def keychain_read(account: str) -> str:
    proc = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN,
                           "-a", account, "-w"], capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        raise RuntimeError("alerts aren't set up (run once with --setup-alerts)")
    return proc.stdout.strip()


def keychain_save(account: str, value: str) -> None:
    # Through stdin (-i), so the key never shows up in the process list.
    proc = subprocess.run(["security", "-i"], capture_output=True, text=True, timeout=30,
                          input=f"add-generic-password -U -s {KEYCHAIN} -a {account} -w {value}\n")
    if proc.returncode != 0 or keychain_read(account) != value:
        raise RuntimeError(f"couldn't save the {account} key in the Keychain")


def setup_alerts(cli: Cli, scope: str) -> None:
    """Copy the job's phone keys from the secret scope into the Mac's Keychain.

    Kept on the Mac because they matter most when Databricks isn't answering.
    """
    for account, (name, shape) in KEYS.items():
        try:
            secret = cli(["secrets", "get-secret", scope, name])
            value = base64.b64decode(secret["value"]).decode().strip()
        except (RuntimeError, KeyError, ValueError):
            if account == "widget":
                continue  # optional: only the Mac fallback uses it
            value = getpass.getpass(f"Couldn't read it from Databricks. Pushover {account}: ")
        if not shape.fullmatch(value):
            raise RuntimeError(f"that {name} doesn't look right (wrong length or characters)")
        keychain_save(account, value)


def https_context() -> ssl.SSLContext:
    """Verified HTTPS on any Python: python.org's macOS builds ship without certificates."""
    system = Path("/etc/ssl/cert.pem")
    if ssl.get_default_verify_paths().cafile is None and system.exists():
        return ssl.create_default_context(cafile=str(system))
    return ssl.create_default_context()


def send_alert(title: str, message: str, read: Callable[[str], str] = keychain_read,
               open_url: Callable = urllib.request.urlopen) -> None:
    """One normal-priority push. Raises RuntimeError without ever quoting a key."""
    form = {"token": read("token"), "user": read("user"), "title": title, "message": message}
    try:
        with open_url(PUSHOVER_URL, urllib.parse.urlencode(form).encode(), timeout=30,
                      context=https_context()) as resp:
            ok = json.load(resp).get("status") == 1
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Pushover didn't take it ({type(exc).__name__})") from None
    if not ok:
        raise RuntimeError("Pushover rejected it")


def score_is_missing(repo: str, now: datetime, read: Callable[[str], str] = keychain_read,
                     open_url: Callable = urllib.request.urlopen) -> bool:
    """True when the widget's data has no score for today: the run was too early."""
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/contents/latest.json",
        headers={"Authorization": f"Bearer {read('widget')}",
                 "Accept": "application/vnd.github.raw+json"})
    try:
        with open_url(request, timeout=30, context=https_context()) as resp:
            latest = json.load(resp)
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"couldn't read the widget data ({type(exc).__name__})") from None
    return latest.get("date") != now.date().isoformat() or (
        latest.get("status") == "not_enough_data")


def mac_fallback(repo: str, profiles: str, timezone: str) -> tuple[str, str]:
    """Make today's card here: ("sent" | "no_data" | "failed", detail)."""
    python = FALLBACK / "venv" / "bin" / "python"
    if not python.exists():
        return "failed", "the Mac fallback isn't installed"
    keys = {account: keychain_read(account) for account in KEYS}
    env = {**os.environ, "PYTHONPATH": str(FALLBACK / "src")}
    try:
        proc = subprocess.run(
            [str(python), "-m", "garmin_lakehouse.mac_fallback", "--widget-repo", repo,
             "--profiles", profiles, "--timezone", timezone],
            input=json.dumps(keys), capture_output=True, text=True, env=env,
            timeout=FALLBACK_TIMEOUT_S)
        answer = json.loads(proc.stdout.strip().splitlines()[-1])
        return answer["result"], answer["detail"]
    except subprocess.TimeoutExpired:
        return "failed", f"the Mac fallback took over {FALLBACK_TIMEOUT_S // 60} min"
    except (OSError, IndexError, KeyError, TypeError, ValueError):
        return "failed", "the Mac fallback crashed"


def alert_text(action: str, reason: str) -> str:
    """What the phone says. Fixed sentences: the raw error stays in the Mac's log."""
    if "currently disabled" in reason:
        why = "Databricks is blocking new runs for now. The check tries again tomorrow."
    elif action == "failed":
        why = "I started the job again and that run failed too."
    elif action == "leave":
        why = "A manual run failed today, so I didn't start another."
    else:
        why = "I couldn't check or start the job (expired token, or no connection?)."
    return f"{why} The widget shows an older score until a run succeeds."


def ensure(cli: Cli, job_name: str, now: datetime, dry_run: bool = False,
           sleep: Callable[[float], None] | None = None) -> tuple[str, str]:
    """Start today's run if it's missing. With `sleep`, also watch it finish."""
    job_id = find_job(cli, job_name)
    runs = _items(cli(["jobs", "list-runs", "--job-id", str(job_id), "--expand-tasks",
                       "--start-time-from", str(start_of_today_ms(now))]), "runs")
    action, reason = decide(runs)
    if action == "start":
        days = backfill_days(cli, job_id, now)
        body = {"job_id": job_id}
        if days > DEFAULT_DAYS:
            body["notebook_params"] = {"days": str(days)}
        if dry_run:
            reason += f" (dry run: would pull {days} days; nothing started)"
        else:
            started = cli(["jobs", "run-now", "--no-wait", "--json", json.dumps(body)])
            reason += f"; started run {started.get('run_id')} pulling {days} days"
            if sleep:
                action, ending = watch(cli, started["run_id"], sleep)
                reason += f"; {ending}"
    return action, reason


def main(argv: list[str] | None = None, cli_factory: Callable[[str], Cli] = databricks_cli,
         clock: Callable[[ZoneInfo], datetime] = datetime.now,
         sleep: Callable[[float], None] = time.sleep,
         alert: Callable[[str, str], None] = send_alert,
         missing: Callable[[str, datetime], bool] = score_is_missing,
         fallback: Callable[[str, str, str], tuple[str, str]] = mac_fallback) -> int:
    parser = argparse.ArgumentParser(description="Start the daily Garmin job if it hasn't run")
    parser.add_argument("--profile", default="free-pat")
    parser.add_argument("--job-name", default="garmin-daily")
    parser.add_argument("--timezone", default="America/Chicago")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--setup-alerts", action="store_true",
                        help="save the Pushover keys in the Keychain and send a test alert")
    parser.add_argument("--secret-scope", default="garmin")
    # Not --profile: an access token made for the daily check can't read secrets.
    parser.add_argument("--login-profile", default="free",
                        help="normal CLI login, used only by --setup-alerts")
    parser.add_argument("--widget-repo", default="",
                        help="private repo with latest.json; turns the Mac fallback on")
    args = parser.parse_args(argv)

    if args.setup_alerts:
        try:
            setup_alerts(cli_factory(args.login_profile), args.secret_scope)
            alert("Garmin alerts are on", "You'll get this only when a morning has no new data.")
        except RuntimeError as exc:
            print(f"ERROR {exc}")
            return 1
        print("Keys saved in the Keychain; test alert sent")
        return 0

    now = clock(ZoneInfo(args.timezone))
    stamp = now.strftime("%Y-%m-%d %H:%M %Z")
    try:
        action, reason = ensure(cli_factory(args.profile), args.job_name, now, args.dry_run,
                                sleep)
    except (RuntimeError, ValueError, KeyError) as exc:
        action, reason = "error", str(exc)
    no_run = action in ("error", "failed", "leave")
    delivered = False
    if args.widget_repo and not args.dry_run and (no_run or action == "ok"):
        try:
            if not missing(args.widget_repo, now):
                # Never a second card: even if the check itself failed, today is done.
                if no_run:
                    delivered = True
                    reason += " [today's score is already out]"
            else:
                result, detail = fallback(
                    args.widget_repo, f"{args.profile},{args.login_profile}", args.timezone)
                delivered = result == "sent"
                reason += f" [Mac fallback {result}: {detail}]"
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            reason += f" [no Mac fallback: {exc}]"
    if no_run and not delivered and not args.dry_run:
        try:
            alert("No new Garmin data today", alert_text(action, reason))
            reason += " [alert sent]"
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            reason += f" [no alert: {exc}]"
    print(f"{stamp} {action.upper()} {reason}")
    return 0 if delivered else {"error": 1, "failed": 1, "leave": 2}.get(action, 0)


if __name__ == "__main__":
    sys.exit(main())
