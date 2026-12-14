import csv
import io
import json
import uuid
import zipfile
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.forms import ModelForm
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse, QueryDict
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from accounts.models import User
from tracker import forms
from tracker.http import members, methods
from tracker.models import (
    Activity,
    Advice,
    Change,
    DayLog,
    Goal,
    Marker,
    Meal,
    PlanPhase,
    Preference,
    ProcessedOperation,
    Profile,
    SavedMeal,
    Trip,
    WeightEntry,
)
from tracker.services import (
    hindsight,
    history,
    importers,
    milestones,
    offsite,
    overview,
    rawdata,
    report,
    rowing,
    swing,
    workouts,
)
from tracker.services.history import TRACKED, Recorder, UndoConflict
from tracker.services.plan import COMEBACK_LENGTH, Plan, clashes

BLANK_LOOKBACK = 7
MAX_BULK_DAYS = 62


def person(request: HttpRequest) -> User:
    assert isinstance(request.user, User)  # noqa: S101 - narrows the type; login_required guarantees it
    return request.user


def today() -> date:
    return timezone.localdate()


def parse_day(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise Http404 from exc


def own_or_new(model: Any, owner: User, day: date) -> Any:
    return model.objects.filter(owner=owner, date=day).first() or model(owner=owner, date=day)


# ── Day screen ──────────────────────────────────────────────────────────────


def day_context(request: HttpRequest, day: date) -> dict[str, Any]:
    owner, now = person(request), today()
    monday = day - timedelta(day.weekday())
    week = overview.days(owner, monday, monday + timedelta(6), now)
    state = next(d for d in week if d.date == day)
    context: dict[str, Any] = {
        "state": state,
        "week": week,
        "day": day,
        "today": now,
        "is_today": day == now,
        "prev": day - timedelta(1),
        "next": day + timedelta(1),
        "o": overview.build(owner, now),
        "extras": forms.ExtrasForm(instance=state.log or DayLog()),
        "op_id": uuid.uuid4(),
        "kinds": Activity.Kind.choices,
        "levels": Activity.Level.choices,
        "slots": Meal.Slot.choices,
        "qualities": Meal.Quality.choices,
        "sizes": Meal.Size.choices,
        "saved": SavedMeal.objects.filter(owner=owner),
        "workouts": workouts.grouped(),
        "recent_rows": recent_rows(owner),
        "favourites": Meal.objects.filter(owner=owner, favourite=True).order_by("-pk")[:8],
        "last_weight": WeightEntry.objects.filter(owner=owner, date__lte=day).last(),
    }
    if state.weight:
        context["swing"] = swing.explain(owner, day, context["o"].weights)
    planned = Plan(owner).on(day)
    context |= {"plan": planned, "open": open_sections(owner, state), "cards": relevant_cards(state)}
    if planned.comeback:
        context |= {"comeback_day": (day - planned.comeback.end).days, "comeback_length": COMEBACK_LENGTH}
    if not any(m.slot == Meal.Slot.BREAKFAST for m in state.meals):
        context["usual_breakfast"] = planned.breakfast
    if day == now:
        fresh = milestones.reached(context["o"].goal, context["o"].trend)
        context["milestones"] = [m for m in fresh if (now - m.date).days <= 1]
        yesterday = overview.days(owner, now - timedelta(1), now - timedelta(1), now)[0]
        # You only know in the morning whether last night's fast held.
        if timezone.localtime().hour < 12 and yesterday.planned_fast and not (yesterday.log and yesterday.log.fast):
            context["last_night"] = yesterday
        dismissed = request.session.get("blank_dismissed", "")
        start = now - timedelta(BLANK_LOOKBACK)
        blanks = [
            d.date
            for d in overview.days(owner, start, now - timedelta(1), now)
            if d.blank and d.date.isoformat() > dismissed
        ]
        if Change.objects.filter(owner=owner, at__date__lt=now).exists():
            context["blanks"] = blanks
    return context


def relevant_cards(state: overview.DayState) -> dict[str, bool]:
    """Fast and gym cards only on their days, or when something is already logged there. Rowing is daily."""
    return {
        "dinner": state.planned_fast or bool(state.log and state.log.fast),
        "gym": state.planned_gym or state.gym_done,
        "rowing": state.trip is None or state.row_done,
    }


def open_sections(owner: User, state: overview.DayState) -> set[str]:
    """Which cards start unfolded: the ones still waiting for an answer."""
    pref = Preference.objects.filter(owner=owner).first() or Preference(owner=owner)
    log = state.log
    waiting = {
        "weight": not state.weight,
        "dinner": not (log and log.fast),
        "food": not (log and log.ate),
        "rowing": not state.row_done,
        "gym": not state.gym_done,
        "other": False,
        "details": False,
    }
    if not pref.quiet:
        waiting |= dict.fromkeys(("weight", "dinner", "food", "rowing", "gym"), True)
    return {name for name, show in waiting.items() if show and name not in pref.hidden and not state.trip}


def day_response(
    request: HttpRequest, day: date, toast: str = "", recorder: Recorder | None = None, error: str = ""
) -> HttpResponse:
    if not request.headers.get("HX-Request"):
        if error:
            return HttpResponse(error, status=422, content_type="text/plain")
        return redirect("day", day=day.isoformat())
    context = day_context(request, day) | {
        "toast": error or toast,
        "toast_error": bool(error),
        "undo": recorder.batch if recorder and recorder.count else None,
    }
    return render(request, "tracker/_day.html", context)


@members("GET")
def today_view(request: HttpRequest) -> HttpResponse:
    if not Goal.objects.filter(owner=person(request)).exists():
        return redirect("plan")
    return render(request, "tracker/day.html", day_context(request, today()))


@members("GET")
def day_view(request: HttpRequest, day: str) -> HttpResponse:
    return render(request, "tracker/day.html", day_context(request, parse_day(day)))


def recent_rows(owner: User) -> list[workouts.Workout]:
    """The last few different PyRow workouts, for logging the same one again."""
    titles = Activity.objects.filter(owner=owner, kind="row").order_by("-date", "-pk").values_list("title", flat=True)
    known = workouts.library()
    return [known[t] for t in dict.fromkeys(titles[:60]) if t in known][:4]


DayAction = Callable[[HttpRequest, date, User], tuple[str, Recorder]]
ACTIONS: dict[str, DayAction] = {}


def action(func: DayAction) -> DayAction:
    ACTIONS[getattr(func, "__name__", "")] = func
    return func


def problem(exc: ValidationError) -> str:
    return " ".join(exc.messages)


@members("POST")
def day_action(request: HttpRequest, day: str, name: str) -> HttpResponse:
    """Every quick-log button lands here. An operation id makes offline replays idempotent."""
    when, owner = parse_day(day), person(request)
    handler = ACTIONS.get(name)
    if handler is None:
        raise Http404
    if when > today():
        return day_response(request, when, error="You can't log a day that hasn't happened yet.")
    try:
        op_id = uuid.UUID(request.POST["op_id"]) if request.POST.get("op_id") else None
    except ValueError:
        op_id = None
    try:
        with transaction.atomic():
            if op_id:
                _, fresh = ProcessedOperation.objects.get_or_create(owner=owner, op_id=op_id)
                if not fresh:
                    return day_response(request, when, "Already saved")
            toast, recorder = handler(request, when, owner)
    except ValidationError as exc:
        return day_response(request, when, error=problem(exc))
    except IntegrityError:
        return day_response(request, when, error="That conflicted with another save. Please try again.")
    # An offline entry for another day was replayed from this screen: stay on the screen's day.
    return day_response(request, parse_day(request.POST.get("view") or day), toast, recorder)


def save_form(recorder: Recorder, form: ModelForm) -> Any:
    if not form.is_valid():
        raise ValidationError(
            [
                f"{form.fields[f].label or f if f in form.fields else ''}: {e}".lstrip(": ")
                for f, errors in form.errors.items()
                for e in errors
            ]
        )
    obj = form.save(commit=False)
    recorder.save(obj)
    return obj


def choice(request: HttpRequest, allowed: list[str], field: str = "value") -> str:
    value = request.POST.get(field, "")
    if value not in allowed:
        raise ValidationError("Unknown option.")
    return value


@action
def weight(request: HttpRequest, day: date, owner: User) -> tuple[str, Recorder]:
    entry = own_or_new(WeightEntry, owner, day)
    if not request.POST.get("kg", "").strip():
        rec = Recorder(owner, f"Removed weight for {day:%d %b}")
        if entry.pk:
            rec.delete(entry)
        return "Weight cleared", rec
    rec = Recorder(owner, f"Weight for {day:%d %b}")
    entry.source = "manual"
    obj = save_form(rec, forms.WeightForm(request.POST, instance=entry))
    return f"{obj.kg:g} kg saved", rec


def set_log(request: HttpRequest, day: date, owner: User, field: str, options: list[str]) -> tuple[str, Recorder]:
    value = choice(request, options)
    log = own_or_new(DayLog, owner, day)
    # Tapping the selected option again clears it back to unknown (but an offline replay never toggles).
    setattr(log, field, "" if getattr(log, field) == value and request.headers.get("HX-Request") else value)
    rec = Recorder(owner, f"{'Fast' if field == 'fast' else 'Food'} for {day:%d %b}")
    rec.save(log)
    return "Saved", rec


@action
def fast(request: HttpRequest, day: date, owner: User) -> tuple[str, Recorder]:
    return set_log(request, day, owner, "fast", DayLog.Fast.values)


@action
def ate(request: HttpRequest, day: date, owner: User) -> tuple[str, Recorder]:
    return set_log(request, day, owner, "ate", DayLog.Ate.values)


@action
def extras(request: HttpRequest, day: date, owner: User) -> tuple[str, Recorder]:
    rec = Recorder(owner, f"Details for {day:%d %b}")
    save_form(rec, forms.ExtrasForm(request.POST, instance=own_or_new(DayLog, owner, day)))
    return "Details saved", rec


@action
def activity(request: HttpRequest, day: date, owner: User) -> tuple[str, Recorder]:
    pk = request.POST.get("pk")
    obj = find(Activity, owner, pk) if pk else Activity(owner=owner, date=day)
    rec = Recorder(owner, f"Exercise for {day:%d %b}")
    obj.source = "manual"
    saved = save_form(rec, forms.ActivityForm(with_workout(only_its_fields(request.POST), obj), instance=obj))
    return f"{saved.get_kind_display()} saved", rec


# Rowing effort is never typed: it comes from the chosen PyRow workout's difficulty.
KIND_FIELDS = {"row": {"level", "distance_km"}, "gym": {"effort"}}
OPTIONAL = {"level", "distance_km", "effort"}


def only_its_fields(post: QueryDict) -> QueryDict:
    """The form hides what a kind doesn't use, but hidden fields still arrive: a level chosen before switching
    from rowing to a walk must not be saved, and a rowing effort comes only from its workout."""
    unused = OPTIONAL - KIND_FIELDS.get(post.get("kind", ""), {"distance_km", "effort"})
    if not any(post.get(name) for name in unused):
        return post
    data = post.copy()
    for name in unused:
        data.pop(name, None)
    return data


def with_workout(post: QueryDict, before: Activity) -> QueryDict:
    """Fill name, level, minutes and effort from the chosen PyRow workout. Minutes typed by hand win (a session cut
    short); the effort is the workout's difficulty, so how hard it was never needs asking."""
    name = post.get("workout", "")
    if not name or post.get("kind") != "row":
        return post
    workout = workouts.library().get(name)
    if workout is None:
        raise ValidationError("Unknown workout.")
    data = post.copy()
    data["title"], data["level"], data["effort"] = workout.name, workout.level, str(workout.difficulty)
    typed = post.get("minutes", "").strip()
    switched = before.pk and before.title != name and typed == f"{before.minutes or 0:g}"
    if not typed or switched:
        data["minutes"] = f"{workout.minutes:g}"
    return data


@action
def effort(request: HttpRequest, day: date, owner: User) -> tuple[str, Recorder]:
    """One-tap rating for a session that has none."""
    value = choice(request, [str(n) for n in range(1, 11)])
    obj = find(Activity, owner, request.POST.get("pk"))
    obj.effort = int(value)
    rec = Recorder(owner, f"Effort for {day:%d %b}")
    rec.save(obj)
    return "Effort saved", rec


@action
def skip_comeback(request: HttpRequest, day: date, owner: User) -> tuple[str, Recorder]:
    rec = Recorder(owner, "Back to the full plan")
    trip = Plan(owner).comeback(day)
    if trip:
        trip.comeback = False
        rec.save(trip)
    return "Back to the full plan", rec


@action
def end_trip(request: HttpRequest, day: date, owner: User) -> tuple[str, Recorder]:
    """Home early: the trip ends the day before, or disappears if it only started today."""
    trip = Plan(owner).trip(day)
    rec = Recorder(owner, "Trip ended early")
    if trip and trip.start < day:
        trip.end = day - timedelta(1)
        rec.save(trip)
    elif trip:
        rec.delete(trip)
    return "Welcome back", rec


@action
def saved_meal(request: HttpRequest, day: date, owner: User) -> tuple[str, Recorder]:
    item = find(SavedMeal, owner, request.POST.get("pk"))
    rec = Recorder(owner, f"{item.text} on {day:%d %b}")
    rec.save(Meal(owner=owner, date=day, slot=item.slot, text=item.text, kcal=item.kcal, protein_g=item.protein_g))
    return f"{item.text} added", rec


@action
def gym(request: HttpRequest, day: date, owner: User) -> tuple[str, Recorder]:
    rec = Recorder(owner, f"Gym for {day:%d %b}")
    if Activity.objects.filter(owner=owner, date=day, kind="gym").exists():
        return "Gym is already logged", rec
    rec.save(Activity(owner=owner, date=day, kind="gym", minutes=60))
    return "Gym done", rec


@action
def meal(request: HttpRequest, day: date, owner: User) -> tuple[str, Recorder]:
    pk = request.POST.get("pk")
    obj = find(Meal, owner, pk) if pk else Meal(owner=owner, date=day)
    rec = Recorder(owner, f"Meal for {day:%d %b}")
    obj.source = "manual"
    save_form(rec, forms.MealForm(request.POST, instance=obj))
    return "Meal saved", rec


@action
def repeat_meal(request: HttpRequest, day: date, owner: User) -> tuple[str, Recorder]:
    rec = Recorder(owner, f"Meal for {day:%d %b}")
    rec.save(copy_of(find(Meal, owner, request.POST.get("pk")), day))
    return "Meal added", rec


@action
def copy_meals(request: HttpRequest, day: date, owner: User) -> tuple[str, Recorder]:
    rec = Recorder(owner, f"Copied meals to {day:%d %b}")
    for item in Meal.objects.filter(owner=owner, date=day - timedelta(1)):
        rec.save(copy_of(item, day))
    return (f"{rec.count} meals copied" if rec.count else "Nothing was logged the day before"), rec


@action
def remove(request: HttpRequest, day: date, owner: User) -> tuple[str, Recorder]:
    model = {"meal": Meal, "activity": Activity}.get(request.POST.get("model", ""))
    if model is None:
        raise ValidationError("Unknown record.")
    rec = Recorder(owner, f"Removed {model._meta.verbose_name} on {day:%d %b}")
    rec.delete(find(model, owner, request.POST.get("pk")))
    return "Removed", rec


@action
def as_planned(request: HttpRequest, day: date, owner: User) -> tuple[str, Recorder]:
    rec = Recorder(owner, f"{day:%d %b} as planned")
    apply_planned(rec, owner, day)
    return ("Logged as planned" if rec.count else "Nothing new to log"), rec


def add_usual_breakfast(rec: Recorder, owner: User, day: date) -> None:
    text = Plan(owner).on(day).breakfast
    if text and not Meal.objects.filter(owner=owner, date=day, slot=Meal.Slot.BREAKFAST).exists():
        rec.save(Meal(owner=owner, date=day, slot=Meal.Slot.BREAKFAST, text=text))


@action
def usual_breakfast(request: HttpRequest, day: date, owner: User) -> tuple[str, Recorder]:
    rec = Recorder(owner, f"Usual breakfast for {day:%d %b}")
    add_usual_breakfast(rec, owner, day)
    return ("Breakfast saved" if rec.count else "Breakfast is already logged"), rec


def apply_planned(rec: Recorder, owner: User, day: date) -> None:
    """Fill only what is unknown; an explicit answer is never overwritten."""
    planned = Plan(owner).on(day)
    log = own_or_new(DayLog, owner, day)
    if planned.fast and not log.fast:
        log.fast = DayLog.Fast.YES
    if not log.ate:
        log.ate = DayLog.Ate.NORMAL
    rec.save(log)
    add_usual_breakfast(rec, owner, day)
    if planned.gym and not Activity.objects.filter(owner=owner, date=day, kind="gym").exists():
        rec.save(Activity(owner=owner, date=day, kind="gym", minutes=60))


def find(model: Any, owner: User, pk: str | None) -> Any:
    obj = model.objects.filter(owner=owner, pk=pk).first() if pk and pk.isdigit() else None
    if obj is None:
        raise ValidationError("That record no longer exists.")
    return obj


def copy_of(source: Meal, day: date) -> Meal:
    return Meal(
        owner=source.owner,
        date=day,
        slot=source.slot,
        text=source.text,
        quality=source.quality,
        size=source.size,
        kcal=source.kcal,
        protein_g=source.protein_g,
        private=source.private,
    )


@members("POST")
def dismiss_blanks(request: HttpRequest) -> HttpResponse:
    request.session["blank_dismissed"] = (today() - timedelta(1)).isoformat()
    return day_response(request, today())


@members("POST")
def undo_view(request: HttpRequest, batch: uuid.UUID) -> HttpResponse:
    try:
        text, error = f"Undone: {history.undo(person(request), batch)}", False
    except UndoConflict as exc:
        text, error = str(exc), True
    if request.headers.get("HX-Request"):
        day = parse_day(request.POST.get("view") or today().isoformat())
        return day_response(request, day, "" if error else text, error=text if error else "")
    (messages.error if error else messages.success)(request, text)
    return redirect("history")


# ── Calendar ────────────────────────────────────────────────────────────────


@members("GET")
def calendar_view(request: HttpRequest, month: str = "") -> HttpResponse:
    try:
        first = datetime.strptime(month, "%Y-%m").date() if month else today().replace(day=1)
        previous, following = (first - timedelta(1)).replace(day=1), (first + timedelta(32)).replace(day=1)
        start = first - timedelta(first.weekday())
        end = following - timedelta(1)
        end += timedelta(6 - end.weekday())
    except (ValueError, OverflowError) as exc:
        raise Http404 from exc
    context = {
        "days": overview.days(person(request), start, end, today()),
        "first": first,
        "today": today(),
        "prev": previous,
        "next": following,
    }
    return render(request, "tracker/calendar.html", context)


@members("GET")
def go_view(request: HttpRequest) -> HttpResponse:
    return redirect("day", day=parse_day(request.GET.get("day", "")).isoformat())


BULK = {"fasted", "not_fasted", "gym", "light", "normal", "heavy", "planned"}


@members("POST")
def bulk_view(request: HttpRequest) -> HttpResponse:
    owner, what = person(request), request.POST.get("what", "")
    days = sorted({parse_day(d) for d in request.POST.getlist("days")})
    back = redirect("calendar_month", month=request.POST.get("month") or f"{today():%Y-%m}")
    if what not in BULK or not days or len(days) > MAX_BULK_DAYS or days[-1] > today():
        messages.error(request, "Pick some past days and an action.")
        return back
    rec = Recorder(owner, f"{what.replace('_', ' ').capitalize()} on {len(days)} days")
    with transaction.atomic():
        for day in days:
            if what == "planned":
                apply_planned(rec, owner, day)
            elif what == "gym":
                if not Activity.objects.filter(owner=owner, date=day, kind="gym").exists():
                    rec.save(Activity(owner=owner, date=day, kind="gym", minutes=60))
            else:
                log = own_or_new(DayLog, owner, day)
                if what in DayLog.Ate.values:
                    log.ate = what
                else:
                    log.fast = DayLog.Fast.YES if what == "fasted" else DayLog.Fast.NO
                rec.save(log)
    messages.success(request, f"{rec.label}: {rec.count} changes", extra_tags=str(rec.batch) if rec.count else "")
    return back


# ── Trends ──────────────────────────────────────────────────────────────────


@members("GET")
def trends_view(request: HttpRequest) -> HttpResponse:
    owner, now = person(request), today()
    monday = now - timedelta(now.weekday())
    start = monday - timedelta(weeks=11)
    states = overview.days(owner, start, monday + timedelta(6), now)
    weeks = []
    for n in range(0, len(states), 7):
        chunk = states[n : n + 7]
        acts = [a for d in chunk for a in d.activities]
        # Last night's fast is still open today, so it only counts once answered.
        planned = [d for d in chunk if d.planned_fast and (d.date < now or d.fasted)]
        answered = [d for d in planned if d.log and d.log.fast]
        weeks.append(
            {
                "start": chunk[0].date,
                "gym": sum(a.kind == "gym" for a in acts),
                "row": round(sum(a.minutes or 0 for a in acts if a.kind == "row")),
                "gym_min": round(sum(a.minutes or 0 for a in acts if a.kind == "gym")),
                "other": round(sum(a.minutes or 0 for a in acts if a.kind not in ("gym", "row"))),
                "fasts": sum(d.fasted for d in chunk),
                "planned": len(planned),
                "answered": len(answered),
            }
        )
    logged = sum(not d.blank for d in states if d.date <= now)
    total = sum(d.date <= now for d in states)
    o = overview.build(owner, now)
    return render(
        request,
        "tracker/trends.html",
        {
            "o": o,
            "markers": Marker.objects.filter(owner=owner),
            "rowing": rowing.advise(owner, now),
            "reached": milestones.reached(o.goal, o.trend),
            "coming": milestones.upcoming(o.goal, o.current),
            "ranges": [(30, "30 days"), (90, "90 days"), (365, "Year"), (0, "All")],
            "weeks": weeks[::-1],
            "today": now,
            "logged": logged,
            "total": total,
            "heat": states,
            "recent": list(zip(o.weights, [v for _, v in o.trend], strict=True))[-30:][::-1],
        },
    )


@members("GET")
def chart_data(request: HttpRequest) -> JsonResponse:
    owner, now = person(request), today()
    o = overview.build(owner, now)
    try:
        span = int(request.GET.get("days", "90"))
    except ValueError:
        span = 90
    since = now - timedelta(span) if 0 < span <= 3650 else date.min
    until = o.goal.target_date if o.goal and request.GET.get("future") == "1" else now
    ahead = None
    if o.fit and until > now:
        plan, span_days = Plan(owner), (until - now).days
        steps = [now + timedelta(n) for n in range(0, span_days, 3)] + [until]
        ahead = [(d, *o.fit.at(d, plan.active_days(now, d))) for d in steps]

    def cut(points):
        return [(d.isoformat(), v) for d, v in points if since <= d <= until]

    markers = [m for m in Marker.objects.filter(owner=owner) if since <= m.date <= until]
    monday = now - timedelta(now.weekday())
    week_minutes = {monday - timedelta(weeks=n): [0.0, 0.0, 0.0] for n in range(11, -1, -1)}
    for a in Activity.objects.filter(owner=owner, date__gte=min(week_minutes), minutes__isnull=False):
        bucket = week_minutes.get(a.date - timedelta(a.date.weekday()))
        if bucket:
            bucket[{"row": 0, "gym": 1}.get(a.kind, 2)] += a.minutes or 0
    return JsonResponse(
        {
            "weights": cut(o.weights),
            "trend": cut(o.trend),
            "path": cut(o.path),
            "markers": [(m.date.isoformat(), m.label) for m in markers],
            "ahead": [(d.isoformat(), mid, low, high) for d, mid, low, high in ahead] if ahead else [],
            "target": o.goal.target_kg if o.goal else None,
            "weeks": [(d.isoformat(), *(round(v) for v in values)) for d, values in week_minutes.items()],
        }
    )


@members("GET")
def weigh_in_view(request: HttpRequest, day: str) -> HttpResponse:
    """What one weigh-in means, for a tap on the chart."""
    when = parse_day(day)
    found = swing.explain(person(request), when)
    if found is None:
        raise Http404
    return render(request, "tracker/_swing.html", {"swing": found, "swing_day": when})


@members("GET")
def then_view(request: HttpRequest) -> HttpResponse:
    past = hindsight.build(person(request), today())
    return render(request, "tracker/then.html", {"past": past})


@members("GET")
def then_data(request: HttpRequest) -> JsonResponse:
    past = hindsight.build(person(request), today())
    return JsonResponse(
        {
            "weights": [(d.isoformat(), kg) for d, kg in past.weights],
            "trend": [(d.isoformat(), kg) for d, kg in past.trend],
            "step": hindsight.STEP,
            "near": hindsight.NEAR,
            "horizons": hindsight.HORIZONS,
            "snapshots": [(s.day.isoformat(), s.now, s.ahead) for s in past.snapshots],
        }
    )


# ── Plan ────────────────────────────────────────────────────────────────────


@members("GET", "POST")
def plan_view(request: HttpRequest) -> HttpResponse:
    owner = person(request)
    goal = Goal.objects.filter(owner=owner).first() or Goal(owner=owner)
    profile = Profile.objects.filter(owner=owner).first() or Profile(owner=owner)
    new = not goal.pk
    which = request.POST.get("form")
    goal_form = forms.GoalForm(request.POST if which == "goal" else None, instance=goal, prefix="g")
    profile_form = forms.ProfileForm(request.POST if which == "profile" else None, instance=profile, prefix="p")
    if request.method == "POST":
        form = goal_form if which == "goal" else profile_form
        if form.is_valid():
            rec = Recorder(owner, "Goal" if which == "goal" else "Profile")
            rec.save(form.save(commit=False))
            messages.success(request, "Saved", extra_tags=str(rec.batch) if rec.count else "")
            return redirect("plan")
    phases = list(PlanPhase.objects.filter(owner=owner))
    current = Plan(owner).phase(today())
    return render(
        request,
        "tracker/plan.html",
        {
            "goal_form": goal_form,
            "profile_form": profile_form,
            "new": new,
            "o": overview.build(owner, today()),
            "trips": Trip.objects.filter(owner=owner).order_by("-start")[:12],
            "phases": [(p, clashes(p), bool(current and p.pk == current.pk)) for p in phases],
        },
    )


@members("GET", "POST")
def phase_view(request: HttpRequest, pk: int | None = None) -> HttpResponse:
    owner = person(request)
    phase = get_object_or_404(PlanPhase, pk=pk, owner=owner) if pk else PlanPhase(owner=owner)
    form = forms.PhaseForm(request.POST or None, instance=phase)
    if request.method == "POST":
        rec = Recorder(owner, f"Plan phase {phase.name or request.POST.get('name', '')}")
        if request.POST.get("delete") and phase.pk:
            rec.delete(phase)
        elif form.is_valid():
            try:
                rec.save(form.save(commit=False))
            except ValidationError:
                form.add_error("start_date", "Another phase already starts that day.")
        if form.is_bound and rec.count == 0 and form.errors:
            return render(request, "tracker/phase.html", {"form": form, "phase": phase})
        messages.success(request, "Plan saved", extra_tags=str(rec.batch) if rec.count else "")
        for day in clashes(phase) if not request.POST.get("delete") else []:
            messages.warning(request, f"{day} has both a fast and gym. Is that intended?")
        return redirect("plan")
    return render(request, "tracker/phase.html", {"form": form, "phase": phase})


# ── Data: import, export, history ───────────────────────────────────────────


@members("GET", "POST")
def import_view(request: HttpRequest) -> HttpResponse:
    owner = person(request)
    context: dict[str, Any] = {"form": forms.ImportForm()}
    if request.method != "POST":
        return render(request, "tracker/import.html", context)
    if request.POST.get("confirm"):
        rows = request.session.pop("import_rows", [])
        replace = bool(request.POST.get("replace"))
        rec = Recorder(owner, f"Imported {len(rows)} weights")
        with transaction.atomic():
            for text, kg in rows:
                entry = own_or_new(WeightEntry, owner, date.fromisoformat(text))
                # What was typed by hand always beats a file unless replacing was asked for.
                if entry.pk and (entry.kg == kg or not (replace or entry.source == "import")):
                    continue
                entry.kg, entry.source = kg, "import"
                rec.save(entry)
        messages.success(request, f"{rec.count} weights imported", extra_tags=str(rec.batch) if rec.count else "")
        return redirect("trends")
    form = forms.ImportForm(request.POST, request.FILES)
    upload = request.FILES.get("file")
    if not form.is_valid() or upload is None or (upload.size or 0) > settings.MAX_IMPORT_SIZE:
        messages.error(request, "Choose a file of up to 20 MB.")
        return redirect("import")
    try:
        parsed = importers.parse(upload.read(), form.cleaned_data["order"] or "auto")
    except importers.ImportProblem as exc:
        messages.error(request, str(exc))
        return redirect("import")
    rows = [(d, kg) for d, kg in parsed.rows if d <= today()]
    existing = dict(WeightEntry.objects.filter(owner=owner).values_list("date", "kg"))
    request.session["import_rows"] = [(d.isoformat(), kg) for d, kg in rows]
    context |= {
        "rows": rows,
        "parsed": parsed,
        "first_rows": rows[:5],
        "last_rows": rows[-5:],
        "new": sum(d not in existing for d, _ in rows),
        "same": sum(existing.get(d) == kg for d, kg in rows),
        "different": sum(d in existing and existing[d] != kg for d, kg in rows),
        "jumps": [(a, b) for a, b in pairwise(rows) if abs(a[1] - b[1]) > 4 and (b[0] - a[0]).days <= 7][:5],
    }
    return render(request, "tracker/import.html", context)


def csv_safe(value: Any) -> Any:
    """Stop spreadsheets from running text that looks like a formula."""
    return "'" + value if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


@members("GET")
def export_view(request: HttpRequest) -> HttpResponse:
    owner, buffer, everything = person(request), io.BytesIO(), {}
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, model in TRACKED.items():
            rows = list(model._default_manager.filter(owner=owner).values())
            for row in rows:
                row.pop("owner_id")
            everything[name] = rows
            text = io.StringIO()
            if rows:
                writer = csv.DictWriter(text, rows[0])
                writer.writeheader()
                writer.writerows({k: csv_safe(v) for k, v in row.items()} for row in rows)
            archive.writestr(f"{name}.csv", text.getvalue())
        archive.writestr("slowtide.json", json.dumps(everything, default=_json, indent=1, ensure_ascii=False))
    response = HttpResponse(buffer.getvalue(), content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="slowtide-{today()}.zip"'
    return response


def _json(value: Any) -> str:
    if isinstance(value, (date, time)):
        return value.isoformat()
    raise TypeError(type(value))


@members("GET")
def history_view(request: HttpRequest) -> HttpResponse:
    batches: dict[uuid.UUID, dict[str, Any]] = {}
    for c in Change.objects.filter(owner=person(request))[:400]:
        item = batches.setdefault(c.batch, {"label": c.label, "at": c.at, "undone": c.undone, "count": 0})
        item["count"] += 1
    return render(request, "tracker/history.html", {"batches": list(batches.items())[:60]})


@members("GET")
def more_view(request: HttpRequest) -> HttpResponse:
    return render(request, "tracker/more.html", {"offsite": offsite.status()})


@members("GET")
def tour_view(request: HttpRequest) -> HttpResponse:
    """Slides explaining the app. The pictures use invented numbers."""
    week = [(letter, 10 + n, n == 3) for n, letter in enumerate("MTWTFSS")]
    dots = [(10 + n * 20, 40 + n * 3.6 + (9 if n % 3 == 1 else -6 if n % 4 == 0 else 2)) for n in range(15)]
    return render(request, "tracker/tour.html", {"demo_week": week, "demo_dots": dots})


@members("GET", "POST")
def saved_meals_view(request: HttpRequest, pk: int | None = None) -> HttpResponse:
    owner = person(request)
    item = get_object_or_404(SavedMeal, pk=pk, owner=owner) if pk else SavedMeal(owner=owner)
    form = forms.SavedMealForm(request.POST or None, instance=item)
    if request.method == "POST":
        rec = Recorder(owner, "Saved meals")
        if request.POST.get("delete") and item.pk:
            rec.delete(item)
        elif form.is_valid():
            rec.save(form.save(commit=False))
        if rec.count or not form.errors:
            messages.success(request, "Saved", extra_tags=str(rec.batch) if rec.count else "")
            return redirect("saved_meals")
    context = {"form": form, "item": item, "items": SavedMeal.objects.filter(owner=owner)}
    return render(request, "tracker/saved_meals.html", context)


@members("GET", "POST")
def markers_view(request: HttpRequest, pk: int | None = None) -> HttpResponse:
    owner = person(request)
    item = get_object_or_404(Marker, pk=pk, owner=owner) if pk else Marker(owner=owner)
    form = forms.MarkerForm(request.POST or None, instance=item)
    if request.method == "POST":
        rec = Recorder(owner, "Chart marker")
        if request.POST.get("delete") and item.pk:
            rec.delete(item)
        elif form.is_valid():
            rec.save(form.save(commit=False))
        if rec.count or not form.errors:
            messages.success(request, "Saved", extra_tags=str(rec.batch) if rec.count else "")
            return redirect("markers")
    context = {"form": form, "item": item, "items": Marker.objects.filter(owner=owner)}
    return render(request, "tracker/markers.html", context)


@members("GET", "POST")
def trips_view(request: HttpRequest, pk: int | None = None) -> HttpResponse:
    owner = person(request)
    item = get_object_or_404(Trip, pk=pk, owner=owner) if pk else Trip(owner=owner)
    form = forms.TripForm(request.POST or None, instance=item)
    if request.method == "POST":
        rec = Recorder(owner, "Trip")
        if request.POST.get("delete") and item.pk:
            rec.delete(item)
        elif form.is_valid():
            rec.save(form.save(commit=False))
        if rec.count or not form.errors:
            messages.success(request, "Saved", extra_tags=str(rec.batch) if rec.count else "")
            return redirect("plan")
    context = {"form": form, "item": item, "items": Trip.objects.filter(owner=owner)}
    return render(request, "tracker/trip.html", context)


@members("GET", "POST")
def settings_view(request: HttpRequest) -> HttpResponse:
    owner = person(request)
    pref = Preference.objects.filter(owner=owner).first() or Preference(owner=owner)
    form = forms.PreferenceForm(request.POST or None, instance=pref)
    if request.method == "POST" and form.is_valid():
        rec = Recorder(owner, "Settings")
        rec.save(form.save(commit=False))
        messages.success(request, "Saved", extra_tags=str(rec.batch) if rec.count else "")
        return redirect("settings")
    return render(request, "tracker/settings.html", {"form": form, "email_ready": settings.EMAIL_READY})


@members("GET")
def week_view(request: HttpRequest, monday: str = "") -> HttpResponse:
    """The weekly recap in the app: the same content as the email."""
    now = today()
    start = parse_day(monday) if monday else now - timedelta(now.weekday() + 7)
    start -= timedelta(start.weekday())
    if start > now:
        raise Http404
    context = {
        "r": report.build(person(request), start, now),
        "raw": rawdata.week(person(request), start),
        "prev": start - timedelta(7),
        "next": start + timedelta(7),
        "today": now,
        "muted": Advice.objects.filter(owner=person(request), muted_at__isnull=False),
    }
    return render(request, "tracker/week.html", context)


@members("POST")
def mute_view(request: HttpRequest) -> HttpResponse:
    """ "Not for me": the suggestion stays away for eight weeks. Tapping again brings it back."""
    owner, key = person(request), request.POST.get("key", "")[:40]
    monday = parse_day(request.POST.get("week", ""))
    if key not in {x.key for x in report.build(owner, monday, today()).suggestions}:
        muted = Advice.objects.filter(owner=owner, key=key, muted_at__isnull=False)
        messages.success(request, "It can come back now" if muted.update(muted_at=None) else "Nothing to change")
    else:
        item, _ = Advice.objects.get_or_create(owner=owner, key=key, week=monday)
        item.muted_at = timezone.now()
        item.save()
        messages.success(request, "You won't see that one for eight weeks")
    return redirect("week_of", monday=monday.isoformat())


# ── PWA ─────────────────────────────────────────────────────────────────────


@methods("GET")
def manifest(request: HttpRequest) -> JsonResponse:
    icons = [
        {
            "src": f"{settings.STATIC_URL}tracker/icon-{n}.png",
            "sizes": f"{n}x{n}",
            "type": "image/png",
            "purpose": purpose,
        }
        for n in (192, 512)
        for purpose in ("any", "maskable")
    ]
    return JsonResponse(
        {
            "name": "Slowtide",
            "short_name": "Slowtide",
            "start_url": "/",
            "scope": "/",
            "display": "standalone",
            "background_color": "#06151c",
            "theme_color": "#06151c",
            "icons": icons,
        },
        content_type="application/manifest+json",
    )


@methods("GET")
def service_worker(request: HttpRequest) -> HttpResponse:
    source = Path(__file__).parent / "static" / "tracker" / "sw.js"
    response = HttpResponse(source.read_text(), content_type="text/javascript")
    response["Cache-Control"] = "no-cache"
    return response


@methods("GET")
def session_check(request: HttpRequest) -> JsonResponse:
    """Gives the offline queue a fresh CSRF token, or a clear 401 so it keeps its entries."""
    if not request.user.is_authenticated:
        return JsonResponse({"detail": "login"}, status=401)
    return JsonResponse({"csrf": get_token(request), "user": person(request).pk})
