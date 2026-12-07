"""Checkpoint file: which submissions have already been handled."""

import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone

from openms_email_sync.tally import format_ts, parse_ts


@dataclass
class Checkpoint:
    # Newest submittedAt processed, plus the IDs at exactly that instant
    # (Tally's startDate filter is inclusive, so those come back next run).
    last_submitted_at: datetime
    ids_at_last: set[str] = field(default_factory=set)

    def is_done(self, sub_id: str, submitted_at: datetime) -> bool:
        return submitted_at < self.last_submitted_at or (
            submitted_at == self.last_submitted_at and sub_id in self.ids_at_last
        )

    def advance(self, sub_id: str, submitted_at: datetime) -> None:
        if submitted_at > self.last_submitted_at:
            self.last_submitted_at = submitted_at
            self.ids_at_last = {sub_id}
        elif submitted_at == self.last_submitted_at:
            self.ids_at_last.add(sub_id)


def load(path: str) -> Checkpoint | None:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return None
    return Checkpoint(parse_ts(data["last_submitted_at"]), set(data.get("ids_at_last", [])))


def check_writable(path: str) -> None:
    """Fail fast, before any contact is pushed, if the checkpoint can't be saved."""
    directory = os.path.dirname(os.path.abspath(path))
    try:
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".write_test.")
        os.close(fd)
        os.unlink(tmp)
    except OSError as err:
        raise PermissionError(
            f"cannot write checkpoint directory {directory} ({err.strerror}); "
            f"on the host run: sudo chown 10001:10001 state"
        ) from None


def save(path: str, cp: Checkpoint) -> None:
    """Atomic write: temp file in the same directory, then rename."""
    data = {
        "last_submitted_at": format_ts(cp.last_submitted_at),
        "ids_at_last": sorted(cp.ids_at_last),
        "updated_at": format_ts(datetime.now(timezone.utc)),
    }
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".last_run.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
