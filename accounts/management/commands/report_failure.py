"""Called by systemd when one of the app's jobs fails. At most one email per job and day."""

from datetime import timedelta

from django.core.management import call_command
from django.core.management.base import BaseCommand

from accounts import security
from accounts.models import User


class Command(BaseCommand):
    help = "Tell the owners that a job failed."

    def add_arguments(self, parser):
        parser.add_argument("unit")

    def handle(self, *args, **options):
        for user in User.objects.filter(is_active=True):
            text = f"A background job failed: {options['unit']}."
            security.alert(user, text, timedelta(days=1))
        call_command("send_alerts")
