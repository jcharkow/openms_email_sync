"""Upsert contacts into an EmailOctopus list (API v2)."""

import hashlib
from urllib.parse import quote

from openms_email_sync import http

API = "https://api.emailoctopus.com"
PERMANENT_REJECTIONS = {400, 409, 422}


class EmailOctopusError(Exception):
    """Unexpected API failure: abort the run, do not advance the checkpoint."""


class ContactRejected(Exception):
    """EmailOctopus refused this one contact (e.g. invalid address). Skip it."""


def _detail(status, data) -> str:
    # Only the API's own messages: never echo request values back into logs.
    if not isinstance(data, dict):
        return f"HTTP {status}"
    parts = [str(data.get("detail") or data.get("title") or "")]
    for err in data.get("errors") or []:
        parts.append(f"{err.get('pointer', '')}: {err.get('detail', '')}")
    return f"HTTP {status} " + "; ".join(p for p in parts if p)


def contact_id(email: str) -> str:
    return hashlib.md5(email.strip().lower().encode()).hexdigest()


def sync_contact(api_key, list_id, email, first_name, last_name, *, req=http.request) -> str:
    """Create or update a subscribed contact.

    Returns "created", "updated" or "skipped_unsubscribed". Someone who
    unsubscribed in EmailOctopus is never resubscribed by this job.
    """
    headers = {"Authorization": f"Bearer {api_key}"}
    base = f"{API}/lists/{quote(list_id)}/contacts"

    status, data = req("GET", f"{base}/{contact_id(email)}", headers=headers)
    if status == 200:
        if isinstance(data, dict) and data.get("status") == "unsubscribed":
            return "skipped_unsubscribed"
        existed = True
    elif status == 404:
        existed = False
    else:
        raise EmailOctopusError(f"looking up contact failed: {_detail(status, data)}")

    body = {"email_address": email, "status": "subscribed"}
    fields = {k: v for k, v in (("FirstName", first_name), ("LastName", last_name)) if v}
    if fields:
        body["fields"] = fields  # never send empty values: don't wipe existing names

    status, data = req("PUT", base, headers=headers, body=body)
    if status in (200, 201):
        return "updated" if existed else "created"
    if status in PERMANENT_REJECTIONS:
        raise ContactRejected(_detail(status, data))
    raise EmailOctopusError(f"upserting contact failed: {_detail(status, data)}")
