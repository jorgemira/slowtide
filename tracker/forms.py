from typing import Any

from django import forms

from tracker.models import (
    Activity,
    DayLog,
    Goal,
    Marker,
    Meal,
    PlanPhase,
    Preference,
    Profile,
    SavedMeal,
    Trip,
    WeightEntry,
)
from tracker.services.plan import WEEKDAYS


class DateInput(forms.DateInput):
    input_type = "date"

    def __init__(self):
        super().__init__(format="%Y-%m-%d")


class CommaFloatField(forms.FloatField):
    """Accepts 91,8 as well as 91.8 because phone keyboards differ."""

    def to_python(self, value):
        return super().to_python(value.replace(",", ".") if isinstance(value, str) else value)


class WeightForm(forms.ModelForm):
    kg = CommaFloatField(min_value=30, max_value=350)

    class Meta:
        model = WeightEntry
        fields = ["kg"]


class ExtrasForm(forms.ModelForm):
    waist_cm = CommaFloatField(required=False, label="Waist (cm)")
    sleep_h = CommaFloatField(required=False, label="Sleep (h)")
    water_l = CommaFloatField(required=False, label="Water (L)")
    alcohol_units = CommaFloatField(required=False, label="Alcoholic drinks")

    class Meta:
        model = DayLog
        fields = [
            "waist_cm",
            "sleep_h",
            "water_l",
            "alcohol_units",
            "hunger",
            "mood",
            "energy",
            "last_meal",
            "first_meal_next_day",
            "note",
            "private",
        ]
        widgets = {
            "note": forms.Textarea(attrs={"rows": 2}),
            "last_meal": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "first_meal_next_day": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
        }
        labels = {
            "hunger": "Hunger 1 to 5",
            "mood": "Mood 1 to 5",
            "energy": "Energy 1 to 5",
            "first_meal_next_day": "First meal next day",
            "private": "Private (never sent to AI)",
        }


class MealForm(forms.ModelForm):
    class Meta:
        model = Meal
        fields = ["slot", "text", "quality", "size", "kcal", "protein_g", "favourite", "private"]


class SavedMealForm(forms.ModelForm):
    protein_g = CommaFloatField(required=False, label="Protein (g)")

    class Meta:
        model = SavedMeal
        fields = ["text", "slot", "kcal", "protein_g"]


class MarkerForm(forms.ModelForm):
    class Meta:
        model = Marker
        fields = ["date", "label"]
        widgets = {"date": DateInput()}


class TripForm(forms.ModelForm):
    class Meta:
        model = Trip
        fields = ["name", "start", "end", "comeback"]
        widgets = {"start": DateInput(), "end": DateInput()}

    def clean(self):
        data = super().clean() or {}
        start, end = data.get("start"), data.get("end")
        if start and end and end < start:
            self.add_error("end", "The last day can't be before the first.")
        return data


class PreferenceForm(forms.ModelForm):
    hidden = forms.MultipleChoiceField(
        choices=[("food", "Food"), ("rowing", "Rowing"), ("other", "Anything else"), ("details", "More detail")],
        required=False,
        label="Always fold",
        widget=forms.CheckboxSelectMultiple,
    )

    class Meta:
        model = Preference
        fields = ["quiet", "hidden", "weekly_email", "email_address"]

    def clean(self):
        data = super().clean() or {}
        if data.get("weekly_email") and not data.get("email_address"):
            self.add_error("email_address", "Where should it go?")
        return data


class ActivityForm(forms.ModelForm):
    minutes = CommaFloatField(required=False)
    distance_km = CommaFloatField(required=False, label="Distance (km)")

    class Meta:
        model = Activity
        fields = ["kind", "minutes", "effort", "title", "level", "distance_km"]


class ProfileForm(forms.ModelForm):
    class Meta:
        model = Profile
        fields = ["height_cm", "birth_date", "sex", "activity_factor"]
        labels = {"height_cm": "Height (cm)"}
        widgets = {"birth_date": DateInput()}


class GoalForm(forms.ModelForm):
    start_kg = CommaFloatField(min_value=30, max_value=350, label="Start weight (kg)")
    target_kg = CommaFloatField(min_value=30, max_value=350, label="Target weight (kg)")

    class Meta:
        model = Goal
        fields = ["start_date", "start_kg", "target_date", "target_kg"]
        widgets = {"start_date": DateInput(), "target_date": DateInput()}

    def clean(self):
        data = super().clean() or {}
        start, end = data.get("start_date"), data.get("target_date")
        if start and end and end <= start:
            self.add_error("target_date", "The target date must be after the start.")
        return data


def _weekdays(label: str) -> forms.TypedMultipleChoiceField:
    return forms.TypedMultipleChoiceField(
        choices=[(n + 1, day) for n, day in enumerate(WEEKDAYS)],
        coerce=int,
        required=False,
        label=label,
        widget=forms.CheckboxSelectMultiple,
    )


class PhaseForm(forms.ModelForm):
    fast_days = _weekdays("Skip dinner on")
    gym_days = _weekdays("Gym on")

    class Meta:
        model = PlanPhase
        fields = ["name", "start_date", "maintenance", "fast_days", "gym_days"]
        widgets = {"start_date": DateInput()}

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        for number, day in enumerate(WEEKDAYS, 1):
            self.fields[f"breakfast_{number}"] = forms.CharField(
                required=False, max_length=200, label=day, initial=self.instance.breakfasts.get(str(number), "")
            )

    @property
    def breakfast_fields(self) -> list[forms.BoundField]:
        return [self[f"breakfast_{number}"] for number in range(1, 8)]

    def save(self, commit: bool = True) -> PlanPhase:
        texts = {str(n): self.cleaned_data.get(f"breakfast_{n}", "") for n in range(1, 8)}
        self.instance.breakfasts = {day: text for day, text in texts.items() if text}
        return super().save(commit)


class ImportForm(forms.Form):
    file = forms.FileField(required=False)
    order = forms.ChoiceField(
        choices=[("auto", "Detect"), ("dmy", "Day first"), ("mdy", "Month first")], required=False, label="Date order"
    )
