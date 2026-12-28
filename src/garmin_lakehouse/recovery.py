"""Recovery score v1: a transparent 1-99% score with green / yellow / red bands.

Each morning compares last night with your own previous 7 days:

    driver               weight   good direction    0 at        100 at
    HRV vs baseline       45%     higher            -25%        +25%
    sleep performance     25%     more              0 h         >= sleep need
    resting HR vs base    20%     lower             +5 bpm      -5 bpm
    respiratory rate      10%     unchanged         +/-2.5 br   within 0.5 br/min

The score is the weighted average, clipped to 1-99, and banded like this:

    green   67-99   recovered, ready for a hard day
    yellow  34-66   maintaining, moderate strain
    red      1-33   rest is what the body needs

Until there are at least 3 days of HRV history the score is NULL ("calibrating"),
because a baseline built from one night says very little.

A day with neither HRV nor sleep (the watch wasn't worn overnight) gets no score
either ("not_enough_data"). Resting heart rate is still reported on such days, and
on its own it once scored a day 4% and red. `score_status` says which case it is.

This is deliberately a hand-written formula, not a model. It's easy to explain
and gives the later ML model (issue #6) a benchmark to beat.
"""

from __future__ import annotations

from pyspark.sql import Column, DataFrame
from pyspark.sql import functions as F

WEIGHTS = {"hrv": 0.45, "sleep": 0.25, "rhr": 0.20, "resp": 0.10}
MIN_BASELINE_DAYS = 3
GREEN_FROM, YELLOW_FROM = 67, 34


def _clip(col: Column, low: float = 0.0, high: float = 100.0) -> Column:
    # greatest()/least() skip NULLs, so greatest(NULL, 0) is 0, not NULL. Keep a
    # missing reading missing, or it would silently count as the worst score.
    return F.when(col.isNotNull(), F.least(F.greatest(col, F.lit(low)), F.lit(high)))


def _components(sleep_need_hours: float) -> dict[str, Column]:
    return {
        # +25% over baseline -> 100, flat -> 50, -25% -> 0
        "hrv": _clip(50 + 2 * F.col("hrv_vs_baseline_pct")),
        # hours slept as a share of hours needed
        "sleep": _clip(F.col("sleep_hours") / sleep_need_hours * 100),
        # 5 bpm under baseline -> 100, flat -> 50, 5 bpm over -> 0
        "rhr": _clip(50 - 10 * F.col("resting_hr_delta")),
        # breathing rate is normally steady; only a real change costs points
        "resp": _clip(100 - 50 * (F.abs(F.col("respiration_delta")) - 0.5)),
    }


def _weighted(parts: dict[str, Column]) -> Column:
    # Weighted average over the drivers that exist today, so one missing
    # signal (e.g. no respiration reading) doesn't sink the whole score.
    num = sum((F.coalesce(parts[k] * w, F.lit(0.0)) for k, w in WEIGHTS.items()), F.lit(0.0))
    den = sum(
        (F.when(parts[k].isNotNull(), F.lit(w)).otherwise(0.0) for k, w in WEIGHTS.items()),
        F.lit(0.0),
    )
    return F.when(den > 0, num / den)


def suggest_workout(band: Column, acwr: Column, status: Column) -> Column:
    """Map recovery band + acute:chronic load ratio to a concrete session."""
    ramping = acwr > 1.3
    # No ratio yet (under 3 weeks of history) is "unknown", not "normal": a green
    # day then gets a solid session, not an all-out one.
    unknown_load = acwr.isNull()
    return (
        F.when(
            status == "not_enough_data",
            "No HRV or sleep from last night: go by feel, and wear the watch tonight.",
        )
        .when(band.isNull(), "Calibrating: train as usual while your baseline builds.")
        .when(
            (band == "green") & ramping,
            "Recovered, but load is ramping fast. Quality over volume: 30-40 min tempo.",
        )
        .when(
            (band == "green") & unknown_load,
            "Recovered. Load history is still building: a solid session, not a max effort.",
        )
        .when(band == "green", "Primed. Go hard: intervals or your long run/ride.")
        .when(
            (band == "yellow") & F.coalesce(ramping, F.lit(False)),
            "Hold steady: 45-60 min Zone 2, no intensity.",
        )
        .when(band == "yellow", "Moderate day: 60 min Zone 2 or a strength session.")
        .otherwise("Recover: rest or a 20-30 min easy walk + mobility. Prioritize sleep.")
    )


def recovery_score(gold: DataFrame, sleep_need_hours: float = 8.0) -> DataFrame:
    """Add the score, its band, each driver's 0-100 sub-score and a suggested workout."""
    if not 0 < sleep_need_hours <= 16:
        raise ValueError(f"sleep need must be between 0 and 16 hours, got {sleep_need_hours}")
    parts = _components(sleep_need_hours)
    raw = _weighted(parts)
    ready = F.col("baseline_days") >= MIN_BASELINE_DAYS
    # One of the two overnight signals must be there; the rest only refine them.
    overnight = parts["hrv"].isNotNull() | parts["sleep"].isNotNull()
    status = (
        F.when(~F.coalesce(ready, F.lit(False)), "calibrating")
        .when(~overnight, "not_enough_data")
        .otherwise("scored")
    )
    score = F.when(status == "scored", _clip(F.round(raw), 1, 99).cast("int"))
    band = (
        F.when(score >= GREEN_FROM, "green")
        .when(score >= YELLOW_FROM, "yellow")
        .when(score.isNotNull(), "red")
    )
    return (
        gold.withColumn("recovery_score", score)
        .withColumn("recovery_band", band)
        .withColumn("score_status", status)
        .withColumn("sleep_performance_pct", F.round(parts["sleep"]).cast("int"))
        .withColumn("hrv_component", F.round(parts["hrv"], 1))
        .withColumn("sleep_component", F.round(parts["sleep"], 1))
        .withColumn("rhr_component", F.round(parts["rhr"], 1))
        .withColumn("resp_component", F.round(parts["resp"], 1))
        .withColumn(
            "suggested_workout",
            suggest_workout(F.col("recovery_band"), F.col("acute_chronic_ratio"),
                            F.col("score_status")),
        )
    )
