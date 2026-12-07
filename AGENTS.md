# AGENTS.md

Guidance for coding agents working in this repo. Read `README.md` first for the purpose and architecture.

## What this project is

This is a one-shot, cron-triggered Docker job. It pulls new Tally form submissions (form `pbV6Qq`) since the last run, filters them to newsletter opt-ins, and upserts those people into an EmailOctopus list via the EmailOctopus API. It runs once a day. Keep it small: one script and a few modules. No web server, no database, no framework.

## Ground rules

- **Personal data:** submissions contain names, emails and affiliations.
  - Never log, print, commit or put PII in test fixtures. Fixtures use obviously fake data, e.g. `jane.doe@example.org`.
  - Logs may contain counts, submission IDs and timestamps only.
- **Secrets:** read them only from environment variables. Never commit `.env`. Keep `.env.example` up to date with placeholder values.
- **Idempotency is required:**
  - Advance the checkpoint (`last_run.json`) only after every push in the run has succeeded.
  - Push operations must be upserts keyed by email.
  - Write the checkpoint atomically: write a temp file, then rename it.
- **Respect consent:** never add someone whose opt-in is unchecked or missing. When in doubt, skip them and log the submission ID.
- **Support `DRY_RUN=true`:** fetch and filter as normal, log what would be pushed, write nothing, and leave the checkpoint unchanged.
- **Exit codes:** `0` on success, including "nothing new". Non-zero on any failure, so cron and monitoring can detect it.

## Tech defaults (until told otherwise)

- **Efficiency matters.** The host has 2 CPU and 4 GB RAM and runs other services.
  - Python 3.12 with the **standard library only**: `urllib.request`, `json`. No `requests`, no `pydantic`, no `requirements.txt` unless that becomes unavoidable.
  - Base the image on `python:3.12-alpine`, run as a non-root user, and add no build toolchain.
  - The Compose file limits the container to `mem_limit: 128m` and `cpus: 0.5`.
  - Stream pages of submissions one at a time. Never load everything into memory.
- Sync only email, FirstName and LastName to EmailOctopus, with status `SUBSCRIBED`.
- Name splitting lives in a pure function (`split_name`) and follows the rules table in the README. It needs thorough unit tests, including names with only a first name, empty names, "Last, First" and titles.
- Find the opt-in field by a configurable label or ID (`TALLY_NEWSLETTER_FIELD`, default `NewsletterSignUp`; a question ID like `YZ8v4z` also works). Do not hard-code it.
- Checkpoint rules:
  - With no checkpoint yet, start from `START_DATE`.
  - After that, take only submissions newer than the stored timestamp and ID.
- EmailOctopus rules:
  - Upsert by email.
  - Never resubscribe a contact whose status is unsubscribed.
  - Verify the endpoints against the current EmailOctopus API docs before implementing them.
- Monitoring uses healthchecks.io pings to `HEALTHCHECK_URL`:
  - Send `/start`, then success or `/fail`.
  - The fail body is a short error summary with no PII.
  - A failed ping must never fail or crash the sync.
  - Skip pings entirely when the variable isn't set.
- Handle Tally API pagination and rate limits, with retry and backoff on 429 and 5xx responses.

## Layout

```
src/openms_email_sync/  main.py (entrypoint), tally.py, emailoctopus.py, names.py, state.py, healthcheck.py, http.py
tests/             unittest + fakes.py (fake Tally/EmailOctopus APIs)
deploy/            crontab, logrotate.conf
Dockerfile, docker-compose.yml, .env.example
```

- Every function that makes network calls takes a `req=` parameter, the HTTP function. Tests pass `FakeAPI` here. Keep that pattern.
- Update the README whenever behaviour, settings or exit codes change.

## Testing

- Run `PYTHONPATH=src:tests python3 -m unittest discover -s tests`. It uses standard-library `unittest`, so no pytest is needed. The tests must pass with no network access, with every HTTP call mocked through `tests/fakes.py`.
- Cover these cases:
  - checkpoint filtering
  - `split_name` edge cases
  - opt-in true, false and missing
  - pagination
  - a failed push does not advance the checkpoint
  - dry run
  - healthcheck pings: start, success, fail, unset URL, and a network error that is swallowed

## Known unknowns

- Tally's docs don't specify the shape of a checkbox answer.
  - The opt-in is a single-option checkbox whose option text is empty, and the API doesn't return its label, so it is matched by question title or ID (`"single"` mode in `tally.FieldMap`).
  - In `"single"` mode any selection counts as checked. Unanswered questions are left out of `responses`.
  - Confirmed on the live form (2026-12-07): a ticked box gives `['Sign Me Up for the OpenMS Newsletter']`, and an unticked box is missing from `responses`. If this changes, fix `tally._truthy` and add a test.
- EmailOctopus doesn't document whether upserting with `status: subscribed` resubscribes an unsubscribed contact. The job therefore looks the contact up first and skips anyone unsubscribed. Don't remove that lookup.
