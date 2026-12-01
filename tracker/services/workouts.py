"""The PyRow workout library, for logging a session by name."""

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path

FILE = Path(__file__).resolve().parent.parent / "data" / "pyrow.json"


@dataclass(frozen=True)
class Workout:
    name: str
    level: str
    minutes: float

    @property
    def label(self) -> str:
        """Without the level prefix, because the list is already grouped by level."""
        return f"{self.name.removeprefix(f'{self.level.capitalize()} - ')} ({self.minutes:g} min)"


@cache
def library() -> dict[str, Workout]:
    return {w["name"]: Workout(**w) for w in json.loads(FILE.read_text())}


def grouped() -> list[tuple[str, list[Workout]]]:
    levels = ("beginner", "intermediate", "advanced")
    return [
        (lv.capitalize(), sorted((w for w in library().values() if w.level == lv), key=lambda w: w.minutes))
        for lv in levels
    ]
