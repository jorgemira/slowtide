"""How unusual is one weigh-in, judged only against the person's own earlier changes."""

from dataclasses import dataclass, field
from datetime import date, timedelta

from accounts.models import User
from tracker.models import DayLog, WeightEntry
from tracker.services import stats

LOOKBACK = 90
MAX_GAP = 7
MIN_PAIRS = 15
KCAL_PER_KG = 7700


@dataclass(frozen=True)
class Swing:
    kg: float
    previous: date | None = None
    gap: int = 0
    change: float | None = None
    usual: float | None = None  # four in five earlier changes over this gap were no bigger
    large: float | None = None  # nineteen in twenty
    pairs: int = 0
    trend_change: float | None = None  # over the week up to this day
    kcal: int | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def size(self) -> str:
        if self.change is None or self.usual is None or self.large is None:
            return "unknown"
        if abs(self.change) <= self.usual + 1e-9:
            return "usual"
        return "big" if abs(self.change) <= self.large + 1e-9 else "rare"

    @property
    def moved(self) -> float:
        return abs(self.change or 0)

    @property
    def trend_moved(self) -> float:
        return abs(self.trend_change or 0)


def quantile(ordered: list[float], share: float) -> float:
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))]


def explain(owner: User, day: date, weights: list[tuple[date, float]] | None = None) -> Swing | None:
    """None without a weigh-in that day. Later weigh-ins are ignored, so the answer never changes afterwards."""
    if weights is None:
        rows = WeightEntry.objects.filter(owner=owner, date__lte=day).order_by("date")
        weights = list(rows.values_list("date", "kg"))
    weights = [(d, kg) for d, kg in weights if d <= day]
    if not weights or weights[-1][0] != day:
        return None
    kg = weights[-1][1]
    if len(weights) < 2:
        return Swing(kg)
    previous, before = weights[-2]
    gap, change = (day - previous).days, round(kg - before, 2)
    if gap > MAX_GAP:
        return Swing(kg, previous, gap, change)
    known = dict(weights)
    sizes = sorted(
        round(abs(value - known[earlier]), 2)
        for d, value in weights
        if 0 < (day - d).days <= LOOKBACK and (earlier := d - timedelta(gap)) in known
    )
    enough = len(sizes) >= MIN_PAIRS
    return Swing(
        kg,
        previous,
        gap,
        change,
        quantile(sizes, 0.8) if enough else None,
        quantile(sizes, 0.95) if enough else None,
        len(sizes),
        _trend_change(weights, day),
        int(round(abs(change) * KCAL_PER_KG, -2)) if gap == 1 and abs(change) >= 0.5 else None,
        _notes(owner, day, change),
    )


def _trend_change(weights: list[tuple[date, float]], day: date) -> float | None:
    line = stats.trend([(d, kg) for d, kg in weights if (day - d).days < 4 * stats.WINDOW_DAYS])
    earlier = [kg for d, kg in line if 6 <= (day - d).days <= 9]
    recent = sum((day - d).days < stats.WINDOW_DAYS for d, _ in weights)
    return round(line[-1][1] - earlier[-1], 1) if earlier and recent >= stats.MIN_POINTS else None


def _notes(owner: User, day: date, change: float) -> list[str]:
    """What the diary says about the evening before, only where it points the same way as the scale."""
    log = DayLog.objects.filter(owner=owner, date=day - timedelta(1)).first()
    if log is None:
        return []
    if change < 0:
        return ["You skipped dinner the evening before, so there was less food in you."] if log.fast == "yes" else []
    notes = []
    if change > 0 and log.ate == DayLog.Ate.HEAVY:
        notes.append("You logged a heavy day before, so there may be more food and water in you.")
    if change > 0:
        earlier = DayLog.objects.filter(owner=owner, date=day - timedelta(2), fast="yes").exists()
        if earlier and log.fast == "no":
            notes.append("The weigh-in before came after a skipped dinner and this one didn't.")
    return notes
