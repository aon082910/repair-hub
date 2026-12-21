"""Password rules of the AoN Sign-In Spec (section 3) as Django's own hasher and validator."""
from django.contrib.auth.hashers import Argon2PasswordHasher
from django.core.exceptions import ValidationError

from .aon_signin import (
    ARGON_MEMORY,
    ARGON_THREADS,
    ARGON_TIME,
    MAX_PASSWORD_LEN,
    MIN_PASSWORD_LEN,
    check_policy,
    hash_password,
    verify,
)


class AonArgon2Hasher(Argon2PasswordHasher):
    """argon2id with the spec's settings (S-PASS-1). Django finds a hasher by the text before the first "$",
    so the stored value is the PHC string with Django's own prefix: `argon2` + `$argon2id$v=19$...`."""

    memory_cost = ARGON_MEMORY
    time_cost = ARGON_TIME
    parallelism = ARGON_THREADS

    def encode(self, password, salt):
        # The module makes its own random salt; Django's text salt is not used.
        return self.algorithm + hash_password(password)

    def verify(self, password, encoded):
        return verify(password, encoded.removeprefix(self.algorithm))[0]

    def must_update(self, encoded):
        """Only a weaker hash is replaced (S-PASS-3). Django's version also judges the salt as if it were text."""
        params = self.decode(encoded)
        return (
            params["memory_cost"] < ARGON_MEMORY
            or params["time_cost"] < ARGON_TIME
            or params["parallelism"] < ARGON_THREADS
        )


class SignInPasswordValidator:
    """S-PASS-4: 12 characters or more, 256 bytes or less, no other rules."""

    def validate(self, password, user=None):
        problem = check_policy(password)
        if problem:
            raise ValidationError(f"Password: {problem}.", code="password_policy")

    def get_help_text(self):
        return f"Use at least {MIN_PASSWORD_LEN} characters and at most {MAX_PASSWORD_LEN} bytes."
