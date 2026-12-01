"""Consistent nightly snapshot of the live database, verified before older ones are pruned."""

import gzip
import shutil
import sqlite3
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone


class Command(BaseCommand):
    help = "Back up the database (safe while the app is running)."

    def add_arguments(self, parser):
        parser.add_argument("--to", type=Path, default=settings.DATA_DIR / "backups")
        parser.add_argument("--keep", type=int, default=30)

    def handle(self, *args, **options):
        folder: Path = options["to"]
        folder.mkdir(parents=True, exist_ok=True, mode=0o750)
        final = folder / f"slowtide-{timezone.localtime():%Y%m%d-%H%M%S}.sqlite3.gz"
        plain, partial = final.with_suffix(".tmp"), final.with_suffix(".part")
        try:
            source = sqlite3.connect(settings.DATABASES["default"]["NAME"])
            target = sqlite3.connect(plain)
            with target:
                source.backup(target)
            ok = target.execute("PRAGMA integrity_check").fetchone()[0]
            users = target.execute("SELECT count(*) FROM accounts_user").fetchone()[0]
            source.close()
            target.close()
            if ok != "ok":
                raise CommandError(f"Backup failed its integrity check: {ok}")
            with plain.open("rb") as src, gzip.open(partial, "wb") as dst:
                shutil.copyfileobj(src, dst)
            partial.chmod(0o640)
            partial.rename(final)
        finally:
            plain.unlink(missing_ok=True)
            partial.unlink(missing_ok=True)
        for old in sorted(folder.glob("slowtide-*.sqlite3.gz"))[: -max(1, options["keep"])]:
            old.unlink()
        self.stdout.write(f"{final} ({users} users)")
