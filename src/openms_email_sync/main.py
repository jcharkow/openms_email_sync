"""Entry point: one sync run, then exit.

Usage:
  python -m openms_email_sync            # sync (honours DRY_RUN)
  python -m openms_email_sync inspect    # show the form's questions (no personal data)
"""

import logging
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timezone

from openms_email_sync import emailoctopus, healthcheck, http, state, tally
from openms_email_sync.names import split_name

log = logging.getLogger("openms_email_sync")

EXIT_OK, EXIT_FAILED, EXIT_REJECTED, EXIT_CONFIG = 0, 1, 2, 3


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    tally_api_key: str
    tally_form_id: str
    optin_field: str
    name_field: str
    email_field: str
    eo_api_key: str
    eo_list_id: str
    start_date: datetime
    state_path: str
    dry_run: bool
    healthcheck_url: str

    @classmethod
    def from_env(cls, env=os.environ) -> "Config":
        dry_run = env.get("DRY_RUN", "").strip().lower() in {"1", "true", "yes"}
        required = ["TALLY_API_KEY"] + ([] if dry_run else ["EMAILOCTOPUS_API_KEY", "EMAILOCTOPUS_LIST_ID"])
        missing = [k for k in required if not env.get(k, "").strip()]
        if missing:
            raise ConfigError(f"missing required setting(s): {', '.join(missing)}")
        raw_start = env.get("START_DATE", "2026-12-04").strip()
        try:
            start = datetime.fromisoformat(raw_start.replace("Z", "+00:00"))
        except ValueError:
            raise ConfigError(f"START_DATE is not an ISO date: {raw_start!r}") from None
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        return cls(
            tally_api_key=env["TALLY_API_KEY"].strip(),
            tally_form_id=env.get("TALLY_FORM_ID", "pbV6Qq").strip(),
            optin_field=env.get("TALLY_NEWSLETTER_FIELD", "NewsletterSignUp"),
            name_field=env.get("TALLY_NAME_FIELD", "Name"),
            email_field=env.get("TALLY_EMAIL_FIELD", "Email"),
            eo_api_key=env.get("EMAILOCTOPUS_API_KEY", "").strip(),
            eo_list_id=env.get("EMAILOCTOPUS_LIST_ID", "").strip(),
            start_date=start,
            state_path=env.get("STATE_PATH", "/data/last_run.json"),
            dry_run=dry_run,
            healthcheck_url=env.get("HEALTHCHECK_URL", "").strip(),
        )


@dataclass
class Result:
    seen: int = 0
    opted_in: int = 0
    created: int = 0
    updated: int = 0
    skipped_unsubscribed: int = 0
    skipped_no_email: int = 0
    rejected: list | None = None

    def summary(self) -> str:
        return (
            f"new={self.seen} opted_in={self.opted_in} created={self.created} "
            f"updated={self.updated} skipped_unsubscribed={self.skipped_unsubscribed} "
            f"skipped_no_email={self.skipped_no_email} rejected={len(self.rejected or [])}"
        )


def _field_map(cfg: Config, page) -> tally.FieldMap:
    return tally.FieldMap(
        page.get("questions"),
        optin_label=cfg.optin_field,
        name_label=cfg.name_field,
        email_label=cfg.email_field,
    )


def run(cfg: Config, *, req=http.request) -> Result:
    if not cfg.dry_run:
        state.check_writable(cfg.state_path)
    checkpoint = state.load(cfg.state_path)
    if checkpoint is None:
        log.info("no checkpoint yet: starting from START_DATE %s", tally.format_ts(cfg.start_date))
        checkpoint = state.Checkpoint(cfg.start_date)
    since = checkpoint.last_submitted_at
    new_checkpoint = state.Checkpoint(checkpoint.last_submitted_at, set(checkpoint.ids_at_last))

    result = Result(rejected=[])
    seen_ids = set()  # page-based paging can repeat an item if new ones arrive mid-run

    for page in tally.iter_pages(cfg.tally_api_key, cfg.tally_form_id, since, req=req):
        submissions = page.get("submissions") or []
        if not submissions:
            continue
        fields = _field_map(cfg, page)
        fields.check()
        log.debug("page %s: %d submissions, opt-in question(s) %s",
                  page.get("page"), len(submissions), fields.optin)
        for raw in submissions:
            sub = tally.extract(raw, fields)
            done = sub.id in seen_ids or checkpoint.is_done(sub.id, sub.submitted_at)
            log.debug(
                "submission %s submitted=%s completed=%s already_done=%s opted_in=%s "
                "has_email=%s answers=%s",
                sub.id, tally.format_ts(sub.submitted_at), raw.get("isCompleted"), done,
                sub.opted_in, "@" in sub.email, tally.debug_answers(raw, fields),
            )
            if done:
                continue
            seen_ids.add(sub.id)
            result.seen += 1
            new_checkpoint.advance(sub.id, sub.submitted_at)
            if not sub.opted_in:
                continue
            result.opted_in += 1
            if "@" not in sub.email:
                result.skipped_no_email += 1
                log.warning("submission %s opted in but has no usable email; skipped", sub.id)
                continue
            first, last = split_name(sub.name)
            if cfg.dry_run:
                log.info("DRY_RUN: would subscribe submission %s (first=%s last=%s)",
                         sub.id, bool(first), bool(last))
                continue
            try:
                outcome = emailoctopus.sync_contact(
                    cfg.eo_api_key, cfg.eo_list_id, sub.email, first, last, req=req
                )
            except emailoctopus.ContactRejected as err:
                result.rejected.append((sub.id, str(err)))
                log.warning("submission %s rejected by EmailOctopus: %s", sub.id, err)
                continue
            setattr(result, outcome, getattr(result, outcome) + 1)
            log.info("submission %s: %s", sub.id, outcome)

    if cfg.dry_run:
        log.info("DRY_RUN: checkpoint not written")
    elif result.seen:
        state.save(cfg.state_path, new_checkpoint)
        log.info("checkpoint advanced to %s", tally.format_ts(new_checkpoint.last_submitted_at))
    return result


def inspect(cfg: Config, *, req=http.request, out=sys.stdout) -> None:
    """Print question structure and answer *types* only (no personal data)."""
    page = next(tally.iter_pages(cfg.tally_api_key, cfg.tally_form_id, cfg.start_date, req=req))
    print(f"form {cfg.tally_form_id}: {len(page.get('questions') or [])} questions, "
          f"{len(page.get('submissions') or [])} submissions on first page since "
          f"{tally.format_ts(cfg.start_date)}", file=out)
    for q in page.get("questions") or []:
        opts = [f.get("title") for f in q.get("fields") or [] if f.get("title") != q.get("title")]
        extra = f"  options={opts}" if opts else ""
        print(f"  [{q.get('id')}] {q.get('type')}: {q.get('title')!r}{extra}", file=out)
    fields = _field_map(cfg, page)
    print(f"matched: opt-in={fields.optin} email={fields.email_ids} name={fields.name_ids}", file=out)
    # Show opt-in answer values, but only for choice questions: their values
    # are option texts, never free text typed by a person.
    types = {q.get("id"): q.get("type") for q in page.get("questions") or []}
    values = {}
    for raw in page.get("submissions") or []:
        answers = tally.answers_of(raw)
        for qid, _ in fields.optin:
            value = answers.get(qid, "<absent>")
            key = repr(value)[:60] if types.get(qid) in tally.CHOICE_TYPES else type(value).__name__
            values[key] = values.get(key, 0) + 1
    opted = sum(fields.is_opted_in(tally.answers_of(s)) for s in page.get("submissions") or [])
    print(f"opt-in answers: {values}  -> opted in: {opted}", file=out)


def main(argv=None) -> int:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )
    argv = argv or []
    try:
        cfg = Config.from_env()
    except ConfigError as err:
        log.error("%s", err)
        healthcheck.ping(os.environ.get("HEALTHCHECK_URL", "").strip(), "fail", f"config error: {err}")
        return EXIT_CONFIG

    if argv[:1] == ["inspect"]:
        inspect(cfg)
        return EXIT_OK

    healthcheck.ping(cfg.healthcheck_url, "start")
    try:
        result = run(cfg)
    except Exception as err:  # noqa: BLE001 - report every failure to monitoring
        message = f"sync failed: {type(err).__name__}: {err}"
        log.error("%s", message)
        healthcheck.ping(cfg.healthcheck_url, "fail", message)
        return EXIT_FAILED

    summary = ("DRY_RUN " if cfg.dry_run else "") + result.summary()
    log.info("done: %s", summary)
    if result.rejected:
        lines = [summary] + [f"submission {sid}: {why}" for sid, why in result.rejected]
        healthcheck.ping(cfg.healthcheck_url, "fail", "\n".join(lines))
        return EXIT_REJECTED
    healthcheck.ping(cfg.healthcheck_url, "success", summary)
    return EXIT_OK
