from dataclasses import dataclass, field
from enum import IntEnum, StrEnum


class Area(StrEnum):
    WEIGHT = "Weight"
    ENERGY = "Energy balance"
    FASTING = "Fasting"
    GYM = "Gym"
    ROWING = "Rowing"
    LOAD = "Training load"
    FOOD = "Food"
    RECOVERY = "Recovery"
    AHEAD = "Looking ahead"
    DATA = "Data"


class Priority(IntEnum):
    SAFETY = 0
    IMPORTANT = 1
    USEFUL = 2
    MINOR = 3


class Push(StrEnum):
    """Which way a suggestion pulls, so the arbiter can refuse contradictions."""

    NONE = ""
    EASE = "ease"
    MORE = "more"


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


@dataclass(frozen=True)
class Finding:
    """One observation. With `action` it competes to become a suggestion; without, it only informs."""

    key: str
    area: Area
    evidence: str
    action: str = ""
    general: str = ""  # advice that comes from general knowledge rather than from this person's data
    priority: Priority = Priority.USEFUL
    push: Push = Push.NONE
    confidence: Confidence = Confidence.MEDIUM
    good: bool = False

    @property
    def text(self) -> str:
        return self.action

    @property
    def why(self) -> str:
        return self.evidence


@dataclass
class Verdict:
    suggestions: list[Finding] = field(default_factory=list)
    keep: list[Finding] = field(default_factory=list)
    noticed: list[Finding] = field(default_factory=list)
    silent: list[str] = field(default_factory=list)
