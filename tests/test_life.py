from datetime import date, timedelta
from io import StringIO
from statistics import median
from typing import cast

import pytest
from django.core import mail
from django.core.mail import EmailMultiAlternatives
from django.core.management import CommandError, call_command

from tests.conftest import TODAY
from tracker.models import Activity, DayLog, Goal, Meal, PlanPhase, Preference, Trip, WeeklyEmail, WeightEntry
from tracker.services import milestones, overview, rawdata, report, rowing, workouts
from tracker.services.plan import Plan, goal_path

MONDAY = date(2030, 5, 6)
HX = {"HX-Request": "true"}


@pytest.fixture
def trip(user):
    return Trip.objects.create(owner=user, name="Alps", start=date(2030, 5, 6), end=date(2030, 5, 12))


def rows(user, n=6, level="beginner", hard=True, share=1.0):
    """Sessions of the level's hardest workout, or its gentlest."""
    options = sorted((w for w in workouts.library().values() if w.level == level), key=lambda w: w.difficulty)
    workout = options[-1] if hard else options[0]
    for i in range(n):
        Activity.objects.create(
            owner=user,
            date=TODAY - timedelta(i * 2),
            kind="row",
            level=level,
            title=workout.name,
            minutes=round(workout.minutes * share, 1),
            effort=workout.difficulty,
        )


# ── Trips ───────────────────────────────────────────────────────────────────


def test_nothing_is_planned_or_missing_on_a_trip(user, trip):
    PlanPhase.objects.update(breakfasts={"1": "Toast"})
    plan = Plan(user).on(MONDAY)
    assert (plan.fast, plan.gym, plan.breakfast, plan.trip) == (False, False, "", trip)
    assert not overview.days(user, MONDAY, MONDAY, TODAY)[0].blank
    assert Plan(user).on(date(2030, 4, 1)).phase is None


def test_goal_line_is_flat_during_a_trip_and_still_lands(user, trip):
    path = dict(goal_path(Goal.objects.get(), Plan(user)))
    assert path[trip.start] == path[trip.end + timedelta(1)]
    assert path[date(2030, 8, 1)] == pytest.approx(64, abs=0.02)


def test_goal_spent_entirely_away_is_survivable(user, web):
    Trip.objects.create(owner=user, name="World", start=date(2030, 4, 1), end=date(2031, 4, 1))
    for url in ("/", "/trends/", "/plan/", "/trends/data/?future=1", "/trends/week/"):
        assert web.get(url).status_code == 200


def test_trend_rate_restarts_after_a_long_trip(user, trip):
    for n in range(40):
        WeightEntry.objects.create(owner=user, date=TODAY - timedelta(n), kg=70)
    assert overview.build(user, TODAY).fit is None
    trip.delete()
    assert overview.build(user, TODAY).fit is not None


def test_trip_form_and_ownership(web, client, other):
    bad = web.post("/plan/trip/", {"name": "X", "start": "2030-06-02", "end": "2030-06-01"})
    assert b"before the first" in bad.content
    web.post("/plan/trip/", {"name": "Sea", "start": "2030-06-01", "end": "2030-06-09", "comeback": "on"})
    pk = Trip.objects.get().pk
    assert b"Sea" in web.get("/plan/").content
    client.force_login(other)
    assert client.get(f"/plan/trip/{pk}/").status_code == 404


@pytest.mark.parametrize(("started", "left"), [(3, 1), (0, 0)])
def test_coming_home_early(act, user, started, left):
    Trip.objects.create(owner=user, name="Sea", start=TODAY - timedelta(started), end=TODAY + timedelta(5))
    act("end_trip")
    assert Trip.objects.count() == left
    assert Plan(user).trip(TODAY) is None
    assert not left or Trip.objects.get().end == TODAY - timedelta(1)


# ── Comeback ────────────────────────────────────────────────────────────────


def test_first_week_back_is_easier_then_normal(user, trip):
    PlanPhase.objects.update(fast_days=[1, 3, 5], gym_days=[2, 4, 6])
    plan = Plan(user)
    week = [plan.on(trip.end + timedelta(n)) for n in range(1, 8)]
    assert [d.fast for d in week] == [True] + [False] * 6
    assert [i for i, d in enumerate(week) if d.gym] == [1, 3]
    assert plan.on(trip.end + timedelta(8)).fast


def test_short_trips_need_no_comeback(user):
    Trip.objects.create(owner=user, name="Weekend", start=date(2030, 5, 10), end=date(2030, 5, 12))
    assert Plan(user).comeback(date(2030, 5, 13)) is None


def test_comeback_can_be_skipped_and_undone(act, web, user, trip):
    assert b"Easing back in, day 3 of 7" in web.get("/").content
    act("skip_comeback")
    assert b"Easing back in" not in web.get("/").content
    assert Plan(user).on(TODAY).fast


# ── Cards ───────────────────────────────────────────────────────────────────


def cards(web, day):
    return web.get(f"/day/{day}/").context["cards"]


def test_fast_and_gym_cards_only_on_their_days(web, act):
    assert cards(web, TODAY) == {"dinner": True, "gym": False, "rowing": True}
    tuesday = TODAY - timedelta(1)
    assert cards(web, tuesday) == {"dinner": False, "gym": True, "rowing": True}
    act("fast", tuesday, value="yes")
    act("gym")
    assert cards(web, tuesday)["dinner"]
    assert cards(web, TODAY)["gym"]


def test_rowing_card_is_daily_except_on_trips(web, user):
    assert all(cards(web, TODAY - timedelta(n))["rowing"] for n in range(7))
    Trip.objects.create(owner=user, name="Sea", start=TODAY, end=TODAY)
    assert not cards(web, TODAY)["rowing"]


def test_unplanned_fast_and_gym_stay_reachable(web):
    page = web.get(f"/day/{date(2030, 5, 12)}/").content
    assert b"Skipped dinner" in page
    assert b"Gym class done" in page


def test_answered_cards_fold_unless_turned_off(act, web, user):
    assert "weight" in web.get("/").context["open"]
    act("weight", kg="70")
    assert "weight" not in web.get("/").context["open"]
    web.post("/more/settings/", {"hidden": ["rowing"]})
    assert "weight" in web.get("/").context["open"]
    assert "rowing" not in web.get("/").context["open"]


def test_effort_in_one_tap(act, web):
    act("activity", kind="gym", minutes="60")
    row = Activity.objects.get()
    assert b"Brutal" in web.get("/").content
    act("effort", pk=row.pk, value="8")
    act("effort", pk=row.pk, value="11")
    row.refresh_from_db()
    assert row.effort == 8
    assert b"Brutal" not in web.get("/").content


def test_rowing_difficulty_comes_from_the_workout(act, web):
    workout = workouts.library()["Intermediate - Two Tens"]
    act("activity", kind="row", workout=workout.name, effort="2")
    row = Activity.objects.get()
    assert (row.effort, row.level, row.minutes) == (workout.difficulty, "intermediate", workout.minutes)
    page = web.get("/").content.decode()
    assert f"difficulty {workout.difficulty}/10" in page
    assert "Brutal" not in page
    act("activity", pk=row.pk, kind="row", workout="", minutes="20", effort="9")
    row.refresh_from_db()
    assert row.effort is None


def test_workout_difficulty_spans_the_library_and_follows_the_levels():
    library = workouts.library().values()
    assert {w.difficulty for w in library} == set(range(1, 11))
    middle = [median(w.difficulty for w in library if w.level == lv) for lv in rowing.LEVELS]
    assert middle == sorted(middle) and len(set(middle)) == 3


# ── Rowing level ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("kwargs", "kind"),
    [
        ({}, rowing.UP),
        ({"n": 5}, rowing.MORE),
        ({"hard": False}, rowing.STAY),
        ({"share": 0.8}, rowing.STAY),
        ({"share": 0.4}, rowing.EASE),
        ({"level": "advanced"}, rowing.STAY),
    ],
)
def test_level_advice(user, kwargs, kind):
    rows(user, **kwargs)
    advice = rowing.advise(user, TODAY)
    assert advice and advice.kind == kind


def test_easy_workouts_alone_point_to_the_harder_ones(user):
    rows(user, hard=False)
    advice = rowing.advise(user, TODAY)
    assert advice and advice.title == "Try the harder beginner workouts"
    assert advice.try_these and all(w.level == "beginner" for w in advice.try_these)


def test_moving_up_offers_the_next_level_at_a_familiar_length(user):
    rows(user)
    advice = rowing.advise(user, TODAY)
    assert advice and {w.level for w in advice.try_these} == {"intermediate"}


def test_no_rowing_advice_without_rows_or_while_away(user):
    assert rowing.advise(user, TODAY) is None
    rows(user)
    Trip.objects.create(owner=user, name="Sea", start=TODAY, end=TODAY)
    assert rowing.advise(user, TODAY) is None


def test_comeback_beats_moving_up(user, trip):
    rows(user)
    advice = rowing.advise(user, TODAY)
    assert advice and advice.kind == rowing.EASE


# ── Milestones ──────────────────────────────────────────────────────────────


def test_milestones_use_the_trend_and_the_goal(user):
    goal = Goal.objects.get()
    start = goal.start_date
    line = [(start + timedelta(n), 70 - n * 0.25) for n in range(1, 25)]
    labels = [m.label for m in milestones.reached(goal, line)]
    assert labels == ["Goal reached", "Under 65 kg", "Three quarters of the way", "Halfway", "A quarter of the way"]
    assert milestones.reached(goal, [(start - timedelta(9), 60.0)]) == []
    ahead = milestones.upcoming(goal, 68)
    assert ahead and (ahead.label, ahead.kg_away) == ("Halfway", 1.0)
    assert milestones.upcoming(goal, 64) is None
    assert milestones.reached(None, line) == []


def test_lowest_of_the_year_needs_history(user):
    goal = Goal.objects.get()
    old = [(goal.start_date - timedelta(200), 75.0), (goal.start_date - timedelta(100), 72.0)]
    low = [m.label for m in milestones.reached(goal, [*old, (goal.start_date + timedelta(3), 69.9)])]
    assert low == ["Lowest trend in a year"]
    assert milestones.reached(goal, [(goal.start_date + timedelta(3), 69.9)]) == []


# ── Weekly recap ────────────────────────────────────────────────────────────


@pytest.fixture
def busy(user):
    Preference.objects.create(owner=user, weekly_email=True, email_address="ana@example.com")
    for n in range(14):
        day = MONDAY - timedelta(7) + timedelta(n)
        WeightEntry.objects.create(owner=user, date=day, kg=70 - n * 0.05)
    DayLog.objects.create(owner=user, date=MONDAY, fast="yes")
    Activity.objects.create(owner=user, date=MONDAY + timedelta(1), kind="gym", minutes=60)
    for n in (0, 0, 2):
        Activity.objects.create(owner=user, date=MONDAY + timedelta(n), kind="row", minutes=20)
    return user


def send(**options):
    out = StringIO()
    call_command("weekly_email", stdout=out, stderr=out, **options)
    return out.getvalue()


def test_report_counts_the_week(busy):
    r = report.build(busy, MONDAY)
    assert (r.weighins, r.fasts, r.fasts_planned, r.fasts_unknown) == (7, 1, 2, 1)
    assert (r.gym, r.gym_planned, r.rows, r.row_days, r.row_minutes) == (1, 2, 3, 2, 60)
    assert r.change == pytest.approx(-0.35, abs=0.1)
    assert r.headline.startswith("Trend down")
    assert len(r.suggestions) <= 3


def test_email_is_sent_once(busy):
    assert "sent" in send()
    assert "already" in send()
    message = mail.outbox[0]
    assert len(mail.outbox) == 1
    assert message.to == ["ana@example.com"]
    assert "6 May to 12 May" in message.subject
    assert "1 of 2 planned (1 not answered)" in message.body
    assert "Rowing: 2 days, 60 min" in message.body


def test_dry_run_sends_and_records_nothing(busy):
    assert "Weigh-ins: 7" in send(dry_run=True)
    assert not mail.outbox
    assert not WeeklyEmail.objects.exists()


def test_failed_email_can_be_retried(busy, monkeypatch):
    def boom(*args, **kwargs):
        raise OSError

    with monkeypatch.context() as patch:
        patch.setattr("tracker.management.commands.weekly_email.EmailMultiAlternatives.send", boom)
        with pytest.raises(CommandError):
            send()
    assert not WeeklyEmail.objects.exists()
    send()
    assert len(mail.outbox) == 1


def test_no_email_while_away_or_unused_or_not_asked_for(busy):
    trip = Trip.objects.create(owner=busy, name="Sea", start=MONDAY, end=MONDAY + timedelta(6))
    assert "away" in send()
    trip.delete()
    assert "nothing logged" in send(week=date(2030, 1, 7))
    Preference.objects.update(weekly_email=False)
    assert send() == ""
    assert not mail.outbox


def test_email_escapes_what_was_typed(busy):
    Trip.objects.create(owner=busy, name="<b>Sea</b>", start=TODAY - timedelta(2), end=TODAY + timedelta(9))
    send()
    html = str(cast(EmailMultiAlternatives, mail.outbox[0]).alternatives[0][0])
    assert "<b>Sea" not in html
    assert "<b>Sea</b> starts Monday" in mail.outbox[0].body


def test_email_carries_the_raw_week(busy):
    DayLog.objects.filter(date=MONDAY).update(sleep_h=7.5, mood=4, note="Long   day\nat work")
    Meal.objects.create(owner=busy, date=MONDAY, slot="lunch", text="Lentils", kcal=550, protein_g=28)
    send()
    body = mail.outbox[0].body
    raw = body[body.index("RAW DATA") :]
    assert "## Mon 6 May, planned: fast" in raw
    assert "fast: fasted; sleep 7.5 h; mood 4/5" in raw
    assert "note: Long day at work" in raw
    assert 'meal: lunch, "Lentils", 550 kcal, 28 g protein' in raw
    assert "exercise: gym, 60 min" in raw
    assert raw.count("weight: ") == 7
    assert "## Sun 12 May" in raw
    html = str(cast(EmailMultiAlternatives, mail.outbox[0]).alternatives[0][0])
    assert "Lentils" in html


def test_raw_data_leaves_out_private_entries(busy):
    DayLog.objects.filter(date=MONDAY).update(note="Secret note", private=True)
    Meal.objects.create(owner=busy, date=MONDAY, slot="dinner", text="Secret cake", private=True)
    Meal.objects.create(owner=busy, date=MONDAY, slot="lunch", text="Soup")
    raw = rawdata.week(busy, MONDAY)
    assert "Secret" not in raw
    assert "day log: marked private, left out" in raw
    assert "1 private meal left out" in raw
    assert "Soup" in raw


def test_raw_data_says_unlogged_days_are_unknown(user):
    raw = rawdata.week(user, MONDAY)
    assert raw.count("nothing logged") == 7
    assert "unknown, not missed" in raw


def test_week_page_matches_and_refuses_the_future(busy, web):
    web.force_login(busy)
    page = web.get(f"/trends/week/{MONDAY}/").content
    assert b"rowing on 2 days" in page
    assert b"Copy raw data" in page and b"## Mon 6 May, planned" in page
    assert web.get("/trends/week/2031-01-06/").status_code == 404


def test_settings_need_an_address_for_email(web):
    assert b"Where should it go" in web.post("/more/settings/", {"weekly_email": "on"}).content
    web.post("/more/settings/", {"quiet": "on", "weekly_email": "on", "email_address": "a@example.com"})
    assert Preference.objects.get().weekly_email


@pytest.mark.parametrize("phrase", ["fail", "cheat", "burn off", "make up for", "missed"])
def test_tone(busy, phrase):
    Trip.objects.create(owner=busy, name="Sea", start=MONDAY - timedelta(20), end=MONDAY - timedelta(10))
    rows(busy, share=0.4)
    text = " ".join(f"{s.text} {s.why}" for s in report.build(busy, MONDAY + timedelta(7)).suggestions)
    assert phrase not in text.lower()


def test_weighins_alone_never_mean_the_gym_was_skipped(user):
    for n in range(28):
        WeightEntry.objects.create(owner=user, date=TODAY - timedelta(n), kg=70, source="import")
    r = report.build(user, MONDAY)
    assert (r.gym_planned, r.training_known) == (0, False)
    assert not any("gym" in s.text for s in r.suggestions)


def test_gym_suggestion_needs_two_weeks_of_logged_training(user):
    for n in range(14):
        day = MONDAY - timedelta(7) + timedelta(n)
        Activity.objects.create(owner=user, date=day, kind="row", minutes=20)
    PlanPhase.objects.update(start_date=date(2030, 4, 1))
    texts = [s.text for s in report.build(user, MONDAY).suggestions]
    assert any("plan fewer" in text for text in texts)
    for day in (1, 3, -6):
        Activity.objects.create(owner=user, date=MONDAY + timedelta(day), kind="gym", minutes=60)
    texts = [s.text for s in report.build(user, MONDAY).suggestions]
    assert not any("plan fewer" in text for text in texts)


def test_an_unlogged_week_reads_as_unknown(user, web):
    Preference.objects.create(owner=user, weekly_email=True, email_address="ana@example.com")
    for n in range(7):
        WeightEntry.objects.create(owner=user, date=MONDAY + timedelta(n), kg=70)
    text = send(dry_run=True)
    for line in ("Fasts: not answered", "Gym: not logged", "Rowing: not logged"):
        assert line in text
    DayLog.objects.create(owner=user, date=MONDAY, fast="no")
    assert "Fasts: 0 of 2 planned (1 not answered)" in send(dry_run=True)
    web.force_login(user)
    assert web.get(f"/trends/week/{MONDAY}/").status_code == 200
