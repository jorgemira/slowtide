"""Sign-in protection: attempt limits, authenticator codes, recovery codes, known devices and alerts."""

import contextlib
import hashlib
import hmac
import ipaddress
import re
import secrets
from datetime import timedelta
from typing import cast

import pyotp
from django.conf import settings
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.utils import timezone

from accounts.models import Attempt, Device, RecoveryCode, SecurityEvent, Totp, User

DEVICE_DAYS = 90
MINUTES, DAY = timedelta(minutes=15), timedelta(days=1)
# bucket kind: (tries, window) pairs that must all hold
LIMITS = {
    "ip": ((5, MINUTES), (20, DAY)),
    "all": ((40, timedelta(hours=1)),),
    "device": ((10, MINUTES),),
    "code": ((5, MINUTES), (15, DAY)),
}


def digest(text: str) -> str:
    return hmac.new(settings.SECRET_KEY.encode(), text.encode(), hashlib.sha256).hexdigest()


# ── Attempt limits ──────────────────────────────────────────────────────────


def client_ip(request: HttpRequest) -> str:
    """The proxy appends the real address, so only the last entry can be believed. IPv6 counts per /64."""
    raw = request.META.get("REMOTE_ADDR") or ""
    if settings.BEHIND_PROXY:
        raw = request.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return "unknown"
    return str(ipaddress.ip_network(f"{ip}/64", strict=False).network_address) if ip.version == 6 else str(ip)


def reserve(*buckets: tuple[str, str]) -> list[int] | None:
    """Count a try in every bucket, or return None when any is full.

    Counting first (in one write transaction) means parallel guesses cannot slip past the limit.
    """
    now = timezone.now()
    with transaction.atomic():
        Attempt.objects.filter(at__lt=now - 2 * DAY).delete()
        for kind, name in buckets:
            for limit, window in LIMITS[kind]:
                if Attempt.objects.filter(bucket=f"{kind}:{name}", at__gt=now - window).count() >= limit:
                    return None
        return [Attempt.objects.create(bucket=f"{kind}:{name}", at=now).pk for kind, name in buckets]


def release(ids: list[int]) -> None:
    Attempt.objects.filter(pk__in=ids).delete()


# ── Authenticator and recovery codes ────────────────────────────────────────


def has_totp(user: User) -> bool:
    return Totp.objects.filter(owner=user, confirmed_at__isnull=False).exists()


def check_totp(totp: Totp, code: str) -> bool:
    """Accepts the neighbouring half-minutes for clock drift, and each code only once."""
    code = re.sub(r"\s", "", code)
    if not re.fullmatch(r"[0-9]{6}", code):
        return False
    generator = pyotp.TOTP(totp.secret)
    now = int(timezone.now().timestamp()) // 30
    for step in (now - 1, now, now + 1):
        if hmac.compare_digest(generator.generate_otp(step), code):
            return bool(Totp.objects.filter(pk=totp.pk, last_step__lt=step).update(last_step=step))
    return False


def check_second_step(user: User, code: str) -> str:
    """'totp', 'recovery' or ''."""
    totp = Totp.objects.filter(owner=user, confirmed_at__isnull=False).first()
    if totp and check_totp(totp, code):
        return "totp"
    plain = re.sub(r"[^a-z0-9]", "", code.lower())
    if len(plain) == 16:
        used = RecoveryCode.objects.filter(owner=user, digest=digest(plain), used_at__isnull=True)
        if used.update(used_at=timezone.now()):
            return "recovery"
    return ""


def new_recovery_codes(user: User) -> list[str]:
    """Replaces all earlier ones. Only digests are stored, so these can be shown just once."""
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    codes = ["".join(secrets.choice(alphabet) for _ in range(16)) for _ in range(8)]
    with transaction.atomic():
        RecoveryCode.objects.filter(owner=user).delete()
        RecoveryCode.objects.bulk_create(RecoveryCode(owner=user, digest=digest(c)) for c in codes)
    return ["-".join(re.findall("....", c)) for c in codes]


# ── Devices and alerts ──────────────────────────────────────────────────────


def device_name(request: HttpRequest) -> str:
    agent = request.headers.get("User-Agent", "")
    browser = next((b for b in ("Firefox", "Edg", "Chrome", "Safari") if b in agent), "A browser")
    system = next((s for s in ("Android", "iPhone", "iPad", "Windows", "Mac OS", "Linux") if s in agent), "")
    return f"{browser.replace('Edg', 'Edge')}{f' on {system}' if system else ''}"


def known_device(request: HttpRequest, user: User | None = None) -> Device | None:
    token = request.COOKIES.get(settings.DEVICE_COOKIE, "")
    if not token:
        return None
    since = timezone.now() - timedelta(days=DEVICE_DAYS)
    found = Device.objects.filter(digest=digest(token), last_seen__gt=since)
    return (found.filter(owner=user) if user else found).first()


def remember(request: HttpRequest, response: HttpResponse, user: User, two_step: bool) -> Device:
    device = known_device(request, user)
    if device is None:
        token = secrets.token_urlsafe(32)
        device = Device.objects.create(owner=user, digest=digest(token), name=device_name(request), two_step=two_step)
        response.set_cookie(
            settings.DEVICE_COOKIE,
            token,
            max_age=DEVICE_DAYS * 86400,
            secure=settings.SESSION_COOKIE_SECURE,
            httponly=True,
            samesite="Lax",
            path="/",
        )
        alert(user, f"New sign-in: {device.name}, from {client_ip(request)}.")
    elif two_step and not device.two_step:
        device.two_step = True
        device.save(update_fields=["two_step"])
    request.session["device"] = device.pk
    return device


def alert(user: User, text: str, once_per: timedelta | None = None) -> None:
    since = timezone.now() - once_per if once_per else None
    if since and SecurityEvent.objects.filter(owner=user, text=text, at__gt=since).exists():
        return
    SecurityEvent.objects.create(owner=user, text=text)
    # Touching this file wakes the mail job (a systemd path unit).
    with contextlib.suppress(OSError):
        (settings.DATA_DIR / "notify").write_text(str(timezone.now().timestamp()))


def person(request: HttpRequest) -> User:
    return cast(User, request.user)
