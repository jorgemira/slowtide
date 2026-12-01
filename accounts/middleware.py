from collections.abc import Callable
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import logout
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.utils import timezone

from accounts import security
from accounts.models import Device

SMALL, LARGE = 256 * 1024, 20 * 1024 * 1024
OPEN_PATHS = ("/static/", "/login/", "/logout/", "/sw.js", "/manifest.webmanifest", "/robots.txt")


class Guard:
    """Runs after authentication and before any request body is read."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self._oversized(request) or self._gate(request) or self.get_response(request)
        response["X-Robots-Tag"] = "noindex, nofollow"
        response["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
        if not request.path.startswith("/static/"):
            response.setdefault("Cache-Control", "private, no-store")
        return response

    def _oversized(self, request: HttpRequest) -> HttpResponse | None:
        """Strangers may not make the Pi read or store large uploads."""
        allowed = LARGE if request.user.is_authenticated and request.path == "/more/import/" else SMALL
        try:
            length = int(request.META.get("CONTENT_LENGTH") or 0)
        except ValueError:
            length = -1
        if request.headers.get("Transfer-Encoding") or not 0 <= length <= allowed:
            return HttpResponse("Too large", status=413, content_type="text/plain")
        return None

    def _gate(self, request: HttpRequest) -> HttpResponse | None:
        if not settings.STRICT_SIGN_IN or not request.user.is_authenticated:
            return None
        if request.path.startswith(OPEN_PATHS):
            return None
        user = security.person(request)
        device = Device.objects.filter(pk=request.session.get("device"), owner=user).first()
        if device is None:  # removed from the device list, or a session from before this existed
            logout(request)
            return self._to(request, "/login/")
        now = timezone.now()
        if now - device.last_seen > timedelta(hours=1):
            Device.objects.filter(pk=device.pk).update(last_seen=now)
        if request.session.get("weak_password") and request.path != "/security/password/":
            return self._to(request, "/security/password/")
        if request.path.startswith("/security/"):
            return None
        if not security.has_totp(user) or not device.two_step:
            return self._to(request, "/security/setup/")
        return None

    @staticmethod
    def _to(request: HttpRequest, where: str) -> HttpResponse:
        if request.headers.get("HX-Request"):
            return HttpResponse(status=401, headers={"HX-Redirect": where})
        if request.method != "GET":  # an offline replay must see a refusal, not a redirect it takes for success
            return HttpResponse("Sign in again", status=401, content_type="text/plain")
        return redirect(where)
