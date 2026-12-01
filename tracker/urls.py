from django.urls import path

from tracker import views

urlpatterns = [
    path("", views.today_view, name="today"),
    path("day/<str:day>/", views.day_view, name="day"),
    path("day/<str:day>/<str:name>/", views.day_action, name="day_action"),
    path("blanks/dismiss/", views.dismiss_blanks, name="dismiss_blanks"),
    path("undo/<uuid:batch>/", views.undo_view, name="undo"),
    path("calendar/", views.calendar_view, name="calendar"),
    path("calendar/bulk/", views.bulk_view, name="bulk"),
    path("calendar/go/", views.go_view, name="go"),
    path("calendar/<str:month>/", views.calendar_view, name="calendar_month"),
    path("trends/", views.trends_view, name="trends"),
    path("trends/data/", views.chart_data, name="chart_data"),
    path("plan/", views.plan_view, name="plan"),
    path("plan/phase/", views.phase_view, name="phase_new"),
    path("plan/phase/<int:pk>/", views.phase_view, name="phase"),
    path("more/", views.more_view, name="more"),
    path("more/import/", views.import_view, name="import"),
    path("more/export/", views.export_view, name="export"),
    path("more/meals/", views.saved_meals_view, name="saved_meals"),
    path("more/meals/<int:pk>/", views.saved_meals_view, name="saved_meal"),
    path("trends/markers/", views.markers_view, name="markers"),
    path("trends/markers/<int:pk>/", views.markers_view, name="marker"),
    path("more/history/", views.history_view, name="history"),
    path("session/", views.session_check, name="session"),
    path("manifest.webmanifest", views.manifest, name="manifest"),
    path("sw.js", views.service_worker, name="sw"),
]
