import pytest

from garmin_lakehouse.card import driver_rows, message_text, render_card
from garmin_lakehouse.recovery import recovery_score


@pytest.fixture
def score(spark):
    """Score hand-built gold rows; returns {name: row}."""

    def run(rows: dict[str, dict], **kw):
        base = {
            "hrv_vs_baseline_pct": 0.0, "sleep_hours": 8.0, "resting_hr_delta": 0.0,
            "respiration_delta": 0.0, "baseline_days": 7, "acute_chronic_ratio": 1.0,
        }
        data = [{"name": n, **base, **r} for n, r in rows.items()]
        schema = (
            "name string, hrv_vs_baseline_pct double, sleep_hours double, "
            "resting_hr_delta double, respiration_delta double, baseline_days int, "
            "acute_chronic_ratio double"
        )
        df = spark.createDataFrame([tuple(d[c.split()[0]] for c in schema.split(", "))
                                    for d in data], schema)
        return {r.name: r for r in recovery_score(df, **kw).collect()}

    return run


def test_a_normal_night_with_full_sleep_is_just_green(score):
    # Everything exactly at baseline with full sleep: HRV 50, sleep 100, RHR 50, resp 100.
    row = score({"flat": {}})["flat"]
    assert row.recovery_score == round(0.45 * 50 + 0.25 * 100 + 0.20 * 50 + 0.10 * 100)  # 68
    assert row.recovery_band == "green"


@pytest.mark.parametrize(
    "overrides,band",
    [
        ({"hrv_vs_baseline_pct": 25.0, "resting_hr_delta": -5.0}, "green"),
        ({"hrv_vs_baseline_pct": -10.0, "sleep_hours": 6.0}, "yellow"),
        ({"hrv_vs_baseline_pct": -25.0, "resting_hr_delta": 5.0, "sleep_hours": 4.0}, "red"),
    ],
)
def test_bands(score, overrides, band):
    assert score({"d": overrides})["d"].recovery_band == band


def test_score_is_clipped_to_1_99(score):
    rows = score({
        "best": {"hrv_vs_baseline_pct": 80.0, "resting_hr_delta": -20.0, "sleep_hours": 10.0},
        "worst": {"hrv_vs_baseline_pct": -80.0, "resting_hr_delta": 20.0, "sleep_hours": 0.0,
                  "respiration_delta": 5.0},
    })
    assert rows["best"].recovery_score == 99
    assert rows["worst"].recovery_score == 1


def test_lower_hrv_and_higher_rhr_lower_the_score(score):
    rows = score({
        "base": {},
        "low_hrv": {"hrv_vs_baseline_pct": -15.0},
        "high_rhr": {"resting_hr_delta": 4.0},
    })
    assert rows["low_hrv"].recovery_score < rows["base"].recovery_score
    assert rows["high_rhr"].recovery_score < rows["base"].recovery_score


def test_small_breathing_changes_are_ignored_big_ones_cost_points(score):
    rows = score({"tiny": {"respiration_delta": 0.4}, "big": {"respiration_delta": -2.0}})
    assert rows["tiny"].resp_component == 100
    assert rows["big"].resp_component == 25


def test_calibrating_until_three_days_of_history(score):
    rows = score({"day2": {"baseline_days": 2}, "day3": {"baseline_days": 3}})
    assert rows["day2"].recovery_score is None and rows["day2"].recovery_band is None
    assert rows["day2"].suggested_workout.startswith("Calibrating")
    assert rows["day3"].recovery_score is not None


def test_a_day_without_hrv_or_sleep_gets_no_score(score):
    # Dec 2026: resting HR alone (watch not worn overnight) scored a day 4% and red.
    row = score({"d": {"hrv_vs_baseline_pct": None, "sleep_hours": None,
                       "respiration_delta": None, "resting_hr_delta": 4.6}})["d"]
    assert row.recovery_score is None and row.recovery_band is None
    assert row.score_status == "not_enough_data"
    assert row.suggested_workout.startswith("No HRV or sleep")


@pytest.mark.parametrize("missing", ["hrv_vs_baseline_pct", "sleep_hours"])
def test_one_overnight_signal_is_enough(score, missing):
    row = score({"d": {missing: None}})["d"]
    assert row.recovery_score is not None and row.score_status == "scored"


def test_calibrating_wins_over_not_enough_data(score):
    rows = score({
        "new": {"baseline_days": 0, "hrv_vs_baseline_pct": None, "sleep_hours": None},
        "unknown": {"baseline_days": None},
    })
    assert {r.score_status for r in rows.values()} == {"calibrating"}


def test_missing_driver_reweights_instead_of_failing(score):
    row = score({"no_resp": {"respiration_delta": None}})["no_resp"]
    # (0.45*50 + 0.25*100 + 0.20*50) / 0.90
    assert row.recovery_score == round((22.5 + 25 + 10) / 0.9)


def test_sleep_need_is_configurable(score):
    row = score({"d": {"sleep_hours": 7.0}}, sleep_need_hours=7.0)["d"]
    assert row.sleep_performance_pct == 100


@pytest.mark.parametrize(
    "overrides,expected",
    [
        ({"hrv_vs_baseline_pct": 25.0}, "Primed"),
        ({"hrv_vs_baseline_pct": 25.0, "acute_chronic_ratio": 1.5}, "ramping fast"),
        ({"hrv_vs_baseline_pct": -10.0, "sleep_hours": 6.0}, "Moderate day"),
        ({"hrv_vs_baseline_pct": -10.0, "sleep_hours": 6.0, "acute_chronic_ratio": 1.5},
         "Hold steady"),
        ({"hrv_vs_baseline_pct": -25.0, "resting_hr_delta": 5.0, "sleep_hours": 4.0}, "Recover"),
        # no load ratio yet (under 3 weeks): green is a solid day, never "go hard"
        ({"hrv_vs_baseline_pct": 25.0, "acute_chronic_ratio": None}, "not a max effort"),
        ({"hrv_vs_baseline_pct": -10.0, "sleep_hours": 6.0, "acute_chronic_ratio": None},
         "Moderate day"),
    ],
)
def test_workout_follows_band_and_load(score, overrides, expected):
    assert expected in score({"d": overrides})["d"].suggested_workout


# --- card -----------------------------------------------------------------

DAY = {
    "calendar_date": "2026-10-27", "recovery_score": 74, "recovery_band": "green",
    "hrv_last_night": 67, "hrv_vs_baseline_pct": 36.7, "resting_hr": 55,
    "resting_hr_delta": -2.0, "avg_respiration": 14.5, "respiration_delta": 0.1,
    "sleep_performance_pct": 86, "suggested_workout": "Primed. Go hard.",
}


def test_arrows_are_green_when_the_change_is_good():
    rows = {name: (arrow, color) for name, _, arrow, color in driver_rows(DAY)}
    assert rows["HEART RATE VARIABILITY"] == ("▲", "#16EC06")  # HRV up = good
    assert rows["RESTING HEART RATE"] == ("▼", "#16EC06")  # RHR down = good
    assert rows["RESPIRATORY RATE"][0] == "•"  # within normal range


@pytest.mark.parametrize("delta, arrow", [(0.6, "▲"), (-0.6, "▼"), (0.1, "•"), (None, "•")])
def test_sleep_arrow_compares_with_your_own_week(delta, arrow):
    rows = {name: a for name, _, a, _ in driver_rows({**DAY, "sleep_hours_delta": delta})}
    assert rows["SLEEP PERFORMANCE"] == arrow


def test_bad_changes_are_red():
    bad = {**DAY, "hrv_vs_baseline_pct": -20.0, "resting_hr_delta": 4.0, "respiration_delta": 2.0}
    colors = [color for _, _, _, color in driver_rows(bad)]
    assert colors[:3] == ["#FF5A5A"] * 3


def test_message_text_is_short():
    text = message_text(DAY)
    assert text.startswith("Recovery 74% (GREEN)")
    assert "HRV 67 ▲" in text and "RHR 55 ▼" in text
    assert "•" not in text  # a measure in its normal range gets no mark
    assert len(text) <= 160  # short enough to read in a notification banner


def test_push_body_does_not_repeat_the_score():
    body = message_text(DAY, with_head=False)
    assert not body.startswith("Recovery") and body.startswith("HRV")


def test_calibrating_message():
    assert "calibrating" in message_text({"recovery_score": None, "suggested_workout": "x"})


def test_not_enough_data_message():
    text = message_text({"recovery_score": None, "score_status": "not_enough_data"})
    assert text.startswith("Recovery: not enough data") and "calibrating" not in text


@pytest.mark.parametrize("day", [
    DAY,
    {**DAY, "recovery_score": None, "recovery_band": None},
    {**DAY, "recovery_score": None, "recovery_band": None, "score_status": "not_enough_data"},
])
def test_render_card_writes_a_png(tmp_path, day):
    out = render_card(day, tmp_path / "card.png")
    data = out.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert 10_000 < len(data) < 600_000  # comfortably within MMS limits


@pytest.mark.parametrize("need", [0, -1, 20])
def test_sleep_need_must_be_sensible(spark, need):
    df = spark.createDataFrame([(1.0,)], "sleep_hours double")
    with pytest.raises(ValueError, match="sleep need"):
        recovery_score(df, sleep_need_hours=need)
