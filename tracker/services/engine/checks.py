"""The rules. Each looks at one thing, and stays quiet when the data cannot support a statement."""

from collections.abc import Callable, Iterator
from datetime import timedelta
from statistics import mean

from tracker.services import milestones, rowing
from tracker.services.engine.base import Area, Confidence, Finding, Priority, Push
from tracker.services.engine.facts import Facts
from tracker.services.plan import WEEKDAYS

type Check = Callable[[Facts], Iterator[Finding]]
CHECKS: list[Check] = []


def check(func: Check) -> Check:
    CHECKS.append(func)
    return func


def kg(value: float) -> str:
    return f"{abs(value):.1f} kg"


# ── Weight ──────────────────────────────────────────────────────────────────


@check
def pace(f: Facts) -> Iterator[Finding]:
    if not (f.recent and f.month and f.limit):
        return
    both = f"{f.recent.per_week:+.2f} kg a week over 14 days and {f.month.per_week:+.2f} over 28."
    if f.resting:
        yield Finding("pace", Area.WEIGHT, both)
        return
    # A clear case needs both windows over the limit, the recent one even at its cautious end.
    if -f.recent.high > f.limit * 1.5 and -f.month.high > f.limit * 1.5 and not f.water_reasons:
        yield Finding(
            "very-fast",
            Area.WEIGHT,
            both,
            "Eat more for now, and talk to a doctor if you didn't intend to lose this fast.",
            "Losing well above 1.5% of body weight a week for a month deserves a check.",
            Priority.SAFETY,
            Push.EASE,
            Confidence.HIGH,
        )
    elif -f.recent.per_week > f.limit and -f.month.per_week > f.limit:
        if f.water_reasons:
            yield Finding(
                "fast-water",
                Area.WEIGHT,
                f"{both} That is above 1% a week, but {' and '.join(f.water_reasons)}, so part of it may be water.",
                confidence=Confidence.LOW,
            )
        else:
            yield Finding(
                "fast",
                Area.WEIGHT,
                f"{both} Both are above 1% of your weight ({f.limit:.1f} kg).",
                "You could eat a little more and lose nothing in the long run.",
                "Slower loss tends to keep more muscle, and protein helps with that.",
                Priority.IMPORTANT,
                Push.EASE,
                Confidence.HIGH if -f.recent.high > f.limit else Confidence.MEDIUM,
            )
    elif -f.month.per_week > f.limit >= -f.recent.per_week:
        yield Finding("slowing", Area.WEIGHT, f"{both} The quick part has settled into a sustainable pace.", good=True)
    elif f.month.high < 0:
        yield Finding("steady", Area.WEIGHT, f"{both} A steady, sustainable loss.", good=True)
    else:
        yield Finding("pace", Area.WEIGHT, both, confidence=Confidence.LOW)


@check
def plateau(f: Facts) -> Iterator[Finding]:
    rate = f.rate(21)
    if f.resting or not rate or f.o.to_go <= 1 or abs(rate.per_week) >= 0.12 or rate.margin > 0.5:
        return
    if any(f.plan.resting(f.end - timedelta(n)) for n in range(21)):
        return
    evidence = f"{rate.per_week:+.2f} kg a week over the last three weeks ({rate.points} weigh-ins)."
    waist = _waist_change(f)
    if waist is not None and waist <= -1:
        yield Finding(
            "plateau-waist",
            Area.WEIGHT,
            f"{evidence} But your waist is down {abs(waist):.0f} cm, so it isn't really a plateau.",
            good=True,
        )
    elif f.water_reasons:
        yield Finding(
            "plateau-water",
            Area.WEIGHT,
            f"{evidence} {f.water_reasons[0].capitalize()}, which can hide fat loss.",
            "Give it two more weeks before changing anything, and measure your waist.",
            priority=Priority.USEFUL,
            confidence=Confidence.LOW,
        )
    else:
        kept, answered, _ = f.fasts()
        hint = "One more planned fast kept" if answered >= 4 and kept / answered < 0.7 else "A slightly smaller lunch"
        yield Finding(
            "plateau",
            Area.WEIGHT,
            evidence,
            f"{hint} or a daily walk is usually enough to restart it.",
            "Plateaus of a few weeks are normal.",
            Priority.IMPORTANT,
            Push.MORE,
        )


@check
def regain(f: Facts) -> Iterator[Finding]:
    """Catches a slow rise early, against the lowest trend of the past four months."""
    window = [(d, v) for d, v in f.o.trend if (f.end - d).days <= 120]
    now = f.trend_at(f.end)
    if now is None or len(window) < 10 or f.water_reasons:
        return
    low_day, low = min(window, key=lambda p: p[1])
    rising = f.recent and f.recent.low > 0
    if now - low >= 1.5 and (f.end - low_day).days >= 14 and rising:
        yield Finding(
            "regain",
            Area.WEIGHT,
            f"The trend is {kg(now - low)} above its low of {low:.1f} on {low_day:%-d %B}.",
            "A good moment to pick up one habit again: whichever is easiest for you.",
            "Small regains are far easier to turn round than large ones.",
            Priority.IMPORTANT,
            Push.MORE,
        )


@check
def goal_position(f: Facts) -> Iterator[Finding]:
    if not f.goal or f.o.current is None or f.o.to_go == 0 or f.end < f.goal.start_date:
        return
    spike = f.start_spike
    if spike is not None and spike >= 1:
        yield Finding(
            "start-spike",
            Area.WEIGHT,
            f"Your start weight is {kg(spike)} above the average of the days around it, so progress since then "
            "looks larger than it is. You can change it in Plan.",
            confidence=Confidence.HIGH,
        )
    if f.resting or not f.o.required_week or not f.limit:
        return
    need = f.o.required_week
    if need > f.limit:
        yield Finding(
            "goal-steep",
            Area.AHEAD,
            f"Reaching it on time needs {need:.2f} kg a week, above 1% of your weight.",
            "Consider a later goal date. The weight matters more than the day.",
            "",
            Priority.IMPORTANT,
            Push.EASE,
            Confidence.HIGH,
        )
    elif f.recent and f.month:
        pace = -(f.recent.per_week + f.month.per_week) / 2
        if pace >= need:
            mid, low, high = f.o.expected or (None, None, None)
            caution = ""
            if mid is not None and mid > f.goal.target_kg + 0.5:
                caution = f" Early pace rarely lasts, so a cautious forecast for the date is {low} to {high} kg."
            yield Finding(
                "goal-ahead",
                Area.AHEAD,
                f"You need {need:.2f} kg a week and are losing about {pace:.2f}.{caution}",
                good=not caution,
            )
        elif pace < need * 0.6 and f.month.points >= 10:
            yield Finding(
                "goal-behind",
                Area.AHEAD,
                f"You need {need:.2f} kg a week and are losing about {max(0, pace):.2f}.",
                "Choose one: a small change you can keep, or a later date. Both are fine.",
                "",
                Priority.USEFUL,
                Push.MORE,
            )
    if f.best_stretch and need > f.best_stretch * 1.1:
        yield Finding(
            "goal-history",
            Area.AHEAD,
            f"The most you have kept up for twelve weeks is {f.best_stretch:.2f} kg a week, and this needs {need:.2f}.",
            confidence=Confidence.MEDIUM,
        )


@check
def next_milestone(f: Facts) -> Iterator[Finding]:
    ahead = milestones.upcoming(f.goal, f.o.current)
    if ahead and not f.resting:
        yield Finding("milestone", Area.AHEAD, f"Next milestone: {ahead.label}, {ahead.kg_away:.1f} kg away.")


@check
def wobble(f: Facts) -> Iterator[Finding]:
    if f.noise and f.noise >= 0.6:
        yield Finding(
            "noise",
            Area.DATA,
            f"Your weight wobbles by about {f.noise:.1f} kg around its trend, so a single "
            f"weigh-in within {2 * f.noise:.1f} kg of it means nothing.",
            confidence=Confidence.HIGH,
        )


def _waist_change(f: Facts) -> float | None:
    values = [(d.date, d.log.waist_cm) for d in f.days if d.log and d.log.waist_cm]
    if len(values) < 2 or (values[-1][0] - values[0][0]).days < 14:
        return None
    return values[-1][1] - values[0][1]


@check
def waist(f: Facts) -> Iterator[Finding]:
    change = _waist_change(f)
    if change is not None:
        word = "down" if change < 0 else "up"
        yield Finding(
            "waist", Area.WEIGHT, f"Waist {word} {abs(change):.1f} cm over your measurements.", good=change <= -1
        )
    elif f.water_reasons and f.o.to_go > 1 and not any(d.log and d.log.waist_cm for d in f.last(28)):
        yield Finding(
            "waist-start",
            Area.DATA,
            f"The scale is hard to read now because {f.water_reasons[0]}.",
            "Measure your waist once this week and again in two or three weeks.",
            "Waist is little affected by water, so it shows fat loss the scale hides.",
            Priority.USEFUL,
        )


# ── Energy and food ─────────────────────────────────────────────────────────


@check
def energy(f: Facts) -> Iterator[Finding]:
    if f.real_burn and f.intake:
        yield Finding(
            "burn",
            Area.ENERGY,
            f"Measured from your own data, you burn about {f.real_burn} kcal a day and eat about {f.intake}.",
            confidence=Confidence.MEDIUM,
        )
    elif f.deficit and f.deficit[1] > 0 and not f.resting:
        low, high = max(0, f.deficit[0]), f.deficit[1]
        note = " Part of it may be water, so the true figure is likely lower." if f.water_reasons else ""
        yield Finding(
            "deficit",
            Area.ENERGY,
            f"Your trend corresponds to a shortfall of {low} to {high} kcal a day.{note}",
            confidence=Confidence.LOW if f.water_reasons else Confidence.MEDIUM,
        )
    if f.intake and f.resting_kcal and f.intake < f.resting_kcal * 0.85:
        yield Finding(
            "low-intake",
            Area.ENERGY,
            f"You log about {f.intake} kcal a day; your body uses about {f.resting_kcal} at complete rest.",
            "Eat more on ordinary days, unless meals are going unlogged.",
            "Staying well below resting needs costs muscle and energy.",
            Priority.SAFETY,
            Push.EASE,
        )


@check
def protein(f: Facts) -> Iterator[Finding]:
    if not f.protein or not f.o.current:
        return
    grams, days = f.protein
    reference = min(f.o.current, f.goal.target_kg if f.goal else f.o.current)
    low, high = 1.2 * reference, 1.6 * reference
    evidence = f"About {grams:.0f} g a day over {days} fully logged days."
    if grams < low:
        yield Finding(
            "protein",
            Area.FOOD,
            evidence,
            f"Aim for roughly {low:.0f} to {high:.0f} g of protein a day.",
            "1.2 to 1.6 g per kilo of goal weight is a common range while losing weight and training.",
            Priority.USEFUL,
        )
    else:
        yield Finding("protein-ok", Area.FOOD, f"{evidence} That is in a good range.", good=True)


@check
def alcohol(f: Facts) -> Iterator[Finding]:
    known = [d.log.alcohol_units for d in f.last(14) if d.log and d.log.alcohol_units is not None]
    if len(known) < 5:
        return
    weekly = mean(known) * 7
    if weekly > 10:
        yield Finding(
            "alcohol",
            Area.FOOD,
            f"About {weekly:.0f} drinks a week on the days you noted.",
            "Two drink-free days more a week would be the easiest calories to leave out.",
            "A drink is typically 100 to 150 kcal.",
            Priority.USEFUL,
            Push.MORE,
        )


@check
def eating(f: Facts) -> Iterator[Finding]:
    known = [d for d in f.last(28) if d.log and d.log.ate]
    if len(known) < 12:
        return
    heavy = [d for d in known if d.log and d.log.ate == "heavy"]
    weekend = [d for d in heavy if d.date.isoweekday() >= 6]
    if len(heavy) >= 5 and len(weekend) >= len(heavy) * 0.7:
        yield Finding(
            "weekends",
            Area.FOOD,
            f"{len(weekend)} of your {len(heavy)} heavy days were at the weekend.",
            "Pick one weekend meal to enjoy fully and keep the others ordinary.",
            "",
            Priority.MINOR,
            Push.MORE,
        )
    after = [f.days[i + 1] for i, d in enumerate(f.days[:-1]) if d.fasted and f.days[i + 1].log]
    rebound = [d for d in after if d.log and d.log.ate == "heavy"]
    if len(after) >= 6 and len(rebound) >= len(after) * 0.5:
        yield Finding(
            "rebound",
            Area.FASTING,
            f"{len(rebound)} of the {len(after)} days after a fast were heavy ones.",
            "Try a bigger, protein-rich lunch on fasting days so the next day is easier.",
            "",
            Priority.USEFUL,
        )


# ── Fasting and gym ─────────────────────────────────────────────────────────


@check
def fasting(f: Facts) -> Iterator[Finding]:
    kept, answered, planned = f.fasts()
    if answered < 4:
        if planned >= 4 and not f.resting:
            yield Finding(
                "fasts-unknown",
                Area.DATA,
                f"{planned - answered} of {planned} planned fasts in four weeks are unanswered.",
            )
        return
    evidence = f"{kept} of {answered} answered fasts kept in four weeks."
    if kept / answered >= 0.8:
        yield Finding("fasts-good", Area.FASTING, evidence, good=True)
    by_day: dict[int, list[bool]] = {}
    for d in f.last(56):
        if d.planned_fast and d.log and d.log.fast:
            by_day.setdefault(d.date.isoweekday(), []).append(d.fasted)
    weak = [(n, v) for n, v in by_day.items() if len(v) >= 4 and sum(v) / len(v) <= 0.4]
    if weak and len(by_day) > 1:
        n, v = min(weak, key=lambda w: sum(w[1]) / len(w[1]))
        yield Finding(
            "fast-day",
            Area.FASTING,
            f"{WEEKDAYS[n - 1]} fasts worked {sum(v)} times out of {len(v)}.",
            f"Try moving the {WEEKDAYS[n - 1]} fast to another day.",
            "",
            Priority.USEFUL,
        )
    elif kept / answered < 0.5:
        yield Finding(
            "fasts-many",
            Area.FASTING,
            evidence,
            "Plan one fast fewer and keep it, rather than more and not.",
            "",
            Priority.USEFUL,
            Push.EASE,
        )


@check
def gym(f: Facts) -> Iterator[Finding]:
    weeks = f.tracked_weeks(4)
    # Partly logged weeks say little; only weeks with several diary days are judged.
    weeks = [w for w in weeks if sum(bool(d.log or d.meals or d.activities) for d in w) >= 4]
    planned = sum(d.planned_gym for w in weeks for d in w)
    done = sum(d.gym_done for w in weeks for d in w)
    if len(weeks) < 2 or planned < 4:
        return
    evidence = f"{done} classes of {planned} planned in {len(weeks)} logged weeks."
    if done >= planned * 0.8:
        yield Finding("gym-good", Area.GYM, evidence, good=True)
    elif done < planned * 0.5:
        yield Finding(
            "gym-fewer",
            Area.GYM,
            evidence,
            "If the gym days don't fit at the moment, plan fewer of them.",
            "",
            Priority.USEFUL,
            Push.EASE,
        )


# ── Rowing, load and recovery ───────────────────────────────────────────────


@check
def rows(f: Facts) -> Iterator[Finding]:
    weeks = f.tracked_weeks(4)
    if weeks:
        counts = [sum(d.row_done for d in w) for w in weeks]
        minutes = [f.minutes(w, "row") for w in weeks]
        if len(weeks) >= 2 and mean(counts[1:]) > 0 and any(counts):
            yield Finding(
                "row-habit",
                Area.ROWING,
                f"Rowed on {counts[0]} days this week ({minutes[0]:.0f} min), against "
                f"{mean(counts[1:]):.0f} days usually ({mean(minutes[1:]):.0f} min).",
                good=counts[0] >= 5 and counts[0] >= mean(counts[1:]),
            )
        elif counts[0]:
            yield Finding("row-habit", Area.ROWING, f"Rowed on {counts[0]} days this week, {minutes[0]:.0f} min.")
    advice = rowing.advise(f.owner, f.end)
    if not advice or f.comeback:
        return
    if advice.kind in (rowing.UP, rowing.EASE):
        sample = f" For example: {advice.try_these[0].name}." if advice.try_these else ""
        up = advice.kind == rowing.UP
        yield Finding(
            "row-up" if up else "row-ease",
            Area.ROWING,
            advice.why,
            f"{advice.title}.{sample}",
            "",
            Priority.USEFUL if up else Priority.IMPORTANT,
            Push.MORE if up else Push.EASE,
        )
    else:
        yield Finding("row-level", Area.ROWING, f"{advice.title}. {advice.why}")


@check
def load(f: Facts) -> Iterator[Finding]:
    this, usual = f.minutes(f.last(7)), f.minutes(f.last(28, 7)) / 4
    if usual >= 60 and this >= usual * 1.5 and len(f.tracked_weeks(5)) >= 4:
        yield Finding(
            "load-jump",
            Area.LOAD,
            f"{this:.0f} minutes of training this week against a usual {usual:.0f}.",
            "Keep next week similar, to let your body catch up.",
            "",
            Priority.IMPORTANT,
            Push.EASE,
        )
    acute, chronic = f.load(f.last(7)), f.load(f.last(28, 7))
    if acute and chronic and this < usual * 1.5 and acute >= chronic / 4 * 1.5:
        yield Finding(
            "load-effort",
            Area.LOAD,
            "Not more minutes, but noticeably harder ones than in the last four weeks.",
            "Make the next couple of sessions easy ones.",
            "",
            Priority.USEFUL,
            Push.EASE,
        )
    streak = 0
    for d in reversed(f.days):
        if not d.activities:
            break
        streak += 1
    if streak >= 14:
        yield Finding(
            "rest-day",
            Area.LOAD,
            f"{streak} days in a row with training.",
            "Take one complete rest day this week.",
            "Rest is when training turns into fitness.",
            Priority.USEFUL,
            Push.EASE,
        )


@check
def recovery(f: Facts) -> Iterator[Finding]:
    sleep, feel, hunger = f.scores("sleep_h"), f.scores("energy"), f.scores("hunger")
    fast = bool(f.recent and f.limit and -f.recent.per_week > f.limit)
    if feel is not None and feel <= 2.2:
        cause = " while losing quickly" if fast else ""
        yield Finding(
            "tired",
            Area.RECOVERY,
            f"Energy averages {feel:.1f} out of 5 over two weeks{cause}.",
            "Make this an easy week, and eat a bit more on training days." if fast else "Make this an easy week.",
            "If tiredness lasts or you feel dizzy or unwell, see a doctor.",
            Priority.SAFETY if fast else Priority.IMPORTANT,
            Push.EASE,
        )
    if sleep is not None and sleep < 6.5:
        yield Finding(
            "sleep",
            Area.RECOVERY,
            f"About {sleep:.1f} hours of sleep a night.",
            "An extra half hour of sleep may help more than an extra session.",
            "Short sleep tends to increase hunger.",
            Priority.USEFUL,
            Push.EASE,
        )
    if hunger is not None and hunger >= 4.2:
        yield Finding(
            "hungry",
            Area.RECOVERY,
            f"Hunger averages {hunger:.1f} out of 5.",
            "Add protein and vegetables before cutting anything else.",
            "",
            Priority.USEFUL,
            Push.EASE,
        )


@check
def coincidence_of_strain(f: Facts) -> Iterator[Finding]:
    """Several mild signs together mean more than any one of them."""
    signs = []
    if f.recent and f.limit and -f.recent.per_week > f.limit and not f.water_reasons:
        signs.append("losing above 1% a week")
    if (e := f.scores("energy")) is not None and e < 3:
        signs.append("energy below average")
    if (s := f.scores("sleep_h")) is not None and s < 6.8:
        signs.append("short sleep")
    # Rowing effort is the workout's own difficulty, not how it felt, so only the other sessions say this.
    rated = [a.effort for d in f.last(10) for a in d.activities if a.effort and a.kind != "row"]
    if len(rated) >= 4 and mean(rated) >= 8:
        signs.append("sessions feeling hard")
    if len(signs) >= 3:
        yield Finding(
            "strain",
            Area.RECOVERY,
            f"Several signs at once: {', '.join(signs)}.",
            "Take a lighter week: one fast fewer, easy rows, and a normal dinner after the gym.",
            "",
            Priority.SAFETY,
            Push.EASE,
            Confidence.MEDIUM,
        )


# ── Looking ahead and data ──────────────────────────────────────────────────


@check
def coming(f: Facts) -> Iterator[Finding]:
    monday = f.end + timedelta(1)
    soon = [monday + timedelta(n) for n in range(7)]
    if f.comeback:
        yield Finding(
            "comeback",
            Area.AHEAD,
            "Weight after a trip is partly water and food, so the scale says little this week.",
            f"Ease back in after {f.comeback.name}: one fast, two gym classes, gentle rows.",
            "",
            Priority.IMPORTANT,
            Push.EASE,
            Confidence.HIGH,
        )
    for trip in (t for t in f.plan.trips if t.start in soon):
        yield Finding(
            "trip",
            Area.AHEAD,
            "Nothing is planned while you are away.",
            f"{trip.name} starts {trip.start:%A}.",
            "",
            Priority.IMPORTANT,
            confidence=Confidence.HIGH,
        )
    for phase in f.plan.phases:
        if not 0 < (phase.start_date - f.end).days <= 14:
            continue
        before = f.plan.phase(f.end)
        fasts = len(phase.fast_days) - (len(before.fast_days) if before else 0)
        gyms = len(phase.gym_days) - (len(before.gym_days) if before else 0)
        when = f"{phase.start_date:%A %-d %B}"
        if phase.maintenance:
            gap = f.worst_gap
            lesson = f" Your last long gap, {gap[0]:%B} to {gap[1]:%B}, ended {gap[2]:.1f} kg up." if gap else ""
            yield Finding(
                "holidays",
                Area.AHEAD,
                f"“{phase.name}” starts {when}.{lesson}",
                "Keep just one habit going through it: two weigh-ins a week is enough.",
                "",
                Priority.IMPORTANT,
                confidence=Confidence.HIGH,
            )
        elif before and (fasts > 0) + (gyms > 0) + before.maintenance >= 2:
            yield Finding(
                "ramp",
                Area.AHEAD,
                f"“{phase.name}” starts {when}, with several things increasing at once.",
                "Keep rows at your present level for its first two weeks, then move up.",
                "",
                Priority.IMPORTANT,
                Push.EASE,
                Confidence.HIGH,
            )
        else:
            yield Finding("phase", Area.AHEAD, f"“{phase.name}” starts {when}.")


@check
def data_quality(f: Facts) -> Iterator[Finding]:
    recent = [d for d in f.last(7) if d.weight]
    if len(recent) < 2 and not f.resting:
        yield Finding(
            "weigh-more",
            Area.DATA,
            f"{len(recent)} weigh-ins this week.",
            "Two or three weigh-ins a week keep the trend honest.",
            "",
            Priority.MINOR,
        )
    rated = [a for d in f.last(21) for a in d.activities if a.kind != "row"]
    if len(rated) >= 5 and sum(bool(a.effort) for a in rated) < len(rated) * 0.4:
        yield Finding(
            "rate",
            Area.DATA,
            "Most recent sessions have no effort rating.",
            "Tap how a session felt. It unlocks training-load advice.",
            "",
            Priority.MINOR,
        )
    diary = [d for d in f.last(14) if d.log or d.meals or d.activities]
    yield Finding("coverage", Area.DATA, f"You noted something besides weight on {len(diary)} of the last 14 days.")
