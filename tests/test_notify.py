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
    """Answers each POST with the next scripted response (an exception is raised)."""

    def __init__(self, response=None, script=None):
        self.script = list(script) if script else None
        self.response = response or FakeResponse()
        self.calls = []

    def post(self, url, data, files=None, timeout=None):
        name, fh, mime = files["attachment"]
        self.calls.append({"url": url, "data": data, "file": (name, fh.read()[:8], mime)})
        answer = self.script.pop(0) if self.script else self.response
        if isinstance(answer, Exception):
            raise answer
        return answer


class NotJson(FakeResponse):
    def json(self):
        raise ValueError("not JSON")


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


def test_an_alert_leads_the_body_and_pings():
    payload = build_payload({**DAY, "recovery_band": "yellow"}, "t", "u", alert="Down 22 points.")
    assert payload["message"].startswith("Down 22 points.\nHRV") and payload["priority"] == 0


def test_send_card_passes_the_alert_on(png):
    session = FakeSession()
    send_card(DAY, png, "t", "u", session=session, alert="Red day.")
    assert session.calls[0]["data"]["message"].startswith("Red day.")


def test_not_enough_data_title_is_quiet():
    day = {"recovery_score": None, "score_status": "not_enough_data"}
    payload = build_payload(day, "t", "u")
    assert payload["title"] == "Recovery: not enough data" and payload["priority"] == -1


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


def no_wait(seconds):
    pass


def test_a_network_hiccup_is_retried(png):
    session = FakeSession(script=[ConnectionRefusedError("refused"), FakeResponse()])
    assert send_card(DAY, png, "t", "u", session=session, sleep=no_wait)["status"] == 1
    assert len(session.calls) == 2


def test_pushover_overload_is_retried(png):
    session = FakeSession(script=[FakeResponse(503, {}), FakeResponse()])
    send_card(DAY, png, "t", "u", session=session, sleep=no_wait)
    assert len(session.calls) == 2


def test_gives_up_after_three_tries_with_one_error_type(png):
    session = FakeSession(script=[ConnectionRefusedError()] * 3)
    with pytest.raises(PushoverError, match="couldn't reach Pushover"):
        send_card(DAY, png, "t", "u", session=session, sleep=no_wait)
    assert len(session.calls) == 3


def test_a_bad_request_is_not_retried(png):
    session = FakeSession(script=[FakeResponse(400, {"status": 0, "errors": ["bad"]})])
    with pytest.raises(PushoverError, match="rejected"):
        send_card(DAY, png, "t", "u", session=session, sleep=no_wait)
    assert len(session.calls) == 1


def test_a_non_json_answer_is_still_a_pushover_error(png):
    session = FakeSession(script=[NotJson(502)] * 3)
    with pytest.raises(PushoverError):
        send_card(DAY, png, "t", "u", session=session, sleep=no_wait)


@pytest.mark.parametrize("error", [TimeoutError("read timed out"), ConnectionResetError()])
def test_a_maybe_delivered_card_is_not_sent_twice(png, error):
    session = FakeSession(script=[error, FakeResponse()])
    with pytest.raises(PushoverError, match="wasn't sent again"):
        send_card(DAY, png, "t", "u", session=session, sleep=no_wait)
    assert len(session.calls) == 1


def test_a_server_error_after_sending_is_not_retried(png):
    session = FakeSession(script=[FakeResponse(500, {}), FakeResponse()])
    with pytest.raises(PushoverError):
        send_card(DAY, png, "t", "u", session=session, sleep=no_wait)
    assert len(session.calls) == 1


def test_a_missing_image_is_a_pushover_error(tmp_path):
    with pytest.raises(PushoverError, match="can't read the card image"):
        send_card(DAY, tmp_path / "nope.png", "t", "u", session=FakeSession())


def test_a_wrapped_dns_failure_counts_as_never_sent():
    from garmin_lakehouse.notify import _never_sent

    class NameResolutionError(OSError):
        pass

    class MaxRetryError(Exception):
        pass

    class WrappedConnectionError(OSError):
        pass

    inner = MaxRetryError("Max retries exceeded")
    inner.__cause__ = NameResolutionError("can't resolve api.pushover.net")
    assert _never_sent(WrappedConnectionError(inner))
    assert not _never_sent(TimeoutError("read timed out"))


def test_message_text_never_decides_a_retry():
    from garmin_lakehouse.notify import _never_sent
    assert not _never_sent(OSError("Failed to resolve? NameResolutionError mentioned in text"))


def test_a_text_reason_does_not_crash_the_retry_check():
    from garmin_lakehouse.notify import _never_sent

    class HTTPErrorWithText(OSError):
        reason = "Service Unavailable"

    assert not _never_sent(HTTPErrorWithText())


def test_a_suppressed_context_is_not_a_cause():
    from garmin_lakehouse.notify import _never_sent
    try:
        try:
            raise ConnectionRefusedError()
        except ConnectionRefusedError:
            raise TimeoutError("read timed out") from None
    except TimeoutError as exc:
        assert not _never_sent(exc)
