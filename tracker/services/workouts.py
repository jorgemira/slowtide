"""The PyRow workout library, for logging a session by name."""

import json
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path

FILE = Path(__file__).resolve().parent.parent / "data" / "pyrow.json"


@dataclass(frozen=True)
class Workout:
    name: str
    level: str
    minutes: float
    intensity: float = 0
    difficulty: int = 0

    @property
    def label(self) -> str:
        """Without the level prefix, because the list is already grouped by level."""
        return f"{self.name.removeprefix(f'{self.level.capitalize()} - ')} ({self.minutes:g} min, {self.difficulty}/10)"


@cache
def library() -> dict[str, Workout]:
    """Every workout, with its difficulty from 1 (gentlest in the library) to 10 (hardest), by intensity."""
    items = [Workout(**w) for w in json.loads(FILE.read_text())]
    ranked = sorted(w.intensity for w in items)
    top = max(1, len(ranked) - 1)
    return {w.name: replace(w, difficulty=1 + round(9 * ranked.index(w.intensity) / top)) for w in items}


def grouped() -> list[tuple[str, list[Workout]]]:
    levels = ("beginner", "intermediate", "advanced")
    return [
        (lv.capitalize(), sorted((w for w in library().values() if w.level == lv), key=lambda w: w.minutes))
        for lv in levels
    ]
