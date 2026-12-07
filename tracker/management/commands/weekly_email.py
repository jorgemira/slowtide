"""Sends last week's recap, at most once per user and week."""

import io
import smtplib
from datetime import date, timedelta

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.template.loader import render_to_string
from django.utils import timezone

from tracker.models import Advice, Preference, WeeklyEmail
from tracker.services import rawdata, report


class Command(BaseCommand):
    help = "Email last week's recap to everyone who asked for it."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Print the text instead of sending.")
        parser.add_argument("--week", type=date.fromisoformat, help="Monday of the week to report on.")

    def handle(self, *args, **options):
        today = timezone.localdate()
        monday = options["week"] or today - timedelta(today.weekday() + 7)
        if monday.weekday():
            raise CommandError("--week must be a Monday")
        failed = 0
        if options["dry_run"] and isinstance(out := getattr(self.stdout, "_out", None), io.TextIOWrapper):
            # The Pi's service shell may use a Latin-1 locale; the recap has quotes and arrows it can't print.
            out.reconfigure(encoding="utf-8")
        for pref in Preference.objects.filter(weekly_email=True).select_related("owner"):
            user = pref.owner
            if not user.is_active or not pref.email_address:
                continue
            week = report.build(user, monday)
            if week.away or week.empty:
                self.stdout.write(f"user {user.pk}: skipped, {'away' if week.away else 'nothing logged'}")
                continue
            context = {"r": week, "link": settings.PUBLIC_URL, "raw": rawdata.week(user, monday)}
            text = render_to_string("tracker/email/weekly.txt", context).strip() + "\n"
            if options["dry_run"]:
                self.stdout.write(text)
                continue
            # The claim is rolled back if sending fails, so a retry can still deliver it.
            try:
                with transaction.atomic():
                    _, fresh = WeeklyEmail.objects.get_or_create(owner=user, week=monday)
                    if not fresh:
                        self.stdout.write(f"user {user.pk}: already sent")
                        continue
                    message = EmailMultiAlternatives(
                        f"{week.headline} · {monday:%-d %b} to {week.end:%-d %b}", text, to=[pref.email_address]
                    )
                    message.attach_alternative(render_to_string("tracker/email/weekly.html", context), "text/html")
                    for item in week.suggestions:
                        Advice.objects.update_or_create(owner=user, key=item.key, week=monday, defaults={"sent": True})
                    message.send()
                self.stdout.write(f"user {user.pk}: sent")
            except (OSError, smtplib.SMTPException) as exc:
                failed += 1
                self.stderr.write(f"user {user.pk}: {type(exc).__name__}")
        if failed:
            raise CommandError(f"{failed} emails could not be sent")
