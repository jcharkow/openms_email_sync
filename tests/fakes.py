"""Fake HTTP layer for tests. All data is invented."""

import re
from urllib.parse import parse_qs, urlparse

OPTIN = "Sign me up for OpenMS newsletter"

QUESTIONS = [
    {"id": "qName", "type": "INPUT_TEXT", "title": "Name", "fields": [{"title": "Name"}]},
    {"id": "qMail", "type": "INPUT_EMAIL", "title": "Email", "fields": [{"title": "Email"}]},
    {"id": "qAff", "type": "INPUT_TEXT", "title": "Affiliation", "fields": []},
    {
        "id": "qNews",
        "type": "CHECKBOXES",
        "title": "Newsletter",
        "fields": [{"title": OPTIN}],
    },
]


def submission(sid, ts, name="Jane Doe", email=None, optin=True, optin_answer=None):
    responses = [
        {"questionId": "qName", "answer": name},
        {"questionId": "qMail", "answer": email if email is not None else f"{sid.lower()}@example.org"},
    ]
    if optin_answer is not None:
        responses.append({"questionId": "qNews", "answer": optin_answer})
    elif optin:
        responses.append({"questionId": "qNews", "answer": [OPTIN]})
    return {"id": sid, "submittedAt": ts, "isCompleted": True, "responses": responses}


class FakeAPI:
    """Mimics Tally (newest first, page-based) and EmailOctopus v2."""

    def __init__(self, submissions, page_size=2, contacts=None, put_status=None, questions=QUESTIONS):
        self.submissions = sorted(submissions, key=lambda s: s["submittedAt"], reverse=True)
        self.page_size = page_size
        self.contacts = contacts or {}  # md5 -> status
        self.put_status = put_status or {}  # email -> status code
        self.questions = questions
        self.calls = []
        self.puts = []

    def __call__(self, method, url, headers=None, body=None, **_):
        self.calls.append((method, url))
        u = urlparse(url)
        if u.netloc == "api.tally.so":
            q = parse_qs(u.query)
            page, start = int(q["page"][0]), q["startDate"][0]
            items = [s for s in self.submissions if s["submittedAt"] >= start]
            lo = (page - 1) * self.page_size
            chunk = items[lo : lo + self.page_size]
            return 200, {
                "page": page,
                "hasMore": lo + self.page_size < len(items),
                "questions": self.questions,
                "submissions": chunk,
            }
        if u.netloc == "api.emailoctopus.com":
            m = re.fullmatch(r"/lists/[^/]+/contacts/([0-9a-f]{32})", u.path)
            if method == "GET" and m:
                status = self.contacts.get(m.group(1))
                return (200, {"status": status}) if status else (404, {"detail": "Not found."})
            if method == "PUT" and u.path.endswith("/contacts"):
                self.puts.append(body)
                code = self.put_status.get(body["email_address"], 200)
                if code != 200:
                    return code, {"detail": "Unprocessable content.", "errors": [
                        {"pointer": "/email_address", "detail": "This value is not a valid email address."}
                    ]}
                return 200, {"status": body["status"]}
        raise AssertionError(f"unexpected request {method} {url}")
