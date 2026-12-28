import pytest

from garmin_lakehouse.alerts import alert_reason, should_push


def day(score, band="yellow"):
    return {"recovery_score": score, "recovery_band": band}


def test_red_day_is_an_alert_even_without_history():
    assert alert_reason(day(30, "red"), []) == "Red day."


def test_big_drop_is_an_alert_on_a_yellow_day():
    assert alert_reason(day(50), [70, 75, 70]) == "Down 22 points from your 7-day average."


def test_a_red_day_that_is_also_a_big_drop_reports_the_drop():
    assert alert_reason(day(30, "red"), [70, 70, 70]).startswith("Down 40")


@pytest.mark.parametrize("score, alert", [(50, True), (51, False)])
def test_the_drop_threshold_is_20_points(score, alert):
    assert (alert_reason(day(score), [70, 70, 70]) is not None) is alert


def test_two_days_are_not_an_average():
    assert alert_reason(day(40), [90, 90]) is None


def test_no_score_is_never_an_alert():
    assert alert_reason(day(None, None), [90, 90, 90]) is None


@pytest.mark.parametrize("mode, alert, widget, push", [
    ("daily", None, True, True),
    ("alerts", None, True, False),
    ("alerts", "Red day.", True, True),
    ("alerts", None, False, True),  # a broken widget never means silence
])
def test_should_push(mode, alert, widget, push):
    assert should_push(mode, alert, widget) is push


def test_a_misspelled_mode_is_an_error():
    with pytest.raises(ValueError, match="push_mode"):
        should_push("alert", None, True)
