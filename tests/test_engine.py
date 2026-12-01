"""Scenarios for the recommendation engine. All people and numbers here are invented."""

import random
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise

import pytest

from tests.conftest import TODAY
from tests.test_life import MONDAY, busy, rows, send  # noqa: F401
from tracker.models import Activity, Advice, DayLog, Goal, Marker, Meal, PlanPhase, Trip, WeightEntry
from tracker.services import stats
from tracker.services.engine import arbiter, checks, facts, patterns
from tracker.services.engine.base import Priority, Push

END = TODAY


@pytest.fixture
def me(user):
    Goal.objects.update(start_date=date(2030, 1, 1), start_kg=80, target_kg=62, target_date=date(2030, 12, 1))
    PlanPhase.objects.update(start_date=date(2030, 1, 1))
    return user


def weigh(user, per_week, days=90, end=END, kg=72.0, every=1):
    for n in range(0, days, every):
        WeightEntry.objects.create(owner=user, date=end - timedelta(n), kg=round(kg - per_week * n / 7, 2))


def log(user, n, **fields):
    DayLog.objects.update_or_create(owner=user, date=END - timedelta(n), defaults=fields)


def found(user, end=END):
    f = facts.gather(user, end)
    return {x.key: x for check in checks.CHECKS for x in check(f)}


def keys(user, end=END):
    return [x.key for x in arbiter.judge(facts.gather(user, end)).suggestions]


# ── Pace ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("per_week", "key"), [(-0.5, "steady"), (-0.9, "fast"), (-1.4, "very-fast"), (0.0, "pace")])
def test_pace_bands(me, per_week, key):
    weigh(me, per_week)
    assert key in found(me)


def test_fast_month_that_has_slowed_is_not_a_warning(me):
    weigh(me, -0.5, days=14)
    weigh(me, -1.6, days=40, end=END - timedelta(14), kg=73)
    result = found(me)
    assert "slowing" in result
    assert "fast" not in result


def test_creatine_and_restarts_explain_fast_loss_instead_of_warning(me):
    weigh(me, -0.9)
    Marker.objects.create(owner=me, date=END - timedelta(20), label="Creatine")
    assert "fast-water" in found(me)
    assert "fast" not in keys(me)
    Marker.objects.all().delete()
    assert "fast" in keys(me)


def test_restart_after_a_gap_is_recognised(me):
    weigh(me, -0.9, days=28)
    WeightEntry.objects.create(owner=me, date=END - timedelta(60), kg=74)
    assert "you restarted recently" in facts.gather(me, END).water_reasons


def test_goal_is_not_judged_before_it_starts(me):
    Goal.objects.update(start_date=END + timedelta(10), target_date=END + timedelta(30))
    weigh(me, -0.5)
    assert not {"goal-steep", "goal-ahead", "goal-behind"} & set(found(me))


def test_one_heavy_week_does_not_make_a_trend(me):
    weigh(me, -0.5, days=8)
    assert not {"fast", "very-fast", "steady"} & set(found(me))


def test_plateau_needs_three_quiet_weeks_and_respects_the_waist(me):
    weigh(me, 0.0)
    assert "plateau" in keys(me)
    log(me, 30, waist_cm=95)
    log(me, 1, waist_cm=92)
    assert "plateau-waist" in found(me)
    assert "plateau" not in keys(me)


def test_regain_is_caught_early_but_not_from_noise(me):
    weigh(me, 0.5, days=42)
    weigh(me, -0.5, days=60, end=END - timedelta(42), kg=69)
    assert "regain" in found(me)
    WeightEntry.objects.all().delete()
    weigh(me, -0.2)
    WeightEntry.objects.filter(date=END).update(kg=75)
    assert "regain" not in found(me)


def test_start_spike_is_pointed_out(me):
    Goal.objects.update(start_date=END - timedelta(20), start_kg=76)
    weigh(me, -0.5)
    assert "start-spike" in found(me)


def test_steep_goal_suggests_a_later_date_not_more_effort(me):
    Goal.objects.update(target_date=END + timedelta(30))
    weigh(me, -0.5)
    result = found(me)["goal-steep"]
    assert result.push == Push.EASE
    assert not any(x.push == Push.MORE for x in arbiter.judge(facts.gather(me, END)).suggestions)


# ── Food ────────────────────────────────────────────────────────────────────


def eat(user, days, kcal, protein):
    for n in range(days):
        for slot in ("breakfast", "lunch", "dinner"):
            Meal.objects.create(owner=user, date=END - timedelta(n), slot=slot, kcal=kcal, protein_g=protein)


def test_real_burn_comes_from_intake_and_trend(me):
    weigh(me, -0.5)
    eat(me, 14, 600, 25)
    f = facts.gather(me, END)
    assert f.intake == 1800
    assert f.real_burn == pytest.approx(1800 + 550, abs=15)
    assert "protein-ok" in found(me) or "protein" in found(me)


def test_partly_logged_food_is_never_taken_as_all_of_it(me):
    weigh(me, -0.5)
    for n in range(20):
        Meal.objects.create(owner=me, date=END - timedelta(n), slot="breakfast", kcal=300, protein_g=10)
    f = facts.gather(me, END)
    assert (f.intake, f.real_burn, f.protein) == (None, None, None)


def test_low_protein_and_very_low_intake(me):
    weigh(me, -0.5)
    eat(me, 14, 250, 10)
    result = found(me)
    assert result["low-intake"].priority == Priority.SAFETY
    assert "74 to 99 g" in result["protein"].action


# ── Fasting, gym, rowing, load ──────────────────────────────────────────────


def test_the_fast_day_that_does_not_work_is_named(me):
    for n in range(56):
        day = END - timedelta(n)
        if day.isoweekday() == 1:
            log(me, n, fast="yes")
        elif day.isoweekday() == 3:
            log(me, n, fast="no")
    assert "Wed fast to another day" in found(me)["fast-day"].action


def test_unanswered_fasts_are_not_failures(me):
    weigh(me, -0.5)
    result = found(me)
    assert "fasts-unknown" in result
    assert not {"fasts-many", "fast-day"} & set(result)


def test_load_jump_needs_a_known_baseline(me):
    for n in range(7):
        Activity.objects.create(owner=me, date=END - timedelta(n), kind="row", minutes=60)
    assert "load-jump" not in found(me)
    for n in range(7, 35):
        Activity.objects.create(owner=me, date=END - timedelta(n), kind="row", minutes=20)
    assert found(me)["load-jump"].push == Push.EASE
    assert "rest-day" in found(me)


def test_tired_and_losing_fast_is_a_safety_matter(me):
    weigh(me, -0.9)
    for n in range(10):
        log(me, n, energy=2)
    verdict = arbiter.judge(facts.gather(me, END))
    assert verdict.suggestions[0].key == "tired"
    assert "doctor" in verdict.suggestions[0].general


def test_several_mild_signs_add_up(me):
    weigh(me, -0.9)
    for n in range(10):
        log(me, n, energy=3 if n % 3 == 0 else 2.9 and 2, sleep_h=6.6)
        Activity.objects.create(owner=me, date=END - timedelta(n), kind="row", minutes=20, effort=8)
    assert "strain" in found(me)


def test_moving_up_a_level_is_withheld_while_easing(me):
    rows(me)
    assert "row-up" in keys(me)
    weigh(me, -0.9)
    assert "fast" in keys(me)
    assert "row-up" not in keys(me)


def test_holidays_bring_the_lesson_of_the_last_gap(me):
    PlanPhase.objects.create(owner=me, name="Break", start_date=END + timedelta(5), maintenance=True)
    weigh(me, -0.3, days=60, kg=72)
    weigh(me, -0.3, days=60, end=END - timedelta(120), kg=70)
    finding = found(me)["holidays"]
    assert "kg up" in finding.evidence
    assert "holidays" in keys(me)


def test_a_big_step_up_in_the_plan_is_softened(me):
    PlanPhase.objects.create(
        owner=me, name="More", start_date=END + timedelta(5), fast_days=[1, 3, 5], gym_days=[2, 4, 6]
    )
    assert "ramp" in keys(me)


# ── Arbiter ─────────────────────────────────────────────────────────────────


def test_not_for_me_mutes_for_eight_weeks_but_never_safety(me, web):
    weigh(me, 0.0)
    assert "plateau" in keys(me)
    web.post("/trends/mute/", {"key": "plateau", "week": str(END - timedelta(END.weekday()))})
    assert "plateau" not in keys(me)
    Advice.objects.update(muted_at=datetime(2030, 3, 1, tzinfo=UTC))
    assert "plateau" in keys(me)
    Advice.objects.create(owner=me, key="very-fast", week=END, muted_at=datetime.now(UTC))
    WeightEntry.objects.all().delete()
    weigh(me, -1.4)
    assert "very-fast" in keys(me)


def test_mute_can_be_reversed_and_is_private(me, web, client, other):
    weigh(me, 0.0)
    data = {"key": "plateau", "week": str(END - timedelta(END.weekday()))}
    web.post("/trends/mute/", data)
    client.force_login(other)
    client.post("/trends/mute/", data)
    assert Advice.objects.filter(muted_at__isnull=False).count() == 1
    client.force_login(me)
    web.post("/trends/mute/", data)
    assert "plateau" in keys(me)


def test_the_same_suggestion_is_not_repeated_three_weeks_running(me):
    weigh(me, 0.0)
    sunday = date(2030, 5, 12)
    for n in (1, 2):
        Advice.objects.create(owner=me, key="plateau", week=sunday - timedelta(6 + 7 * n), sent=True)
    verdict = arbiter.judge(facts.gather(me, sunday))
    assert "plateau" not in [x.key for x in verdict.suggestions]
    assert "plateau: said recently" in verdict.silent


def test_email_remembers_what_it_said_and_shows_the_full_picture(busy):  # noqa: F811
    from django.core import mail

    send()
    assert set(Advice.objects.values_list("sent", flat=True)) <= {True}
    body = mail.outbox[0].body
    assert "THE FULL PICTURE" in body
    assert "Not medical advice" in body


def test_resting_means_no_pushing(me):
    weigh(me, 0.0)
    Trip.objects.create(owner=me, name="Sea", start=END - timedelta(1), end=END + timedelta(3))
    assert not any(x.push == Push.MORE for x in arbiter.judge(facts.gather(me, END)).suggestions)


# ── Patterns ────────────────────────────────────────────────────────────────


def diary(user, effect, seed):
    rng = random.Random(seed)  # noqa: S311
    kg = 75.0
    for n in range(80, 0, -1):
        fasted = rng.random() < 0.5
        WeightEntry.objects.create(owner=user, date=END - timedelta(n), kg=round(kg, 2))
        log(user, n, fast="yes" if fasted else "no", ate=rng.choice(["light", "normal", "heavy"]))
        kg = 75 + rng.gauss(0, 0.3) + (kg - 75) * 0.2 + (effect if fasted else 0)


def test_a_real_pattern_is_found_and_called_water(me):
    diary(me, -0.7, 1)
    texts = [x.evidence for x in patterns.find(facts.gather(me, END))]
    assert any("After a fast" in t and "lower" in t and "water" in t for t in texts)


def test_random_data_rarely_yields_patterns(me):
    hits = 0
    for seed in range(20):
        WeightEntry.objects.all().delete()
        DayLog.objects.all().delete()
        diary(me, 0.0, seed)
        hits += bool(patterns.find(facts.gather(me, END)))
    assert hits <= 3  # about 5% is expected by design


def test_patterns_need_enough_of_both_kinds(me):
    for n in range(30):
        WeightEntry.objects.create(owner=me, date=END - timedelta(n), kg=70 + n % 2)
        log(me, n, fast="yes")
    assert patterns.find(facts.gather(me, END)) == []


# ── Projection ──────────────────────────────────────────────────────────────


def test_projection_is_cautious_and_slows_down():
    points = [(END - timedelta(n), 80 + 0.1 * n) for n in range(60, -1, -1)]
    fit = stats.fit(points, END)
    assert fit and fit.sustained == pytest.approx(-0.05)
    path = [fit.at(END + timedelta(30 * n)) for n in range(6)]
    drops = [a[0] - b[0] for a, b in pairwise(path)]
    assert drops[0] > drops[-1] > 0
    widths = [high - low for _, low, high in path]
    assert widths == sorted(widths)


def test_long_rate_starts_again_after_a_break():
    before = [(END - timedelta(n), 90 - 0.1 * n) for n in range(80, 55, -1)]
    after = [(END - timedelta(n), 80 + 0.1 * n) for n in range(30, -1, -1)]
    fit = stats.fit(before + after, END)
    assert fit and fit.long_per_day == pytest.approx(-0.1)


def test_unreachable_targets_have_no_date():
    fit = stats.fit([(END - timedelta(n), 80 + 0.01 * n) for n in range(27, -1, -1)], END)
    assert fit
    assert fit.days_to(60) is None


# ── Anything goes ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("seed", range(60))
def test_invariants_hold_for_any_diary(me, seed):
    rng = random.Random(seed)  # noqa: S311
    slope, level = rng.uniform(-2, 1), rng.uniform(55, 120)
    for n in range(100):
        day = END - timedelta(n)
        if rng.random() < 0.7:
            WeightEntry.objects.create(owner=me, date=day, kg=round(level - slope * n / 7 + rng.gauss(0, 0.6), 1))
        if rng.random() < 0.6:
            pick = lambda *o: rng.choice([*o, None])  # noqa: E731
            log(
                me,
                n,
                fast=rng.choice(["yes", "no", "partial", ""]),
                ate=rng.choice(["light", "heavy", "normal", ""]),
                energy=pick(1, 2, 3, 5),
                hunger=pick(1, 3, 5),
                sleep_h=pick(5, 7, 8),
                alcohol_units=pick(0, 2, 6),
                waist_cm=pick(80, 85),
            )
        if rng.random() < 0.5:
            Activity.objects.create(
                owner=me,
                date=day,
                kind=rng.choice(["row", "gym", "walk"]),
                minutes=rng.choice([20, 60, None]),
                effort=rng.choice([3, 6, 9, None]),
            )
        if rng.random() < 0.4:
            Meal.objects.create(
                owner=me,
                date=day,
                slot=rng.choice(["breakfast", "lunch", "dinner"]),
                kcal=rng.choice([200, 700, None]),
                protein_g=rng.choice([5, 40, None]),
            )
    if seed % 3 == 0:
        Trip.objects.create(
            owner=me, name="Away", start=END - timedelta(rng.randint(8, 30)), end=END - timedelta(rng.randint(0, 7))
        )
    verdict = arbiter.judge(facts.gather(me, END))
    said = verdict.suggestions
    assert len(said) <= arbiter.MAX_SUGGESTIONS
    assert len({x.key for x in said}) == len(said)
    strong_ease = any(x.push == Push.EASE and x.priority <= Priority.IMPORTANT for x in said)
    assert not (strong_ease and any(x.push == Push.MORE for x in said))
    assert [x.priority for x in said] == sorted(x.priority for x in said)
    for x in [*said, *verdict.keep, *verdict.noticed]:
        text = f"{x.evidence} {x.action} {x.general}".lower()
        assert x.evidence
        assert "none" not in text.split()
        assert "nan" not in text.split()
        for word in ("fail", "cheat", "burn off", "make up for", "lazy", "should have", "-0.0 "):
            assert word not in text
