import io
import sqlite3
import zipfile
from datetime import date, timedelta

import pytest

from tracker.models import Activity, Goal, PlanPhase, Profile
from tracker.services import stats
from tracker.services.importers import ImportProblem, parse
from tracker.services.plan import Plan, clashes, goal_path

D = date(2030, 5, 15)


def line(n, per_day, step=1):
    return [(D - timedelta(i), 80 - per_day * i) for i in range(n, -1, -step)]


def test_trend_does_not_lag_a_steady_loss():
    points = [(D + timedelta(i), 80 - 0.15 * i) for i in range(40)]
    assert stats.trend(points)[-1][1] == pytest.approx(points[-1][1], abs=0.01)


def test_trend_smooths_a_spike():
    points = [(D + timedelta(i), 80.0 + (2 if i == 10 else 0)) for i in range(21)]
    assert stats.trend(points)[10][1] < 80.4


def test_trend_copes_with_few_points_and_long_gaps():
    assert stats.trend([]) == []
    assert stats.trend([(D, 80.0)]) == [(D, 80.0)]
    assert stats.trend([(D, 80.0), (D + timedelta(60), 70.0)])[-1][1] == 70.0


def test_rapid_early_loss_is_flagged_and_not_extrapolated():
    f = stats.fit([(D - timedelta(i), 80 + 0.2 * i) for i in range(20, -1, -1)], D)
    assert f and f.fast
    assert f.per_week == pytest.approx(-1.4)
    assert f.at(D + timedelta(70))[0] > 72.5


def test_fit_direction_and_arrival():
    f = stats.fit([(D - timedelta(i), 80 + 0.1 * i) for i in range(20, -1, -1)], D)
    assert f is not None
    assert f.per_week == pytest.approx(-0.7)
    assert 79.4 <= f.at(D + timedelta(10))[0] <= 79.6  # half of the recent pace
    assert f.days_to(79) in (20, 21)
    assert f.days_to(81) == 0


@pytest.mark.parametrize("points", [[], line(3, 0.1), line(8, 0.1), line(28, 0.1, step=14)])
def test_fit_refuses_thin_data(points):
    assert stats.fit(points, D) is None


def test_old_weighins_are_not_used_for_projection():
    assert stats.fit([(d - timedelta(60), kg) for d, kg in line(20, 0.1)], D) is None


def test_gaining_never_predicts_arrival():
    f = stats.fit([(D - timedelta(i), 80 - 0.1 * i) for i in range(20, -1, -1)], D)
    assert f and f.days_to(70) is None


def test_resting_kcal_is_mifflin():
    p = Profile(height_cm=180, birth_date=date(1990, 5, 16), sex="m")
    assert stats.age(p, D) == 39
    assert stats.resting_kcal(p, 80, D) == (800 + 1125 - 195 + 5)


def test_activity_without_minutes_is_unknown():
    assert stats.activity_kcal(Activity(kind="gym"), 80) is None
    assert stats.activity_kcal(Activity(kind="gym", minutes=60), 80) == 400


def test_path_is_flat_in_maintenance_and_lands_on_target(user):
    PlanPhase.objects.create(owner=user, name="Rest", start_date=date(2030, 6, 1), maintenance=True)
    PlanPhase.objects.create(owner=user, name="Go", start_date=date(2030, 6, 11))
    path = dict(goal_path(Goal.objects.get(owner=user), Plan(user)))
    assert path[date(2030, 6, 2)] == path[date(2030, 6, 11)]
    assert path[date(2030, 8, 1)] == pytest.approx(64, abs=0.02)


def test_goal_entirely_in_maintenance_has_no_path(user):
    PlanPhase.objects.all().update(maintenance=True)
    assert goal_path(Goal.objects.get(owner=user), Plan(user)) == []


def test_phases_apply_from_their_date(user):
    PlanPhase.objects.create(owner=user, name="New", start_date=date(2030, 5, 19), fast_days=[7], gym_days=[1])
    plan = Plan(user)
    assert plan.on(date(2030, 5, 13)).fast
    assert plan.on(date(2030, 5, 19)).fast
    assert plan.on(date(2030, 5, 20)).gym
    assert not plan.on(date(2030, 5, 20)).fast
    assert plan.on(date(2030, 4, 1)).phase is None


def test_fast_on_gym_day_is_flagged():
    assert clashes(PlanPhase(fast_days=[1, 2], gym_days=[2])) == ["Tue"]
    assert clashes(PlanPhase(fast_days=[7, 2, 4], gym_days=[1, 3, 5])) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Date;Weight\n2030-05-01;70,5\n2030-05-02;70.1 kg\n", [(date(2030, 5, 1), 70.5), (date(2030, 5, 2), 70.1)]),
        ("25/04/2030,71\n26/04/2030,70.8", [(date(2030, 4, 25), 71.0), (date(2030, 4, 26), 70.8)]),
        ("04/25/30\t71.2", [(date(2030, 4, 25), 71.2)]),
        ("Date;BMI;Weight\n01.05.2030 07:30;24.1;70.5", [(date(2030, 5, 1), 70.5)]),
        ("Fecha;Peso (kg)\n01/05/2030;70,5", [(date(2030, 5, 1), 70.5)]),
    ],
)
def test_delimited_import(text, expected):
    assert parse(text.encode()).rows == expected


def test_import_warns_about_ambiguous_dates_and_accepts_override():
    data = b"01/02/2030;70"
    assert parse(data).notes
    assert parse(data, "mdy").rows[0][0] == date(2030, 1, 2)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"hello",
        b"Date;lbs\n2030-01-01;170",
        b"13/01/2030;70\n01/13/2030;70",
        b"PK\x03\x04broken",
        b"SQLite format 3\x00broken",
    ],
)
def test_bad_imports_explain_themselves(data):
    with pytest.raises(ImportProblem):
        parse(data)


def test_utf16_and_bad_rows():
    result = parse("Date;Weight\n2030-05-01;70,5\n2030-02-31;70\n2030-05-03;900".encode("utf-16"))
    assert len(result.rows) == 1
    assert result.skipped == 3


def test_health_connect_zip(tmp_path):
    path = tmp_path / "health_connect_export.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE weight_record_table (time INTEGER, zone_offset INTEGER, weight REAL)")
    # 23:30 UTC on 30 April is already 1 May two hours east.
    db.execute("INSERT INTO weight_record_table VALUES (1903822200000, 7200, 70500)")
    db.commit()
    db.close()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.write(path, path.name)
    assert parse(buffer.getvalue()).rows == [(date(2030, 5, 1), 70.5)]


def test_monitor_your_weight_export():
    text = (
        "Start Weight: 75.0; Start Date: Mar 01, 2030;\nTarget Weight: 65.0; Target Date: Aug 01, 2030\n\n"
        "74.0; Mar 13, 2030 07:51; \n73.9; Mar 14, 2030 21:10; after dinner\n73.1; Mar 14, 2030 07:18;80\n"
    )
    result = parse(text.encode())
    assert result.rows == [(date(2030, 3, 13), 74.0), (date(2030, 3, 14), 73.1)]
    assert "1 days had several" in result.notes[0]


def test_twelve_hour_clock_keeps_the_morning_weight():
    assert parse(b"70; Mar 1, 2030 12:30 PM;\n69; Mar 1, 2030 08:00 AM;").rows == [(date(2030, 3, 1), 69.0)]


def test_arrival_skips_maintenance(user):
    PlanPhase.objects.create(owner=user, name="Rest", start_date=D + timedelta(5), maintenance=True)
    assert Plan(user).after_active_days(D, 10) is None
    PlanPhase.objects.create(owner=user, name="Go", start_date=D + timedelta(12))
    assert Plan(user).after_active_days(D, 10) == D + timedelta(17)
