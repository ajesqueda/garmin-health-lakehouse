"""Publish today's card as one small JSON file for the iPhone home screen widget.

The file goes to a PRIVATE GitHub repo through the contents API. The phone reads it
with its own read-only token, so it never holds a Databricks credential. Only what
the card already shows is published: score, band, four readings, note, suggestion.

The commit's author is a bot identity, so a daily data update doesn't count as a
contribution on anyone's GitHub profile.

API reference: https://docs.github.com/rest/repos/contents
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Protocol

from garmin_lakehouse.card import BAD, GOOD, driver_rows

FILE = "latest.json"
BOT = {"name": "garmin-daily", "email": "garmin-daily@example.invalid"}
LABELS = ("HRV", "RHR", "Resp", "Sleep")  # same order as driver_rows()
TONES = {GOOD: "good", BAD: "bad"}


class PublishError(RuntimeError):
    pass


class HttpSession(Protocol):
    def request(self, method: str, url: str, **kwargs: Any) -> Any: ...


def widget_payload(day: Mapping[str, Any], updated_at: datetime) -> dict[str, Any]:
    """What the widget draws. Already formatted, so the phone only does layout."""
    return {
        "version": 1,
        "date": str(day["calendar_date"]),
        "status": day.get("score_status")
        or ("calibrating" if day.get("recovery_score") is None else "scored"),
        "score": day.get("recovery_score"),
        "band": day.get("recovery_band"),
        "drivers": [
            {"label": label, "value": value, "arrow": arrow, "tone": TONES.get(color, "flat")}
            for label, (_, value, arrow, color) in zip(LABELS, driver_rows(day), strict=True)
        ],
        "note": day.get("coach_note") or "",
        "workout": day.get("suggested_workout") or "",
        "updated_at": updated_at.isoformat(timespec="seconds"),
    }


def publish(
    payload: Mapping[str, Any], repo: str, token: str, session: HttpSession | None = None
) -> None:
    """Create or replace latest.json in `owner/name`. Raises PublishError on failure.

    Refuses a public repo: these are health readings.
    """
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise PublishError("the widget repo must look like owner/name")
    if not token:
        raise PublishError("missing GitHub token")
    if session is None:
        import requests

        session = requests.Session()

    def call(method: str, path: str = "", ok: tuple[int, ...] = (200,), **kwargs: Any) -> Any:
        try:
            response = session.request(
                method, f"https://api.github.com/repos/{repo}{path}", timeout=20,
                headers={"Authorization": f"Bearer {token}",
                         "Accept": "application/vnd.github+json"}, **kwargs)
        except OSError as exc:  # requests' errors are OSErrors
            raise PublishError(f"couldn't reach GitHub: {type(exc).__name__}") from None
        if response.status_code not in ok:
            raise PublishError(f"GitHub answered {response.status_code} to {method}")
        return response

    if call("GET").json().get("private") is not True:
        raise PublishError("the widget repo is public; not publishing health data")

    path = f"/contents/{FILE}"
    text = json.dumps(payload, ensure_ascii=False, indent=1)
    for attempt in (1, 2):
        current = call("GET", path, ok=(200, 404))
        body = {
            "message": f"data: {payload['date']}",
            "content": base64.b64encode(text.encode()).decode(),
            "author": BOT, "committer": BOT,
        }
        if current.status_code == 200:
            body["sha"] = current.json()["sha"]
        # 409 = the file changed between the read and the write: read it once more.
        ok = (200, 201, 409) if attempt == 1 else (200, 201)
        if call("PUT", path, ok=ok, json=body).status_code != 409:
            return
