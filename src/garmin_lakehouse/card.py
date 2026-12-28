"""Render the daily recovery card: a score ring plus driver rows, as a PNG.

    ┌──────────────────────────┐
    │        ╭───────╮         │   ring fills to the score, in the band color
    │        │  74%  │         │
    │        │RECOVERY│        │
    │        ╰───────╯         │
    │ HRV               56 ▲   │   arrow = direction vs your 7-day baseline,
    │ Resting HR        52 ▼   │   colored green when that direction is good
    │ Respiratory rate 14.5 •  │
    │ Sleep performance 86% ▲  │
    │ WHY  Your HRV was ...    │   coach note, when there is one (see coach.py)
    │ TODAY  Primed. Go hard.  │   suggested workout
    └──────────────────────────┘

Sized for a picture message (MMS): 720 x 1100 px, taller with a note, well under
carriers' size limits.
"""

from __future__ import annotations

import textwrap
from collections.abc import Mapping
from pathlib import Path
from typing import Any

BAND_COLORS = {"green": "#16EC06", "yellow": "#FFDE00", "red": "#FF0026", None: "#7A8794"}
BG, PANEL, ROW_LINE = "#101518", "#1A2126", "#2A333A"
TEXT, MUTED = "#FFFFFF", "#8A97A3"
GOOD, BAD, FLAT = "#16EC06", "#FF5A5A", "#8A97A3"


def _arrow(delta: float | None, higher_is_good: bool | None, deadband: float) -> tuple[str, str]:
    """Pick ▲/▼/• and its color for a change vs baseline."""
    if delta is None or abs(delta) <= deadband:
        return "•", FLAT
    up = delta > 0
    if higher_is_good is None:  # e.g. respiratory rate: any real change is a flag
        return ("▲" if up else "▼"), BAD
    return ("▲" if up else "▼"), (GOOD if up == higher_is_good else BAD)


def driver_rows(day: Mapping[str, Any]) -> list[tuple[str, str, str, str]]:
    """(label, value, arrow, arrow color) for each driver, from one gold row."""

    def fmt(v: Any, pattern: str) -> str:
        return "--" if v is None else pattern.format(v)

    return [
        ("HEART RATE VARIABILITY", fmt(day.get("hrv_last_night"), "{:.0f}"),
         *_arrow(day.get("hrv_vs_baseline_pct"), True, 3.0)),
        ("RESTING HEART RATE", fmt(day.get("resting_hr"), "{:.0f}"),
         *_arrow(day.get("resting_hr_delta"), False, 1.0)),
        ("RESPIRATORY RATE", fmt(day.get("avg_respiration"), "{:.1f}"),
         *_arrow(day.get("respiration_delta"), None, 0.5)),
        ("SLEEP PERFORMANCE", fmt(day.get("sleep_performance_pct"), "{}%"),
          # vs your own 7-day average, like the other rows (not a fixed target)
         *_arrow(day.get("sleep_hours_delta"), True, 0.25)),
    ]


def no_score_label(day: Mapping[str, Any]) -> str:
    """Why there's no score today, for the card, the title and the text."""
    return "not enough data" if day.get("score_status") == "not_enough_data" else "calibrating"


def render_card(day: Mapping[str, Any], out: Path) -> Path:
    """Draw the card for one gold_recovery_score row and save it as PNG."""
    import matplotlib

    matplotlib.use("Agg")  # headless: no display on a server
    import matplotlib.pyplot as plt
    from matplotlib.patches import FancyBboxPatch, Wedge

    score = day.get("recovery_score")
    band = day.get("recovery_band")
    color = BAND_COLORS.get(band, BAND_COLORS[None])

    # The card grows downwards to fit the note; everything above it stays put.
    why = textwrap.wrap(day.get("coach_note") or "", width=60)
    extra = 4 * len(why) + 7 if why else 0

    fig = plt.figure(figsize=(7.2, 11 + extra / 10), dpi=100, facecolor=BG)
    ax = fig.add_axes((0, 0, 1, 1))
    ax.set_xlim(0, 72)
    ax.set_ylim(-extra, 110)
    ax.axis("off")

    ax.text(36, 104, str(day.get("calendar_date", "")), color=MUTED, ha="center",
            fontsize=13, family="DejaVu Sans")

    # Ring: a dim full track, then the score's share drawn clockwise from the top.
    cx, cy, r, width = 36, 76, 21, 3.2
    ax.add_patch(Wedge((cx, cy), r, 0, 360, width=width, color=ROW_LINE))
    if score is not None:
        sweep = 360 * score / 100
        ax.add_patch(Wedge((cx, cy), r, 90 - sweep, 90, width=width, color=color))
        ax.text(cx + 1.5, cy + 1.5, f"{score}", color=TEXT, ha="right", va="center",
                fontsize=58, fontweight="bold")
        ax.text(cx + 2.0, cy + 3.0, "%", color=TEXT, ha="left", va="center",
                fontsize=28, fontweight="bold")
        label = "RECOVERY"
    else:
        ax.text(cx, cy + 1.5, "--", color=TEXT, ha="center", va="center", fontsize=52)
        label = no_score_label(day).upper()
    ax.text(cx, cy - 8, label, color=TEXT, ha="center", va="center", fontsize=13,
            fontweight="bold")

    # Driver rows on a panel.
    ax.add_patch(FancyBboxPatch((4, 22), 64, 27, boxstyle="round,pad=0.4,rounding_size=2",
                                color=PANEL))
    for i, (name, value, arrow, arrow_color) in enumerate(driver_rows(day)):
        y = 44 - i * 6.6
        ax.text(7, y, name, color=TEXT, va="center", fontsize=11.5, fontweight="bold")
        ax.text(61, y, value, color=TEXT, ha="right", va="center", fontsize=16,
                fontweight="bold")
        ax.text(64.5, y, arrow, color=arrow_color, ha="center", va="center", fontsize=12)
        if i < 3:
            ax.plot([6, 66], [y - 3.3, y - 3.3], color=ROW_LINE, lw=1)

    if why:
        ax.text(6, 15, "WHY", color=MUTED, fontsize=12, fontweight="bold", va="center")
        for j, line in enumerate(why):
            ax.text(6, 10.5 - j * 4, line, color=TEXT, fontsize=13, va="center")

    # Suggested workout, wrapped to the card width.
    ax.text(6, 15 - extra, "TODAY", color=color, fontsize=12, fontweight="bold", va="center")
    lines = textwrap.wrap(day.get("suggested_workout") or "", width=42)
    for j, line in enumerate(lines[:3]):
        ax.text(6, 10.5 - extra - j * 4, line, color=TEXT, fontsize=13, va="center")

    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, facecolor=BG)
    plt.close(fig)
    return out


def message_text(day: Mapping[str, Any], with_head: bool = True) -> str:
    """The plain-text body sent with the image (also the fallback if images fail).

    Only a measure that moved away from its baseline gets an arrow; one in its
    normal range gets nothing (a dot next to the " · " separators read as clutter
    on a phone). A push notification already shows the score as its title, so it
    asks for with_head=False and the body doesn't repeat it.
    """
    score = day.get("recovery_score")
    if score is None:
        head = f"Recovery: {no_score_label(day)}"
        if no_score_label(day) == "calibrating":
            head += " (need 3+ nights of HRV history)"
    else:
        head = f"Recovery {score}% ({(day.get('recovery_band') or '').upper()})"
    short = ["HRV", "RHR", "Resp", "Sleep"]  # SMS-length labels, same order as the card
    detail = " · ".join(
        f"{label} {value}" + (f" {arrow}" if arrow in ("▲", "▼") else "")
        for label, (_, value, arrow, _) in zip(short, driver_rows(day), strict=True)
    )
    lines = ([head] if with_head else []) + [
        detail, day.get("coach_note") or "", day.get("suggested_workout") or ""]
    return "\n".join(line for line in lines if line)
