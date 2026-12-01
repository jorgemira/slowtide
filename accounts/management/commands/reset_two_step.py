"""For a lost phone and lost recovery codes. Needs access to the server itself."""

from django.core.management.base import BaseCommand, CommandError

from accounts.models import Attempt, Device, RecoveryCode, Totp, User


class Command(BaseCommand):
    help = "Remove a user's authenticator, recovery codes, devices and attempt limits."

    def add_arguments(self, parser):
        parser.add_argument("username")

    def handle(self, *args, **options):
        user = User.objects.filter(username=options["username"]).first()
        if user is None:
            raise CommandError("No such user")
        for model in (Totp, RecoveryCode, Device):
            model._default_manager.filter(owner=user).delete()
        Attempt.objects.all().delete()
        self.stdout.write("Done. Set up two-step sign-in again before making the server public.")
