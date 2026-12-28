"""The coach note: what the model may say, and what happens when it says something else.
All readings are synthetic."""

import time

import pytest

from garmin_lakehouse import coach
from garmin_lakehouse.card import message_text, render_card

DAY = {
    "recovery_score": 74, "recovery_band": "green", "suggested_workout": "Primed.",
    "hrv_last_night": 56, "hrv_vs_baseline_pct": 12.4, "hrv_component": 74.8,
    "resting_hr": 52, "resting_hr_delta": 2.2, "rhr_component": 28.0,
    "avg_respiration": 14.5, "respiration_delta": 0.1, "resp_component": 100.0,
    "sleep_hours": 6.9, "sleep_hours_delta": -0.1, "sleep_component": 86.0,
    "sleep_performance_pct": 86,
}
GOOD = ("Your HRV was 12.4% above your 7-day baseline, which lifted your score, but resting "
        "heart rate 2.2 bpm above baseline held it back.")
RECENT = [60, 62, 64, 58]


def found(**changes):
    return coach.facts({**DAY, **changes}, RECENT)


def check(text, **changes):
    return coach.check_note(text, found(**changes), {**DAY, **changes}["recovery_band"])


class Model:
    """Answers each prompt with the next scripted reply (an exception is raised)."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def test_facts_use_the_cards_deadbands():
    f = found()
    assert f["hrv"].directions == {1} and f["rhr"].directions == {1}
    assert f["resp"].directions == set() and "in line with" in f["resp"].text
    assert f["score"].numbers == {74.0, 61.0}


def test_the_reasons_are_the_biggest_moves_and_never_an_in_range_measure():
    assert [f.name for f in coach.main_drivers(found())] == ["HRV", "Resting heart rate"]
    in_range = found(hrv_vs_baseline_pct=2.9, hrv_component=55.8)
    assert "HRV" not in [f.name for f in coach.main_drivers(in_range)]


def test_a_missing_reading_is_left_out():
    f = found(hrv_last_night=None)
    assert "hrv" not in f
    assert "describes a measure with no reading" in check(
        "Your HRV was above baseline.", hrv_last_night=None)


@pytest.mark.parametrize("text", [
    GOOD,
    "You scored 74% because your HRV was 12.4% above baseline.",
    "HRV and resting heart rate were both above your baseline.",
    "Higher resting heart rate pulled your score down.",
    "Your HRV was 56 ms and above baseline, a green day.",
    "Your score is above your recent average of 61%, helped by HRV.",
])
def test_true_notes_pass(text):
    assert check(text) == []


@pytest.mark.parametrize(("text", "problem"), [
    ("Your HRV was 15% above baseline.", "number not in the facts"),
    ("Your HRV was 2.2% above baseline.", "number not in the facts"),  # another's number
    ("Your HRV was 12.4% below baseline.", "wrong direction"),
    ("Your HRV dropped last night.", "wrong direction"),
    ("Respiratory rate was above baseline.", "wrong direction"),  # it's in its normal range
    ("HRV and sleep were above baseline.", "wrong direction"),  # sleep wasn't
    ("Your score is below your recent average, and HRV helped.", "wrong direction"),
    ("Your HRV hurt your score.", "helped and hurt mixed up"),
    ("Your resting heart rate was 2.2 bpm above baseline, which lifted your score.",
     "helped and hurt mixed up"),
    ("HRV above baseline makes this a red day.", "wrong band color"),
    ("Your HRV is slightly above baseline.", "claims a size it can't verify"),
    ("Your HRV is above baseline, so you should go hard.",
     "gives advice or a health conclusion"),
    ("Your resting heart rate is up; you may be getting sick.",
     "gives advice or a health conclusion"),
    ("Your HRV was twelve percent above baseline.", "spells out a number"),
    ("You recovered nicely.", "names no measure"),
    ("HRV helped. Sleep was normal. All good.", "more than two sentences"),
    ("HRV " + "helped " * 60, "too long"),
    ("  ", "empty"),
])
def test_wrong_notes_are_rejected(text, problem):
    assert problem in check(text)


def test_a_good_answer_is_used_as_is():
    model = Model(f'"{GOOD}"\n')
    note = coach.coach_note(DAY, model, RECENT)
    assert (note.text, note.source, note.rejected) == (GOOD, "llm", [])


def test_a_bad_answer_gets_one_retry_that_says_what_was_wrong():
    model = Model("Your HRV was 99% above baseline.", GOOD)
    note = coach.coach_note(DAY, model, RECENT)
    assert note.source == "llm" and note.rejected == ["number not in the facts"]
    assert "rejected for: number not in the facts" in model.prompts[1]


def test_two_bad_answers_end_in_the_template():
    note = coach.coach_note(DAY, Model("Go run!", "Go run!"), RECENT)
    assert note.source == "template"
    assert note.text == ("Helped by HRV (12.4% above the 7-day baseline). Held back by "
                         "resting heart rate (2.2 bpm above the 7-day baseline).")


def test_the_template_passes_its_own_check():
    assert coach.check_note(coach.fallback_note(found()), found(), "green") == []


def test_a_broken_model_never_costs_the_note():
    note = coach.coach_note(DAY, Model(RuntimeError("secret detail")), RECENT)
    assert note.source == "template"
    assert note.rejected == ["model error: RuntimeError"]  # the type, never the message


def test_a_slow_model_is_given_up_on():
    start = time.monotonic()
    note = coach.coach_note(DAY, coach.with_timeout(lambda _: time.sleep(5) or GOOD, 0.05))
    assert note.source == "template" and time.monotonic() - start < 2
    assert note.rejected == ["model error: TimeoutError"]


def test_with_timeout_passes_answers_and_errors_through():
    assert coach.with_timeout(lambda p: p.upper(), 5)("hi") == "HI"
    with pytest.raises(ValueError):
        coach.with_timeout(Model(ValueError()), 5)("hi")


def test_calibrating_days_and_ordinary_days_dont_call_the_model():
    model = Model()
    assert coach.coach_note({**DAY, "recovery_score": None}, model) is None
    ordinary = {**DAY, "hrv_vs_baseline_pct": 1.0, "hrv_component": 52.0,
                "resting_hr_delta": 0.2, "rhr_component": 48.0}
    assert "Nothing moved far" in coach.coach_note(ordinary, model).text
    assert model.prompts == []


def test_the_prompt_never_carries_the_workout():
    model = Model(GOOD)
    coach.coach_note(DAY, model, RECENT)
    assert "Primed" not in model.prompts[0]


def test_the_message_puts_the_note_above_the_workout():
    assert message_text({**DAY, "coach_note": GOOD}).splitlines()[-2:] == [GOOD, "Primed."]
    assert message_text(DAY).splitlines()[-1] == "Primed."


def test_the_card_grows_for_a_note_and_is_unchanged_without_one(tmp_path):
    from PIL import Image

    plain = Image.open(render_card(DAY, tmp_path / "plain.png"))
    noted = Image.open(render_card({**DAY, "coach_note": GOOD}, tmp_path / "noted.png"))
    assert plain.size == (720, 1100)
    assert noted.width == 720 and noted.height > 1100
