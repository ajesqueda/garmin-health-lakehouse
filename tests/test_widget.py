"""The phone widget: what gets published, and what the script draws from it.
All readings are synthetic."""

import base64
import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from garmin_lakehouse.widget import PublishError, publish, widget_payload

ROOT = Path(__file__).parents[1]
DAY = {
    "calendar_date": "2026-10-27", "recovery_score": 74, "recovery_band": "green",
    "score_status": "scored", "hrv_last_night": 56, "hrv_vs_baseline_pct": 12.4,
    "resting_hr": 52, "resting_hr_delta": 2.2, "avg_respiration": 14.5,
    "respiration_delta": 0.1, "sleep_performance_pct": 86, "sleep_hours_delta": -0.1,
    "suggested_workout": "Primed. Go hard.", "coach_note": "Your HRV lifted your score.",
    "total_steps": 9999,
}
PAYLOAD = widget_payload(DAY, datetime(2026, 10, 27, 12, 3, tzinfo=UTC))


# --- publishing --------------------------------------------------------------------


class Reply:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body or {}

    def json(self):
        return self._body


class FakeGitHub:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


PRIVATE = Reply(200, {"private": True})


def test_payload_holds_only_what_the_card_shows():
    assert set(PAYLOAD) == {"version", "date", "status", "score", "band", "drivers", "note",
                            "workout", "updated_at"}
    assert PAYLOAD["drivers"][0] == {"label": "HRV", "value": "56", "arrow": "▲", "tone": "good"}
    assert [d["tone"] for d in PAYLOAD["drivers"]] == ["good", "bad", "flat", "flat"]
    json.dumps(PAYLOAD)


def test_first_publish_creates_the_file_as_a_bot():
    gh = FakeGitHub(PRIVATE, Reply(404), Reply(201))
    publish(PAYLOAD, "me/data", "tok", gh)
    method, url, kwargs = gh.calls[-1]
    assert (method, url) == ("PUT", "https://api.github.com/repos/me/data/contents/latest.json")
    body = kwargs["json"]
    assert json.loads(base64.b64decode(body["content"])) == PAYLOAD
    assert "sha" not in body
    assert body["author"] == body["committer"]
    assert body["author"]["email"].endswith(".invalid")  # never counts as a contribution


def test_later_publishes_replace_the_file():
    gh = FakeGitHub(PRIVATE, Reply(200, {"sha": "abc"}), Reply(200))
    publish(PAYLOAD, "me/data", "tok", gh)
    assert gh.calls[-1][2]["json"]["sha"] == "abc"


def test_a_conflict_is_read_again_once():
    gh = FakeGitHub(PRIVATE, Reply(200, {"sha": "a"}), Reply(409),
                    Reply(200, {"sha": "b"}), Reply(200))
    publish(PAYLOAD, "me/data", "tok", gh)
    assert gh.calls[-1][2]["json"]["sha"] == "b"
    gh = FakeGitHub(PRIVATE, Reply(404), Reply(409), Reply(404), Reply(409))
    with pytest.raises(PublishError, match="409"):
        publish(PAYLOAD, "me/data", "tok", gh)


@pytest.mark.parametrize("answer", [{"private": False}, {}])
def test_a_public_repo_is_refused_before_anything_is_written(answer):
    gh = FakeGitHub(Reply(200, answer))
    with pytest.raises(PublishError, match="public"):
        publish(PAYLOAD, "me/data", "tok", gh)
    assert [c[0] for c in gh.calls] == ["GET"]


def test_errors_never_carry_the_token():
    for gh in (FakeGitHub(Reply(401)), FakeGitHub(ConnectionError("Bearer s3cret"))):
        with pytest.raises(PublishError) as info:
            publish(PAYLOAD, "me/data", "s3cret", gh)
        assert "s3cret" not in str(info.value)


@pytest.mark.parametrize(("repo", "token"), [("nope", "t"), ("a/b/c", "t"), ("a/b", "")])
def test_bad_settings_make_no_request(repo, token):
    gh = FakeGitHub()
    with pytest.raises(PublishError):
        publish(PAYLOAD, repo, token, gh)
    assert gh.calls == []


# --- the script on the phone -------------------------------------------------------

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="no Node.js on PATH")


def run(now="2026-10-27T09:00:00", family="medium", token="tok", status=200, data=PAYLOAD,
        cache=None, answer=None, online=True):
    given = {
        "now": now, "family": family, "token": token, "answer": answer,
        "reply": {"status": status, "body": json.dumps(data)} if online else None,
        "cache": json.dumps(cache) if cache else None,
    }
    done = subprocess.run(
        ["node", str(ROOT / "tests/scriptable_harness.mjs"),
         str(ROOT / "widget/recovery-widget.js"), json.dumps(given)],
        capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def walk(box):
    for item in box["items"]:
        yield item
        yield from walk(item) if "items" in item else ()


def texts(log):
    return [i["text"] for i in walk(log["shown"]) if i["type"] == "text"]


def ring_colors(log):
    return [a["color"] for i in walk(log["shown"]) if "backgroundImage" in i
            for a in i["backgroundImage"]["arcs"]]


@needs_node
def test_medium_shows_the_score_drivers_and_note():
    log = run()
    shown = texts(log)
    assert {"74%", "Recovery", "Today", "HRV", "56", "▲", "Your HRV lifted your score."} <= set(
        shown)
    assert ring_colors(log)[-1] == "#16EC06"
    assert log["done"]


@needs_node
def test_it_reads_the_private_file_with_the_keychain_token():
    [request] = run()["requests"]
    assert request["url"] == (
        "https://api.github.com/repos/ajesqueda/garmin-widget-data/contents/latest.json")
    assert request["headers"]["Authorization"] == "Bearer tok"


@needs_node
def test_old_data_never_looks_like_today():
    log = run(now="2026-10-29T09:00:00")
    assert "From Oct 27" in texts(log) and "Today" not in texts(log)
    assert "Your HRV lifted your score." not in texts(log)
    assert "#16EC06" not in ring_colors(log)


@needs_node
@pytest.mark.parametrize(("now", "expected"), [
    ("2026-10-27T09:00:00", "2026-10-28T07:10"),  # today's card is here: tomorrow morning
    ("2026-10-28T06:00:00", "2026-10-28T07:10"),  # too early for a new one
    ("2026-10-28T09:00:00", "2026-10-28T09:30"),  # late: look again in half an hour
])
def test_next_refresh(now, expected):
    stamp = run(now=now)["shown"]["refreshAfterDate"].replace("Z", "+00:00")
    assert datetime.fromisoformat(stamp).astimezone().strftime("%Y-%m-%dT%H:%M") == expected


@needs_node
@pytest.mark.parametrize(("status", "caption"), [
    ("not_enough_data", "Not enough data"), ("calibrating", "Calibrating")])
def test_days_without_a_score(status, caption):
    shown = texts(run(data={**PAYLOAD, "status": status, "score": None, "band": None}))
    assert "--" in shown and caption in shown


@needs_node
@pytest.mark.parametrize("broken", [{"online": False}, {"status": 401}, {"status": 500}])
def test_a_failed_request_shows_the_last_good_card(broken):
    assert "74%" in texts(run(cache=PAYLOAD, **broken))


@needs_node
def test_problems_are_explained_when_there_is_nothing_to_show():
    assert "Offline" in texts(run(online=False))
    assert any("Token expired" in t for t in texts(run(status=401)))
    assert any("run this once" in t for t in texts(run(token=None)))


@needs_node
def test_first_run_in_the_app_saves_the_token():
    log = run(family=None, token=None, answer=" new-token ")
    assert log["keychain"] == {"garmin-widget-token": "new-token"}
    assert log["requests"][0]["headers"]["Authorization"] == "Bearer new-token"


@needs_node
@pytest.mark.parametrize("family", ["small", "accessoryCircular", "accessoryRectangular",
                                    "accessoryInline"])
def test_every_size_shows_the_score(family):
    assert "74%" in " ".join(texts(run(family=family)))
    old = " ".join(texts(run(family=family, now="2026-10-29T09:00:00")))
    assert "old" in old or "From Oct 27" in old


def test_no_token_is_written_in_the_script():
    source = (ROOT / "widget/recovery-widget.js").read_text(encoding="utf-8")
    assert "github_pat_..." in source  # the placeholder
    assert source.count("github_pat_") == 1 and "ghp_" not in source
