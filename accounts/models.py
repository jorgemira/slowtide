from django.contrib.auth.models import AbstractUser


class User(AbstractUser):
    """Our own user model from day one, so accounts can grow without a painful swap."""
