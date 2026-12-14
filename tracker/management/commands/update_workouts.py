"""Refresh the bundled PyRow workout list from a PyRow checkout's workouts.json."""

import json
from pathlib import Path

from django.core.management.base import BaseCommand

from tracker.services.workouts import FILE


def seconds(sections: list[dict]) -> int:
    """Playing time, with PyRow's rule: rest goes between repeats, or after a section that is not repeated."""
    total = 0
    for s in sections:
        repeats, rest = s.get("repeats", 1), s.get("rest_after", 0)
        total += s["duration"] * repeats + rest * (repeats - 1 if repeats != 1 else 1)
    return total


def intensity(sections: list[dict]) -> float:
    """How hard a workout is per minute, rest included. A stroke's work grows with stroke rate x tension, and how hard
    it feels grows faster than linearly, hence the power. Only the order matters: the app turns it into a 1-10 rank."""
    work = sum(s["duration"] * s.get("repeats", 1) * (s["stroke_rate"] * s["tension"] / 60) ** 1.5 for s in sections)
    return work / max(1, seconds(sections))


class Command(BaseCommand):
    help = "Rebuild tracker/data/pyrow.json."

    def add_arguments(self, parser):
        parser.add_argument("source", type=Path)

    def handle(self, *args, **options):
        rows = [
            {
                "name": w["name"],
                "level": w.get("level", "beginner"),
                "minutes": round(seconds(w["sections"]) / 60, 1),
                "intensity": round(intensity(w["sections"]), 3),
            }
            for w in json.loads(options["source"].read_text())
        ]
        FILE.write_text(json.dumps(rows, indent=0, ensure_ascii=False) + "\n")
        self.stdout.write(f"{len(rows)} workouts")
