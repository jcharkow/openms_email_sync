"""Read form submissions from the Tally API and pull out the fields we need."""

import logging
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote, urlencode

from openms_email_sync import http

log = logging.getLogger(__name__)

API = "https://api.tally.so"
PAGE_SIZE = 100  # API max is 500; 100 keeps memory per page tiny
TRUTHY_STRINGS = {"true", "yes", "checked", "on", "1"}


class TallyError(Exception):
    pass


@dataclass(frozen=True)
class Submission:
    id: str
    submitted_at: datetime
    email: str
    name: str
    opted_in: bool


def parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def format_ts(value: datetime) -> str:
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def iter_pages(api_key, form_id, since: datetime, *, req=http.request):
    """Yield raw response pages of completed submissions on/after ``since``."""
    headers = {"Authorization": f"Bearer {api_key}"}
    page = 1
    while True:
        query = urlencode(
            {"page": page, "limit": PAGE_SIZE, "filter": "completed", "startDate": format_ts(since)}
        )
        status, data = req("GET", f"{API}/forms/{quote(form_id)}/submissions?{query}", headers=headers)
        if status != 200 or not isinstance(data, dict):
            raise TallyError(f"Tally API returned HTTP {status} for page {page}")
        yield data
        if not data.get("hasMore"):
            return
        page += 1


def _norm(text) -> str:
    return " ".join(str(text).split()).casefold()


class FieldMap:
    """Locates the email, name and opt-in questions in a page's ``questions``."""

    def __init__(self, questions, *, optin_label, name_label, email_label):
        self.optin = []  # list of (question_id, matched_on_title)
        self.email_ids = []
        self.name_ids = []
        optin, name, email = _norm(optin_label), _norm(name_label), _norm(email_label)
        for q in questions or []:
            if q.get("isDeleted"):
                continue
            qid, title = q.get("id"), _norm(q.get("title", ""))
            field_titles = {_norm(f.get("title", "")) for f in q.get("fields") or []}
            if title == optin or optin in field_titles:
                self.optin.append((qid, title == optin))
            if q.get("type") == "INPUT_EMAIL" or title == email:
                self.email_ids.append(qid)
            if title == name:
                self.name_ids.append(qid)
        self._optin_label = optin

    def check(self):
        missing = [
            what
            for what, ids in (("opt-in", self.optin), ("email", self.email_ids), ("name", self.name_ids))
            if not ids
        ]
        if missing:
            raise TallyError(
                f"could not find the {', '.join(missing)} question(s) on the form; "
                "run `python -m openms_email_sync inspect` and check the TALLY_*_FIELD settings"
            )

    def is_opted_in(self, answers: dict) -> bool:
        return any(
            _truthy(answers.get(qid), self._optin_label, on_title) for qid, on_title in self.optin
        )

    def first_text(self, answers: dict, ids) -> str:
        for qid in ids:
            value = answers.get(qid)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""


def _truthy(answer, label: str, matched_on_title: bool) -> bool:
    """Is a checkbox answer "checked"?

    Tally's answer shape varies by block type: a bool for a lone checkbox, a
    list of selected option texts for a checkbox group, sometimes a string.
    """
    if answer is None:
        return False
    if isinstance(answer, bool):
        return answer
    if isinstance(answer, str):
        value = _norm(answer)
        return value == label or (matched_on_title and value in TRUTHY_STRINGS)
    if isinstance(answer, list):
        return any(_truthy(item, label, matched_on_title) for item in answer)
    return False


def answers_of(submission) -> dict:
    return {r.get("questionId"): r.get("answer") for r in submission.get("responses") or []}


def extract(submission, fields: FieldMap) -> Submission:
    answers = answers_of(submission)
    return Submission(
        id=str(submission["id"]),
        submitted_at=parse_ts(submission["submittedAt"]),
        email=fields.first_text(answers, fields.email_ids),
        name=fields.first_text(answers, fields.name_ids),
        opted_in=fields.is_opted_in(answers),
    )
