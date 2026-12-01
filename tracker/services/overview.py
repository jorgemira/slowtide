"""Assembles what the screens show."""

from dataclasses import dataclass, field
from datetime import date, timedelta

from accounts.models import User
from tracker.models import Activity, DayLog, Goal, Meal, Profile, Trip, WeightEntry
from tracker.services import stats
from tracker.services.plan import Plan, goal_path

SAFE_WEEKLY_FRACTION = 0.01


@dataclass
class Overview:
    goal: Goal | None
    profile: Profile | None
    weights: list[tuple[date, float]]
    trend: list[tuple[date, float]]
    fit: stats.Fit | None
    current: float | None = None
    progress: float = 0
    lost: float = 0
    to_go: float = 0
    required_week: float | None = None
    too_fast: bool = False
    expected: tuple[float, float, float] | None = None
    arrival: date | None = None
    path: list[tuple[date, float]] = field(default_factory=list)
    path_gap: float | None = None
    bmi: float | None = None
    burn: int | None = None


def build(owner: User, today: date) -> Overview:
    goal = Goal.objects.filter(owner=owner).first()
    profile = Profile.objects.filter(owner=owner).first()
    weights = list(WeightEntry.objects.filter(owner=owner, date__lte=today).values_list("date", "kg"))
    line = stats.trend(weights)
    plan = Plan(owner)
    # A line fitted across a long trip would mix two different stretches, so it starts again afterwards.
    back = plan.last_long_trip_end(today)
    since_trip = [(d, kg) for d, kg in weights if back is None or d > back]
    o = Overview(goal, profile, weights, line, stats.fit(since_trip, today))
    o.current = line[-1][1] if line else None
    if goal:
        _add_goal(o, goal, plan, today)
    if profile and o.current:
        o.bmi = stats.bmi(o.current, profile.height_cm)
        rest = stats.resting_kcal(profile, o.current, today)
        recent = Activity.objects.filter(owner=owner, date__gt=today - timedelta(28), date__lte=today)
        exercise = sum(stats.activity_kcal(a, o.current) or 0 for a in recent) / 28
        o.burn = round((rest * profile.activity_factor + exercise) / 10) * 10
    return o


def _add_goal(o: Overview, goal: Goal, plan: Plan, today: date) -> None:
    o.path = goal_path(goal, plan)
    if o.current is None:
        return
    total = goal.start_kg - goal.target_kg
    o.lost = round(goal.start_kg - o.current, 1)
    o.to_go = round(max(0, o.current - goal.target_kg), 1)
    o.progress = min(1, max(0, (goal.start_kg - o.current) / total)) if total > 0 else 0
    if (active := plan.active_days(max(today, goal.start_date), goal.target_date)) and o.to_go:
        o.required_week = round(o.to_go / active * 7, 2)
        o.too_fast = o.required_week > o.current * SAFE_WEEKLY_FRACTION
    if o.fit:
        if today < goal.target_date:
            o.expected = o.fit.at(goal.target_date, plan.active_days(today, goal.target_date))
        if (needed := o.fit.days_to(goal.target_kg)) is not None:
            o.arrival = plan.after_active_days(today, needed)
    if (planned := dict(o.path).get(today)) is not None:
        o.path_gap = round(o.current - planned, 1)


@dataclass
class DayState:
    date: date
    weight: WeightEntry | None
    log: DayLog | None
    meals: list[Meal]
    activities: list[Activity]
    planned_fast: bool
    planned_gym: bool
    today: date
    trip: Trip | None = None

    @property
    def fasted(self) -> bool:
        return bool(self.log and self.log.fast in ("yes", "partial"))

    @property
    def gym_done(self) -> bool:
        return any(a.kind == "gym" for a in self.activities)

    @property
    def row_done(self) -> bool:
        return any(a.kind == "row" for a in self.activities)

    @property
    def blank(self) -> bool:
        return not (self.weight or self.log or self.meals or self.activities or self.trip)

    @property
    def future(self) -> bool:
        return self.date > self.today


def days(owner: User, start: date, end: date, today: date) -> list[DayState]:
    plan = Plan(owner)
    span = {"owner": owner, "date__range": (start, end)}
    weights = {w.date: w for w in WeightEntry.objects.filter(**span)}
    logs = {log.date: log for log in DayLog.objects.filter(**span)}
    meals: dict[date, list[Meal]] = {}
    for meal in Meal.objects.filter(**span):
        meals.setdefault(meal.date, []).append(meal)
    acts: dict[date, list[Activity]] = {}
    for act in Activity.objects.filter(**span):
        acts.setdefault(act.date, []).append(act)
    out = []
    for n in range((end - start).days + 1):
        d = start + timedelta(n)
        p = plan.on(d)
        out.append(
            DayState(d, weights.get(d), logs.get(d), meals.get(d, []), acts.get(d, []), p.fast, p.gym, today, p.trip)
        )
    return out
