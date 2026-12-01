"""Everything the checks may look at, computed once. Unknown is always None, never zero."""

from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import cached_property
from statistics import mean, median, stdev

from accounts.models import User
from tracker.models import Goal, Marker, Profile
from tracker.services import overview, stats
from tracker.services.overview import DayState
from tracker.services.plan import Plan

HISTORY = 84  # days of diary the checks look back over
KCAL_PER_KG = 7700


@dataclass(frozen=True)
class Rate:
    """A slope with its two-standard-error margin, in kg per week."""

    per_week: float
    margin: float
    points: int

    @property
    def low(self) -> float:
        return self.per_week - self.margin

    @property
    def high(self) -> float:
        return self.per_week + self.margin


@dataclass
class Facts:
    owner: User
    end: date
    plan: Plan
    goal: Goal | None
    profile: Profile | None
    o: overview.Overview
    days: list[DayState]
    markers: list[Marker] = field(default_factory=list)

    @property
    def weights(self) -> list[tuple[date, float]]:
        return self.o.weights

    @property
    def resting(self) -> bool:
        return self.plan.resting(self.end)

    @property
    def comeback(self):
        return self.plan.comeback(self.end + timedelta(1))

    def last(self, n: int, skip: int = 0) -> list[DayState]:
        """The n most recent days, optionally stepping back first."""
        stop = len(self.days) - skip
        return self.days[max(0, stop - n) : stop]

    def weeks(self, n: int) -> list[list[DayState]]:
        """Newest first."""
        return [w for i in range(n) if len(w := self.last(7, i * 7)) == 7]

    # ── Weight ──────────────────────────────────────────────────────────────

    def rate(self, span: int, until: date | None = None) -> Rate | None:
        until = until or self.end
        back = self.plan.last_long_trip_end(until)
        points = [(d, kg) for d, kg in self.weights if 0 <= (until - d).days < span and (back is None or d > back)]
        if len(points) < max(5, span // 3) or (points[-1][0] - points[0][0]).days < span * 0.7:
            return None
        fit = stats.line(points, until)
        return Rate(fit.slope * 7, 2 * fit.error * 7, len(points))

    @cached_property
    def recent(self) -> Rate | None:
        return self.rate(14)

    @cached_property
    def month(self) -> Rate | None:
        return self.rate(28)

    @property
    def limit(self) -> float | None:
        return self.o.current * stats.MAX_WEEKLY_LOSS if self.o.current else None

    @cached_property
    def noise(self) -> float | None:
        """Typical day-to-day wobble around the trend."""
        off = [kg - t for (d, kg), (_, t) in zip(self.weights, self.o.trend, strict=True) if (self.end - d).days < 56]
        return stdev(off) if len(off) >= 15 else None

    def average(self, start: date, span: int = 7) -> float | None:
        values = [kg for d, kg in self.weights if 0 <= (d - start).days < span]
        return mean(values) if len(values) >= 3 else None

    def trend_at(self, day: date, reach: int = 4) -> float | None:
        near = [kg for d, kg in self.o.trend if 0 <= (day - d).days <= reach]
        return near[-1] if near else None

    @cached_property
    def restarted(self) -> date | None:
        """First weigh-in after the latest gap of three weeks or more, if that was within six weeks."""
        found = None
        for (a, _), (b, _) in zip(self.weights, self.weights[1:], strict=False):
            if (b - a).days >= 21 and (self.end - b).days <= 42:
                found = b
        return found

    @cached_property
    def water_reasons(self) -> list[str]:
        """Things in the diary that move water, and so make the scale a poor judge of fat for a while."""
        reasons = []
        if self.restarted:
            reasons.append("you restarted recently")
        for m in self.markers:
            if "creatin" in m.label.lower() and 0 <= (self.end - m.date).days <= 35:
                reasons.append(f"you started creatine {(self.end - m.date).days} days ago")
        trip = self.plan.last_long_trip_end(self.end)
        if trip and (self.end - trip).days <= 14:
            reasons.append("you are just back from a trip")
        return reasons

    @cached_property
    def start_spike(self) -> float | None:
        """How far the goal's start weight sits above the average of the week around it."""
        if not self.goal:
            return None
        around = [
            kg for d, kg in self.weights if abs((d - self.goal.start_date).days) <= 6 and d != self.goal.start_date
        ]
        return round(self.goal.start_kg - mean(around), 1) if len(around) >= 4 else None

    @cached_property
    def best_stretch(self) -> float | None:
        """The fastest loss ever kept up for twelve weeks, in kg per week."""
        best = None
        trend = self.o.trend
        j = 0
        for d, kg in trend:
            while (d - trend[j][0]).days > 84:
                j += 1
            if 77 <= (d - trend[j][0]).days <= 84:
                pace = (trend[j][1] - kg) / (d - trend[j][0]).days * 7
                best = pace if best is None else max(best, pace)
        return best

    @cached_property
    def worst_gap(self) -> tuple[date, date, float] | None:
        """The weigh-in gap of three weeks or more that cost the most within a year."""
        gaps = [
            (a, b, round(kb - ka, 1))
            for (a, ka), (b, kb) in zip(self.weights, self.weights[1:], strict=False)
            if (b - a).days >= 21 and (self.end - b).days <= 365
        ]
        gaps = [g for g in gaps if g[2] >= 1.5]
        return max(gaps, key=lambda g: g[2], default=None)

    # ── Energy ──────────────────────────────────────────────────────────────

    @property
    def resting_kcal(self) -> int | None:
        return stats.resting_kcal(self.profile, self.o.current, self.end) if self.profile and self.o.current else None

    @property
    def deficit(self) -> tuple[int, int] | None:
        """Daily shortfall implied by the trend, as a range."""
        if not self.month:
            return None
        low, high = (-x * KCAL_PER_KG / 7 for x in (self.month.high, self.month.low))
        return int(round(low, -1)), int(round(high, -1))

    def complete_food_days(self, n: int = 21) -> list[DayState]:
        """Days whose food is fully counted: every meal has calories and dinner is accounted for."""
        return [
            d
            for d in self.last(n)
            if len(d.meals) >= 2
            and all(m.kcal is not None for m in d.meals)
            and (d.fasted or any(m.slot == "dinner" for m in d.meals))
        ]

    @cached_property
    def intake(self) -> int | None:
        counted = self.complete_food_days()
        return round(mean(sum(m.kcal or 0 for m in d.meals) for d in counted)) if len(counted) >= 10 else None

    @cached_property
    def real_burn(self) -> int | None:
        """Measured rather than from a formula: what was eaten plus what the trend says was lost."""
        if self.intake is None or not self.month or self.water_reasons:
            return None
        return round(self.intake - self.month.per_week * KCAL_PER_KG / 7)

    @cached_property
    def protein(self) -> tuple[float, int] | None:
        counted = [d for d in self.complete_food_days() if all(m.protein_g is not None for m in d.meals)]
        if len(counted) < 4:
            return None
        return mean(sum(m.protein_g or 0 for m in d.meals) for d in counted), len(counted)

    # ── Diary ───────────────────────────────────────────────────────────────

    def scores(self, name: str, n: int = 14, least: int = 5) -> float | None:
        values = [v for d in self.last(n) if d.log and (v := getattr(d.log, name)) is not None]
        return mean(values) if len(values) >= least else None

    def fasts(self, n: int = 28) -> tuple[int, int, int]:
        """(kept, answered, planned) among planned fasting days."""
        planned = [d for d in self.last(n) if d.planned_fast]
        answered = [d for d in planned if d.log and d.log.fast]
        return sum(d.fasted for d in answered), len(answered), len(planned)

    def training_days(self, n: int) -> list[DayState]:
        return [d for d in self.last(n) if d.activities]

    def tracked_weeks(self, n: int) -> list[list[DayState]]:
        """Weeks in which training was actually being logged, newest first."""
        return [w for w in self.weeks(n) if any(d.activities for d in w)]

    @staticmethod
    def minutes(days: list[DayState], kind: str | None = None) -> float:
        return sum(a.minutes or 0 for d in days for a in d.activities if kind in (None, a.kind))

    @staticmethod
    def load(days: list[DayState]) -> float | None:
        """Session load (minutes x effort); None unless most sessions were rated."""
        acts = [a for d in days for a in d.activities if a.minutes]
        rated = [a for a in acts if a.effort]
        if not acts or len(rated) < len(acts) * 0.6:
            return None
        typical = median(a.effort for a in rated if a.effort)
        return sum((a.minutes or 0) * (a.effort or typical) for a in acts)


def gather(owner: User, end: date) -> Facts:
    o = overview.build(owner, end)
    return Facts(
        owner=owner,
        end=end,
        plan=Plan(owner),
        goal=o.goal,
        profile=o.profile,
        o=o,
        days=overview.days(owner, end - timedelta(HISTORY - 1), end, end),
        markers=list(Marker.objects.filter(owner=owner, date__lte=end)),
    )
