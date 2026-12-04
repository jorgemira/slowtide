import gzip
import io
import json
import os
import re
import sqlite3
import subprocess
import uuid
import zipfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection

from tests.conftest import TODAY
from tracker.management.commands.update_workouts import seconds
from tracker.models import (
    Activity,
    Change,
    DayLog,
    Goal,
    Marker,
    Meal,
    PlanPhase,
    ProcessedOperation,
    SavedMeal,
    WeightEntry,
)
from tracker.services import workouts

YESTERDAY = TODAY - timedelta(1)


@pytest.mark.parametrize(
    "url",
    [
        "/",
        f"/day/{YESTERDAY}/",
        "/day/2031-01-01/",
        "/calendar/",
        "/calendar/2030-02/",
        "/trends/",
        "/trends/data/?days=0&future=1",
        "/plan/",
        "/plan/phase/",
        "/more/",
        "/more/import/",
        "/more/history/",
        "/more/export/",
        "/api/v1/weights/",
        "/api/schema/",
        "/session/",
    ],
)
def test_pages_work_and_need_login(web, client, url):
    assert web.get(url).status_code == 200
    client.logout()
    assert client.get(url).status_code in (302, 401, 403)


@pytest.mark.parametrize("url", ["/day/nope/", "/calendar/2030-99/", "/calendar/go/?day=x"])
def test_bad_urls_are_404(web, url):
    assert web.get(url).status_code == 404


def test_public_endpoints(client, db):
    assert client.get("/sw.js")["Content-Type"].startswith("text/javascript")
    assert client.get("/manifest.webmanifest").json()["name"] == "Slowtide"
    assert "script-src 'self'" in client.get("/login/")["Content-Security-Policy"]


@pytest.mark.parametrize("typed", ["69.4", "69,4"])
def test_weight_with_dot_or_comma(act, user, typed):
    act("weight", kg=typed)
    entry = WeightEntry.objects.get(owner=user, date=TODAY)
    assert entry.kg == 69.4


def test_past_day_can_be_added_changed_and_cleared(act):
    act("weight", YESTERDAY, kg="70")
    act("weight", YESTERDAY, kg="69")
    assert WeightEntry.objects.get().kg == 69
    act("weight", YESTERDAY, kg="")
    assert not WeightEntry.objects.exists()


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("weight", {"kg": "7"}),
        ("weight", {"kg": "abc"}),
        ("weight", {"kg": "nan"}),
        ("fast", {"value": "maybe"}),
        ("remove", {"model": "user", "pk": "1"}),
        ("remove", {"model": "meal", "pk": "x"}),
        ("activity", {"kind": "swim"}),
    ],
)
def test_bad_input_changes_nothing(act, name, data):
    response = act(name, **data)
    assert response.status_code == 200
    assert b"toast err" in response.content
    assert not Change.objects.exists()


def test_future_is_refused(act):
    assert b"hasn" in act("fast", TODAY + timedelta(1), value="yes").content
    assert not DayLog.objects.exists()


def test_tapping_again_clears_back_to_unknown(act):
    act("fast", value="yes")
    act("fast", value="yes")
    assert DayLog.objects.get().fast == ""


def test_offline_replay_is_applied_once_and_never_toggles(web):
    op = str(uuid.uuid4())
    for _ in range(2):
        assert web.post(f"/day/{TODAY}/activity/", {"kind": "row", "minutes": "20", "op_id": op}).status_code == 302
    assert Activity.objects.count() == 1
    for _ in range(2):
        web.post(f"/day/{TODAY}/fast/", {"value": "yes", "op_id": str(uuid.uuid4())})
    assert DayLog.objects.get().fast == "yes"


def test_rejected_replay_is_reported_and_can_be_retried(web):
    op = str(uuid.uuid4())
    assert web.post(f"/day/{TODAY}/weight/", {"kg": "5", "op_id": op}).status_code == 422
    assert not ProcessedOperation.objects.exists()


def test_as_planned_fills_only_unknowns(act):
    tuesday = TODAY - timedelta(1)
    act("as_planned", tuesday)
    assert Activity.objects.get().kind == "gym"
    assert DayLog.objects.get().fast == ""
    act("fast", TODAY, value="no")
    act("as_planned", TODAY)
    assert DayLog.objects.get(date=TODAY).fast == "no"


def test_gym_button_twice_logs_once(act):
    act("gym")
    act("gym")
    assert Activity.objects.count() == 1


def test_meals_favourites_and_copy(act):
    act("meal", YESTERDAY, slot="lunch", text="<b>Soup</b>", favourite="on", private="on")
    meal = Meal.objects.get()
    response = act("copy_meals")
    assert b"<b>Soup" not in response.content
    assert Meal.objects.get(date=TODAY).private
    act("repeat_meal", pk=meal.pk)
    assert Meal.objects.count() == 3
    act("meal", YESTERDAY, pk=meal.pk, slot="dinner", text="Rice")
    meal.refresh_from_db()
    assert (meal.slot, meal.text) == ("dinner", "Rice")


def test_details_do_not_erase_quick_answers(act):
    act("fast", value="yes")
    act("extras", waist_cm="90,5", note="ok")
    log = DayLog.objects.get()
    assert (log.fast, log.waist_cm, log.note) == ("yes", 90.5, "ok")


def test_undo_restores_and_refuses_to_clobber(act, web, user):
    act("weight", kg="70")
    first = Change.objects.latest("pk").batch
    act("weight", kg="69")
    second = Change.objects.latest("pk").batch
    web.post(f"/undo/{first}/")
    assert WeightEntry.objects.get().kg == 69
    web.post(f"/undo/{second}/")
    web.post(f"/undo/{first}/")
    assert not WeightEntry.objects.exists()


def test_undo_of_delete_brings_it_back(act, web):
    act("activity", kind="row", minutes="30", effort="7")
    act("remove", model="activity", pk=Activity.objects.get().pk)
    web.post(f"/undo/{Change.objects.latest('pk').batch}/")
    assert Activity.objects.get().effort == 7


def test_undo_conflict_on_replaced_record_is_clean(act, web):
    act("weight", kg="70")
    act("weight", kg="")
    batch = Change.objects.latest("pk").batch
    act("weight", kg="71")
    web.post(f"/undo/{batch}/")
    assert WeightEntry.objects.get().kg == 71


def test_bulk_fill_and_bulk_undo(web):
    days = [str(TODAY - timedelta(n)) for n in range(3)]
    for what in ("fasted", "gym", "heavy"):
        web.post("/calendar/bulk/", {"days": days, "what": what})
    assert DayLog.objects.filter(fast="yes", ate="heavy").count() == 3
    assert Activity.objects.count() == 3
    web.post(f"/undo/{Change.objects.latest('pk').batch}/")
    assert DayLog.objects.filter(ate="").count() == 3


def test_bulk_refuses_future_and_unknown(web):
    web.post("/calendar/bulk/", {"days": [str(TODAY + timedelta(1))], "what": "fasted"})
    web.post("/calendar/bulk/", {"days": [str(TODAY)], "what": "hack"})
    assert not Change.objects.exists()


def test_last_night_is_asked_only_in_the_morning(web, clock):
    assert b"Last night" not in web.get("/").content
    clock.move_to(datetime(2030, 5, 14, 8, 0, tzinfo=ZoneInfo("Europe/Madrid")))
    assert b"Last night" in web.get("/").content


def test_just_after_midnight_counts_as_the_new_local_day(web, clock):
    clock.move_to(datetime(2030, 5, 16, 0, 30, tzinfo=ZoneInfo("Europe/Madrid")))
    assert b"16 May 2030" in web.get("/").content


def test_blank_days_card_appears_and_can_be_dismissed(act, web, clock):
    act("weight", kg="70")
    clock.move_to(datetime(2030, 5, 20, 18, 0, tzinfo=ZoneInfo("Europe/Madrid")))
    web.force_login(WeightEntry.objects.get().owner)
    assert b"are blank" in web.get("/").content
    web.post("/blanks/dismiss/", headers={"HX-Request": "true"})
    assert b"are blank" not in web.get("/").content


def test_unanswered_fasts_are_unknown_not_missed(web):
    week = web.get("/trends/").context["weeks"][0]
    assert (week["planned"], week["answered"]) == (1, 0)


# ── Isolation ───────────────────────────────────────────────────────────────


def test_users_cannot_touch_each_others_data(client, act, other):
    act("weight", kg="70")
    act("activity", kind="row", minutes="20")
    act("meal", slot="lunch", text="Secret stew", favourite="on")
    batch, activity, meal = Change.objects.latest("pk").batch, Activity.objects.get(), Meal.objects.get()
    phase = PlanPhase.objects.get()
    client.force_login(other)
    hx = {"HX-Request": "true"}
    for name, data in (
        ("remove", {"model": "activity", "pk": activity.pk}),
        ("repeat_meal", {"pk": meal.pk}),
        ("activity", {"pk": activity.pk, "kind": "gym"}),
        ("meal", {"pk": meal.pk, "slot": "dinner"}),
    ):
        client.post(f"/day/{TODAY}/{name}/", data, headers=hx)
    client.post(f"/undo/{batch}/")
    assert client.get(f"/plan/phase/{phase.pk}/").status_code == 404
    assert client.get("/api/v1/weights/").json()["count"] == 0
    assert client.delete(f"/api/v1/activities/{activity.pk}/").status_code == 404
    assert b"Secret stew" not in client.get(f"/day/{TODAY}/").content
    archive = zipfile.ZipFile(io.BytesIO(client.get("/more/export/").content))
    assert json.loads(archive.read("slowtide.json"))["weightentry"] == []
    activity.refresh_from_db()
    assert (activity.kind, Meal.objects.count()) == ("row", 1)


def test_expired_session_redirects_the_whole_page(client, db):
    response = client.post(f"/day/{TODAY}/gym/", headers={"HX-Request": "true"})
    assert (response.status_code, response["HX-Redirect"]) == (401, "/login/")


def test_csrf_is_enforced(user):
    from django.test import Client

    strict = Client(enforce_csrf_checks=True)
    strict.force_login(user)
    assert strict.post(f"/day/{TODAY}/gym/").status_code == 403


# ── API ─────────────────────────────────────────────────────────────────────


def test_api_crud_is_recorded(web, user, other):
    made = web.post("/api/v1/weights/", {"date": "2030-05-01", "kg": 70, "owner": other.pk}, "application/json")
    assert made.status_code == 201, made.content
    url = f"/api/v1/weights/{made.json()['id']}/"
    assert WeightEntry.objects.get().owner == user
    assert web.patch(url, {"kg": 69}, "application/json").json()["kg"] == 69
    assert web.post("/api/v1/weights/", {"date": "2030-05-01", "kg": 70}, "application/json").status_code == 400
    assert web.delete(url).status_code == 204
    assert Change.objects.count() == 3


# ── Plan ────────────────────────────────────────────────────────────────────


def test_new_user_is_guided_to_set_a_goal(client, other):
    client.force_login(other)
    assert client.get("/")["Location"] == "/plan/"
    for url in ("/plan/", "/trends/", "/trends/data/", f"/day/{TODAY}/"):
        assert client.get(url).status_code == 200
    client.post(
        "/plan/",
        {
            "form": "goal",
            "g-start_date": "2030-05-01",
            "g-start_kg": "80,5",
            "g-target_date": "2030-09-01",
            "g-target_kg": "75",
        },
    )
    assert Goal.objects.get(owner=other).start_kg == 80.5
    assert client.get("/").status_code == 200


def test_impossible_goal_is_rejected(web):
    response = web.post(
        "/plan/",
        {
            "form": "goal",
            "g-start_date": "2030-05-01",
            "g-start_kg": "80",
            "g-target_date": "2030-04-01",
            "g-target_kg": "75",
        },
    )
    assert b"after the start" in response.content


def test_phase_edit_warns_about_clash_and_duplicate_start(web):
    data = {"name": "New", "start_date": "2030-06-01", "fast_days": [1, 2], "gym_days": [2]}
    assert b"both a fast and gym" in web.post("/plan/phase/", data, follow=True).content
    assert b"already starts" in web.post("/plan/phase/", data).content
    pk = PlanPhase.objects.get(name="New").pk
    web.post(f"/plan/phase/{pk}/", {"delete": "1"})
    assert not PlanPhase.objects.filter(pk=pk).exists()


def test_too_fast_goal_warns(act, web):
    Goal.objects.update(target_date=date(2030, 5, 25))
    assert b"above 1%" in act("weight", kg="70").content


# ── Import, export, backup ──────────────────────────────────────────────────


def upload(web, text):
    return web.post("/more/import/", {"file": SimpleUploadedFile("w.csv", text.encode()), "order": "auto"})


def test_import_previews_is_repeatable_and_keeps_typed_values(act, web):
    act("weight", YESTERDAY, kg="70")
    text = f"{YESTERDAY};66\n{TODAY};69\n{TODAY + timedelta(3)};60"
    assert upload(web, text).context["new"] == 1
    assert WeightEntry.objects.count() == 1
    for _ in range(2):
        upload(web, text)
        web.post("/more/import/", {"confirm": "1"})
    assert dict(WeightEntry.objects.values_list("date", "kg")) == {YESTERDAY: 70, TODAY: 69}


def test_import_is_one_undo(web):
    upload(web, "2030-05-01;70\n2030-05-02;69")
    web.post("/more/import/", {"confirm": "1"})
    web.post(f"/undo/{Change.objects.latest('pk').batch}/")
    assert not WeightEntry.objects.exists()


def test_export_is_complete_and_spreadsheet_safe(act, web):
    act("meal", slot="lunch", text="=HYPERLINK(1)", kcal="300")
    archive = zipfile.ZipFile(io.BytesIO(web.get("/more/export/").content))
    assert "'=HYPERLINK" in archive.read("meal.csv").decode()
    assert json.loads(archive.read("slowtide.json"))["meal"][0]["text"] == "=HYPERLINK(1)"


@pytest.mark.django_db(transaction=True)
def test_backup_can_be_restored(tmp_path, settings):
    live = tmp_path / "live.sqlite3"
    source = sqlite3.connect(live)
    connection.ensure_connection()
    connection.connection.backup(source)
    source.execute(
        "INSERT INTO accounts_user (username,password,first_name,last_name,email,is_superuser,is_staff,"
        "is_active,date_joined) VALUES ('ana','','','','',0,0,1,'2030-01-01')"
    )
    source.commit()
    source.close()
    settings.DATABASES["default"]["NAME"], original = live, settings.DATABASES["default"]["NAME"]
    folder = tmp_path / "out"
    folder.mkdir()
    for n in range(4):
        (folder / f"slowtide-2020010{n}-000000.sqlite3.gz").touch()
    try:
        call_command("backup", to=folder, keep=2)
    finally:
        settings.DATABASES["default"]["NAME"] = original
    files = sorted(folder.iterdir())
    assert len(files) == 2
    restored = tmp_path / "restored.sqlite3"
    restored.write_bytes(gzip.decompress(files[-1].read_bytes()))
    assert sqlite3.connect(restored).execute("SELECT username FROM accounts_user").fetchall() == [("ana",)]
    assert files[-1].stat().st_mode & 0o777 == 0o640


# ── Usual breakfast ─────────────────────────────────────────────────────────


def test_usual_breakfast_follows_the_phase_and_is_never_assumed(act, web):
    PlanPhase.objects.update(breakfasts={"3": "Porridge"})
    assert b"Had breakfast: Porridge" in web.get("/").content
    assert not Meal.objects.exists()
    act("usual_breakfast")
    act("usual_breakfast")
    act("as_planned")
    assert [m.text for m in Meal.objects.all()] == ["Porridge"]
    assert b"Had breakfast" not in web.get("/").content
    act("usual_breakfast", TODAY - timedelta(1))  # a free day has nothing to add
    assert Meal.objects.count() == 1


def test_breakfasts_are_edited_per_phase_and_continue_in_maintenance(web):
    pk = PlanPhase.objects.get().pk
    data = {"name": "Base", "start_date": "2030-05-01", "maintenance": "on", "breakfast_3": "Toast", "breakfast_7": ""}
    web.post(f"/plan/phase/{pk}/", data)
    assert PlanPhase.objects.get().breakfasts == {"3": "Toast"}
    assert b'value="Toast"' in web.get(f"/plan/phase/{pk}/").content
    assert b"Had breakfast: Toast" in web.get("/").content


# ── PyRow workouts and one-tap meals ────────────────────────────────────────

ROW = "Beginner - Pete Plan - Week 1"


def test_library_matches_pyrow_timing():
    sections = [{"duration": 60, "repeats": 3, "rest_after": 30}, {"duration": 100, "rest_after": 20}, {"duration": 40}]
    assert seconds(sections) == 180 + 60 + 120 + 40
    assert len(workouts.library()) == 116
    assert [len(items) for _, items in workouts.grouped()] == [18, 49, 49]


def test_workout_fills_details_and_typed_minutes_win(act):
    act("activity", kind="row", workout=ROW)
    act("activity", kind="row", workout=ROW, minutes="7,5")
    full, short = Activity.objects.order_by("pk")
    assert (full.title, full.level, full.minutes) == (ROW, "beginner", workouts.library()[ROW].minutes)
    assert short.minutes == 7.5


def test_switching_workout_updates_minutes_unless_they_were_changed(act):
    act("activity", kind="row", workout=ROW)
    row = Activity.objects.get()
    new = next(w for w in workouts.library().values() if w.level == "advanced" and w.minutes != row.minutes)
    act("activity", pk=row.pk, kind="row", workout=new.name, minutes=f"{row.minutes:g}")
    row.refresh_from_db()
    assert (row.minutes, row.level) == (new.minutes, "advanced")
    act("activity", pk=row.pk, kind="row", workout=ROW, minutes="3")
    row.refresh_from_db()
    assert row.minutes == 3


def test_unknown_workout_is_refused_and_gym_ignores_it(act):
    act("activity", kind="row", workout="Nope")
    assert not Activity.objects.exists()
    act("activity", kind="gym", workout=ROW, minutes="60")
    assert Activity.objects.get().title == ""


def test_each_kind_keeps_only_its_own_fields(act):
    act("activity", kind="walk", level="advanced", distance_km="4,5", minutes="50", title="Park")
    walk = Activity.objects.get()
    assert (walk.level, walk.distance_km, walk.minutes, walk.title) == ("", 4.5, 50, "Park")
    act("activity", pk=walk.pk, kind="gym", distance_km="4,5", minutes="60")
    walk.refresh_from_db()
    assert (walk.kind, walk.distance_km, walk.minutes) == ("gym", None, 60)
    act("activity", kind="row", level="advanced", distance_km="5")
    assert Activity.objects.get(kind="row").level == "advanced"


def test_new_exercise_starts_as_a_walk_and_marks_fields_per_kind(web):
    page = web.get(f"/day/{TODAY}/").text
    assert 'value="walk" required checked' in page and 'value="row" required checked' not in page
    assert 'data-for="row"><label>PyRow' in page


def test_recent_workouts_are_offered_again(act, web):
    act("activity", YESTERDAY, kind="row", workout=ROW)
    assert [w.name for w in web.get("/").context["recent_rows"]] == [ROW]


def test_saved_meal_is_a_template_until_tapped(act, web, client, other):
    web.post("/more/meals/", {"text": "Shake", "slot": "breakfast", "kcal": "100", "protein_g": "20,5"})
    item = SavedMeal.objects.get()
    assert not Meal.objects.exists()
    assert b"Shake" in web.get("/").content
    act("saved_meal", pk=item.pk)
    assert (Meal.objects.get().kcal, Meal.objects.get().protein_g) == (100, 20.5)
    web.post(f"/more/meals/{item.pk}/", {"text": "Shake", "slot": "breakfast", "kcal": "90"})
    assert Meal.objects.get().kcal == 100
    client.force_login(other)
    assert client.get(f"/more/meals/{item.pk}/").status_code == 404
    assert b"toast err" in act("saved_meal", pk=item.pk).content
    assert Meal.objects.count() == 1


def test_saved_meal_can_be_deleted_and_undone(web):
    web.post("/more/meals/", {"text": "Shake", "slot": "snack"})
    web.post(f"/more/meals/{SavedMeal.objects.get().pk}/", {"delete": "1"})
    assert not SavedMeal.objects.exists()
    web.post(f"/undo/{Change.objects.latest('pk').batch}/")
    assert SavedMeal.objects.get().text == "Shake"
    assert b"required" in web.post("/more/meals/", {"text": ""}).content


# ── Off-site backup ─────────────────────────────────────────────────────────


def test_offsite_status_is_visible(web, settings, tmp_path, clock):
    settings.DATA_DIR = tmp_path
    assert b"No off-site backup yet" in web.get("/more/").content
    mark = tmp_path / "offsite-last-ok"
    mark.write_text(str(int(datetime.now(UTC).timestamp())))
    assert b"Last verified" in web.get("/more/").content
    assert b"something is wrong" not in web.get("/more/").content
    mark.write_text(str(int((datetime.now(UTC) - timedelta(days=4)).timestamp())))
    assert b"something is wrong" in web.get("/more/").content


@pytest.mark.parametrize(("fail", "ok"), [("", True), ("copy", False), ("check", False)])
def test_offsite_script_only_reports_verified_uploads(tmp_path, fail, ok):
    tools, data, log = tmp_path / "bin", tmp_path / "data", tmp_path / "log"
    tools.mkdir()
    (data / "backups").mkdir(parents=True)
    (data / "backups" / "slowtide-20300101-000000.sqlite3.gz").write_text("x")
    (tools / "age").write_text('#!/bin/sh\n: > "$4"\n')
    (tools / "rclone").write_text(
        f'#!/bin/sh\necho "$@" >> {log}\n[ "$1" = "{fail}" ] && exit 1\n'
        '[ "$1" = lsf ] && for i in $(seq -w 1 62); do echo "slowtide-$i.sqlite3.gz.age"; done\nexit 0\n'
    )
    for tool in tools.iterdir():
        tool.chmod(0o700)
    env = {"PATH": f"{tools}:/usr/bin:/bin", "SLOWTIDE_DATA_DIR": str(data), "SLOWTIDE_AGE_RECIPIENT": "age1x"}
    script = Path(__file__).parent.parent / "deploy" / "offsite.sh"
    done = subprocess.run([script], env=env, capture_output=True)  # noqa: S603
    assert (done.returncode == 0) is ok
    assert (data / "offsite-last-ok").exists() is ok
    deleted = [line for line in log.read_text().splitlines() if line.startswith("deletefile")]
    assert len(deleted) == (2 if ok else 0)
    assert not ok or deleted[-1].endswith("slowtide-01.sqlite3.gz.age")


def test_offsite_script_refuses_an_old_backup(tmp_path):
    (tmp_path / "backups").mkdir()
    old = tmp_path / "backups" / "slowtide-20300101-000000.sqlite3.gz"
    old.write_text("x")
    os.utime(old, (0, 0))
    script = Path(__file__).parent.parent / "deploy" / "offsite.sh"
    env = {"PATH": "/usr/bin:/bin", "SLOWTIDE_DATA_DIR": str(tmp_path), "SLOWTIDE_AGE_RECIPIENT": "x"}
    done = subprocess.run([script], env=env, capture_output=True)  # noqa: S603
    assert b"26 hours" in done.stderr


def test_markers_appear_on_the_chart_and_belong_to_their_owner(web, client, other):
    web.post("/trends/markers/", {"date": "2030-05-02", "label": "New shoes"})
    assert web.get("/trends/data/").json()["markers"] == [["2030-05-02", "New shoes"]]
    assert b"New shoes" in web.get("/trends/").content
    pk = Marker.objects.get().pk
    web.post(f"/trends/markers/{pk}/", {"date": "2030-01-02", "label": "Old"})
    assert web.get("/trends/data/?days=30").json()["markers"] == []
    client.force_login(other)
    assert client.get(f"/trends/markers/{pk}/").status_code == 404
    assert client.get("/trends/data/").json()["markers"] == []


def test_tour_is_reachable_and_its_links_work(web, client):
    assert 'href="/more/tour/"' in web.get("/more/").text
    page = web.get("/more/tour/").text
    assert page.count('class="slide"') == 16 and "1 of 16" in page
    pages = {link for link in re.findall(r'href="(/[^"#]*)"', page) if not link.startswith("/static/")}
    assert len(pages) > 10
    for link in pages:
        assert web.get(link).status_code in (200, 302), link
    assert client.get("/more/tour/").status_code in (200, 302)
    client.logout()
    assert client.get("/more/tour/")["Location"].startswith("/login/")
