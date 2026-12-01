"""When to move up a PyRow level. A suggestion only, and silent unless the sessions support it."""

from dataclasses import dataclass, field
from datetime import date, timedelta
from statistics import median

from accounts.models import User
from tracker.models import Activity
from tracker.services import workouts
from tracker.services.plan import Plan

LEVELS = ["beginner", "intermediate", "advanced"]
WINDOW = timedelta(days=21)
NEEDED = 6
RATED = 3
COMPLETE = 0.9
UP, EASE, STAY, MORE = "up", "ease", "stay", "more"


@dataclass(frozen=True)
class Advice:
    kind: str
    level: str
    title: str
    why: str
    try_these: list[workouts.Workout] = field(default_factory=list)


def _share(activity: Activity) -> float | None:
    workout = workouts.library().get(activity.title)
    return activity.minutes / workout.minutes if workout and activity.minutes else None


def advise(owner: User, today: date) -> Advice | None:
    plan = Plan(owner)
    if plan.resting(today):
        return None
    rows = list(
        Activity.objects.filter(owner=owner, kind="row", date__gt=today - WINDOW, date__lte=today)
        .exclude(level="")
        .order_by("-date", "-pk")
    )
    if not rows:
        return None
    level = rows[0].level
    if plan.comeback(today):
        lower = LEVELS[max(0, LEVELS.index(level) - 1)]
        return Advice(EASE, level, "Row easy this week", "You are just back from a trip.", _like(rows, lower))

    recent = rows[:4]
    strained = [r for r in recent if (r.effort or 0) >= 9 or ((s := _share(r)) is not None and s < 0.6)]
    if len(recent) == 4 and len(strained) >= 2:
        lower = LEVELS[max(0, LEVELS.index(level) - 1)]
        why = f"{len(strained)} of your last 4 sessions were very hard or cut short."
        return Advice(EASE, level, "Take the next few rows easier", why, _like(rows, lower))

    at_level = [r for r in rows if r.level == level]
    if len(at_level) < NEEDED:
        return Advice(MORE, level, f"Keep going at {level}", f"{len(at_level)} of {NEEDED} sessions in three weeks.")
    complete = [r for r in at_level if (s := _share(r)) is not None and s >= COMPLETE]
    efforts = [r.effort for r in at_level if r.effort]
    if len(complete) < NEEDED - 1:
        return Advice(STAY, level, f"Stay at {level}", "Most sessions weren't complete PyRow workouts yet.")
    if len(efforts) < RATED:
        return Advice(MORE, level, "Rate a few rows", "Your effort says whether it is time to move up.")
    if median(efforts) > 6:
        return Advice(STAY, level, f"Stay at {level}", f"Typical effort is {median(efforts):g}/10. Wait until it is 6.")
    why = f"{len(complete)} complete sessions in three weeks at a typical effort of {median(efforts):g}/10."
    if level == LEVELS[-1]:
        return Advice(STAY, level, "Advanced feels comfortable", why + " Try longer workouts.", _longer(rows))
    higher = LEVELS[LEVELS.index(level) + 1]
    return Advice(UP, level, f"Try {higher}", why + " Mix one in and see how it feels.", _like(rows, higher))


def _typical(rows: list[Activity]) -> float:
    return median([r.minutes for r in rows if r.minutes] or [20])


def _like(rows: list[Activity], level: str) -> list[workouts.Workout]:
    """Workouts of another level that are about as long as the usual ones."""
    options = [w for w in workouts.library().values() if w.level == level]
    return sorted(options, key=lambda w: (abs(w.minutes - _typical(rows)), w.name))[:3]


def _longer(rows: list[Activity]) -> list[workouts.Workout]:
    options = [w for w in workouts.library().values() if w.level == LEVELS[-1] and w.minutes > _typical(rows)]
    return sorted(options, key=lambda w: (w.minutes, w.name))[:3]
