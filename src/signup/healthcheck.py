"""healthchecks.io pings. A failed ping never fails the sync itself."""

import logging
import time
import urllib.request

log = logging.getLogger(__name__)

MAX_BODY = 10_000
_sleep = time.sleep


def ping(url: str | None, kind: str = "success", message: str = "", *, retries=3, timeout=10) -> None:
    """kind: "start", "success" or "fail". No-op when ``url`` is empty."""
    if not url:
        return
    target = url.rstrip("/") + {"start": "/start", "fail": "/fail"}.get(kind, "")
    data = message.encode("utf-8")[:MAX_BODY]
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                target, data=data, method="POST", headers={"User-Agent": "openms-email-signup/1.0"}
            )
            with urllib.request.urlopen(req, timeout=timeout):
                return
        except Exception as err:  # noqa: BLE001 - monitoring must never break the job
            if attempt + 1 < retries:
                _sleep(2**attempt)
            else:
                log.warning("healthcheck %s ping failed: %s", kind, type(err).__name__)
