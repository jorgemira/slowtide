from django.contrib import admin

from tracker import models

for model in (
    models.Profile,
    models.Goal,
    models.PlanPhase,
    models.WeightEntry,
    models.DayLog,
    models.Meal,
    models.SavedMeal,
    models.Marker,
    models.Advice,
    models.Trip,
    models.Preference,
    models.WeeklyEmail,
    models.Activity,
    models.Change,
):
    admin.site.register(model)
