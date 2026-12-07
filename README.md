# openms_email_sync

A small job that runs on a schedule on the OpenMS server. Each run it:

1. Fetches new submissions to the OpenMS Tally form ([tally.so/r/pbV6Qq](https://tally.so/r/pbV6Qq)) received since the last successful run.
2. Keeps only the submissions where the newsletter sign-up option is checked.
3. Adds or updates those people as contacts on an **EmailOctopus** list through the EmailOctopus API.
4. Saves a checkpoint so the next run only handles newer submissions.

> **Status:** the code is written and the tests pass with mocked APIs. It hasn't run against the real Tally and EmailOctopus APIs yet. Follow the first-time setup below, starting with `inspect` and a dry run.

## Architecture

```
cron (host) ──► docker compose run --rm openms_email_sync
                   │
                   ├─ GET Tally API: form submissions newer than the checkpoint
                   ├─ filter: NewsletterSignUp checkbox == checked
                   ├─ upsert each one into the EmailOctopus list (by email)
                   └─ write the new checkpoint to the mounted volume
```

- **Runtime:** a one-shot Docker container. It starts, does one sync, and exits. It is not a long-running service.
- **Footprint:** the server is small (2 CPU, 4 GB RAM), so the job is built to be light:
  - Python standard library only, with no third-party packages, on a `python:3.12-alpine` image of about 75 MB.
  - `docker-compose.yml` limits the container to 128 MB of memory, half a CPU and 32 processes. Its filesystem is read-only apart from `/data`, and it runs as a non-root user with no extra privileges.
  - It holds one page of submissions (100) at a time and runs for a few seconds a day.
- **Scheduling:** the host's crontab calls `docker compose run` **once a day**. The container has no cron daemon inside it.
- **State:** a small JSON file (`state/last_run.json`) on a mounted volume. It stores the newest `submittedAt` processed and the submission IDs at that exact time.
- **Source:** the Tally REST API (`https://api.tally.so`), authenticated with an API key from the Tally workspace settings. This needs a Tally account with API access.
- **Destination:** the EmailOctopus API (`https://api.emailoctopus.com`). It authenticates with an API key and upserts contacts into one list with status `SUBSCRIBED`, so no double opt-in email is sent. The job uses API v2:
  - `GET /lists/{id}/contacts/{md5(email)}` to check whether the person has unsubscribed.
  - `PUT /lists/{id}/contacts` to create or update the contact.

## What gets synced

Only three fields go to EmailOctopus: **email, first name and last name**. Affiliation, role, interests and platforms stay in Tally.

The form has a single "Name" field, so the job works out the first and last name:

| Input | FirstName | LastName |
|---|---|---|
| `Jane` | Jane | *(empty)* |
| `Jane Doe` | Jane | Doe |
| `Jane Mary Doe` | Jane | Mary Doe |
| `Maria de la Cruz` | Maria | de la Cruz |
| `Doe, Jane` | Jane | Doe |
| `Jane Doe, PhD` | Jane | Doe |
| `Dr. Jane Doe` / `Prof Jane Doe` | Jane | Doe |
| `  jane   doe ` | jane | doe |

The rules are:
- Trim spaces and collapse repeated whitespace.
- Drop a trailing ", PhD", ", MD" or ", Jr" style suffix.
- If a comma remains, treat the name as "Last, First".
- Drop a leading academic title (Dr, Prof, Mr, Ms, Mrs, with or without a dot).
- The first remaining word becomes the first name and everything after it becomes the last name.
- Keep the capitalisation exactly as the person typed it.
- An empty name gives an email-only contact.
- Empty values are never sent, so an existing name in EmailOctopus is never blanked.

## Form fields (from the public form)

| Field | Required | Notes |
|---|---|---|
| Name | yes | |
| Email | yes | Key used to deduplicate people |
| Affiliation | yes | |
| Role | no | Single choice |
| Areas of interest | no | Multiple choice: DIA/OpenSWATH, Top Down/FLASH, GSoC, QuantMS, Metabolomics, pyOpenMS, Immunopeptidomics/MHCquant, Other |
| Platforms | no | Multiple choice: Windows, Docker, Mac, Nextflow, Linux, Conda, Other |
| "Sign me up for OpenMS newsletter" | no | A single-option checkbox, question title `NewsletterSignUp`, ID `YZ8v4z`. This is the opt-in that decides whether a person is synced. It only appears once an email has been typed. |
| (reach-out checkbox) | no | Question title `ReachOut`, ID `dYr19D`. Not used by this job |

## Configuration

Settings are passed as environment variables through `.env`. Copy `.env.example` to `.env` to start. Never commit `.env`.

| Variable | Purpose |
|---|---|
| `TALLY_API_KEY` | Tally API token |
| `TALLY_FORM_ID` | `pbV6Qq` |
| `TALLY_NEWSLETTER_FIELD` | The opt-in checkbox, given as its question title (case and spacing ignored) or its question ID. Default: `NewsletterSignUp`. For a single-option checkbox, any selection counts as opted in |
| `TALLY_NAME_FIELD` / `TALLY_EMAIL_FIELD` | Question titles. Defaults: `Name` / `Email`. Any `INPUT_EMAIL` question also counts as the email field |
| `START_DATE` | `2026-12-04`. The first run (with no checkpoint yet) ignores submissions before this date |
| `STATE_PATH` | Defaults to `/data/last_run.json` |
| `DRY_RUN` | `true` logs what the job would do without pushing anything |
| `HEALTHCHECK_URL` | Your healthchecks.io ping URL, e.g. `https://hc-ping.com/<uuid>`. If it isn't set, the job doesn't ping |
| `EMAILOCTOPUS_API_KEY` | EmailOctopus API key |
| `EMAILOCTOPUS_LIST_ID` | Target list ID (Lists → your list → Settings) |
| `LOG_LEVEL` | Default `INFO` |

Only `TALLY_API_KEY` is needed for `inspect` and dry runs. A real sync also needs both EmailOctopus settings.

## Server layout (recommended)

Use `/opt/openms_email_sync/`. `/opt` is the usual place for self-contained add-on software that isn't installed through the package manager.

```
/opt/openms_email_sync/
├── (repo checkout: Dockerfile, docker-compose.yml, src/ ...)
├── .env            # secrets, chmod 600, not in git
├── state/          # last_run.json (mounted into the container at /data)
└── logs/openms_email_sync.log  # cron output, kept small by logrotate (weekly, 4 kept)
```

`docker-compose.yml` sets the memory and CPU limits, the env file and the state volume. That keeps the crontab line short.

## healthchecks.io setup

1. Create a free account at healthchecks.io and add a check named e.g. `openms_email_sync`.
2. Schedule: choose **Cron**, enter `0 6 * * *`, set the server's timezone, and set the grace period to **1 hour**.
3. Under Integrations, add the email addresses that should receive alerts.
4. Copy the ping URL into `.env` as `HEALTHCHECK_URL`.

## First-time setup on the server

```bash
sudo mkdir -p /opt/openms_email_sync && sudo chown "$USER" /opt/openms_email_sync
git clone git@github.com:jcharkow/openms_email_sync.git /opt/openms_email_sync   # or copy the files
cd /opt/openms_email_sync

cp .env.example .env && chmod 600 .env && nano .env   # fill in keys
mkdir -p state logs
sudo chown 10001:10001 state      # the container runs as uid 10001 and must write here

docker compose build

# 1. Check that the job finds the opt-in, email and name questions (prints no personal data):
docker compose run --rm openms_email_sync inspect

# 2. Dry run: fetches and filters, logs what it would do, writes nothing:
docker compose run --rm -e DRY_RUN=true openms_email_sync

# 3. Real first run (backfills from START_DATE):
docker compose run --rm openms_email_sync

# 4. Schedule it, and set up log rotation:
crontab -e      # paste the line from deploy/crontab
sudo cp deploy/logrotate.conf /etc/logrotate.d/openms_email_sync
```

The user that owns the crontab needs permission to run Docker, either by being in the `docker` group or by running the cron job as root.

**Check `inspect` before the first real run.**
- It should print `matched: opt-in=[('YZ8v4z', 'single')]`.
- It then lists the raw opt-in answers it saw, such as `{"['Sign Me Up for the OpenMS Newsletter']": 2, "'<absent>'": 3}`, and how many people opted in.
- For one line per submission, run a dry run with `-e LOG_LEVEL=DEBUG`. Each line shows the raw checkbox and dropdown answers; typed text appears only as `<str>`.
- To check against older submissions, run it with an earlier start date: `-e START_DATE=2025-01-01`.

**Tally's question titles matter.** The checkbox labels on this form aren't returned by the API, so the questions were given titles in Tally (`NewsletterSignUp`, `ReachOut`). If someone renames the opt-in question, the run fails loudly. To avoid depending on the title, set `TALLY_NEWSLETTER_FIELD=YZ8v4z`.

## Updating

```bash
cd /opt/openms_email_sync && git pull && docker compose build
```

## Behaviour guarantees

- **No duplicates:**
  - The checkpoint is written only after the whole run succeeds, and the write is atomic (temp file, then rename).
  - Each contact is upserted by email, so running again after a failure is safe.
  - A network or API failure (after retries) aborts the run without moving the checkpoint, so the next run retries those submissions.
- **Rejected contacts:**
  - If EmailOctopus refuses one contact (HTTP 400, 409 or 422, e.g. an invalid address), the job skips it and carries on, and the checkpoint still moves forward.
  - The run exits with code 2 and sends a fail ping listing the submission IDs, so someone can check those submissions in Tally.
- **First run:** with no checkpoint yet, the job processes opted-in submissions dated on or after `START_DATE` (2026-12-04).
- **Unsubscribed contacts:** if someone has already unsubscribed in EmailOctopus, the job skips them and never resubscribes them.
- **Checkpoint folder:** before contacting any API, a real run checks that it can write to `state/`. If it can't, the run fails straight away with a hint to fix the folder permissions.
- **Form changes:** if the opt-in, email or name question can't be found on the form, the run fails loudly. It doesn't silently sync nobody.
- **Retries:** HTTP 429 and 5xx responses and network errors are retried 3 times with backoff, respecting `Retry-After`.
- **Monitoring:** the job reports each run to [healthchecks.io](https://healthchecks.io):
  - It pings `/start` when it begins, the plain URL on success with a one-line summary, and `/fail` on failure.
  - The fail ping carries a short error message, at most 10 KB, with no personal data.
  - healthchecks.io emails the team when it receives a fail ping, or when no ping arrives within the grace period. That second case covers cron, Docker or the server being down.
  - A ping that fails never makes the sync itself fail.
- **Privacy:**
  - Names and emails are never logged. Logs show counts and submission IDs only.
  - Errors include only the API's own messages, never the values that were sent.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Success, including "nothing new" |
| 1 | Sync failed (API, network or form-structure error). Checkpoint not moved |
| 2 | Sync done, but some contacts were rejected by EmailOctopus |
| 3 | Configuration error (missing or invalid setting) |

## Development

The code is standard-library Python 3.12, and the tests use `unittest` with every HTTP call mocked:

```bash
PYTHONPATH=src:tests python3 -m unittest discover -s tests
```

```
src/openms_email_sync/
  main.py          entry point, config, the sync loop, `inspect`
  tally.py         Tally API paging, finding the questions, opt-in detection
  emailoctopus.py  contact lookup and upsert
  names.py         split_name()
  state.py         checkpoint load/save (atomic)
  healthcheck.py   healthchecks.io pings
  http.py          urllib JSON client with retry/backoff
tests/             unit tests + fake Tally/EmailOctopus APIs
deploy/            crontab line, logrotate config
```

## Decided

- **Opt-in field:** the checkbox "Sign me up for OpenMS newsletter", which has the Tally question title `NewsletterSignUp` and ID `YZ8v4z`.
- **Destination:** EmailOctopus, via its API. New contacts are `SUBSCRIBED` right away, with no double opt-in.
- **Fields synced:** email, first name and last name. The first and last name are inferred from the single "Name" field.
- **Schedule:** daily at 06:00.
- **Start date:** 2026-12-04.
- **Monitoring:** healthchecks.io. Alerts are emailed from their side, so the server doesn't need to send mail.
- **Server:** Docker and Compose are installed, on a small machine (2 CPU, 4 GB RAM). Install in `/opt/openms_email_sync/`.
- **Language:** Python, standard library only.
