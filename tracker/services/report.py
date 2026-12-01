"""The week in review: used by the weekly email and by its preview in the app."""

from dataclasses import dataclass, field
from datetime import date, timedelta

from accounts.models import User
from tracker.services import milestones, overview, rowing
from tracker.services.plan import Plan

MAX_SUGGESTIONS = 3


@dataclass(frozen=True)
class Suggestion:
    text: str
    why: str


@dataclass
class Report:
    start: date
    end: date
    away: bool
    current: float | None
    change: float | None
    to_go: float | None
    target: str
    weighins: int
    fasts: int
    fasts_planned: int
    fasts_unknown: int
    gym: int
    gym_planned: int
    training_known: bool
    rows: int
    row_days: int
    row_minutes: int
    other_minutes: int
    reached: list[milestones.Milestone]
    coming: milestones.Next | None
    suggestions: list[Suggestion] = field(default_factory=list)

    @property
    def headline(self) -> str:
        if self.change is None:
            return "Your week"
        if self.change <= -0.1:
            return f"Trend down {-self.change:.1f} kg"
        return f"Trend up {self.change:.1f} kg" if self.change >= 0.1 else "Holding steady"

    @property
    def fasts_known(self) -> bool:
        """False when no fast was recorded and none of the planned ones was answered."""
        return bool(self.fasts) or self.fasts_unknown < self.fasts_planned or not self.fasts_planned

    @property
    def empty(self) -> bool:
        return not (self.weighins or self.fasts or self.gym or self.rows or self.other_minutes)


def build(owner: User, monday: date) -> Report:
    sunday = monday + timedelta(6)
    plan = Plan(owner)
    o = overview.build(owner, sunday)
    week = overview.days(owner, monday, sunday, sunday)
    acts = [a for d in week for a in d.activities]
    now, before = _at(o.trend, sunday), _at(o.trend, monday - timedelta(1))
    planned = [d for d in week if d.planned_fast]
    report = Report(
        start=monday,
        end=sunday,
        away=all(plan.trip(d.date) for d in week),
        current=o.current,
        change=round(now - before, 1) if now is not None and before is not None else None,
        to_go=o.to_go if o.goal and o.current else None,
        target=f"{o.goal.target_kg:g} kg by {o.goal.target_date:%-d %b}" if o.goal else "",
        weighins=sum(bool(d.weight) for d in week),
        fasts=sum(d.fasted for d in week),
        fasts_planned=len(planned),
        fasts_unknown=sum(not (d.log and d.log.fast) for d in planned),
        gym=sum(a.kind == "gym" for a in acts),
        # Without any training logged that week, the classes are unknown rather than missed.
        gym_planned=sum(d.planned_gym for d in week) if acts else 0,
        training_known=bool(acts),
        rows=sum(a.kind == "row" for a in acts),
        row_days=sum(d.row_done for d in week),
        row_minutes=round(sum(a.minutes or 0 for a in acts if a.kind == "row")),
        other_minutes=round(sum(a.minutes or 0 for a in acts if a.kind not in ("row", "gym"))),
        reached=[m for m in milestones.reached(o.goal, o.trend) if monday <= m.date <= sunday],
        coming=milestones.upcoming(o.goal, o.current),
    )
    report.suggestions = _suggest(owner, plan, o, report)[:MAX_SUGGESTIONS]
    return report


def _at(trend: list[tuple[date, float]], day: date) -> float | None:
    """The trend on a day, if it was weighed recently enough to say."""
    near = [(d, kg) for d, kg in trend if 0 <= (day - d).days <= 4]
    return near[-1][1] if near else None


def _suggest(owner: User, plan: Plan, o: overview.Overview, r: Report) -> list[Suggestion]:
    """Ordered by importance. Only what the data supports, and nothing about 'making up' for anything."""
    out: list[Suggestion] = []
    next_monday = r.end + timedelta(1)
    ahead = [next_monday + timedelta(n) for n in range(7)]

    if back := plan.comeback(next_monday):
        out.append(
            Suggestion(
                f"Ease back in after {back.name}: one fast, two gym classes, gentle rows.",
                "Weight after a trip is partly water and food, so this week's scale says little.",
            )
        )
    elif o.fit and o.fit.fast and not plan.resting(r.end):
        out.append(
            Suggestion(
                "You could eat a little more, protein first.",
                f"You are losing {-o.fit.per_week:.1f} kg a week, above 1% of your weight. Some of it may be water.",
            )
        )

    resting = [plan.resting(r.end - timedelta(n)) for n in range(21)]
    if o.fit and not any(resting) and abs(o.fit.per_week) < 0.1 and o.to_go > 1:
        out.append(
            Suggestion(
                "The trend has been flat. A slightly smaller lunch or one more walk may be enough.",
                f"{o.fit.per_week:+.2f} kg a week over {o.fit.points} weigh-ins.",
            )
        )
    elif o.fit and o.path_gap and o.path_gap > 1 and not plan.resting(r.end):
        out.append(
            Suggestion(
                "You are behind the plan line. Moving the goal date is a fine answer too.",
                f"The trend is {o.path_gap} kg above the line for this date.",
            )
        )

    load = _load(owner, r)
    if load:
        out.append(load)

    trips = [t for t in plan.trips if t.start in ahead]
    phases = [p for p in plan.phases if p.start_date in ahead]
    if trips:
        out.append(Suggestion(f"{trips[0].name} starts {trips[0].start:%A}.", "Nothing is planned while you are away."))
    elif phases:
        out.append(
            Suggestion(f"Your phase “{phases[0].name}” starts {phases[0].start_date:%A}.", "It is in your plan.")
        )

    advice = rowing.advise(owner, r.end)
    if advice and advice.kind in (rowing.UP, rowing.EASE) and not plan.comeback(next_monday):
        names = f" For example: {advice.try_these[0].name}." if advice.try_these else ""
        out.append(Suggestion(f"{advice.title}.{names}", advice.why))

    slipped = _slipped(owner, r)
    if slipped:
        out.append(slipped)
    if r.weighins < 2 and not plan.resting(r.end):
        out.append(Suggestion("Two or three weigh-ins a week keep the trend honest.", f"{r.weighins} this week."))
    return out


def _minutes(owner: User, start: date, end: date) -> float:
    return sum(a.minutes or 0 for d in overview.days(owner, start, end, end) for a in d.activities)


def _load(owner: User, r: Report) -> Suggestion | None:
    """A jump in training time against the average of the four weeks before."""
    this = _minutes(owner, r.start, r.end)
    usual = _minutes(owner, r.start - timedelta(28), r.start - timedelta(1)) / 4
    if usual < 60 or this < usual * 1.5:
        return None
    return Suggestion(
        "Keep next week's training similar, to let your body catch up.",
        f"{this:.0f} minutes this week against a usual {usual:.0f}.",
    )


def _kept(day: overview.DayState) -> bool:
    """Something other than an imported weight was recorded."""
    return bool(day.log or day.meals or day.activities)


def _slipped(owner: User, r: Report) -> Suggestion | None:
    """Two weeks in a row of logged training but under half the planned classes."""
    for start in (r.start, r.start - timedelta(7)):
        week = overview.days(owner, start, start + timedelta(6), r.end)
        planned = sum(d.planned_gym for d in week)
        done = sum(d.gym_done for d in week)
        # Weigh-ins alone say nothing about the gym: only judge weeks in which training was being logged.
        training_logged = any(d.activities for d in week)
        if not training_logged or planned < 2 or done * 2 >= planned or sum(_kept(d) for d in week) < 4:
            return None
    return Suggestion(
        "If the gym days don't fit at the moment, plan fewer of them.",
        "Under half the planned classes were logged two weeks running.",
    )
