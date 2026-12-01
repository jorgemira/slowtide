"""Milestones derived from the smoothed trend, so a single lucky weigh-in never counts."""

from dataclasses import dataclass
from datetime import date, timedelta
from math import ceil

from tracker.models import Goal
from tracker.services.stats import Series

STEP_KG = 5
MIN_HISTORY = timedelta(days=90)


@dataclass(frozen=True)
class Milestone:
    date: date
    label: str


@dataclass(frozen=True)
class Next:
    label: str
    kg_away: float


def _targets(goal: Goal) -> list[tuple[float, str]]:
    span = goal.start_kg - goal.target_kg
    if span <= 0:
        return []
    out = [
        (goal.start_kg - span * p, text)
        for p, text in (
            (0.25, "A quarter of the way"),
            (0.5, "Halfway"),
            (0.75, "Three quarters of the way"),
            (1, "Goal reached"),
        )
    ]
    top = (ceil(goal.start_kg / STEP_KG) - 1) * STEP_KG
    out += [(kg - 0.01, f"Under {kg} kg") for kg in range(top, int(goal.target_kg), -STEP_KG) if kg > goal.target_kg]
    return sorted(out, reverse=True)


def reached(goal: Goal | None, trend: Series) -> list[Milestone]:
    """Newest first. A threshold counts from the day the trend went below it."""
    if goal is None:
        return []
    during = [(d, kg) for d, kg in trend if d > goal.start_date]
    found = []
    for kg, label in _targets(goal):
        hit = next((d for d, value in during if value <= kg), None)
        if hit:
            found.append(Milestone(hit, label))
    if (low := _year_low(trend)) and low.date > goal.start_date:
        found.append(low)
    return sorted(found, key=lambda m: m.date, reverse=True)


def _year_low(trend: Series) -> Milestone | None:
    """Only when the latest value is the lowest of the past year, with enough history to mean something."""
    if not trend:
        return None
    day, value = trend[-1]
    before = [(d, kg) for d, kg in trend[:-1] if (day - d).days <= 365]
    if not before or day - before[0][0] < MIN_HISTORY or value >= min(kg for _, kg in before):
        return None
    return Milestone(day, "Lowest trend in a year")


def upcoming(goal: Goal | None, current: float | None) -> Next | None:
    if goal is None or current is None:
        return None
    ahead = next(((kg, label) for kg, label in _targets(goal) if kg < current), None)
    return Next(ahead[1], round(current - ahead[0], 1)) if ahead else None
