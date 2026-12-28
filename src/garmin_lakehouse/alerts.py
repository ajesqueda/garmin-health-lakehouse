"""Decide when a morning deserves an alert, and whether the card is pushed at all.

An alert is a red day, or a score far below your own last 7 days. It makes the card
ping instead of arriving quietly. `push_mode` then picks which mornings get a card:

    daily    every morning (alert mornings ping)
    alerts   alert mornings only, plus any morning the widget couldn't be updated,
             so a broken widget never means silence

A morning when the job doesn't run at all can't be reported from here: that alert
comes from scripts/ensure_daily_run.py, which runs outside Databricks.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from statistics import mean
from typing import Any

BIG_DROP = 20  # points below the recent average
MIN_DAYS = 3  # fewer scored days than this isn't an average worth comparing with
MODES = ("daily", "alerts")


def alert_reason(day: Mapping[str, Any], earlier: Sequence[float]) -> str | None:
    """Why today is an alert, or None. `earlier` holds the last 7 days' scores."""
    score = day.get("recovery_score")
    if score is None:
        return None
    drop = mean(earlier) - score if len(earlier) >= MIN_DAYS else 0
    if drop >= BIG_DROP:
        return f"Down {drop:.0f} points from your 7-day average."
    if day.get("recovery_band") == "red":
        return "Red day."
    return None


def should_push(mode: str, alert: str | None, widget_updated: bool) -> bool:
    if mode not in MODES:
        raise ValueError(f"push_mode must be one of {MODES}, got {mode!r}")
    return mode == "daily" or alert is not None or not widget_updated
