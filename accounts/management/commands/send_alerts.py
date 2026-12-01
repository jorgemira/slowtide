"""Emails security events that have not been sent yet. Run by a job that, unlike the web process, may send mail."""

import smtplib

from django.core.mail import EmailMessage
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from accounts.models import SecurityEvent
from tracker.models import Preference

PER_RUN = 20
FOOTER = """If a sign-in here was you, there is nothing to do.
If it wasn't, open Slowtide, More, Security: sign out the device and change your password."""


class Command(BaseCommand):
    help = "Email pending security events."

    def handle(self, *args, **options):
        pending = list(SecurityEvent.objects.filter(emailed_at__isnull=True).order_by("pk")[:PER_RUN])
        by_owner: dict[int, list[SecurityEvent]] = {}
        for event in pending:
            by_owner.setdefault(event.owner.pk, []).append(event)
        for owner, events in by_owner.items():
            pref = Preference.objects.filter(owner=owner).first()
            if pref and pref.email_address:
                lines = [f"- {timezone.localtime(e.at):%a %d %b %H:%M}  {e.text}" for e in events]
                body = "\n".join(lines) + "\n\n" + FOOTER
                try:
                    EmailMessage("Slowtide security notice", body, to=[pref.email_address]).send()
                except (OSError, smtplib.SMTPException) as exc:
                    raise CommandError(f"could not send: {type(exc).__name__}") from exc
            SecurityEvent.objects.filter(pk__in=[e.pk for e in events]).update(emailed_at=timezone.now())
        self.stdout.write(f"{len(pending)} events")
