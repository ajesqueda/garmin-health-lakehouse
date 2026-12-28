"""Send the daily recovery card as a Pushover push notification.

Pushover delivers only to your own account: the app token identifies this
project, the user key identifies you, and both live in the Databricks secret
scope (keys `pushover_token` and `pushover_user`). The card PNG is attached so
it shows inline in the notification.

API reference: https://pushover.net/api
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol

API_URL = "https://api.pushover.net/1/messages.json"
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024  # Pushover's attachment limit
ATTEMPTS = 3  # a brief network or Pushover hiccup shouldn't lose the day's card
# Retry only when Pushover clearly did NOT take the message: it said "too many"
# or "unavailable", or the connection never opened. After a timeout or other 5xx
# the card may already be on the phone, and a retry would send it twice.
RETRY_STATUS = {429, 503}
NOT_SENT = ("ConnectTimeout", "ConnectionRefusedError", "NameResolutionError",
            "NewConnectionError")


def _causes(exc: BaseException | None):
    """The exception and everything it wraps: its explicit __cause__ (else its
    __context__, unless that was suppressed with "raise ... from None"), urllib3's
    .reason, and exceptions passed as args (requests wraps urllib3's error there)."""
    seen: set[int] = set()
    todo = [exc]
    while todo:
        e = todo.pop()
        if e is None or id(e) in seen:
            continue
        seen.add(id(e))
        yield e
        # The active chain only: an explicit cause, else the context unless it
        # was suppressed with "raise ... from None".
        todo.append(e.__cause__ if e.__cause__ is not None
                    else None if e.__suppress_context__ else e.__context__)
        # urllib3 keeps the real failure in .reason, and requests passes urllib3's
        # error as an argument; anything that isn't an exception (a text reason) is skipped.
        reason = getattr(e, "reason", None)
        todo += [x for x in (reason, *getattr(e, "args", ())) if isinstance(x, BaseException)]


def _never_sent(exc: BaseException) -> bool:
    """True when the request can't have reached Pushover (so a retry is safe).

    Decided by exception TYPES anywhere in the chain of causes, never by message
    text: requests hides urllib3's NewConnectionError / NameResolutionError inside
    its own ConnectionError.
    """
    return any(
        {c.__name__ for c in type(e).__mro__} & set(NOT_SENT) for e in _causes(exc)
    )


BAND_PRIORITY = {"red": 0, "yellow": -1, "green": -1}  # -1 = quiet, 0 = normal


class PushoverError(RuntimeError):
    pass


class HttpSession(Protocol):
    def post(
        self, url: str, data: dict, files: dict | None = None, timeout: float = ...
    ) -> Any: ...


def build_payload(
    day: Mapping[str, Any], token: str, user: str, alert: str | None = None
) -> dict[str, Any]:
    """Form fields for one notification. Kept separate so it's testable without HTTP.

    `alert` (see alerts.py) goes first in the body and makes the message ping.
    """
    from garmin_lakehouse.card import message_text, no_score_label

    score = day.get("recovery_score")
    band = (day.get("recovery_band") or "").capitalize()
    if score is None:
        title = f"Recovery: {no_score_label(day)}"
    else:
        title = f"Recovery {score}%" + (f" · {band}" if band else "")
    body = message_text(day, with_head=False)
    return {
        "token": token,
        "user": user,
        "title": title,
        # The title already carries the score, so the body starts with the drivers.
        "message": f"{alert}\n{body}" if alert else body,
        # Red days and big drops ping normally; other days arrive quietly.
        "priority": 0 if alert else BAND_PRIORITY.get(day.get("recovery_band"), -1),
    }


def send_card(
    day: Mapping[str, Any],
    image: Path,
    token: str,
    user: str,
    session: HttpSession | None = None,
    sleep: Callable[[float], None] = time.sleep,
    alert: str | None = None,
) -> dict[str, Any]:
    """POST the message with the card attached. Raises PushoverError on failure.

    A connection that never opened and Pushover's 429/503 answers are retried (3
    tries in all, a few seconds apart); anything that may have been delivered fails
    at once instead, so the card is never sent twice. Every failure is a
    PushoverError, so the caller has one thing to catch.
    """
    if not token or not user:
        raise PushoverError("missing Pushover token or user key")
    image = Path(image)
    try:
        size = image.stat().st_size
    except OSError as exc:
        raise PushoverError(f"can't read the card image {image}: {exc.strerror}") from None
    if size > MAX_ATTACHMENT_BYTES:
        raise PushoverError(f"card image is over Pushover's 5 MB limit: {image}")
    if session is None:
        import requests

        session = requests.Session()

    payload = build_payload(day, token, user, alert)
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with image.open("rb") as fh:
                response = session.post(
                    API_URL,
                    data=payload,
                    files={"attachment": (image.name, fh, "image/png")},
                    timeout=30,
                )
        except OSError as exc:  # requests' connection/timeout errors are OSErrors
            if not _never_sent(exc):
                raise PushoverError(f"Pushover didn't answer ({type(exc).__name__}); the card "
                                    "may have arrived, so it wasn't sent again") from None
            if attempt == ATTEMPTS:
                raise PushoverError(f"couldn't reach Pushover: {type(exc).__name__}") from None
            sleep(2 ** attempt)
            continue
        if response.status_code in RETRY_STATUS and attempt < ATTEMPTS:
            sleep(2 ** attempt)
            continue
        try:
            body = response.json() if response.content else {}
        except ValueError:
            body = {}
        if response.status_code != 200 or body.get("status") != 1:
            # Pushover lists problems in `errors`; it never echoes the token back.
            reason = body.get("errors") or response.status_code
            raise PushoverError(f"Pushover rejected the message: {reason}")
        return body
    raise PushoverError("Pushover kept failing")  # pragma: no cover
