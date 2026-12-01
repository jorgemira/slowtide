import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pyotp
import pytest
from django.core import mail
from django.core.management import CommandError, call_command
from django.test import Client
from django.utils import timezone

from accounts import security
from accounts.models import Attempt, Device, RecoveryCode, SecurityEvent, Totp, User
from tests.conftest import TODAY
from tracker.models import Activity, Preference

PASSWORD = "plain tall horse lantern"
NOW = datetime(2030, 5, 15, 18, 0, tzinfo=ZoneInfo("Europe/Madrid"))


@pytest.fixture(autouse=True)
def strict(settings, tmp_path):
    settings.STRICT_SIGN_IN = True
    settings.BEHIND_PROXY = True
    settings.DATA_DIR = tmp_path
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def owner(user):
    user.set_password(PASSWORD)
    user.save()
    return user


@pytest.fixture
def totp(owner):
    return Totp.objects.create(owner=owner, secret=pyotp.random_base32(), confirmed_at=timezone.now())


def code(totp, offset=0):
    return pyotp.TOTP(totp.secret).generate_otp(int(timezone.now().timestamp()) // 30 + offset)


def sign_in(client, password=PASSWORD, ip="198.51.100.7", name="ana", **extra):
    return client.post("/login/", {"username": name, "password": password, **extra}, headers={"X-Forwarded-For": ip})


def second(client, value, ip="198.51.100.7"):
    return client.post("/login/code/", {"code": value}, headers={"X-Forwarded-For": ip})


@pytest.fixture
def inside(client, totp):
    sign_in(client)
    second(client, code(totp))
    return client


def test_full_sign_in(client, totp):
    assert sign_in(client)["Location"] == "/login/code/"
    assert client.get("/")["Location"].startswith("/login/")
    assert second(client, code(totp))["Location"] == "/"
    assert client.get("/").status_code == 200
    cookie = client.cookies["device"]
    assert cookie["httponly"]
    assert cookie["samesite"] == "Lax"
    assert cookie.value not in Device.objects.get().digest


@pytest.mark.parametrize("path", ["/", "/trends/", "/api/v1/weights/", "/more/export/", "/security/", "/api/schema/"])
def test_password_alone_opens_nothing(client, totp, path):
    sign_in(client)
    assert client.get(path).status_code in (302, 403)


def test_codes_work_once_and_expire(client, totp, clock):
    sign_in(client)
    used = code(totp)
    second(client, used)
    other = Client()
    sign_in(other)
    assert b"already used" in second(other, used).content
    assert b"already used" in second(other, code(totp, -5)).content
    clock.move_to(NOW + timedelta(minutes=1))
    assert second(other, code(totp)).status_code == 302


@pytest.mark.parametrize(
    "bad", ["", "12345", "1234567", "abcdef", "\uff11\uff12\uff13\uff14\uff15\uff16", "' OR 1=1", "0" * 500]
)
def test_odd_codes_are_refused(client, totp, bad):
    sign_in(client)
    assert second(client, bad).status_code == 200


def test_second_step_expires_and_needs_the_first(client, totp, clock):
    assert second(client, code(totp))["Location"] == "/login/"
    sign_in(client)
    clock.move_to(NOW + timedelta(minutes=6))
    assert second(client, code(totp))["Location"] == "/login/"


def test_password_change_cancels_a_pending_second_step(client, totp, owner):
    sign_in(client)
    owner.set_password("something else entirely")
    owner.save()
    assert second(client, code(totp))["Location"] == "/login/"


# ── Guessing ────────────────────────────────────────────────────────────────


def test_guessing_is_stopped_per_address_even_with_the_right_password(client, owner):
    for _ in range(5):
        assert sign_in(client, "wrong").status_code == 200
    assert sign_in(client).status_code == 429
    assert sign_in(Client(), ip="198.51.100.8").status_code == 302


def test_forged_forwarding_headers_do_not_give_more_tries(client, owner):
    for n in range(5):
        sign_in(client, "wrong", ip=f"10.0.0.{n}, 198.51.100.7")
    assert sign_in(client, "wrong", ip="203.0.113.1, 198.51.100.7").status_code == 429


def test_one_ipv6_network_counts_as_one(client, owner):
    for n in range(5):
        sign_in(client, "wrong", ip=f"2001:db8::{n}")
    assert sign_in(client, "wrong", ip="2001:db8::ffff").status_code == 429


def test_guessing_from_many_addresses_is_stopped_but_the_owner_is_not(client, inside, owner):
    inside.post("/logout/")
    for n in range(40):
        sign_in(Client(), "wrong", ip=f"203.0.113.{n}")
    assert sign_in(Client(), ip="192.0.2.1").status_code == 429
    assert sign_in(inside).status_code == 302
    assert inside.get("/").status_code == 200


def test_code_guessing_is_stopped_across_addresses(totp):
    for n in range(5):
        c = Client()
        sign_in(c, ip=f"203.0.113.{n}")
        second(c, "000000", ip=f"203.0.113.{n}")
    c = Client()
    sign_in(c, ip="203.0.113.99")
    assert second(c, code(totp), ip="203.0.113.99").status_code == 429
    assert SecurityEvent.objects.filter(text__contains="wrong codes").count() == 1


def test_limits_lift_with_time_and_do_not_pile_up(client, owner, clock):
    for _ in range(5):
        sign_in(client, "wrong")
    clock.move_to(NOW + timedelta(minutes=16))
    assert sign_in(client).status_code == 302
    clock.move_to(NOW + timedelta(days=3))
    sign_in(client, "wrong")
    assert Attempt.objects.count() == 2


def test_unknown_and_wrong_look_the_same(client, owner):
    strip = lambda r: re.sub(rb'value="[^"]{20,}"', b"", r.content)  # noqa: E731
    assert strip(sign_in(client, "wrong")) == strip(sign_in(client, name="nobody"))


@pytest.mark.parametrize(
    "where", ["https://evil.example/", "//evil.example", "javascript:alert(1)", "\\\\evil.example"]
)
def test_no_open_redirect(client, owner, where):
    assert sign_in(client, next=where)["Location"] == "/"


# ── Devices ─────────────────────────────────────────────────────────────────


def test_known_device_skips_the_code_until_removed(inside, owner):
    inside.post("/logout/")
    assert sign_in(inside)["Location"] == "/"
    Device.objects.all().delete()
    assert inside.get("/")["Location"].startswith("/login/")
    assert sign_in(inside)["Location"] == "/login/code/"


def test_device_expires(inside, clock):
    inside.post("/logout/")
    clock.move_to(NOW + timedelta(days=91))
    assert sign_in(inside)["Location"] == "/login/code/"


def test_someone_elses_device_does_not_help(inside, owner):
    inside.post("/logout/")
    eve = User.objects.create_user("eve", password=PASSWORD)
    Totp.objects.create(owner=eve, secret=pyotp.random_base32(), confirmed_at=timezone.now())
    assert sign_in(inside, name="eve")["Location"] == "/login/code/"


def test_devices_can_be_signed_out_remotely(inside, totp, clock):
    clock.move_to(NOW + timedelta(minutes=2))
    other = Client()
    sign_in(other)
    second(other, code(totp))
    assert other.get("/").status_code == 200
    inside.post("/security/device/", {"pk": "others"})
    assert other.get("/").status_code == 302
    assert inside.get("/").status_code == 200


def test_nobody_removes_anothers_device(inside, db):
    eve = User.objects.create_user("eve")
    device = Device.objects.create(owner=eve, digest="x", name="Eve's")
    inside.post("/security/device/", {"pk": device.pk})
    assert Device.objects.filter(pk=device.pk).exists()


def test_removed_device_offline_replay_is_refused_not_lost(inside):
    Device.objects.all().delete()
    response = inside.post(f"/day/{TODAY}/gym/", {})
    assert response.status_code == 401
    assert not Activity.objects.exists()


def test_session_from_before_devices_existed_is_signed_out(client, owner):
    client.force_login(owner)
    assert client.get("/")["Location"].startswith("/login/")


# ── Setup, recovery and passwords ───────────────────────────────────────────


def test_two_step_must_be_set_up_before_anything_else(client, owner):
    sign_in(client)
    for path in ("/", "/trends/", "/api/v1/weights/", "/more/export/"):
        assert client.get(path)["Location"] == "/security/setup/"
    page = client.get("/security/setup/")
    assert b"data:image/svg+xml" in page.content
    totp = Totp.objects.get()
    assert client.post("/security/setup/", {"code": "000000"}).status_code == 200
    codes = client.post("/security/setup/", {"code": code(totp)}).context["codes"]
    assert len(set(codes)) == 8
    assert client.get("/").status_code == 200
    assert client.get("/security/setup/")["Location"] == "/security/"


def test_a_password_only_session_cannot_stay_after_two_step_exists(client, owner):
    sign_in(client)
    Totp.objects.create(owner=owner, secret=pyotp.random_base32(), confirmed_at=timezone.now())
    assert client.get("/")["Location"] == "/security/setup/"
    assert client.get("/security/setup/")["Location"] == "/login/"
    assert sign_in(client)["Location"] == "/login/code/"


def test_password_only_session_cannot_make_recovery_codes_or_see_secret(client, owner, totp):
    c = Client()
    Device.objects.create(owner=owner, digest=security.digest("t"), name="old")
    c.cookies["device"] = "t"
    assert sign_in(c)["Location"] == "/login/code/"
    assert totp.secret.encode() not in c.get("/security/setup/", follow=True).content


def test_recovery_code_works_once_and_tells_the_owner(client, totp, owner):
    codes = security.new_recovery_codes(owner)
    assert codes[0].replace("-", "") not in str(list(RecoveryCode.objects.values_list("digest", flat=True)))
    sign_in(client)
    assert second(client, codes[0].upper())["Location"] == "/"
    other = Client()
    sign_in(other)
    assert second(other, codes[0]).status_code == 200
    assert SecurityEvent.objects.filter(text__contains="7 left").exists()


def test_new_recovery_codes_need_a_fresh_code(inside, totp, clock):
    assert inside.post("/security/recovery/", {"code": "000000"}).status_code == 302
    clock.move_to(NOW + timedelta(minutes=1))
    assert len(inside.post("/security/recovery/", {"code": code(totp)}).context["codes"]) == 8


def test_weak_password_must_be_changed_first(client, owner):
    owner.set_password("short1")
    owner.save()
    sign_in(client, "short1")
    assert client.get("/")["Location"] == "/security/password/"
    data = {"old_password": "short1", "new_password1": "tiny", "new_password2": "tiny"}
    assert b"at least 12" in client.post("/security/password/", data).content
    data |= {"new_password1": PASSWORD, "new_password2": PASSWORD}
    assert client.post("/security/password/", data)["Location"] == "/security/"
    assert client.get("/")["Location"] == "/security/setup/"


def test_changing_the_password_signs_others_out(inside, totp, clock):
    clock.move_to(NOW + timedelta(minutes=2))
    other = Client()
    sign_in(other)
    second(other, code(totp))
    new = "another quite long one"
    inside.post("/security/password/", {"old_password": PASSWORD, "new_password1": new, "new_password2": new})
    assert inside.get("/").status_code == 200
    assert other.get("/").status_code == 302


# ── Alerts ──────────────────────────────────────────────────────────────────


def test_new_device_is_announced_once_by_email(inside, owner, tmp_path):
    Preference.objects.create(owner=owner, email_address="ana@example.com")
    assert (tmp_path / "notify").exists()
    call_command("send_alerts")
    call_command("send_alerts")
    assert len(mail.outbox) == 1
    assert "New sign-in" in mail.outbox[0].body
    assert "198.51.100.7" in mail.outbox[0].body


def test_unsent_alerts_are_kept(inside, owner, monkeypatch):
    Preference.objects.create(owner=owner, email_address="ana@example.com")

    def boom(*args, **kwargs):
        raise OSError

    monkeypatch.setattr("accounts.management.commands.send_alerts.EmailMessage.send", boom)
    with pytest.raises(CommandError):
        call_command("send_alerts")
    assert SecurityEvent.objects.filter(emailed_at__isnull=True).exists()


def test_lockout_is_announced_at_most_daily(client, owner):
    for _ in range(9):
        sign_in(client, "wrong")
    assert SecurityEvent.objects.filter(text__contains="blocked").count() == 1


def test_reset_from_the_server(inside, owner):
    call_command("reset_two_step", "ana")
    assert not Totp.objects.exists()
    with pytest.raises(CommandError):
        call_command("reset_two_step", "nobody")


# ── Surface ─────────────────────────────────────────────────────────────────


def test_strangers_see_almost_nothing(client, db):
    assert client.get("/admin/").status_code == 404
    assert client.get("/robots.txt").content == b"User-agent: *\nDisallow: /\n"
    page = client.get("/login/")
    assert page["X-Robots-Tag"] == "noindex, nofollow"
    assert "no-store" in page["Cache-Control"]
    assert "frame-ancestors 'none'" in page["Content-Security-Policy"]
    for path in ("/api/v1/", "/api/v1/weights/", "/api/schema/", "/trends/data/", "/session/", "/.env", "/.git/config"):
        assert client.get(path).status_code in (302, 401, 403, 404), path


@pytest.mark.parametrize(("path", "size"), [("/login/", 300_000), ("/more/import/", 300_000), ("/", 300_000)])
def test_strangers_cannot_upload(client, db, path, size):
    assert client.post(path, b"x" * size, "application/octet-stream").status_code == 413


def test_chunked_bodies_are_refused(client, db):
    assert client.post("/login/", headers={"Transfer-Encoding": "chunked"}).status_code == 413


def test_sign_in_needs_csrf(owner):
    assert sign_in(Client(enforce_csrf_checks=True)).status_code == 403


def test_htmx_is_sent_to_sign_in(inside):
    Device.objects.all().delete()
    response = inside.post(f"/day/{TODAY}/gym/", headers={"HX-Request": "true"})
    assert (response.status_code, response["HX-Redirect"]) == (401, "/login/")


def test_failed_jobs_are_reported(owner):
    Preference.objects.create(owner=owner, email_address="ana@example.com")
    call_command("report_failure", "slowtide-backup.service")
    call_command("report_failure", "slowtide-backup.service")
    assert len(mail.outbox) == 1
    assert "slowtide-backup" in mail.outbox[0].body


def test_forwarded_host_must_still_be_allowed(client, db, settings):
    settings.USE_X_FORWARDED_HOST = True
    settings.ALLOWED_HOSTS = ["app.example"]
    assert client.get("/login/", headers={"X-Forwarded-Host": "app.example:8443"}).status_code == 200
    assert client.get("/login/", headers={"X-Forwarded-Host": "evil.example"}).status_code == 400


def test_every_production_cookie_is_host_bound(tmp_path):
    """Read in a fresh process, because tests themselves run with the relaxed settings."""
    names = ["SESSION_COOKIE_NAME", "CSRF_COOKIE_NAME", "DEVICE_COOKIE"]
    show = f"from config import settings as s; print(*[getattr(s, n) for n in {names}])"
    show += "; print(s.SESSION_COOKIE_SECURE, s.CSRF_COOKIE_SECURE)"
    env = {"PATH": os.environ["PATH"], "SLOWTIDE_SECRET_KEY": "x" * 50, "SLOWTIDE_DATA_DIR": str(tmp_path)}
    root = Path(__file__).parent.parent
    done = subprocess.run([sys.executable, "-c", show], cwd=root, env=env, capture_output=True, text=True, check=True)  # noqa: S603
    cookies, secure = done.stdout.splitlines()
    assert all(name.startswith("__Host-") for name in cookies.split())
    assert secure == "True True"


def test_script_reads_the_prefixed_token():
    script = (Path(__file__).parent.parent / "tracker/static/tracker/app.js").read_text()
    assert "__Host-csrftoken=" in script


def test_sibling_site_cannot_post(owner, settings):
    c = Client(enforce_csrf_checks=True)
    token = c.get("/login/").content.decode().split('csrfmiddlewaretoken" value="')[1].split('"')[0]
    data = {"username": "ana", "password": PASSWORD, "csrfmiddlewaretoken": token}
    assert c.post("/login/", data, headers={"Origin": "https://sibling.example.ts.net"}).status_code == 403
    assert c.post("/login/", data, headers={"Origin": "http://testserver"}).status_code == 302
