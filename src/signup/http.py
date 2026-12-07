"""Tiny JSON-over-HTTPS client on the standard library, with retry/backoff.

Never logs URLs, headers or bodies: they can contain API keys or personal data.
"""

import json
import logging
import time
import urllib.error
import urllib.request

log = logging.getLogger(__name__)

USER_AGENT = "openms-email-signup/1.0"
RETRY_STATUSES = {429, 500, 502, 503, 504}

# Indirection so tests can skip real sleeping.
_sleep = time.sleep


class TransportError(Exception):
    """Network-level failure after all retries (DNS, timeout, refused...)."""


def _retry_after(headers) -> float | None:
    if headers is None:
        return None
    for name in ("Retry-After", "X-RateLimit-Retry-After", "X-RateLimiting-Retry-After"):
        value = headers.get(name)
        if value:
            try:
                return min(float(value), 60.0)
            except ValueError:
                return None
    return None


def request(method, url, *, headers=None, body=None, timeout=30, retries=3, backoff=2.0):
    """Send a request and return ``(status, parsed_json_or_None)``.

    Non-2xx responses are returned, not raised, so callers can branch on 404 etc.
    429/5xx and network errors are retried with exponential backoff.
    """
    data = json.dumps(body).encode() if body is not None else None
    hdrs = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    hdrs.update(headers or {})
    host = urllib.request.urlparse(url).netloc

    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, _parse(resp.read())
        except urllib.error.HTTPError as err:
            raw = err.read()
            if err.code in RETRY_STATUSES and attempt < retries:
                wait = _retry_after(err.headers) or backoff * 2**attempt
                log.warning("%s %s -> HTTP %s, retrying in %.0fs", method, host, err.code, wait)
                _sleep(wait)
                continue
            return err.code, _parse(raw)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as err:
            if attempt < retries:
                wait = backoff * 2**attempt
                log.warning("%s %s -> network error, retrying in %.0fs", method, host, wait)
                _sleep(wait)
                continue
            reason = getattr(err, "reason", err)
            raise TransportError(f"{method} {host} failed: {reason}") from None
    raise AssertionError("unreachable")


def _parse(raw: bytes):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None
