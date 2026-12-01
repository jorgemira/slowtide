"""Weight trend, projection and formula-based energy estimates. Pure functions, no database access."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from itertools import pairwise
from math import exp, log, sqrt

from tracker.models import Activity, Profile

WINDOW_DAYS = 14
LONG_DAYS = 84
PULL_TO_ZERO = 0.5
SPREAD_NOW, SPREAD_PER_DAY = 0.6, 0.03
SLOWING_DAYS = 350  # 7700 kcal per kg over about 22 kcal a day less burned per kg lost
MAX_WEEKLY_LOSS = 0.01  # fraction of body weight
FIT_DAYS = 28
MIN_POINTS = 5
MIN_SPAN = 10
# Compendium-style METs; without measured power these are only ever estimates.
MET = {"gym": 6.0, "row": 6.0, "walk": 3.3, "cycle": 6.0, "other": 4.0}
ROW_MET = {"beginner": 5.0, "intermediate": 6.5, "advanced": 8.0}

Series = Sequence[tuple[date, float]]


def trend(points: Series) -> list[tuple[date, float]]:
    """Local straight-line smoothing. Unlike a running average it does not lag behind a steady loss."""
    days = [d.toordinal() for d, _ in points]
    result, lo, hi = [], 0, 0
    for day, x in zip((d for d, _ in points), days, strict=True):
        while days[lo] <= x - WINDOW_DAYS:
            lo += 1
        while hi < len(days) and days[hi] < x + WINDOW_DAYS:
            hi += 1
        near = [(days[i] - x, points[i][1], (1 - (abs(days[i] - x) / WINDOW_DAYS) ** 3) ** 3) for i in range(lo, hi)]
        result.append((day, round(_level(near), 2)))
    return result


def _level(near: list[tuple[int, float, float]]) -> float:
    total = sum(w for _, _, w in near)
    mean_x = sum(w * x for x, _, w in near) / total
    mean_y = sum(w * y for _, y, w in near) / total
    sxx = sum(w * (x - mean_x) ** 2 for x, _, w in near)
    # Too few or too close together to tell a slope from noise: use the average instead.
    if len(near) < MIN_POINTS or near[-1][0] - near[0][0] < WINDOW_DAYS // 2:
        return mean_y
    slope = sum(w * (x - mean_x) * (y - mean_y) for x, y, w in near) / sxx
    return mean_y - slope * mean_x


@dataclass(frozen=True)
class Line:
    start: float
    slope: float
    error: float


def line(points: Series, today: date) -> Line:
    """Least squares through (day, kg); `start` is the value on `today`. Needs three distinct days."""
    xy = [((d - today).days, kg) for d, kg in points]
    n = len(xy)
    mean_x = sum(x for x, _ in xy) / n
    mean_y = sum(y for _, y in xy) / n
    sxx = sum((x - mean_x) ** 2 for x, _ in xy)
    slope = sum((x - mean_x) * (y - mean_y) for x, y in xy) / sxx
    start = mean_y - slope * mean_x
    residual = sum((y - start - slope * x) ** 2 for x, y in xy)
    return Line(start, slope, sqrt(residual / (n - 2) / sxx))


@dataclass(frozen=True)
class Fit:
    today: date
    now_kg: float
    per_day: float
    rate_error: float
    points: int
    recent_per_day: float | None = None
    long_per_day: float | None = None

    @property
    def per_week(self) -> float:
        return self.per_day * 7

    @property
    def fast(self) -> bool:
        """Above 1% a week over the month and, when known, over the last two weeks as well."""
        limit = self.now_kg * MAX_WEEKLY_LOSS / 7
        return -self.per_day > limit and (self.recent_per_day is None or -self.recent_per_day > limit)

    @property
    def sustained(self) -> float:
        """The daily rate used for looking ahead.

        Weight moves in bursts and pauses. Replaying a year of weigh-ins, extending the last few weeks predicted
        worse than assuming no change, while half the long-run rate did clearly better. Hence the long window and
        the pull towards zero.
        """
        rate = (self.per_day if self.long_per_day is None else self.long_per_day) * PULL_TO_ZERO
        return max(rate, -self.now_kg * MAX_WEEKLY_LOSS / 7)

    def _change(self, days: float) -> float:
        # Loss slows as the body gets lighter and needs less: with the same eating it decays over about a year.
        return self.sustained * SLOWING_DAYS * (1 - exp(-days / SLOWING_DAYS))

    def at(self, day: date, active: int | None = None) -> tuple[float, float, float]:
        """Expected weight with a rough range. `hindsight` shows how often it really held for this person."""
        ahead = (day - self.today).days if active is None else active
        mid = self.now_kg + self._change(ahead)
        spread = SPREAD_NOW + SPREAD_PER_DAY * abs(ahead)
        return round(mid, 1), round(mid - spread, 1), round(mid + spread, 1)

    def days_to(self, target_kg: float) -> int | None:
        """Active days until the target, or None when the present course does not get there."""
        if self.now_kg <= target_kg:
            return 0
        if self.sustained >= -0.005:
            return None
        share = (self.now_kg - target_kg) / (-self.sustained * SLOWING_DAYS)
        if share >= 1:
            return None
        days = -SLOWING_DAYS * log(1 - share)
        return round(days) if days < 1500 else None


def fit(points: Series, today: date) -> Fit | None:
    """Straight line through recent weigh-ins, or None when there is too little to trust."""
    recent = [(d, kg) for d, kg in points if 0 <= (today - d).days < FIT_DAYS]
    if len(recent) < MIN_POINTS or (recent[-1][0] - recent[0][0]).days < MIN_SPAN:
        return None
    whole = line(recent, today)
    last = [(d, kg) for d, kg in recent if (today - d).days < WINDOW_DAYS]
    half = line(last, today).slope if len(last) >= MIN_POINTS and (last[-1][0] - last[0][0]).days >= MIN_SPAN else None
    stretch = _current_stretch([(d, kg) for d, kg in points if 0 <= (today - d).days < LONG_DAYS])
    long = line(stretch, today).slope if (stretch[-1][0] - stretch[0][0]).days >= FIT_DAYS - 7 else None
    return Fit(today, whole.start, whole.slope, whole.error, len(recent), half, long)


def _current_stretch(points: Series) -> list[tuple[date, float]]:
    """Only what came after the last break of three weeks or more."""
    start = 0
    for i, ((a, _), (b, _)) in enumerate(pairwise(points), 1):
        if (b - a).days >= 21:
            start = i
    return list(points[start:])


def bmi(kg: float, height_cm: int) -> float:
    return round(kg / (height_cm / 100) ** 2, 1)


def age(profile: Profile, today: date) -> int:
    born = profile.birth_date
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def resting_kcal(profile: Profile, kg: float, today: date) -> int:
    """Mifflin-St Jeor."""
    base = 10 * kg + 6.25 * profile.height_cm - 5 * age(profile, today)
    return round(base + (5 if profile.sex == Profile.Sex.MALE else -161))


def activity_kcal(activity: Activity, kg: float) -> int | None:
    """Estimated energy above rest; None when no duration was recorded."""
    if not activity.minutes:
        return None
    met = ROW_MET.get(activity.level, MET["row"]) if activity.kind == "row" else MET[activity.kind]
    return round((met - 1) * kg * activity.minutes / 60)
