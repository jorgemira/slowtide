from datetime import timedelta
from typing import cast

import pyotp
import segno
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.debug import sensitive_post_parameters

from accounts import security
from accounts.models import Device, RecoveryCode, SecurityEvent, Totp, User
from tracker.http import members, methods

PENDING_SECONDS = 300
WAIT = "Too many tries. Wait a while and try again."


def safe_next(request: HttpRequest, value: str) -> str:
    good = url_has_allowed_host_and_scheme(value, {request.get_host()}, require_https=request.is_secure())
    return value if good else "/"


def _finish(request: HttpRequest, user: User, where: str, two_step: bool, weak: bool) -> HttpResponse:
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    response = redirect(where)
    security.remember(request, response, user, two_step)
    if weak:
        request.session["weak_password"] = True
    return response


def _is_weak(password: str, user: User) -> bool:
    try:
        validate_password(password, user)
    except ValidationError:
        return True
    return False


@methods("GET", "POST")
@sensitive_post_parameters("password")
def login_view(request: HttpRequest) -> HttpResponse:
    where = safe_next(request, request.POST.get("next") or request.GET.get("next") or "/")
    context = {"next": where, "error": ""}
    if request.method != "POST":
        return render(request, "accounts/login.html", context)
    name, password = request.POST.get("username", "")[:150], request.POST.get("password", "")[:1000]
    # A known device has its own allowance, so strangers guessing cannot lock the owner out.
    device = security.known_device(request)
    own = device is not None and device.two_step
    buckets = [("device", str(device.pk))] if device and own else [("ip", security.client_ip(request)), ("all", "")]
    tries = security.reserve(*buckets)
    if tries is None:
        for owner in User.objects.filter(username=name, is_active=True):
            security.alert(owner, "Sign-in attempts were blocked after too many wrong tries.", timedelta(days=1))
        return render(request, "accounts/login.html", context | {"error": WAIT}, status=429)
    user = cast(User | None, authenticate(request, username=name, password=password))
    if user is None:
        error = "That username and password don't match."
        return render(request, "accounts/login.html", context | {"error": error})
    security.release(tries)
    weak = _is_weak(password, user)
    if security.has_totp(user) and not (device and device.owner_id == user.pk and device.two_step):
        request.session.cycle_key()
        request.session["pending"] = {
            "user": user.pk,
            "at": timezone.now().timestamp(),
            "next": where,
            "weak": weak,
            "auth": user.get_session_auth_hash(),
        }
        return redirect("login_code")
    return _finish(request, user, where, bool(device and device.two_step), weak)


@methods("GET", "POST")
@sensitive_post_parameters("code")
def code_view(request: HttpRequest) -> HttpResponse:
    pending = request.session.get("pending")
    if not pending or timezone.now().timestamp() - pending["at"] > PENDING_SECONDS:
        request.session.pop("pending", None)
        return redirect("login")
    user = User.objects.filter(pk=pending["user"], is_active=True).first()
    if user is None or user.get_session_auth_hash() != pending["auth"]:
        request.session.pop("pending", None)
        return redirect("login")
    if request.method != "POST":
        return render(request, "accounts/code.html")
    tries = security.reserve(("code", str(user.pk)), ("ip", security.client_ip(request)))
    if tries is None:
        security.alert(user, "Someone with your password entered too many wrong codes.", timedelta(days=1))
        return render(request, "accounts/code.html", {"error": WAIT}, status=429)
    kind = security.check_second_step(user, request.POST.get("code", "")[:40])
    if not kind:
        return render(request, "accounts/code.html", {"error": "That code isn't right, or was already used."})
    security.release(tries)
    request.session.pop("pending")
    if kind == "recovery":
        left = RecoveryCode.objects.filter(owner=user, used_at__isnull=True).count()
        security.alert(user, f"A recovery code was used to sign in. {left} left.")
    return _finish(request, user, pending["next"], True, pending["weak"])


@members("GET", "POST")
@sensitive_post_parameters("code")
def setup_view(request: HttpRequest) -> HttpResponse:
    """Scan, then prove it with a code. A confirmed authenticator cannot be replaced from here."""
    user = security.person(request)
    if security.has_totp(user):
        device = Device.objects.filter(pk=request.session.get("device"), owner=user).first()
        if settings.STRICT_SIGN_IN and device and not device.two_step:
            # Signed in before the authenticator existed: this browser must now pass the second step too.
            request.session.flush()
            return redirect("login")
        return redirect("security")
    totp, _ = Totp.objects.get_or_create(owner=user, defaults={"secret": pyotp.random_base32()})
    error = ""
    if request.method == "POST":
        tries = security.reserve(("code", str(user.pk)))
        if tries is None:
            error = WAIT
        elif security.check_totp(totp, request.POST.get("code", "")[:40]):
            security.release(tries)
            Totp.objects.filter(pk=totp.pk).update(confirmed_at=timezone.now())
            Device.objects.filter(pk=request.session.get("device"), owner=user).update(two_step=True)
            security.alert(user, "Two-step sign-in was switched on.")
            return render(request, "accounts/codes.html", {"codes": security.new_recovery_codes(user)})
        else:
            error = "That code isn't right. Check the phone's clock and try the next one."
    uri = pyotp.TOTP(totp.secret).provisioning_uri(user.username, issuer_name="Slowtide")
    qr = segno.make(uri, error="m").svg_data_uri(scale=5, border=2, dark="#000", light="#fff")
    return render(request, "accounts/setup.html", {"qr": qr, "uri": uri, "secret": totp.secret, "error": error})


@members("GET")
def security_view(request: HttpRequest) -> HttpResponse:
    user = security.person(request)
    context = {
        "devices": Device.objects.filter(owner=user),
        "this": request.session.get("device"),
        "two_step": security.has_totp(user),
        "codes_left": RecoveryCode.objects.filter(owner=user, used_at__isnull=True).count(),
        "events": SecurityEvent.objects.filter(owner=user)[:15],
    }
    return render(request, "accounts/security.html", context)


@members("POST")
def remove_device_view(request: HttpRequest) -> HttpResponse:
    user, pk = security.person(request), request.POST.get("pk", "")
    mine = Device.objects.filter(owner=user)
    if pk == "others":
        mine.exclude(pk=request.session.get("device")).delete()
    elif pk.isdigit():
        mine.filter(pk=pk).delete()
    messages.success(request, "Signed out there")
    return redirect("security")


@members("POST")
@sensitive_post_parameters("code")
def recovery_view(request: HttpRequest) -> HttpResponse:
    """New recovery codes need a fresh authenticator code, so an unlocked phone alone is not enough."""
    user = security.person(request)
    totp = Totp.objects.filter(owner=user, confirmed_at__isnull=False).first()
    tries = security.reserve(("code", str(user.pk)))
    if totp is None or tries is None or not security.check_totp(totp, request.POST.get("code", "")[:40]):
        messages.error(request, WAIT if tries is None else "That code isn't right.")
        return redirect("security")
    security.release(tries)
    security.alert(user, "New recovery codes were made. The old ones no longer work.")
    return render(request, "accounts/codes.html", {"codes": security.new_recovery_codes(user)})


@members("GET", "POST")
@sensitive_post_parameters()
def password_view(request: HttpRequest) -> HttpResponse:
    user = security.person(request)
    form = PasswordChangeForm(user, request.POST or None)
    if request.method == "POST":
        tries = security.reserve(("code", f"password-{user.pk}"))
        if tries is None:
            form.add_error(None, WAIT)
        elif form.is_valid():
            security.release(tries)
            form.save()
            update_session_auth_hash(request, user)
            request.session.pop("weak_password", None)
            Device.objects.filter(owner=user).exclude(pk=request.session.get("device")).delete()
            security.alert(user, "Your password was changed. Other devices were signed out.")
            messages.success(request, "Password changed")
            return redirect("security")
    return render(request, "accounts/password.html", {"form": form, "weak": request.session.get("weak_password")})


@methods("GET")
def robots_view(request: HttpRequest) -> HttpResponse:
    return HttpResponse("User-agent: *\nDisallow: /\n", content_type="text/plain")
