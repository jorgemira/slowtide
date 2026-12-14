"""A week's logs as plain text, written to be pasted into a chat with an AI.

Entries marked private are never included: that flag promises they are not sent to AI.
"""

from collections.abc import Iterable
from datetime import date, timedelta

from accounts.models import User
from tracker.models import Activity, DayLog, Marker, Meal, Profile
from tracker.services import overview
from tracker.services.plan import Plan

MARKERS_DAYS = 90
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def week(owner: User, monday: date) -> str:
    sunday = monday + timedelta(6)
    o = overview.build(owner, sunday)
    trend = dict(o.trend)
    plan = Plan(owner)
    days = overview.days(owner, monday, sunday, sunday)
    lines = [
        f"Slowtide raw data: {monday:%a %-d %b %Y} to {sunday:%a %-d %b %Y}",
        "",
        "How to read it",
        "- Units: kg, cm, litres, hours, minutes, kcal, grams of protein.",
        "- Hunger, mood and energy are 1 (low) to 5 (high). Exercise effort is how hard it felt, 1 to 10.",
        "- Rowing sessions follow PyRow workouts (beginner, intermediate, advanced). Their difficulty, 1 to 10, is",
        "  the workout's own intensity from its stroke rates and tensions, ranked across all 116 workouts. It is not",
        "  how the row felt. Fewer minutes than the workout's length means it was cut short.",
        "- A fast means dinner was skipped that evening, so it shows on the next morning's weight.",
        "- The trend is a smoothed line through the weigh-ins; day-to-day scale changes are mostly water.",
        "- Anything not listed was not logged. That means unknown, not missed or zero.",
        "",
        "Context",
    ]
    lines += _context(owner, o, plan, monday, sunday)
    lines += ["", "Days"]
    for d in days:
        lines.append("")
        lines += _day(d, trend.get(d.date))
    return "\n".join(lines) + "\n"


def _context(owner: User, o: overview.Overview, plan: Plan, monday: date, sunday: date) -> list[str]:
    out = []
    if profile := Profile.objects.filter(owner=owner).first():
        born = profile.birth_date
        age = sunday.year - born.year - ((sunday.month, sunday.day) < (born.month, born.day))
        out.append(
            f"- Person: {profile.get_sex_display().lower()}, {age} years, {profile.height_cm} cm, "
            f"daily activity factor {profile.activity_factor:g} outside logged exercise"
        )
    if o.goal:
        out.append(
            f"- Goal: from {o.goal.start_kg:g} kg on {o.goal.start_date:%-d %b %Y} "
            f"to {o.goal.target_kg:g} kg by {o.goal.target_date:%-d %b %Y}"
        )
    before = [kg for d, kg in o.trend if d < monday]
    if before:
        out.append(f"- Trend before the week: {before[-1]:.1f} kg")
    if o.current is not None:
        out.append(f"- Trend at the end of the week: {o.current:.1f} kg")
    if o.burn:
        out.append(f"- Estimated daily burn: about {o.burn} kcal")
    for phase in _distinct(plan.phase(monday + timedelta(n)) for n in range(7)):
        if phase.maintenance:
            routine = "maintenance, nothing planned"
        else:
            fasts = ", ".join(WEEKDAYS[n - 1] for n in sorted(phase.fast_days)) or "none"
            gym = ", ".join(WEEKDAYS[n - 1] for n in sorted(phase.gym_days)) or "none"
            routine = f"fast on {fasts}; gym on {gym}"
        out.append(f'- Plan phase "{phase.name}" from {phase.start_date:%-d %b %Y}: {routine}')
    for trip in _distinct(plan.trip(monday + timedelta(n)) for n in range(7)):
        out.append(f'- Away: "{trip.name}", {trip.start:%-d %b} to {trip.end:%-d %b}')
    markers = Marker.objects.filter(owner=owner, date__gt=sunday - timedelta(MARKERS_DAYS), date__lte=sunday)
    out += [f"- Marker {m.date:%-d %b %Y}: {m.label}" for m in markers]
    return out


def _distinct[T](items: Iterable[T | None]) -> list[T]:
    """Each one once, in the order first seen."""
    return list(dict.fromkeys(x for x in items if x is not None))


def _day(d: overview.DayState, trend: float | None) -> list[str]:
    planned = [x for x, on in (("fast", d.planned_fast), ("gym", d.planned_gym)) if on]
    head = f"## {d.date:%a %-d %b}"
    if d.trip:
        head += " (away)"
    head += f", planned: {', '.join(planned) or 'nothing'}"
    out = [head]
    if d.weight:
        out.append(f"weight: {d.weight.kg:.1f} kg" + (f" (trend {trend:.1f})" if trend is not None else ""))
    if d.log and d.log.private:
        out.append("day log: marked private, left out")
    elif d.log:
        out += _log(d.log)
    shared = [m for m in d.meals if not m.private]
    out += [_meal(m) for m in shared]
    if hidden := len(d.meals) - len(shared):
        out.append(f"{hidden} private meal{'s' if hidden > 1 else ''} left out")
    out += [_activity(a) for a in d.activities]
    if len(out) == 1:
        out.append("nothing logged")
    return out


def _log(log: DayLog) -> list[str]:
    parts = []
    if log.fast:
        parts.append(f"fast: {log.get_fast_display().lower()}")
    if log.last_meal:
        parts.append(f"last meal {log.last_meal:%H:%M}")
    if log.first_meal_next_day:
        parts.append(f"first meal next day {log.first_meal_next_day:%H:%M}")
    if log.ate:
        parts.append(f"ate: {log.ate}")
    for name, value, unit in (
        ("sleep", log.sleep_h, " h"),
        ("water", log.water_l, " l"),
        ("alcohol", log.alcohol_units, " units"),
        ("waist", log.waist_cm, " cm"),
        ("hunger", log.hunger, "/5"),
        ("mood", log.mood, "/5"),
        ("energy", log.energy, "/5"),
    ):
        if value is not None:
            parts.append(f"{name} {value:g}{unit}")
    out = ["; ".join(parts)] if parts else []
    if note := " ".join(log.note.split()):
        out.append(f"note: {note}")
    return out


def _meal(m: Meal) -> str:
    bits = [m.slot]
    if m.text:
        bits.append(f'"{m.text}"')
    if m.quality:
        bits.append(m.get_quality_display().lower())
    if m.size:
        bits.append(m.size)
    if m.kcal is not None:
        bits.append(f"{m.kcal} kcal")
    if m.protein_g is not None:
        bits.append(f"{m.protein_g:g} g protein")
    return "meal: " + ", ".join(bits)


def _activity(a: Activity) -> str:
    bits = [a.get_kind_display().lower()]
    if a.title:
        bits.append(f'"{a.title}"')
    if a.minutes is not None:
        bits.append(f"{a.minutes:g} min")
    if a.distance_km is not None:
        bits.append(f"{a.distance_km:g} km")
    if a.level:
        bits.append(f"level {a.level}")
    if a.effort is not None and a.kind == "row":
        bits.append(f"workout difficulty {a.effort}/10")
    elif a.effort is not None:
        bits.append(f"effort {a.effort}/10")
    return "exercise: " + ", ".join(bits)
