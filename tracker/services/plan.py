from dataclasses import dataclass
from datetime import date, timedelta
from typing import Self

from accounts.models import User
from tracker.models import Goal, PlanPhase, Trip

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
COMEBACK_AFTER_DAYS = 5
COMEBACK_LENGTH = 7
COMEBACK_FASTS = 1
COMEBACK_GYM = 2


@dataclass(frozen=True)
class DayPlan:
    phase: PlanPhase | None
    fast: bool = False
    gym: bool = False
    breakfast: str = ""
    trip: Trip | None = None
    comeback: Trip | None = None


class Plan:
    """The user's phases and trips, loaded once and queried per day."""

    def __init__(self, owner: User):
        self.phases = list(PlanPhase.objects.filter(owner=owner).order_by("start_date"))
        self.trips = list(Trip.objects.filter(owner=owner).order_by("start"))

    @classmethod
    def of(cls, phases: list[PlanPhase], trips: list[Trip]) -> Self:
        """A plan made of given records instead of the current ones."""
        plan = cls.__new__(cls)
        plan.phases = sorted(phases, key=lambda p: p.start_date)
        plan.trips = sorted(trips, key=lambda t: t.start)
        return plan

    def phase(self, day: date) -> PlanPhase | None:
        return next((p for p in reversed(self.phases) if p.start_date <= day), None)

    def trip(self, day: date) -> Trip | None:
        return next((t for t in self.trips if t.start <= day <= t.end), None)

    def comeback(self, day: date) -> Trip | None:
        """The long trip whose easier first week covers this day, unless another trip has started."""
        if self.trip(day):
            return None
        return next(
            (
                t
                for t in reversed(self.trips)
                if t.comeback and t.days >= COMEBACK_AFTER_DAYS and 0 < (day - t.end).days <= COMEBACK_LENGTH
            ),
            None,
        )

    def resting(self, day: date) -> bool:
        """Days on which no weight loss is expected."""
        phase = self.phase(day)
        return bool((phase and phase.maintenance) or self.trip(day))

    def _usual(self, day: date) -> tuple[bool, bool]:
        phase = self.phase(day)
        if phase is None or self.resting(day):
            return False, False
        return day.isoweekday() in phase.fast_days, day.isoweekday() in phase.gym_days

    def on(self, day: date) -> DayPlan:
        phase, trip = self.phase(day), self.trip(day)
        if trip:
            return DayPlan(phase, trip=trip)
        breakfast = phase.breakfasts.get(str(day.isoweekday()), "") if phase else ""
        fast, gym = self._usual(day)
        if back := self.comeback(day):
            earlier = [self._usual(back.end + timedelta(n)) for n in range(1, (day - back.end).days)]
            fast = fast and sum(f for f, _ in earlier) < COMEBACK_FASTS
            gym = gym and sum(g for _, g in earlier) < COMEBACK_GYM
        return DayPlan(phase, fast, gym, breakfast, comeback=back)

    def active_days(self, start: date, end: date) -> int:
        """Days in [start, end) on which weight loss is expected."""
        return sum(not self.resting(start + timedelta(n)) for n in range(max(0, (end - start).days)))

    def after_active_days(self, start: date, count: int) -> date | None:
        """The day by which `count` active days have passed, or None if that never happens."""
        day = start
        while count > 0:
            if (day - start).days > 4000:
                return None
            count -= not self.resting(day)
            day += timedelta(1)
        return day

    def last_long_trip_end(self, today: date) -> date | None:
        ends = [t.end for t in self.trips if t.end < today and t.days >= COMEBACK_AFTER_DAYS]
        return max(ends, default=None)


def clashes(phase: PlanPhase) -> list[str]:
    """Weekdays on which the phase plans both skipping dinner and training."""
    if phase.maintenance:
        return []
    return [WEEKDAYS[d - 1] for d in sorted(set(phase.fast_days) & set(phase.gym_days))]


def goal_path(goal: Goal, plan: Plan) -> list[tuple[date, float]]:
    """Target weight per day: straight down on active days, flat during maintenance and trips."""
    total = plan.active_days(goal.start_date, goal.target_date)
    if total == 0:
        return []
    step = (goal.target_kg - goal.start_kg) / total
    kg, day, path = goal.start_kg, goal.start_date, []
    while day <= goal.target_date:
        path.append((day, round(kg, 2)))
        if not plan.resting(day):
            kg += step
        day += timedelta(1)
    return path
