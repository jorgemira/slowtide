from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
import time_machine

from accounts.models import User
from tracker.models import Goal, PlanPhase, Profile

TODAY = date(2030, 5, 15)  # a Wednesday; all numbers in these tests are invented


@pytest.fixture(autouse=True)
def clock():
    with time_machine.travel(datetime(2030, 5, 15, 18, 0, tzinfo=ZoneInfo("Europe/Madrid")), tick=False) as t:
        yield t


@pytest.fixture
def user(db):
    u = User.objects.create_user("ana", password="x")
    Goal.objects.create(owner=u, start_date=date(2030, 5, 1), start_kg=70, target_date=date(2030, 8, 1), target_kg=64)
    Profile.objects.create(owner=u, height_cm=170, birth_date=date(1990, 1, 1), sex="f")
    PlanPhase.objects.create(owner=u, name="Base", start_date=date(2030, 5, 1), fast_days=[1, 3], gym_days=[2, 4])
    return u


@pytest.fixture
def other(db):
    return User.objects.create_user("eve", password="x")


@pytest.fixture
def web(client, user):
    client.force_login(user)
    return client


@pytest.fixture
def act(web):
    def post(name, day=TODAY, **data):
        return web.post(f"/day/{day}/{name}/", data, headers={"HX-Request": "true"})

    return post
