"""Everything the user records. A missing value always means "unknown", never zero or failed."""

import uuid

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

SCALE = [MinValueValidator(1), MaxValueValidator(5)]


class Owned(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")

    class Meta:
        abstract = True


class Source(models.TextChoices):
    MANUAL = "manual", "Manual"
    IMPORT = "import", "Import"
    PYROW = "pyrow", "PyRow"
    AI = "ai", "AI estimate"


class Profile(Owned):
    class Sex(models.TextChoices):
        MALE = "m", "Male"
        FEMALE = "f", "Female"

    owner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    height_cm = models.PositiveSmallIntegerField(validators=[MinValueValidator(100), MaxValueValidator(250)])
    birth_date = models.DateField()
    sex = models.CharField(max_length=1, choices=Sex.choices)
    activity_factor = models.FloatField(
        default=1.2,
        validators=[MinValueValidator(1.0), MaxValueValidator(2.0)],
        help_text="Daily activity outside logged exercise. 1.2 = desk job.",
    )

    def __str__(self) -> str:
        return f"Profile {self.pk}"


class Goal(Owned):
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    start_date = models.DateField()
    start_kg = models.FloatField(validators=[MinValueValidator(30), MaxValueValidator(350)])
    target_date = models.DateField()
    target_kg = models.FloatField(validators=[MinValueValidator(30), MaxValueValidator(350)])

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(target_date__gt=models.F("start_date")), name="goal_dates_ordered"
            )
        ]

    def __str__(self) -> str:
        return f"{self.target_kg} kg by {self.target_date}"


class PlanPhase(Owned):
    """A routine that applies from start_date until the next phase. Weekdays are ISO numbers, Monday = 1."""

    name = models.CharField(max_length=60)
    start_date = models.DateField()
    maintenance = models.BooleanField(default=False, help_text="Hold weight; nothing is planned.")
    fast_days = models.JSONField(default=list, blank=True)
    gym_days = models.JSONField(default=list, blank=True)
    breakfasts = models.JSONField(default=dict, blank=True, help_text="Usual breakfast text by ISO weekday.")

    class Meta:
        ordering = ["start_date"]
        constraints = [models.UniqueConstraint(fields=["owner", "start_date"], name="one_phase_per_start")]

    def __str__(self) -> str:
        return self.name


class Marker(Owned):
    """Something that explains the numbers, such as a trip or a new supplement. Shown on the weight chart."""

    date = models.DateField()
    label = models.CharField(max_length=40)

    class Meta:
        ordering = ["date", "pk"]

    def __str__(self) -> str:
        return self.label


class Trip(Owned):
    """Time away: nothing is planned, blank days are fine and no weight loss is expected."""

    name = models.CharField(max_length=60)
    start = models.DateField("first day")
    end = models.DateField("last day")
    comeback = models.BooleanField("Easier first week back", default=True)

    class Meta:
        ordering = ["start"]
        constraints = [
            models.CheckConstraint(condition=models.Q(end__gte=models.F("start")), name="trip_dates_ordered")
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1


class Preference(Owned):
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    quiet = models.BooleanField("Fold what is already answered", default=True)
    hidden = models.JSONField(default=list, blank=True)
    weekly_email = models.BooleanField("Weekly recap by email", default=False)
    email_address = models.EmailField("Send it to", blank=True)

    def __str__(self) -> str:
        return f"Preferences {self.pk}"


class WeeklyEmail(Owned):
    """Marks a week as sent, so it is never sent twice."""

    week = models.DateField()
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["owner", "week"], name="one_email_per_week")]

    def __str__(self) -> str:
        return f"{self.week}"


class Advice(Owned):
    """A suggestion that was shown, so the engine can avoid nagging and respect "not for me"."""

    key = models.CharField(max_length=40)
    week = models.DateField()
    sent = models.BooleanField(default=False)
    muted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name_plural = "advice"
        constraints = [models.UniqueConstraint(fields=["owner", "key", "week"], name="one_advice_per_week")]

    def __str__(self) -> str:
        return f"{self.key} {self.week}"


class WeightEntry(Owned):
    date = models.DateField()
    kg = models.FloatField(validators=[MinValueValidator(30), MaxValueValidator(350)])
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.MANUAL)

    class Meta:
        ordering = ["date"]
        constraints = [models.UniqueConstraint(fields=["owner", "date"], name="one_weight_per_day")]

    def __str__(self) -> str:
        return f"{self.date}: {self.kg} kg"


class DayLog(Owned):
    class Fast(models.TextChoices):
        YES = "yes", "Fasted"
        PARTIAL = "partial", "Partly"
        NO = "no", "Ate dinner"

    class Ate(models.TextChoices):
        LIGHT = "light", "Light"
        NORMAL = "normal", "Normal"
        HEAVY = "heavy", "Heavy"

    date = models.DateField()
    # A fast belongs to the evening on which dinner was skipped.
    fast = models.CharField(max_length=8, choices=Fast.choices, blank=True)
    last_meal = models.TimeField(null=True, blank=True)
    first_meal_next_day = models.TimeField(null=True, blank=True)
    ate = models.CharField(max_length=8, choices=Ate.choices, blank=True)
    waist_cm = models.FloatField(null=True, blank=True, validators=[MinValueValidator(40), MaxValueValidator(250)])
    alcohol_units = models.FloatField(null=True, blank=True, validators=[MinValueValidator(0), MaxValueValidator(50)])
    water_l = models.FloatField(null=True, blank=True, validators=[MinValueValidator(0), MaxValueValidator(15)])
    sleep_h = models.FloatField(null=True, blank=True, validators=[MinValueValidator(0), MaxValueValidator(24)])
    hunger = models.PositiveSmallIntegerField(null=True, blank=True, validators=SCALE)
    mood = models.PositiveSmallIntegerField(null=True, blank=True, validators=SCALE)
    energy = models.PositiveSmallIntegerField(null=True, blank=True, validators=SCALE)
    note = models.TextField(blank=True, max_length=2000)
    private = models.BooleanField(default=False, help_text="Never sent to AI.")

    class Meta:
        ordering = ["date"]
        constraints = [models.UniqueConstraint(fields=["owner", "date"], name="one_log_per_day")]

    def __str__(self) -> str:
        return f"Log {self.date}"


class Meal(Owned):
    class Slot(models.TextChoices):
        BREAKFAST = "breakfast", "Breakfast"
        LUNCH = "lunch", "Lunch"
        DINNER = "dinner", "Dinner"
        SNACK = "snack", "Snack"

    class Quality(models.TextChoices):
        GOOD = "good", "Good"
        OK = "ok", "OK"
        BAD = "bad", "Not great"

    class Size(models.TextChoices):
        SMALL = "small", "Small"
        MEDIUM = "medium", "Medium"
        LARGE = "large", "Large"

    date = models.DateField()
    slot = models.CharField(max_length=10, choices=Slot.choices)
    text = models.CharField(max_length=500, blank=True)
    quality = models.CharField(max_length=5, choices=Quality.choices, blank=True)
    size = models.CharField(max_length=7, choices=Size.choices, blank=True)
    kcal = models.PositiveIntegerField(null=True, blank=True, validators=[MaxValueValidator(10000)])
    protein_g = models.FloatField(null=True, blank=True, validators=[MinValueValidator(0), MaxValueValidator(1000)])
    favourite = models.BooleanField(default=False)
    private = models.BooleanField(default=False, help_text="Never sent to AI.")
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.MANUAL)

    class Meta:
        ordering = ["date", "pk"]

    def __str__(self) -> str:
        return self.text or self.get_slot_display()


class SavedMeal(Owned):
    """A one-tap meal template. It is not a record of having eaten anything."""

    slot = models.CharField(max_length=10, choices=Meal.Slot.choices, default=Meal.Slot.SNACK)
    text = models.CharField("name", max_length=200)
    kcal = models.PositiveIntegerField(null=True, blank=True, validators=[MaxValueValidator(10000)])
    protein_g = models.FloatField(
        "protein (g)", null=True, blank=True, validators=[MinValueValidator(0), MaxValueValidator(1000)]
    )

    class Meta:
        ordering = ["pk"]

    def __str__(self) -> str:
        return self.text


class Activity(Owned):
    class Kind(models.TextChoices):
        GYM = "gym", "Gym"
        ROW = "row", "Rowing"
        WALK = "walk", "Walk"
        CYCLE = "cycle", "Cycling"
        OTHER = "other", "Other"

    class Level(models.TextChoices):
        BEGINNER = "beginner", "Beginner"
        INTERMEDIATE = "intermediate", "Intermediate"
        ADVANCED = "advanced", "Advanced"

    date = models.DateField()
    kind = models.CharField(max_length=10, choices=Kind.choices)
    minutes = models.FloatField(null=True, blank=True, validators=[MinValueValidator(0.1), MaxValueValidator(1440)])
    effort = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(10)]
    )
    title = models.CharField(max_length=120, blank=True)
    level = models.CharField(max_length=12, choices=Level.choices, blank=True)
    distance_km = models.FloatField(null=True, blank=True, validators=[MinValueValidator(0), MaxValueValidator(1000)])
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.MANUAL)

    class Meta:
        ordering = ["date", "pk"]
        verbose_name_plural = "activities"

    def __str__(self) -> str:
        return f"{self.get_kind_display()} {self.date}"


class Change(Owned):
    """One row of edit history. Rows sharing a batch are undone together."""

    batch = models.UUIDField(default=uuid.uuid4, db_index=True)
    at = models.DateTimeField(auto_now_add=True)
    label = models.CharField(max_length=120)
    model = models.CharField(max_length=20)
    object_id = models.PositiveBigIntegerField()
    before = models.JSONField(null=True)
    after = models.JSONField(null=True)
    undone = models.BooleanField(default=False)

    class Meta:
        ordering = ["-pk"]

    def __str__(self) -> str:
        return self.label


class ProcessedOperation(Owned):
    """Makes replaying an offline entry harmless: each operation id is applied once."""

    op_id = models.UUIDField()
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["owner", "op_id"], name="operation_once")]

    def __str__(self) -> str:
        return str(self.op_id)
