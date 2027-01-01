import json
from datetime import date, datetime

import pytest

from garmin_lakehouse import mac_fallback as M
from garmin_lakehouse.notify import PushoverError
from garmin_lakehouse.widget import PublishError

TODAY = date(2026, 12, 10)
NOW = datetime(2026, 12, 10, 9, 10)
KEYS = {"token": "t", "user": "u", "widget": "w"}


class Client:
    """Signed in with `tokens`; Garmin rotates the login at the given calls to dumps()."""

    def __init__(self, *tokens):
        self.client, self.tokens = self, list(tokens)

    def dumps(self):
        return self.tokens.pop(0) if len(self.tokens) > 1 else self.tokens[0]


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "landing" / "hrv").mkdir(parents=True)
    (tmp_path / "landing" / "hrv" / "2026-12-07.json").write_text("{}")
    (tmp_path / "login.json").write_text("old")
    return tmp_path


def run_pull(monkeypatch, folder, client, copy):
    pulled = []
    monkeypatch.setattr(M, "ingest", lambda c, landing, days, today: pulled.extend(days))
    M.pull(folder / "landing", folder / "login.json", "remote", copy, TODAY,
           sign_in=lambda tokens: client)
    return pulled


def test_a_long_block_is_filled_back_to_the_last_landed_day(monkeypatch, folder):
    days = run_pull(monkeypatch, folder, Client("old"), lambda *a: None)
    assert min(days) <= date(2026, 12, 7) and max(days) == TODAY


@pytest.mark.parametrize("newest, days", [("2026-12-10", 2), ("2026-12-07", 5),
                                          ("2026-01-01", M.MAX_DAYS)])
def test_days_to_pull(tmp_path, newest, days):
    (tmp_path / "hrv").mkdir()
    (tmp_path / "hrv" / f"{newest}__20261210T130000.json").touch()
    assert M.days_to_pull(tmp_path, TODAY) == days


def test_an_unchanged_login_is_not_written_back(monkeypatch, folder):
    copies = []
    run_pull(monkeypatch, folder, Client("old"), lambda *a: copies.append(a))
    assert copies == []


def test_a_rotated_login_goes_back_before_and_after_the_pull(monkeypatch, folder):
    saved = []

    def copy(source, target, whole):
        saved.append((open(source).read(), target))
    # rotated at sign-in (read twice: compare, save), then again while pulling
    run_pull(monkeypatch, folder, Client("new", "new", "newer"), copy)
    assert saved == [("new", "remote"), ("newer", "remote")]


def test_a_login_that_cant_be_saved_stops_everything(monkeypatch, folder):
    tries = []

    def broken(*a):
        tries.append(a)
        raise M.FallbackError("no")
    with pytest.raises(M.FallbackError, match="rotated Garmin login"):
        run_pull(monkeypatch, folder, Client("new"), broken)
    assert len(tries) == 3


def test_a_failed_sign_in_never_quotes_the_login(folder):
    def sign_in(tokens):
        raise ValueError(f"bad login {tokens}")
    with pytest.raises(M.FallbackError) as err:
        M.pull(folder / "landing", folder / "login.json", "r", lambda *a: None, TODAY, sign_in)
    assert "old" not in str(err.value)


def test_the_next_profile_is_tried_when_one_cant_read_files(tmp_path):
    def copier(profile):
        def copy(*a):
            if profile == "free-pat":
                raise M.FallbackError("no files permission")
            copy.used = profile
        return copy
    assert M.fetch_login(["free-pat", "free"], "r", tmp_path / "x", copier).used == "free"
    with pytest.raises(M.FallbackError, match="no files permission"):
        M.fetch_login(["free-pat"], "r", tmp_path / "x", copier)


def rows(today_score, band="yellow"):
    past = {f"2026-12-0{d}": {"recovery_score": 70} for d in range(3, 10)}
    return {**past, "2026-12-10": {
        "calendar_date": TODAY, "recovery_score": today_score, "recovery_band": band,
        "score_status": "scored" if today_score else "not_enough_data",
        "hrv_last_night": 40, "hrv_vs_baseline_pct": -25.0, "resting_hr": 58,
        "resting_hr_delta": 3.0, "sleep_performance_pct": 85, "suggested_workout": "Easy."}}


def deliver(tmp_path, data, publish=lambda *a: None):
    sent = []
    result = M.deliver(data, NOW, "me/data", KEYS, tmp_path, publish,
                       lambda day, card, token, user, alert: sent.append((day, token, alert)))
    return result, sent


def test_the_card_carries_the_template_note_and_the_alert(tmp_path):
    (result, _), [(day, token, alert)] = deliver(tmp_path, rows(40))
    assert result == "sent" and token == "t"
    assert day["coach_note"] and alert.startswith("Down 30")


@pytest.mark.parametrize("data", [rows(None, None), {}])
def test_without_last_nights_data_nothing_is_sent(tmp_path, data):
    (result, _), sent = deliver(tmp_path, data, lambda *a: pytest.fail("published"))
    assert result == "no_data" and sent == []


def test_a_widget_problem_doesnt_stop_the_card(tmp_path):
    def publish(*a):
        raise PublishError("GitHub answered 401 to GET")
    (result, detail), sent = deliver(tmp_path, rows(60), publish)
    assert result == "sent" and len(sent) == 1 and "401" in detail


def test_a_refused_card_is_a_failure(tmp_path):
    def refused(*a, **k):
        raise PushoverError("rejected")
    with pytest.raises(M.FallbackError, match="card not sent"):
        M.deliver(rows(60), NOW, "me/data", KEYS, tmp_path, lambda *a: None, refused)


def test_main_reports_an_unexpected_error_by_type_only(monkeypatch, capsys):
    def crash(*a):
        raise ValueError("hrv was 42")
    monkeypatch.setattr(M, "fetch_login", crash)
    assert M.main(["--widget-repo", "me/data", "--no-send"]) == 1
    answer = json.loads(capsys.readouterr().out)
    assert answer == {"result": "failed", "detail": "unexpected ValueError"}


def test_local_scores_come_from_the_pipelines_own_functions(tmp_path, monkeypatch, spark):
    """One synthetic week through files -> score, on the shared Spark session."""
    def write(endpoint, day, payload):
        path = tmp_path / endpoint / f"{day}.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"endpoint": endpoint, "calendar_date": day,
                                    "fetched_at": f"{day}T13:00:00+00:00", "payload": payload}))
    for d in range(3, 11):
        write("hrv", f"2026-12-{d:02d}", {"hrvSummary": {"lastNightAvg": 60}})
        write("daily_summary", f"2026-12-{d:02d}", {"restingHeartRate": 55})
    scored = M.score(tmp_path, 8.0)
    assert scored["2026-12-10"]["score_status"] == "scored"
    assert scored["2026-12-03"]["score_status"] == "calibrating"
