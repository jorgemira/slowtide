from django.conf import settings
from django.contrib import admin
from django.contrib.auth.views import LogoutView
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView
from rest_framework.permissions import IsAuthenticated

from accounts import views
from tracker.api import router

urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("login/code/", views.code_view, name="login_code"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("security/", views.security_view, name="security"),
    path("security/setup/", views.setup_view, name="setup"),
    path("security/device/", views.remove_device_view, name="remove_device"),
    path("security/recovery/", views.recovery_view, name="recovery"),
    path("security/password/", views.password_view, name="password"),
    path("robots.txt", views.robots_view),
    path("api/v1/", include(router.urls)),
    path("api/schema/", SpectacularAPIView.as_view(permission_classes=[IsAuthenticated]), name="schema"),
    path("", include("tracker.urls")),
]
if settings.ADMIN_ENABLED:
    urlpatterns.insert(0, path("admin/", admin.site.urls))
