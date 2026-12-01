"""The week in review: used by the weekly email and by its preview in the app."""

from dataclasses import dataclass, field
from datetime import date, timedelta

from accounts.models import User
from tracker.services import milestones, overview
from tracker.services.engine import arbiter, facts
from tracker.services.engine.base import Finding, Verdict
from tracker.services.plan import Plan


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
    verdict: Verdict = field(default_factory=Verdict)
    so_far: bool = False

    @property
    def suggestions(self) -> list[Finding]:
        return self.verdict.suggestions

    @property
    def noticed(self) -> list[tuple[str, list[Finding]]]:
        """Everything else worth knowing, by area."""
        areas: dict[str, list[Finding]] = {}
        for x in self.verdict.noticed:
            areas.setdefault(x.area.value, []).append(x)
        return list(areas.items())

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


def build(owner: User, monday: date, today: date | None = None) -> Report:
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
    if today and today < sunday:
        report.so_far = True
    report.verdict = arbiter.judge(facts.gather(owner, min(sunday, today) if today else sunday))
    return report


def _at(trend: list[tuple[date, float]], day: date) -> float | None:
    """The trend on a day, if it was weighed recently enough to say."""
    near = [(d, kg) for d, kg in trend if 0 <= (day - d).days <= 4]
    return near[-1][1] if near else None
