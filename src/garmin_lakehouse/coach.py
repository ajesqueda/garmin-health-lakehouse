"""The coach note: one or two sentences on WHY today's recovery score is what it is.

Python calculates, the language model only explains. The score, its band and the
suggested workout are decided before the model is asked, and its sentence is
checked against the same numbers before anyone sees it:

    gold row -> facts() -> prompt -> model -> check_note() -> the note
                                                  | rejected twice, or no answer
                                                  v
                                            fallback_note()  (plain template)

check_note() rejects a number that isn't in the facts for the measure it's
attached to, a direction that's backwards ("HRV below baseline" when it's above),
"helped" where the measure hurt the score, the wrong band color, words for size it
can't verify ("slightly"), and any training or medical advice. It's a strict filter,
not proof that a sentence is true: when in doubt it rejects, and the template is
used.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

MAX_CHARS = 260
ATTEMPTS = 2
MIN_POINTS = 2  # a measure that moved the score less than this isn't a reason

Ask = Callable[[str], str]  # prompt in, model's text out


@dataclass(frozen=True)
class Fact:
    """One measure as the note may describe it."""

    name: str
    text: str
    numbers: frozenset[float]
    directions: frozenset[int]  # allowed: +1 above, -1 below; empty = in its normal range
    points: float = 0.0  # roughly how far it moved the score (sign = helped or hurt)
    brief: str = ""  # how the template says it


@dataclass(frozen=True)
class Note:
    text: str
    source: str  # "llm" or "template"
    rejected: list[str] = field(default_factory=list)  # reason codes only, never readings


# Deadbands match the arrows on the card, so the note and the card agree.
_DRIVERS: tuple[tuple[str, str, str, str, str, float], ...] = (
    # key, label, value column, delta column, unit, deadband
    ("hrv", "HRV", "hrv_last_night", "hrv_vs_baseline_pct", " ms", 3.0),
    ("rhr", "Resting heart rate", "resting_hr", "resting_hr_delta", " bpm", 1.0),
    ("resp", "Respiratory rate", "avg_respiration", "respiration_delta", " breaths/min", 0.5),
    ("sleep", "Sleep", "sleep_hours", "sleep_hours_delta", " h", 0.25),
)
_WEIGHTS = {"hrv": 0.45, "sleep": 0.25, "rhr": 0.20, "resp": 0.10}
_NEUTRAL = {"hrv": 50, "sleep": 85, "rhr": 50, "resp": 100}  # component on an ordinary day


def _num(value: float) -> str:
    return f"{value:.1f}".removesuffix(".0")


def _side(delta: float, deadband: float) -> int:
    return 0 if abs(delta) <= deadband else (1 if delta > 0 else -1)


def facts(day: Mapping[str, Any], recent_scores: Sequence[int] = ()) -> dict[str, Fact]:
    """Everything the note may say, already calculated, rounded and put in words.

    recent_scores: the previous days' scores, newest first (up to 7 are used).
    """
    out: dict[str, Fact] = {}
    for key, label, value_col, delta_col, unit, deadband in _DRIVERS:
        value, delta = day.get(value_col), day.get(delta_col)
        if value is None:
            continue
        numbers = {float(_num(value))}
        text = f"{label}: {_num(value)}{unit}"
        directions: set[int] = set()
        brief = f"{_num(value)}{unit}"
        if delta is not None:
            side = _side(delta, deadband)
            if side:
                size = _num(abs(delta))
                numbers.add(float(size))
                directions.add(side)
                brief = f"{size}{'%' if key == 'hrv' else unit} " + (
                    "above" if side > 0 else "below") + " the 7-day baseline"
                text += f", {brief}"
            else:
                text += ", in line with the 7-day baseline"
        if key == "sleep" and day.get("sleep_performance_pct") is not None:
            numbers.add(float(day["sleep_performance_pct"]))
            brief = f"{day['sleep_performance_pct']}% of the sleep needed"
            text += f" ({brief})"
        component = day.get(f"{key}_component")
        points = 0.0 if component is None else _WEIGHTS[key] * (component - _NEUTRAL[key])
        out[key] = Fact(label, text, frozenset(numbers), frozenset(directions), points,
                        f"{label if key == 'hrv' else label.lower()} ({brief})")

    score = day.get("recovery_score")
    if score is not None:
        numbers, directions = {float(score)}, set()
        text = f"Recovery score: {score}% ({day.get('recovery_band')})"
        previous = [s for s in recent_scores[:7] if s is not None]
        if len(previous) >= 3:
            average = round(sum(previous) / len(previous))
            numbers.add(float(average))
            directions.add(_side(score - average, 0))
            text += f", recent average {average}%"
        out["score"] = Fact("Recovery score", text, frozenset(numbers),
                            frozenset(directions - {0}))
    return out


def main_drivers(found: Mapping[str, Fact], limit: int = 2) -> list[Fact]:
    """The measures that moved the score most, biggest first.

    One inside its normal range is never a reason, even if it nudged the score a
    little. Sleep is the exception: it's scored against the hours needed.
    """
    moved = [f for k, f in found.items()
             if k != "score" and abs(f.points) >= MIN_POINTS and (f.directions or k == "sleep")]
    return sorted(moved, key=lambda f: -abs(f.points))[:limit]


def build_prompt(found: Mapping[str, Fact], problems: Sequence[str] = ()) -> str:
    drivers = main_drivers(found)
    reasons = "\n".join(
        f"- {f.name} {'helped' if f.points > 0 else 'hurt'} the score" for f in drivers
    )
    retry = (f"\nYour last answer was rejected for: {', '.join(problems)}. "
             "Follow the rules exactly.\n") if problems else ""
    return f"""You explain a daily recovery score to the person who wears the watch.

Facts (the only ones you know):
{chr(10).join('- ' + f.text for f in found.values())}

Main reasons for the score, biggest first:
{reasons}

Shape: "Your <measure> was <number> <above or below> your 7-day baseline, which <lifted
or held back> your score." With two reasons, join them naturally and say what each one did.

Write one or two short sentences, under 200 characters in total, saying why the score is
what it is. Speak to the person as "you". Rules:
- The card beside your note already shows every reading, so use at most two numbers.
- Use only numbers from the facts, written as digits, and copy them exactly.
- Mention only the main reasons. No words for size, such as slightly or much.
- Say above or below exactly as the facts do.
- Explain only. No advice, no workouts, no health conclusions, no greeting.
- Plain text, no quotes, lists or emoji.
{retry}"""


def fallback_note(found: Mapping[str, Fact]) -> str:
    """The same explanation from a template: always true, just less natural."""
    drivers = main_drivers(found)
    if not drivers:
        return "Nothing moved far from your normal range last night."
    helped = [f.brief for f in drivers if f.points > 0]
    hurt = [f.brief for f in drivers if f.points < 0]
    parts = []
    if helped:
        parts.append("Helped by " + " and ".join(helped) + ".")
    if hurt:
        parts.append("Held back by " + " and ".join(hurt) + ".")
    return " ".join(parts)


# --- Checking what the model wrote -------------------------------------------------

_MENTIONS = {
    "hrv": r"\bhrv\b|heart rate variability",
    "rhr": r"resting (?:heart rate|hr)|\brhr\b|heart rate(?! variability)",
    "resp": r"respirat\w*|breath(?:ing|s)?\b",
    "sleep": r"\bsle(?:ep|pt)\w*",
    "score": r"\bscored?\b|\brecovery\b",
}
_UP = r"\b(?:above|higher|up|rose|risen|increased?|elevated|more|over|exceed\w*|longer|better)\b"
_DOWN = r"\b(?:below|lower|down|fell|fallen|dropp?ed|drop|decreased?|reduced|less|under|shorter)\b"
# About the score, not the measure's own direction ("higher resting HR pulled it down").
_EFFECT = (
    r"\b(?:pull|drag|bring|brought|push|weigh|hold|held|lift|driv)\w*"
    r"(?: \w+){0,3} (?:up|down)\b"
)
_HELPED = r"\b(?:help\w*|boost\w*|lift\w*|rais\w*|improv\w*|support\w*)\b"
_HURT = r"\b(?:hurt\w*|held|holding|drag\w*|lower(?:ed|ing)|reduc\w*|cost)\b"
_SIZE = (
    r"\b(?:slight\w*|significant\w*|sharp\w*|much|far|dramatic\w*|great\w*|a (?:bit|little|lot)|"
    r"well (?:above|below)|considerabl\w*|marked\w*|huge\w*|major)\b"
)
_ADVICE = (
    r"\b(?:should|must|try|consider|avoid|aim|recommend\w*|take it easy|go hard|workouts?|"
    r"training|train|exercise|intervals?|run|ride|walk|rest|nap|hydrat\w*|"
    r"ill|illness|sick\w*|infect\w*|disease|diagnos\w*|doctor|medical|fever|overtrain\w*|stress\w*)\b"
)
_NUMBER_WORDS = (
    r"\b(?:two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\w+teen|twenty|thirty|"
    r"forty|fifty|sixty|seventy|eighty|ninety|hundred|half|double|twice|quarter)\b"
)


def _pieces(sentence: str) -> list[str]:
    return [p for p in re.split(r"[,;:()]|\b(?:and|but|while|despite|although|though|with)\b",
                                sentence) if p.strip()]


def check_note(text: str, found: Mapping[str, Fact], band: str | None) -> list[str]:
    """Why this note can't be used, as reason codes. An empty list means it passed."""
    problems: list[str] = []
    low = re.sub(r"\b7[- ]day\b", "weekly", text.lower())  # a label, not a reading

    if not text.strip():
        return ["empty"]
    if len(text) > MAX_CHARS:
        problems.append("too long")
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", low.strip()) if s]
    if len(sentences) > 2 or "\n" in text.strip():
        problems.append("more than two sentences")
    if re.search(_ADVICE, low):
        problems.append("gives advice or a health conclusion")
    if re.search(_NUMBER_WORDS, low):
        problems.append("spells out a number")
    if re.search(_SIZE, low):
        problems.append("claims a size it can't verify")
    if set(re.findall(r"\b(?:green|yellow|red)\b", low)) - {band}:
        problems.append("wrong band color")
    if not any(re.search(p, low) for k, p in _MENTIONS.items() if k != "score"):
        problems.append("names no measure")

    for sentence in sentences:
        about: set[str] = set()  # carried over: "HRV was 56 ms and above baseline"
        subject: set[str] = set()  # the measures a "helped" or "hurt" is about
        waiting: set[str] = set()  # "HRV and sleep were above ...": HRV waits for its claim
        for piece in _pieces(sentence):
            named = {k for k, p in _MENTIONS.items() if re.search(p, piece)}
            numbers = {abs(float(n)) for n in re.findall(r"\d+(?:\.\d+)?", piece)}
            plain = re.sub(_EFFECT, " ", piece)
            sides = ({1} if re.search(_UP, plain) else set()) | (
                {-1} if re.search(_DOWN, plain) else set())
            subject = (named - {"score"}) | (waiting - {"score"}) or subject
            for pattern, sign in ((_HELPED, 1), (_HURT, -1)):
                if re.search(pattern, piece) and any(
                    found[k].points * sign < -0.5 for k in subject if k in found
                ):
                    problems.append("helped and hurt mixed up")
            if named and not numbers and not sides:
                waiting |= named
                about = named
                continue
            about = (named | waiting) if named else (about | waiting)
            waiting = set()

            unknown = about - set(found)
            if unknown and (numbers or sides):
                problems.append("describes a measure with no reading")
            allowed = {n for k, f in found.items() if k in about or not about for n in f.numbers}
            if numbers - allowed:
                problems.append("number not in the facts")
            # In "HRV above baseline lifted your score", the direction is HRV's.
            for key in (about - {"score"}) or about:
                if key in found and sides - found[key].directions:
                    problems.append("wrong direction")
    return list(dict.fromkeys(problems))


# --- Asking ------------------------------------------------------------------------


def with_timeout(ask: Ask, seconds: float) -> Ask:
    """Give up on a slow model: the card matters more than the note."""

    def call(prompt: str) -> str:
        box: dict[str, Any] = {}

        def work() -> None:
            try:
                box["text"] = ask(prompt)
            except Exception as exc:  # handed to the caller below
                box["error"] = exc

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        thread.join(seconds)
        if thread.is_alive():
            raise TimeoutError("the model took too long")
        if "error" in box:
            raise box["error"]
        return box["text"]

    return call


def coach_note(
    day: Mapping[str, Any], ask: Ask, recent_scores: Sequence[int] = ()
) -> Note | None:
    """Today's note, or None while the score is still calibrating. Never raises
    because of the model: any failure or rejected answer ends in the template. On an
    ordinary day there's no reason to explain, so the model isn't called at all."""
    if day.get("recovery_score") is None:
        return None
    found = facts(day, recent_scores)
    if not main_drivers(found):
        return Note(fallback_note(found), "template")
    rejected: list[str] = []
    problems: list[str] = []
    for _ in range(ATTEMPTS):
        try:
            text = (ask(build_prompt(found, problems)) or "").strip().strip('"').strip()
        except Exception as exc:  # the model is optional; the card is not
            rejected.append(f"model error: {type(exc).__name__}")
            break
        problems = check_note(text, found, day.get("recovery_band"))
        if not problems:
            return Note(text, "llm", rejected)
        rejected += problems
    return Note(fallback_note(found), "template", rejected)
