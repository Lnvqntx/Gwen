import json
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

from .base import BrainError

BACKOFF_SECONDS = (1, 2, 4)
MAX_RETRY_DELAY = 30


def retry_after_seconds(value: str) -> float:
    try:
        return max(0, int(value))
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=UTC)
            return max(0, (retry_at - datetime.now(UTC)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return 0


def sse_events(
    client: httpx.Client,
    url: str,
    *,
    headers: dict,
    payload: dict,
    provider: str,
    notice: Callable[[str], None],
    before_request: Callable[[], None] | None = None,
) -> Iterator[dict]:
    try:
        for attempt in range(len(BACKOFF_SECONDS) + 1):
            if before_request is not None:
                before_request()
            with client.stream("POST", url, headers=headers, json=payload) as response:
                if response.status_code != 429:
                    if not response.is_success:
                        raise BrainError(
                            f"{provider} returned HTTP {response.status_code}. "
                            "Check your API key, project access, and model."
                        )
                    yield from _read_sse(response)
                    return
                retry_after = retry_after_seconds(response.headers.get("Retry-After", ""))

            if attempt == len(BACKOFF_SECONDS) or retry_after > MAX_RETRY_DELAY:
                raise BrainError(f"{provider} rate limit reached. Wait for your quota to reset, then try again.")
            delay = max(BACKOFF_SECONDS[attempt], retry_after)
            notice(f"{provider} rate limit reached. Retrying in {delay:g}s…")
            time.sleep(delay)
    except httpx.RequestError:
        raise BrainError(f"Couldn't connect to {provider}. Check your connection and try again.") from None


def _read_sse(response: httpx.Response) -> Iterator[dict]:
    data = []
    for line in response.iter_lines():
        if line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif not line and data:
            yield _decode_event(data)
            data.clear()
    if data:
        yield _decode_event(data)


def _decode_event(data: list[str]) -> dict:
    try:
        event = json.loads("\n".join(data))
        if isinstance(event, dict):
            return event
    except ValueError:
        pass
    raise BrainError("The provider sent an invalid streaming response.")
