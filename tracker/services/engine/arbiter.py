"""Chooses what to say. Safety first, nothing contradictory, at most three things, and no nagging."""

from datetime import timedelta

from tracker.models import Advice
from tracker.services.engine import checks, patterns
from tracker.services.engine.base import Confidence, Finding, Priority, Push, Verdict
from tracker.services.engine.facts import Facts

MAX_SUGGESTIONS = 3
MUTE = timedelta(weeks=8)
REPEAT_AFTER = timedelta(weeks=3)
MAX_IN_A_ROW = 2
CONFIDENCE = {Confidence.HIGH: 0, Confidence.MEDIUM: 1, Confidence.LOW: 2}


def judge(f: Facts) -> Verdict:
    found: list[Finding] = [x for check in checks.CHECKS for x in check(f)]
    found += patterns.find(f)
    candidates = sorted((x for x in found if x.action), key=lambda x: (x.priority, CONFIDENCE[x.confidence]))
    verdict = Verdict()
    muted, tiring = _history(f)

    easing = any(x.push == Push.EASE and x.priority <= Priority.IMPORTANT for x in candidates)
    for x in candidates:
        reason = ""
        if x.priority != Priority.SAFETY and x.key in muted:
            reason = "you said it isn't for you"
        elif x.priority != Priority.SAFETY and x.key in tiring:
            reason = "said recently"
        elif x.push == Push.MORE and (easing or f.resting or f.comeback):
            reason = "this is a time to ease off"
        elif len(verdict.suggestions) == MAX_SUGGESTIONS:
            reason = "less important this week"
        elif any(s.area == x.area and s.push == x.push for s in verdict.suggestions) and x.priority > Priority.SAFETY:
            reason = "similar to another suggestion"
        if reason:
            verdict.silent.append(f"{x.key}: {reason}")
        else:
            verdict.suggestions.append(x)
    verdict.keep = [x for x in found if x.good][:4]
    verdict.noticed = [x for x in found if not x.good and not x.action]
    return verdict


def _history(f: Facts) -> tuple[set[str], set[str]]:
    """Keys the user muted, and keys that were in the last two weekly emails already."""
    past = Advice.objects.filter(owner=f.owner, week__lt=f.end - timedelta(6))
    muted = {
        a.key
        for a in Advice.objects.filter(owner=f.owner, muted_at__isnull=False)
        if a.muted_at and a.muted_at.date() > f.end - MUTE
    }
    tiring = set()
    monday = f.end - timedelta(6)
    by_key: dict[str, set] = {}
    for a in past.filter(week__gte=monday - REPEAT_AFTER, sent=True):
        by_key.setdefault(a.key, set()).add(a.week)
    for key, weeks in by_key.items():
        if sum(monday - timedelta(weeks=n) in weeks for n in (1, 2, 3)) >= MAX_IN_A_ROW:
            tiring.add(key)
    return muted, tiring
