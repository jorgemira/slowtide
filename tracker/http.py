"""Typed view guards. django-stubs' decorators rely on TypeVars that ty cannot resolve yet."""

from collections.abc import Callable
from functools import wraps
from typing import Any

from django.contrib.auth.views import redirect_to_login
from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed

type View = Callable[..., HttpResponse]


def methods(*allowed: str) -> Callable[[View], View]:
    def decorate(view: View) -> View:
        @wraps(view)
        def wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            if request.method not in {*allowed, *(("HEAD",) if "GET" in allowed else ())}:
                return HttpResponseNotAllowed(allowed)
            return view(request, *args, **kwargs)

        return wrapped

    return decorate


def members(*allowed: str) -> Callable[[View], View]:
    """Signed-in users only. HTMX requests get a full-page redirect instead of a login form in a fragment."""

    def decorate(view: View) -> View:
        @wraps(view)
        def guarded(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            if not request.user.is_authenticated:
                if request.headers.get("HX-Request"):
                    return HttpResponse(status=401, headers={"HX-Redirect": "/login/"})
                return redirect_to_login(request.get_full_path() if request.method == "GET" else "/")
            return view(request, *args, **kwargs)

        return methods(*allowed)(guarded)

    return decorate
