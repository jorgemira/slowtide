"""Invented data for screenshots and development."""

import random
from datetime import date, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from accounts.models import User
from tracker.models import Activity, DayLog, Goal, Meal, PlanPhase, Profile, WeightEntry


class Command(BaseCommand):
    help = "Create a 'demo' user with made-up data (development only)."

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("seed_demo only runs with SLOWTIDE_DEBUG=1")
        User.objects.filter(username="demo").delete()
        user = User.objects.create_user("demo", password="demo")  # noqa: S106
        today, rng = timezone.localdate(), random.Random(4)  # noqa: S311
        start = today - timedelta(70)
        Profile.objects.create(owner=user, height_cm=172, birth_date=date(1990, 5, 5), sex="f")
        Goal.objects.create(owner=user, start_date=start, start_kg=78, target_date=today + timedelta(80), target_kg=69)
        PlanPhase.objects.create(
            owner=user,
            name="Easing in",
            start_date=start,
            fast_days=[2, 4],
            gym_days=[3, 5],
            breakfasts={"2": "Porridge and berries"},
        )
        PlanPhase.objects.create(owner=user, name="Trip", start_date=today + timedelta(20), maintenance=True)
        PlanPhase.objects.create(
            owner=user, name="Second wind", start_date=today + timedelta(30), fast_days=[1, 3, 5], gym_days=[2, 4, 6]
        )
        for n in range(71):
            day = start + timedelta(n)
            if rng.random() < 0.75:
                kg = round(78 - n * 0.066 + rng.gauss(0, 0.45), 1)
                WeightEntry.objects.create(owner=user, date=day, kg=kg)
            if day == today or rng.random() < 0.12:
                continue
            weekday = day.isoweekday()
            fast = "" if weekday not in (2, 4) else ("yes" if rng.random() < 0.8 else "no")
            DayLog.objects.create(
                owner=user, date=day, fast=fast, ate=rng.choice(["light", "normal", "normal", "heavy"])
            )
            if weekday in (3, 5) and rng.random() < 0.85:
                Activity.objects.create(owner=user, date=day, kind="gym", minutes=60, effort=rng.randint(5, 8))
            if weekday < 6 and rng.random() < 0.55:
                Activity.objects.create(
                    owner=user,
                    date=day,
                    kind="row",
                    minutes=rng.choice([15, 20, 30, 40]),
                    level=rng.choice(["beginner", "intermediate"]),
                )
        Meal.objects.create(
            owner=user,
            date=today - timedelta(1),
            slot="lunch",
            text="Lentils and two eggs",
            quality="good",
            favourite=True,
        )
        Meal.objects.create(
            owner=user, date=today, slot="breakfast", text="Porridge and coffee", quality="good", favourite=True
        )
        self.stdout.write("Login: demo / demo")
