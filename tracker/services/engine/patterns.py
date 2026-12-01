"""What tends to go together. Reported only when it survives a permutation test corrected for how many were tried."""

import random
from collections.abc import Callable
from dataclasses import dataclass
from statistics import mean

from tracker.services.engine.base import Area, Confidence, Finding
from tracker.services.engine.facts import Facts
from tracker.services.overview import DayState

MIN_GROUP = 8
ROUNDS = 4000
ALPHA = 0.05


@dataclass(frozen=True)
class Question:
    key: str
    area: Area
    yes: str
    test: Callable[[DayState], bool | None]


def _ate(day: DayState, what: str) -> bool | None:
    return day.log.ate == what if day.log and day.log.ate else None


QUESTIONS = [
    Question("fast", Area.FASTING, "After a fast", lambda d: d.fasted if d.log and d.log.fast else None),
    Question("heavy", Area.FOOD, "After a heavy day", lambda d: _ate(d, "heavy")),
    Question(
        "alcohol",
        Area.FOOD,
        "After drinking",
        lambda d: d.log.alcohol_units > 0 if d.log and d.log.alcohol_units is not None else None,
    ),
    Question("gym", Area.GYM, "After the gym", lambda d: d.gym_done if d.activities or d.log else None),
    Question(
        "sleep",
        Area.RECOVERY,
        "After under 6.5 hours of sleep",
        lambda d: d.log.sleep_h < 6.5 if d.log and d.log.sleep_h is not None else None,
    ),
]


def groups(f: Facts, question: Question) -> tuple[list[float], list[float]]:
    """Next-morning weight changes, split by the answer. Only pairs of consecutive weigh-ins count."""
    yes: list[float] = []
    no: list[float] = []
    for today, tomorrow in zip(f.days, f.days[1:], strict=False):
        answer = question.test(today)
        if today.trip or answer is None or not (today.weight and tomorrow.weight):
            continue
        (yes if answer else no).append(tomorrow.weight.kg - today.weight.kg)
    return yes, no


def chance(yes: list[float], no: list[float]) -> float:
    """How often shuffled labels give a difference at least this large. Seeded, so reports are reproducible."""
    rng = random.Random(20)  # noqa: S311
    observed = abs(mean(yes) - mean(no))
    both, n = yes + no, len(yes)
    hits = 0
    for _ in range(ROUNDS):
        rng.shuffle(both)
        hits += abs(mean(both[:n]) - mean(both[n:])) >= observed - 1e-12
    return (hits + 1) / (ROUNDS + 1)


def find(f: Facts) -> list[Finding]:
    tried = []
    for q in QUESTIONS:
        yes, no = groups(f, q)
        if len(yes) >= MIN_GROUP and len(no) >= MIN_GROUP:
            tried.append((chance(yes, no), q, yes, no))
    out = []
    # Holm's correction: the more questions are asked, the stronger each answer has to be.
    for i, (p, q, yes, no) in enumerate(sorted(tried, key=lambda t: t[0])):
        if p > ALPHA / (len(tried) - i):
            break
        gap = mean(yes) - mean(no)
        out.append(
            Finding(
                f"pattern-{q.key}",
                q.area,
                f"{q.yes}, the scale next morning is {abs(gap):.1f} kg "
                f"{'lower' if gap < 0 else 'higher'} than otherwise "
                f"({len(yes)} against {len(no)}). Overnight changes are mostly water and food, not fat.",
                confidence=Confidence.MEDIUM,
            )
        )
    return out
