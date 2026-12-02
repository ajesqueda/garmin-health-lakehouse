"""Send the daily recovery card as a Pushover push notification.

Pushover delivers only to your own account: the app token identifies this
project, the user key identifies you, and both live in the Databricks secret
scope (keys `pushover_token` and `pushover_user`). The card PNG is attached so
it shows inline in the notification.

API reference: https://pushover.net/api
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol

API_URL = "https://api.pushover.net/1/messages.json"
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024  # Pushover's attachment limit
BAND_PRIORITY = {"red": 0, "yellow": -1, "green": -1}  # -1 = quiet, 0 = normal


class PushoverError(RuntimeError):
    pass


class HttpSession(Protocol):
    def post(
        self, url: str, data: dict, files: dict | None = None, timeout: float = ...
    ) -> Any: ...


def build_payload(day: Mapping[str, Any], token: str, user: str) -> dict[str, Any]:
    """Form fields for one notification. Kept separate so it's testable without HTTP."""
    from garmin_lakehouse.card import message_text

    score = day.get("recovery_score")
    band = (day.get("recovery_band") or "").capitalize()
    if score is None:
        title = "Recovery: calibrating"
    else:
        title = f"Recovery {score}%" + (f" · {band}" if band else "")
    return {
        "token": token,
        "user": user,
        "title": title,
        # The title already carries the score, so the body starts with the drivers.
        "message": message_text(day, with_head=False),
        # Red days ping normally; green and yellow arrive quietly.
        "priority": BAND_PRIORITY.get(day.get("recovery_band"), -1),
    }


def send_card(
    day: Mapping[str, Any],
    image: Path,
    token: str,
    user: str,
    session: HttpSession | None = None,
) -> dict[str, Any]:
    """POST the message with the card attached. Raises PushoverError on failure."""
    if not token or not user:
        raise PushoverError("missing Pushover token or user key")
    image = Path(image)
    if image.stat().st_size > MAX_ATTACHMENT_BYTES:
        raise PushoverError(f"card image is over Pushover's 5 MB limit: {image}")
    if session is None:
        import requests

        session = requests.Session()

    with image.open("rb") as fh:
        response = session.post(
            API_URL,
            data=build_payload(day, token, user),
            files={"attachment": (image.name, fh, "image/png")},
            timeout=30,
        )
    body = response.json() if response.content else {}
    if response.status_code != 200 or body.get("status") != 1:
        # Pushover lists problems in `errors`; it never echoes the token back.
        reason = body.get("errors") or response.status_code
        raise PushoverError(f"Pushover rejected the message: {reason}")
    return body
