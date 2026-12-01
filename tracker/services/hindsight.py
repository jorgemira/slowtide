"""What the forecast would have said on any past day, and how it turned out.

Each snapshot sees only weigh-ins up to its day and the plan as the edit history had it then. The formula is today's.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import accumulate
from math import ceil

from accounts.models import User
from tracker.models import PlanPhase, Trip, WeightEntry
from tracker.services import stats
from tracker.services.history import as_of
from tracker.services.plan import Plan

STEP, WEEKS = 7, 16
MAX_SNAPSHOTS = 400
HORIZONS = (1, 2, 4, 8, 16)
NEAR = 3  # days either side in which a trend value counts as the outcome
MIN_COMPARED = 20


@dataclass(frozen=True)
class Snapshot:
    day: date
    now: float
    ahead: list[tuple[float, float, float]]  # every STEP days, starting today


@dataclass(frozen=True)
class Score:
    weeks: int
    compared: int
    miss: float
    still: float  # the miss of simply assuming no change
    caught: int  # percent of outcomes inside the range


@dataclass(frozen=True)
class Hindsight:
    weights: list[tuple[date, float]]
    trend: list[tuple[date, float]]
    snapshots: list[Snapshot]
    scores: list[Score]


def build(owner: User, today: date) -> Hindsight:
    weights = list(WeightEntry.objects.filter(owner=owner, date__lte=today).order_by("date").values_list("date", "kg"))
    trend = stats.trend(weights)
    snapshots = _snapshots(weights, today, _plans(owner)) if weights else []
    return Hindsight(weights, trend, snapshots, _scores(snapshots, dict(trend)))


def _plans(owner: User) -> Callable[[date], Plan]:
    phases, trips = as_of(owner, PlanPhase), as_of(owner, Trip)
    changed = sorted(phases.days | trips.days)
    cache: dict[int, Plan] = {}

    def plan(day: date) -> Plan:
        version = sum(d <= day for d in changed)
        if version not in cache:
            cache[version] = Plan.of(phases.at(day), trips.at(day))
        return cache[version]

    return plan


def _snapshots(weights: list[tuple[date, float]], today: date, plans: Callable[[date], Plan]) -> list[Snapshot]:
    first = weights[0][0]
    stride = max(1, ceil(((today - first).days + 1) / MAX_SNAPSHOTS))
    found = []
    for n in range((today - first).days // stride, -1, -1):
        day = today - timedelta(n * stride)
        plan = plans(day)
        back = plan.last_long_trip_end(day)
        near = [(d, kg) for d, kg in weights if 0 <= (day - d).days < stats.LONG_DAYS and (back is None or d > back)]
        if (fit := stats.fit(near, day)) is None:
            continue
        moving = (not plan.resting(day + timedelta(i)) for i in range(STEP * WEEKS))
        active = list(accumulate(moving, initial=0))
        ahead = [fit.at(day + timedelta(i), active[i]) for i in range(0, STEP * WEEKS + 1, STEP)]
        found.append(Snapshot(day, round(fit.now_kg, 1), ahead))
    return found


def outcome(trend: dict[date, float], day: date) -> float | None:
    for off in range(NEAR + 1):
        for d in (day - timedelta(off), day + timedelta(off)):
            if d in trend:
                return trend[d]
    return None


def _scores(snapshots: list[Snapshot], trend: dict[date, float]) -> list[Score]:
    scores = []
    last = max(trend, default=date.min)
    for weeks in HORIZONS:
        misses, still, caught = [], [], 0
        for s in snapshots:
            target = s.day + timedelta(weeks * 7)
            real = outcome(trend, target) if target <= last else None
            if real is None:
                continue
            mid, low, high = s.ahead[weeks * 7 // STEP]
            real = round(real, 1)
            misses.append(abs(mid - real))
            still.append(abs(s.now - real))
            caught += low <= real <= high
        if (n := len(misses)) >= MIN_COMPARED:
            scores.append(Score(weeks, n, round(sum(misses) / n, 1), round(sum(still) / n, 1), round(100 * caught / n)))
    return scores
