"""Single weigh-ins explained, and forecasts replayed without hindsight."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import time_machine

from tests.conftest import TODAY
from tracker.models import DayLog, PlanPhase, Trip, WeightEntry
from tracker.services import hindsight, overview, swing
from tracker.services.history import Recorder, as_of, undo


def weigh(owner, values, end=TODAY):
    days = len(values)
    WeightEntry.objects.bulk_create(
        WeightEntry(owner=owner, date=end - timedelta(days - 1 - n), kg=kg)
        for n, kg in enumerate(values)
        if kg is not None
    )


def why(owner, day=TODAY):
    found = swing.explain(owner, day)
    assert found
    return found


def falling(n):
    return [round(80 - i * 0.05 + (0.4 if i % 2 else 0), 2) for i in range(n)]


def at(day, hour=12):
    return time_machine.travel(datetime(day.year, day.month, day.day, hour, tzinfo=ZoneInfo("Europe/Madrid")))


# ── Swing ───────────────────────────────────────────────────────────────────


def test_no_weigh_in_means_no_explanation(user):
    assert swing.explain(user, TODAY) is None
    weigh(user, [70.0], end=TODAY - timedelta(1))
    assert swing.explain(user, TODAY) is None


def test_first_weigh_in_and_long_gap_are_not_judged(user, web):
    weigh(user, [70.0, *[None] * 8, 71.0])
    assert why(user, TODAY - timedelta(9)).change is None
    s = why(user)
    assert (s.gap, s.size, s.usual) == (9, "unknown", None)
    assert "too long ago" in web.get(f"/trends/weigh-in/{TODAY}/").text


def test_too_little_history_gives_no_verdict(user, web):
    weigh(user, falling(10))
    assert why(user).size == "unknown"
    text = web.get(f"/trends/weigh-in/{TODAY}/").text
    assert "Not enough earlier" in text and "usual swing, so" not in text


def test_sizes_come_from_own_changes(user):
    for last, size in ((80.3, "usual"), (80.1, "usual"), (82.0, "rare"), (78.0, "rare")):
        WeightEntry.objects.all().delete()
        weigh(user, [80 + (0.4 if n % 2 else 0) for n in range(30)] + [last])
        assert why(user).size == size, last


def test_the_weigh_in_itself_never_widens_its_own_yardstick(user):
    weigh(user, [80.0] * 30 + [85.0])
    assert why(user).usual == 0


def test_later_weigh_ins_change_nothing(user):
    weigh(user, falling(40), end=TODAY - timedelta(20))
    day = TODAY - timedelta(25)
    before = why(user, day)
    weigh(user, [60.0] * 20)
    assert why(user, day) == before


def test_gaps_are_compared_with_equal_gaps(user):
    values = [round(80 + (n % 4) * 0.5, 1) for n in range(40)]
    weigh(user, [*values, None, 80.0])
    s = why(user)
    assert s.gap == 2 and s.usual == 1.0 and s.kcal is None


def test_kcal_only_for_one_day_changes_worth_mentioning(user):
    weigh(user, [80.0] * 20 + [81.0])
    assert why(user).kcal == 7700
    assert why(user, TODAY - timedelta(1)).kcal is None


def test_notes_only_when_they_point_the_same_way(user):
    weigh(user, [80.0] * 20 + [79.0])
    DayLog.objects.create(owner=user, date=TODAY - timedelta(1), fast="yes", note="secret", private=True)
    assert len(why(user).notes) == 1
    assert "secret" not in str(why(user))
    WeightEntry.objects.filter(date=TODAY).update(kg=81)
    assert why(user).notes == []


def test_day_screen_explains_only_days_with_a_weigh_in(user, web):
    weigh(user, falling(30), end=TODAY - timedelta(1))
    assert 'class="swing' not in web.get(f"/day/{TODAY}/").text
    assert 'class="swing' in web.get(f"/day/{TODAY - timedelta(1)}/").text


def test_saving_a_weight_answers_with_its_explanation(user, act):
    weigh(user, falling(30), end=TODAY - timedelta(1))
    assert "since" in act("weight", kg="79").text


def test_explanation_is_private_and_strict(user, client, web, other):
    weigh(user, falling(30))
    assert web.get("/trends/weigh-in/nope/").status_code == 404
    assert web.get("/trends/weigh-in/2030-01-01/").status_code == 404
    client.force_login(other)
    assert client.get(f"/trends/weigh-in/{TODAY}/").status_code == 404


# ── The plan as it was ──────────────────────────────────────────────────────


def test_records_as_they_stood(user):
    trip = Trip(owner=user, name="Coast", start=TODAY, end=TODAY + timedelta(9))
    with at(date(2030, 4, 1)):
        Recorder(user, "Add").save(trip)
    with at(date(2030, 4, 10)):
        trip.name = "Hills"
        Recorder(user, "Edit").save(trip)
    with at(date(2030, 4, 20)):
        Recorder(user, "Remove").delete(Trip.objects.get())
    past = as_of(user, Trip)
    seen = {d: [t.name for t in past.at(date(2030, *d))] for d in ((3, 31), (4, 1), (4, 9), (4, 10), (4, 19), (4, 20))}
    assert list(seen.values()) == [[], ["Coast"], ["Coast"], ["Hills"], ["Hills"], []]
    assert not Trip.objects.exists()  # reading the past restores nothing


def test_undone_changes_never_happened(user):
    rec = Recorder(user, "Add")
    with at(date(2030, 4, 1)):
        rec.save(Trip(owner=user, name="Coast", start=TODAY, end=TODAY))
    undo(user, rec.batch)
    assert as_of(user, Trip).at(TODAY) == []


def test_records_without_history_always_count_and_stay_private(user, other):
    Trip.objects.create(owner=other, name="Theirs", start=TODAY, end=TODAY)
    assert as_of(user, Trip).at(date(2000, 1, 1)) == []
    assert [p.name for p in as_of(user, PlanPhase).at(date(2000, 1, 1))] == ["Base"]


# ── Time machine ────────────────────────────────────────────────────────────


def test_matches_what_the_screens_say_today(user):
    weigh(user, falling(60))
    latest, o = hindsight.build(user, TODAY).snapshots[-1], overview.build(user, TODAY)
    assert o.fit
    assert latest.day == TODAY and latest.now == round(o.fit.now_kg, 1)
    assert latest.ahead[4] == o.fit.at(TODAY + timedelta(28), 28)


def test_past_forecasts_ignore_later_weigh_ins(user):
    weigh(user, falling(60), end=TODAY - timedelta(30))
    cut = TODAY - timedelta(30)
    before = hindsight.build(user, cut).snapshots
    weigh(user, [60.0] * 30)
    after = [s for s in hindsight.build(user, TODAY).snapshots if s.day <= cut]
    assert after == before and before


def test_a_trip_counts_only_once_it_was_known(user):
    weigh(user, falling(60))
    trip = Trip(owner=user, name="Coast", start=TODAY - timedelta(10), end=TODAY + timedelta(40), comeback=False)
    with at(TODAY - timedelta(5)):
        Recorder(user, "Add").save(trip)
    shots = {s.day: s for s in hindsight.build(user, TODAY).snapshots}
    unaware, aware = shots[TODAY - timedelta(6)], shots[TODAY - timedelta(5)]
    assert unaware.ahead[4][0] < unaware.ahead[0][0]
    assert aware.ahead[4] == aware.ahead[0]


def test_steady_loss_scores_well_and_future_is_not_scored(user):
    weigh(user, falling(100))
    past = hindsight.build(user, TODAY)
    assert [s.weeks for s in past.scores] == [1, 2, 4, 8]  # 16 weeks has no outcomes yet
    for s in past.scores:
        assert 0 <= s.caught <= 100 and s.miss <= s.still


def test_gaps_have_no_outcome():
    trend = {date(2030, 1, 1): 80.0, date(2030, 1, 20): 78.0}
    assert hindsight.outcome(trend, date(2030, 1, 4)) == 80.0
    assert hindsight.outcome(trend, date(2030, 1, 10)) is None


def test_years_of_data_stay_small(user):
    weigh(user, falling(1500))
    past = hindsight.build(user, TODAY)
    assert 300 < len(past.snapshots) <= hindsight.MAX_SNAPSHOTS and past.snapshots[-1].day == TODAY


def test_screens_with_and_without_data(user, web, client, other):
    assert "at least 5 weigh-ins" in web.get("/trends/then/").text
    assert web.get("/trends/then/data/").json()["snapshots"] == []
    weigh(user, falling(60))
    page = web.get("/trends/then/")
    assert "How good is it really?" in page.text and "then.js" in page.text
    got = web.get("/trends/then/data/").json()
    assert len(got["snapshots"][0][2]) == hindsight.WEEKS + 1
    client.force_login(other)
    assert client.get("/trends/then/data/").json()["weights"] == []
    client.logout()
    assert client.get("/trends/then/data/").status_code == 302
