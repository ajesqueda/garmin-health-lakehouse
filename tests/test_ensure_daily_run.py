import base64
import importlib.util
import io
import json
import ssl
import subprocess
import urllib.parse
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "ensure_daily_run.py"
spec = importlib.util.spec_from_file_location("ensure_daily_run", SCRIPT)
edr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(edr)

CHICAGO = ZoneInfo("America/Chicago")
NOW = datetime(2026, 11, 20, 9, 7, tzinfo=CHICAGO)
BLOCKED = "Error: Triggering new runs for organization 123 is currently disabled temporarily."


@pytest.fixture(autouse=True)
def phone(monkeypatch):
    """No test waits, and none can reach Pushover or the Keychain: alerts land here."""
    sent = []
    monkeypatch.setattr(edr.main, "__defaults__", (
        *edr.main.__defaults__[:-4], lambda s: None, lambda *a: sent.append(a),
        lambda *a: pytest.fail("looked up the score"), lambda *a: pytest.fail("ran the fallback")))
    return sent


def run(run_id, trigger="PERIODIC", life="TERMINATED", result=None):
    state = {"life_cycle_state": life}
    if result:
        state["result_state"] = result
    return {"run_id": run_id, "trigger": trigger, "state": state}


class FakeCli:
    def __init__(self, runs, jobs=None, history=None, ending=None):
        self.runs = runs
        self.ending = list(ending or [run(999, "ONE_TIME", result="SUCCESS")])
        self.history = history if history is not None else []
        self.jobs = jobs if jobs is not None else [{"job_id": 42, "settings": {}}]
        self.calls = []
        self.started_with = None

    def __call__(self, args):
        self.calls.append(args)
        if args[:2] == ["jobs", "list"]:
            return {"jobs": self.jobs}
        if args[:2] == ["jobs", "list-runs"]:
            return {"runs": self.history if "--completed-only" in args else self.runs}
        if args[:2] == ["jobs", "run-now"]:
            self.started_with = json.loads(args[args.index("--json") + 1])
            assert self.started_with["job_id"] == 42
            return {"run_id": 999}
        if args[:2] == ["jobs", "get-run"]:
            answer = self.ending.pop(0) if len(self.ending) > 1 else self.ending[0]
            if isinstance(answer, Exception):
                raise answer
            return answer
        raise AssertionError(args)

    def started(self):
        return any(c[:2] == ["jobs", "run-now"] for c in self.calls)


@pytest.mark.parametrize("runs, action", [
    ([run(1, result="SUCCESS")], "ok"),
    ([run(1, life="RUNNING")], "running"),
    ([run(1, life="PENDING")], "running"),
    ([], "start"),
    ([run(1, result="FAILED")], "start"),
    ([run(2, trigger="ONE_TIME", result="FAILED"), run(1, result="FAILED")], "leave"),
    ([run(2, trigger="ONE_TIME", result="SUCCESS")], "ok"),
    ([run(1, life="WAITING_FOR_RESOURCES")], "running"),  # any unfinished state is active
    ([run(1, life="SOME_FUTURE_STATE")], "running"),
    ([run(1, life="SKIPPED")], "start"),
    ([run(1, life="INTERNAL_ERROR", result="FAILED")], "start"),
    ([run(2, trigger="ONE_TIME", result="CANCELED")], "start"),  # stopped, not broken
])
def test_decide(runs, action):
    assert edr.decide(runs)[0] == action


def tasks(**results):
    return [{"task_key": k, "state": {"result_state": v}} for k, v in results.items()]


def test_a_failed_phone_card_does_not_rerun_the_whole_job():
    r = run(1, result="FAILED")
    r["tasks"] = tasks(ingest="SUCCESS", medallion="SUCCESS", notify="FAILED")
    action, reason = edr.decide([r])
    assert action == "ok" and "only notify failed" in reason


def test_a_failed_data_task_still_starts_a_run():
    r = run(1, result="FAILED")
    r["tasks"] = tasks(ingest="FAILED", medallion="UPSTREAM_FAILED", notify="UPSTREAM_FAILED")
    assert edr.decide([r])[0] == "start"


def test_runs_are_listed_with_their_tasks():
    cli = FakeCli(runs=[run(1, result="SUCCESS")])
    edr.ensure(cli, "garmin-daily", NOW)
    assert "--expand-tasks" in next(c for c in cli.calls if c[:2] == ["jobs", "list-runs"])


def test_starts_the_job_when_the_scheduler_skipped_today():
    cli = FakeCli(runs=[])
    action, reason = edr.ensure(cli, "garmin-daily", NOW)
    assert action == "start" and cli.started()
    assert "started run 999" in reason


def test_does_nothing_when_todays_run_succeeded():
    cli = FakeCli(runs=[run(1, result="SUCCESS")])
    assert edr.ensure(cli, "garmin-daily", NOW)[0] == "ok"
    assert not cli.started()


def test_dry_run_never_starts():
    cli = FakeCli(runs=[])
    action, reason = edr.ensure(cli, "garmin-daily", NOW, dry_run=True)
    assert action == "start" and not cli.started()
    assert "dry run" in reason


def test_only_asks_for_runs_since_local_midnight():
    cli = FakeCli(runs=[run(1, result="SUCCESS")])
    edr.ensure(cli, "garmin-daily", NOW)
    list_runs = next(c for c in cli.calls if c[:2] == ["jobs", "list-runs"])
    since = int(list_runs[list_runs.index("--start-time-from") + 1])
    assert datetime.fromtimestamp(since / 1000, CHICAGO) == datetime(2026, 11, 20, tzinfo=CHICAGO)


def test_missing_or_duplicate_job_is_an_error():
    with pytest.raises(RuntimeError, match="found 0"):
        edr.ensure(FakeCli(runs=[], jobs=[]), "garmin-daily", NOW)
    with pytest.raises(RuntimeError, match="found 2"):
        edr.ensure(FakeCli(runs=[], jobs=[{"job_id": 1}, {"job_id": 2}]), "garmin-daily", NOW)


def test_main_prints_one_log_line_and_exit_codes(capsys):
    def factory(cli):
        return lambda profile: cli

    def clock(tz):
        return NOW

    assert edr.main([], factory(FakeCli(runs=[])), clock) == 0
    assert edr.main([], factory(FakeCli(runs=[run(1, result="SUCCESS")])), clock) == 0
    leave = FakeCli(runs=[run(2, trigger="ONE_TIME", result="FAILED")])
    assert edr.main([], factory(leave), clock) == 2
    assert not leave.started()
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[0].startswith("2026-11-20 09:07 CST START")
    assert " OK " in lines[1]
    assert " LEAVE " in lines[2]


def test_cli_errors_become_an_error_line(capsys):
    def broken(args):
        raise RuntimeError("Error: invalid access token")

    assert edr.main([], lambda profile: broken, lambda tz: NOW) == 1
    assert "ERROR Error: invalid access token" in capsys.readouterr().out


@pytest.mark.parametrize("error, message", [
    (FileNotFoundError("databricks"), "couldn't run the databricks CLI"),
    (subprocess.TimeoutExpired("databricks", 120), "didn't answer"),
])
def test_cli_launch_problems_are_one_error_line(monkeypatch, capsys, error, message):
    def broken(*a, **k):
        raise error
    monkeypatch.setattr(subprocess, "run", broken)
    assert edr.main([], clock=lambda tz: NOW) == 1
    out = capsys.readouterr().out
    assert out.count("\n") == 1 and " ERROR " in out and message in out


def test_every_cli_call_has_a_timeout(monkeypatch):
    seen = {}

    def fake_run(cmd, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")
    monkeypatch.setattr(subprocess, "run", fake_run)
    edr.databricks_cli("free-pat")(["jobs", "list"])
    assert seen["timeout"] > 0


def done(run_id, day, result="SUCCESS"):
    r = run(run_id, result=result)
    r["start_time"] = int(datetime(2026, 11, day, 7, tzinfo=CHICAGO).timestamp() * 1000)
    return r


def test_after_a_long_outage_the_restart_reaches_back_to_the_last_good_run():
    cli = FakeCli(runs=[], history=[done(5, 5), done(4, 4)])  # last success Nov 5
    action, reason = edr.ensure(cli, "garmin-daily", NOW)  # NOW is Nov 20
    assert action == "start"
    assert cli.started_with == {"job_id": 42, "notebook_params": {"days": "17"}}
    assert "pulling 17 days" in reason


def test_a_short_gap_uses_the_jobs_own_7_days():
    cli = FakeCli(runs=[], history=[done(5, 19)])  # yesterday
    edr.ensure(cli, "garmin-daily", NOW)
    assert cli.started_with == {"job_id": 42}


def test_failed_runs_dont_count_as_the_last_good_one_and_the_pull_is_capped():
    cli = FakeCli(runs=[], history=[done(6, 18, "FAILED"), done(5, 1)])
    edr.ensure(cli, "garmin-daily", NOW)
    assert cli.started_with["notebook_params"] == {"days": "21"}  # from Nov 1, not Nov 18
    cli = FakeCli(runs=[], history=[])
    edr.ensure(cli, "garmin-daily", NOW)
    assert cli.started_with["notebook_params"] == {"days": "14"}  # no history: 14


def test_dry_run_says_how_far_back_it_would_pull():
    cli = FakeCli(runs=[], history=[done(5, 5)])
    _, reason = edr.ensure(cli, "garmin-daily", NOW, dry_run=True)
    assert "would pull 17 days" in reason and cli.started_with is None


def check(cli, argv=()):
    return edr.main(list(argv), lambda profile: cli, lambda tz: NOW)


def test_a_blocked_morning_sends_one_alert_without_the_raw_error(phone, capsys):
    class Blocked(FakeCli):
        def __call__(self, args):
            if args[:2] == ["jobs", "run-now"]:
                raise RuntimeError(BLOCKED)
            return super().__call__(args)

    assert check(Blocked(runs=[])) == 1
    (title, message), = phone
    assert title == "No new Garmin data today"
    assert "blocking new runs" in message and "123" not in message
    assert "[alert sent]" in capsys.readouterr().out


@pytest.mark.parametrize("runs", [[run(1, result="SUCCESS")], [run(1, life="RUNNING")]])
def test_a_good_morning_sends_nothing(phone, runs):
    assert check(FakeCli(runs=runs)) == 0 and phone == []


def test_a_restart_that_works_sends_nothing(phone, capsys):
    cli = FakeCli(runs=[], ending=[run(999, life="RUNNING"), RuntimeError("no answer"),
                                   run(999, result="SUCCESS")])
    assert check(cli) == 0 and phone == []
    assert "it succeeded" in capsys.readouterr().out


def test_a_restart_that_fails_is_an_alert(phone):
    assert check(FakeCli(runs=[], ending=[run(999, result="FAILED")])) == 1
    assert "failed too" in phone[0][1]


def test_a_restart_where_only_the_card_failed_is_not_an_alert(phone):
    ended = {**run(999, result="FAILED"), "tasks": tasks(ingest="SUCCESS", notify="FAILED")}
    assert check(FakeCli(runs=[], ending=[ended])) == 0 and phone == []


def test_a_slow_restart_stops_being_watched_without_an_alert(phone, capsys):
    cli = FakeCli(runs=[], ending=[run(999, life="RUNNING")])
    assert check(cli) == 0 and phone == []
    assert "still running after 15 min" in capsys.readouterr().out


def test_a_failed_manual_run_is_an_alert(phone):
    assert check(FakeCli(runs=[run(2, "ONE_TIME", result="FAILED")])) == 2
    assert "manual run failed" in phone[0][1]


def test_dry_run_never_alerts(phone):
    assert check(FakeCli(runs=[run(2, "ONE_TIME", result="FAILED")]), ["--dry-run"]) == 2
    assert phone == []


def test_an_alert_that_cant_be_sent_is_logged_and_keeps_the_exit_code(capsys):
    def no_keys(*a):
        raise RuntimeError("alerts aren't set up")
    code = edr.main([], lambda p: FakeCli(runs=[], jobs=[]), lambda tz: NOW, alert=no_keys)
    out = capsys.readouterr().out
    assert code == 1 and "[no alert: alerts aren't set up]" in out and out.count("\n") == 1


def test_send_alert_posts_to_pushover_and_never_quotes_a_key():
    seen = {}

    def opened(url, data, timeout, context):
        assert context.verify_mode == ssl.CERT_REQUIRED
        seen.update(url=url, form=dict(urllib.parse.parse_qsl(data.decode())))
        return io.BytesIO(b'{"status": 1}')
    edr.send_alert("Title", "Body", read=lambda a: f"key-{a}", open_url=opened)
    assert seen["url"] == edr.PUSHOVER_URL
    assert seen["form"] == {"token": "key-token", "user": "key-user",
                            "title": "Title", "message": "Body"}

    def refused(url, data, timeout, context):
        raise OSError(f"bad request {data!r}")
    with pytest.raises(RuntimeError) as err:
        edr.send_alert("Title", "Body", read=lambda a: f"key-{a}", open_url=refused)
    assert "key-" not in str(err.value)


def secret(value):
    return {"value": base64.b64encode(value.encode()).decode()}


def test_setup_copies_the_keys_and_sends_a_test_alert(monkeypatch, phone, capsys):
    saved = {}
    monkeypatch.setattr(edr, "keychain_save", saved.__setitem__)
    pat = "github_pat_" + "x" * 30
    keys = {"pushover_token": "a" * 30, "pushover_user": "u" * 30, "widget_github_token": pat}
    assert check(lambda args: secret(keys[args[3]]), ["--setup-alerts"]) == 0
    assert saved == {"token": "a" * 30, "user": "u" * 30, "widget": pat}
    assert len(phone) == 1 and "aaa" not in capsys.readouterr().out


def test_setup_asks_when_databricks_wont_give_the_key_and_checks_its_shape(monkeypatch, capsys):
    monkeypatch.setattr(edr, "keychain_save", lambda *a: pytest.fail("saved a bad key"))
    monkeypatch.setattr(edr.getpass, "getpass", lambda prompt: "x; delete-keychain")

    def denied(args):
        raise RuntimeError("denied")
    assert check(denied, ["--setup-alerts"]) == 1
    assert "doesn't look right" in capsys.readouterr().out


def test_the_key_reaches_the_keychain_through_stdin_only(monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs.get("input")))
        return subprocess.CompletedProcess(cmd, 0, stdout="k" * 30 + "\n", stderr="")
    monkeypatch.setattr(subprocess, "run", fake_run)
    edr.keychain_save("token", "k" * 30)
    assert "k" * 30 in calls[0][1]
    assert all("k" * 30 not in " ".join(cmd) for cmd, _ in calls)


def test_setup_uses_the_normal_login_whatever_profile_the_check_uses(monkeypatch, phone):
    monkeypatch.setattr(edr, "keychain_save", lambda *a: None)
    asked = []

    def factory(profile):
        asked.append(profile)
        return lambda args: secret("github_pat_" + "x" * 30 if "widget" in args[3] else "a" * 30)
    assert edr.main(["--profile", "free-pat", "--setup-alerts"], factory) == 0
    assert asked == ["free"]


WIDGET = ["--widget-repo", "me/data"]


def with_fallback(cli, result="sent", score_missing=True, argv=WIDGET):
    """Exit code, and the arguments of each fallback run."""
    ran = []

    def fallback(*args):
        ran.append(args)
        return result, "detail"
    return edr.main(list(argv), lambda p: cli, lambda tz: NOW, fallback=fallback,
                    missing=lambda repo, now: score_missing), ran


def test_a_blocked_morning_is_made_on_the_mac_without_an_alert(phone, capsys):
    code, ran = with_fallback(FakeCli(runs=[], jobs=[]))
    assert code == 0 and phone == []
    assert ran == [("me/data", "free-pat,free", "America/Chicago")]
    assert "[Mac fallback sent: detail]" in capsys.readouterr().out


@pytest.mark.parametrize("result", ["failed", "no_data"])
def test_a_fallback_that_sends_nothing_still_ends_in_one_alert(phone, result):
    code, _ = with_fallback(FakeCli(runs=[], jobs=[]), result)
    assert code == 1 and len(phone) == 1


def test_a_run_that_was_too_early_is_repeated_on_the_mac(phone):
    good = [run(1, result="SUCCESS")]
    assert len(with_fallback(FakeCli(runs=good), score_missing=True)[1]) == 1
    assert with_fallback(FakeCli(runs=good), score_missing=False)[1] == []


def test_a_failed_check_after_a_good_card_sends_nothing(phone, capsys):
    expired = FakeCli(runs=[], jobs=[])
    assert with_fallback(expired, score_missing=False) == (0, []) and phone == []
    assert "already out" in capsys.readouterr().out


def test_a_night_without_the_watch_is_not_an_alert(phone):
    cli = FakeCli(runs=[run(1, result="SUCCESS")])
    assert with_fallback(cli, "no_data", score_missing=True)[0] == 0 and phone == []


def test_a_run_in_progress_is_left_alone(phone):
    cli = FakeCli(runs=[run(1, life="RUNNING")])
    assert with_fallback(cli, score_missing=True) == (0, [])


def test_no_fallback_on_a_dry_run_or_without_a_widget_repo(phone):
    broken = FakeCli(runs=[], jobs=[])
    assert with_fallback(broken, argv=[*WIDGET, "--dry-run"])[1] == [] and phone == []
    assert with_fallback(broken, argv=[])[1] == [] and len(phone) == 1


def test_an_unreadable_score_is_logged_not_guessed(phone, capsys):
    def unreadable(*a):
        raise RuntimeError("couldn't read the widget data")
    code = edr.main(WIDGET, lambda p: FakeCli(runs=[run(1, result="SUCCESS")]),
                    lambda tz: NOW, missing=unreadable)
    assert code == 0 and phone == []
    assert "[no Mac fallback: couldn't read" in capsys.readouterr().out


@pytest.mark.parametrize("latest, missing", [
    ({"date": "2026-11-20", "status": "scored"}, False),
    ({"date": "2026-11-20", "status": "calibrating"}, False),
    ({"date": "2026-11-20", "status": "not_enough_data"}, True),
    ({"date": "2026-11-19", "status": "scored"}, True),
])
def test_score_is_missing(latest, missing):
    def opened(request, timeout, context):
        assert request.get_header("Authorization") == "Bearer key-widget"
        return io.BytesIO(json.dumps(latest).encode())
    assert edr.score_is_missing("me/data", NOW, lambda a: f"key-{a}", opened) is missing


def test_the_fallback_gets_its_keys_on_stdin_only(monkeypatch, tmp_path):
    python = tmp_path / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.touch()
    seen = {}

    def fake_run(cmd, **kwargs):
        seen.update(kwargs, cmd=" ".join(cmd))
        return subprocess.CompletedProcess(cmd, 0, 'noise\n{"result": "sent", "detail": "d"}\n', "")
    monkeypatch.setattr(edr, "FALLBACK", tmp_path)
    monkeypatch.setattr(edr, "keychain_read", lambda a: f"secret-{a}")
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert edr.mac_fallback("me/data", "free", "America/Chicago") == ("sent", "d")
    assert json.loads(seen["input"])["widget"] == "secret-widget"
    assert "secret" not in seen["cmd"] and "secret" not in str(seen["env"])


def test_a_missing_or_crashed_fallback_is_a_failure_not_an_exception(monkeypatch, tmp_path):
    monkeypatch.setattr(edr, "FALLBACK", tmp_path)
    assert edr.mac_fallback("me/data", "free", "UTC")[0] == "failed"
