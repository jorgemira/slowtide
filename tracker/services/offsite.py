"""Status written by deploy/offsite.sh after each verified off-site upload."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from django.conf import settings

STALE = timedelta(days=3)


@dataclass(frozen=True)
class Status:
    at: datetime | None
    stale: bool


def status() -> Status:
    path = settings.DATA_DIR / "offsite-last-ok"
    try:
        at = datetime.fromtimestamp(int(path.read_text().strip()), UTC)
    except (OSError, ValueError, OverflowError):
        return Status(None, True)
    return Status(at, datetime.now(UTC) - at > STALE)
