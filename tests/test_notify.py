import pytest

from garmin_lakehouse.notify import API_URL, PushoverError, build_payload, send_card

DAY = {
    "calendar_date": "2026-10-27", "recovery_score": 89, "recovery_band": "green",
    "hrv_last_night": 67, "hrv_vs_baseline_pct": 36.7, "resting_hr": 55,
    "resting_hr_delta": -2.0, "avg_respiration": 12.0, "respiration_delta": -0.8,
    "sleep_performance_pct": 86, "suggested_workout": "Primed. Go hard.",
}


class FakeResponse:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self._body = body if body is not None else {"status": 1, "request": "abc"}
        self.content = b"x"

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, response=None):
        self.response = response or FakeResponse()
        self.calls = []

    def post(self, url, data, files=None, timeout=None):
        name, fh, mime = files["attachment"]
        self.calls.append({"url": url, "data": data, "file": (name, fh.read()[:8], mime)})
        return self.response


@pytest.fixture
def png(tmp_path):
    path = tmp_path / "card.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 100)
    return path


def test_payload_has_title_message_and_quiet_priority_on_green():
    payload = build_payload(DAY, token="t", user="u")
    assert payload["title"] == "Recovery 89% · Green"
    assert payload["message"].startswith("HRV")  # the score is in the title, not repeated
    assert payload["priority"] == -1


def test_red_days_use_normal_priority():
    assert build_payload({**DAY, "recovery_band": "red"}, "t", "u")["priority"] == 0


def test_calibrating_title():
    payload = build_payload({"recovery_score": None, "suggested_workout": "x"}, "t", "u")
    assert payload["title"] == "Recovery: calibrating"


def test_send_posts_card_as_png_attachment(png):
    session = FakeSession()
    body = send_card(DAY, png, token="t", user="u", session=session)
    assert body["status"] == 1
    call = session.calls[0]
    assert call["url"] == API_URL
    assert call["file"] == ("card.png", b"\x89PNG\r\n\x1a\n", "image/png")
    assert call["data"]["token"] == "t" and call["data"]["user"] == "u"


def test_rejected_message_raises(png):
    rejected = FakeResponse(400, {"status": 0, "errors": ["user identifier is invalid"]})
    session = FakeSession(rejected)
    with pytest.raises(PushoverError, match="user identifier is invalid"):
        send_card(DAY, png, token="t", user="bad", session=session)


def test_missing_credentials_fail_before_any_request(png):
    session = FakeSession()
    with pytest.raises(PushoverError, match="missing"):
        send_card(DAY, png, token="", user="u", session=session)
    assert session.calls == []


def test_oversized_image_is_rejected(tmp_path):
    big = tmp_path / "big.png"
    big.write_bytes(b"0" * (5 * 1024 * 1024 + 1))
    with pytest.raises(PushoverError, match="5 MB"):
        send_card(DAY, big, token="t", user="u", session=FakeSession())
