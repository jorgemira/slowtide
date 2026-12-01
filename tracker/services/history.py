"""All writes to user data go through here, so every change is validated, logged and undoable."""

import json
import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any

from django.core import serializers
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from tracker.models import (
    Activity,
    Change,
    DayLog,
    Goal,
    Marker,
    Meal,
    Owned,
    PlanPhase,
    Preference,
    Profile,
    SavedMeal,
    Trip,
    WeightEntry,
)

_MODELS: tuple[type[Owned], ...] = (
    Profile,
    Goal,
    PlanPhase,
    WeightEntry,
    DayLog,
    Meal,
    Activity,
    SavedMeal,
    Marker,
    Trip,
    Preference,
)
TRACKED: dict[str, type[Owned]] = {m._meta.model_name or "": m for m in _MODELS}


class UndoConflict(Exception):
    """Something edited the same record after the change being undone."""


def snapshot(obj: Owned) -> dict[str, Any]:
    return json.loads(serializers.serialize("json", [obj]))[0]


class Recorder:
    """Collects related writes under one batch id."""

    def __init__(self, owner: User, label: str):
        self.owner, self.label, self.batch = owner, label[:120], uuid.uuid4()
        self.count = 0

    def _log(self, obj: Owned, pk: int, before: dict | None, after: dict | None) -> None:
        Change.objects.create(
            owner=self.owner,
            batch=self.batch,
            label=self.label,
            model=obj._meta.model_name,
            object_id=pk,
            before=before,
            after=after,
        )
        self.count += 1

    def save(self, obj: Owned) -> None:
        if obj.owner_id != self.owner.pk:  # type: ignore[attr-defined]
            raise PermissionError("Not your record")
        obj.full_clean()
        with transaction.atomic():
            old = type(obj)._default_manager.filter(pk=obj.pk).first() if obj.pk else None
            before = snapshot(old) if old else None
            obj.save()
            obj.refresh_from_db()
            after = snapshot(obj)
            if before != after:
                self._log(obj, obj.pk, before, after)

    def delete(self, obj: Owned) -> None:
        if obj.owner_id != self.owner.pk:  # type: ignore[attr-defined]
            raise PermissionError("Not your record")
        with transaction.atomic():
            pk, before = obj.pk, snapshot(obj)
            obj.delete()
            self._log(obj, pk, before, None)


@dataclass(frozen=True)
class Past[T: Owned]:
    """Every version of one kind of record. Records without history count as always having been there."""

    always: list[T]
    versions: dict[int, list[tuple[date, dict | None]]]  # oldest first; a None state means it did not exist

    @property
    def days(self) -> set[date]:
        return {day for steps in self.versions.values() for day, _ in steps if day != date.min}

    def at(self, day: date) -> list[T]:
        """The records as they stood at the end of that day."""
        states = ([state for when, state in steps if when <= day][-1] for steps in self.versions.values())
        rows = [state for state in states if state]
        found = [restored.object for restored in serializers.deserialize("json", json.dumps(rows))]
        return [*self.always, *found]  # ty: ignore[invalid-explicit-return]


def as_of[T: Owned](owner: User, model: type[T]) -> Past[T]:
    versions: dict[int, list[tuple[date, dict | None]]] = {}
    changes = Change.objects.filter(owner=owner, model=model._meta.model_name, undone=False).order_by("pk")
    for c in changes:
        steps = versions.setdefault(c.object_id, [(date.min, c.before)])
        steps.append((timezone.localdate(c.at), c.after))
    always = model._default_manager.filter(owner=owner).exclude(pk__in=versions)
    return Past(list(always), versions)


def undo(owner: User, batch: uuid.UUID) -> str:
    """Restore the state before a batch, all or nothing. Refuses to clobber later edits."""
    with transaction.atomic():
        changes = list(Change.objects.filter(owner=owner, batch=batch, undone=False).order_by("-pk"))
        if not changes:
            raise UndoConflict("Nothing left to undo.")
        for change in changes:
            model = TRACKED[change.model]
            current = model._default_manager.filter(pk=change.object_id, owner=owner).first()
            now = snapshot(current) if current else None
            if now != change.after:
                raise UndoConflict("This was edited again later, so undoing would lose that newer edit.")
            try:
                # A savepoint keeps a constraint failure from poisoning the outer transaction.
                with transaction.atomic():
                    _restore(change, current)
            except Exception as exc:
                raise UndoConflict("A newer record takes its place, so it can't be restored.") from exc
        Change.objects.filter(pk__in=[c.pk for c in changes]).update(undone=True)
        return changes[0].label


def _restore(change: Change, current: Owned | None) -> None:
    if change.before is None:
        if current:
            current.delete()
        return
    restored = next(iter(serializers.deserialize("json", json.dumps([change.before]))))
    restored.object._state.adding = current is None  # otherwise the row clashes with itself
    restored.object.full_clean()  # type: ignore[union-attr]
    restored.save()
