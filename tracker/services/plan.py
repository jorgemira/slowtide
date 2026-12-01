from dataclasses import dataclass
from datetime import date, timedelta

from accounts.models import User
from tracker.models import Goal, PlanPhase

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


@dataclass(frozen=True)
class DayPlan:
    phase: PlanPhase | None
    fast: bool = False
    gym: bool = False
    breakfast: str = ""


class Plan:
    """The user's phases, loaded once and queried per day."""

    def __init__(self, owner: User):
        self.phases = list(PlanPhase.objects.filter(owner=owner).order_by("start_date"))

    def phase(self, day: date) -> PlanPhase | None:
        return next((p for p in reversed(self.phases) if p.start_date <= day), None)

    def on(self, day: date) -> DayPlan:
        phase = self.phase(day)
        if phase is None:
            return DayPlan(None)
        weekday = day.isoweekday()
        breakfast = phase.breakfasts.get(str(weekday), "")  # breakfast carries on through maintenance
        if phase.maintenance:
            return DayPlan(phase, breakfast=breakfast)
        return DayPlan(phase, weekday in phase.fast_days, weekday in phase.gym_days, breakfast)

    def active_days(self, start: date, end: date) -> int:
        """Days in [start, end) that are not maintenance."""
        days = (start + timedelta(n) for n in range(max(0, (end - start).days)))
        return sum(1 for d in days if not ((p := self.phase(d)) and p.maintenance))

    def after_active_days(self, start: date, count: int) -> date | None:
        """The day by which `count` non-maintenance days have passed, or None if that never happens."""
        day = start
        while count > 0:
            if (day - start).days > 4000:
                return None
            phase = self.phase(day)
            if not (phase and phase.maintenance):
                count -= 1
            day += timedelta(1)
        return day


def clashes(phase: PlanPhase) -> list[str]:
    """Weekdays on which the phase plans both skipping dinner and training."""
    if phase.maintenance:
        return []
    return [WEEKDAYS[d - 1] for d in sorted(set(phase.fast_days) & set(phase.gym_days))]


def goal_path(goal: Goal, plan: Plan) -> list[tuple[date, float]]:
    """Target weight per day: straight down on active days, flat during maintenance."""
    total = plan.active_days(goal.start_date, goal.target_date)
    if total == 0:
        return []
    step = (goal.target_kg - goal.start_kg) / total
    kg, day, path = goal.start_kg, goal.start_date, []
    while day <= goal.target_date:
        path.append((day, round(kg, 2)))
        phase = plan.phase(day)
        if not (phase and phase.maintenance):
            kg += step
        day += timedelta(1)
    return path
