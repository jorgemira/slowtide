"""JSON API. Every queryset is limited to the caller and every write is recorded in the history."""

from typing import Any, cast

from django.core.exceptions import ValidationError as ModelError
from rest_framework import serializers, viewsets
from rest_framework.exceptions import ValidationError
from rest_framework.routers import DefaultRouter

from accounts.models import User
from tracker.models import Activity, DayLog, Goal, Marker, Meal, PlanPhase, Profile, SavedMeal, Trip, WeightEntry
from tracker.services.history import Recorder

EXCLUDED = ["owner"]


class OwnedViewSet(viewsets.ModelViewSet):
    def get_queryset(self) -> Any:
        return super().get_queryset().filter(owner=self.request.user.pk).order_by("pk")

    def _record(self, obj: Any, verb: str) -> None:
        rec = Recorder(cast(User, self.request.user), f"API: {obj._meta.verbose_name} {verb}")
        try:
            rec.delete(obj) if verb == "deleted" else rec.save(obj)
        except ModelError as exc:
            raise ValidationError(exc.messages) from exc

    def perform_create(self, serializer: Any) -> None:
        obj = serializer.Meta.model(owner=self.request.user, **serializer.validated_data)
        self._record(obj, "created")
        serializer.instance = obj

    def perform_update(self, serializer: Any) -> None:
        for name, value in serializer.validated_data.items():
            setattr(serializer.instance, name, value)
        self._record(serializer.instance, "updated")

    def perform_destroy(self, instance: Any) -> None:
        self._record(instance, "deleted")


def viewset_for(target: Any, read_only: tuple[str, ...] = ()) -> type[OwnedViewSet]:
    meta = type("Meta", (), {"model": target, "exclude": EXCLUDED, "read_only_fields": read_only})
    serializer = type(f"{target.__name__}Serializer", (serializers.ModelSerializer,), {"Meta": meta})
    attrs = {"serializer_class": serializer, "queryset": target.objects.all()}
    return type(f"{target.__name__}ViewSet", (OwnedViewSet,), attrs)


router = DefaultRouter()
for path, item in {
    "weights": WeightEntry,
    "days": DayLog,
    "meals": Meal,
    "activities": Activity,
    "goal": Goal,
    "profile": Profile,
    "phases": PlanPhase,
    "saved-meals": SavedMeal,
    "markers": Marker,
    "trips": Trip,
}.items():
    has_source = any(f.name == "source" for f in item._meta.get_fields())
    router.register(path, viewset_for(item, ("source",) if has_source else ()), basename=path)
