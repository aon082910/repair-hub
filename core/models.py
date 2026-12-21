import datetime

from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.contrib.sessions.base_session import AbstractBaseSession
from django.db import models
from django.db.models.query_utils import DeferredAttribute
from django.utils import timezone

from . import signin
from .aon_signin import new_backup_codes, new_totp_secret, totp_uri, totp_verify, use_backup_code


class Favorite(models.Model):
    """A user's bookmark on any object (repair guide, DTC code, vehicle, ...)."""

    user = models.ForeignKey("auth.User", on_delete=models.CASCADE, related_name="favorites")
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.PositiveIntegerField()
    content_object = GenericForeignKey("content_type", "object_id")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("user", "content_type", "object_id")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user} ★ {self.content_object}"


class BrowserSession(AbstractBaseSession):
    """One browser session, see core/sessions.py. `session_key` is the SHA-256 of the cookie's token."""

    session_key = models.CharField(max_length=64, primary_key=True)
    user = models.ForeignKey(
        "auth.User", on_delete=models.CASCADE, null=True, db_constraint=False, related_name="browser_sessions"
    )


class _OpenOnRead(DeferredAttribute):
    def __get__(self, instance, cls=None):
        value = super().__get__(instance, cls)
        return value if instance is None else signin.open_secret(value, instance.user_id)

    def __set__(self, instance, value):
        instance.__dict__[self.field.attname] = value


class SealedSecretField(models.CharField):
    """An authenticator secret: encrypted in the database and in backups, plain when read from the object.
    A plain value (a new secret, or one from before 1.4.0) is encrypted when the object is saved."""

    descriptor_class = _OpenOnRead

    def pre_save(self, instance, add):
        stored = instance.__dict__[self.attname]
        if not stored.startswith(signin.SEALED_PREFIX):
            stored = instance.__dict__[self.attname] = signin.seal_secret(stored, instance.user_id)
        return stored

    def value_from_object(self, instance):  # what `dumpdata` writes to a backup
        return instance.__dict__[self.attname]


class TwoFactorCredential(models.Model):
    """Optional second step (authenticator app) for a staff login. A row with enabled=False
    is a secret generated during setup but not yet confirmed with a code --
    it doesn't affect login until confirmed."""

    MAX_FAILURES = 10
    LOCK_TIME = datetime.timedelta(minutes=15)

    user = models.OneToOneField("auth.User", on_delete=models.CASCADE, related_name="two_factor")
    secret = SealedSecretField(max_length=200, default=new_totp_secret)
    enabled = models.BooleanField(default=False)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    # The time step of the last accepted code. A code from that step or an earlier one is refused (S-2FA-1).
    last_step = models.BigIntegerField(default=0)
    # SHA-256 of each unused backup code, separated by spaces (S-2FA-4).
    backup_codes = models.TextField(default="", blank=True)
    # Lockout lives on the account, so another session or another address does not reset it.
    failed_attempts = models.PositiveIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"2FA for {self.user}"

    @property
    def is_locked(self) -> bool:
        return bool(self.locked_until and self.locked_until > timezone.now())

    @property
    def backup_codes_left(self) -> int:
        return len(self.backup_codes.split())

    def provisioning_uri(self) -> str:
        return totp_uri("Repair-Hub", self.user.username, self.secret)

    def _swap(self, changes, **unchanged) -> bool:
        """Save `changes` only if the row still is what this object was loaded as, so that one code works once
        even when two requests bring it at the same time."""
        where = {"pk": self.pk, "enabled": self.enabled, "secret": self.__dict__["secret"], **unchanged}
        if not type(self).objects.filter(**where).update(**changes):
            return False
        for name, value in changes.items():
            setattr(self, name, value)
        return True

    def enable(self, code: str) -> list[str] | None:
        """Turn the second step on with a first working code. Returns the backup codes to show once, or None."""
        step = totp_verify(self.secret, code)
        codes, hashes = new_backup_codes()
        if step is None or not self._swap({
            "enabled": True, "confirmed_at": timezone.now(), "last_step": step, "backup_codes": " ".join(hashes),
        }):
            return None
        return codes

    def use_code(self, code: str, allow_backup: bool = True) -> str | None:
        """Check a code and use it up. Returns "code", "backup code" or None."""
        if not self.enabled:
            return None
        step = totp_verify(self.secret, code, self.last_step)
        if step is not None:
            return "code" if self._swap({"last_step": step}, last_step__lt=step) else None
        if allow_backup:
            left, found = use_backup_code(code, self.backup_codes.split())
            if found and self._swap({"backup_codes": " ".join(left)}, backup_codes=self.backup_codes):
                return "backup code"
        return None

    def renew_backup_codes(self) -> list[str]:
        codes, hashes = new_backup_codes()
        self.backup_codes = " ".join(hashes)
        self.save(update_fields=["backup_codes"])
        return codes

    def count_failure(self) -> None:
        """One failed try for this account, from any address. The tenth locks its second step for 15 minutes."""
        rows = type(self).objects.filter(pk=self.pk)
        rows.update(failed_attempts=models.F("failed_attempts") + 1)
        if rows.filter(failed_attempts__gte=self.MAX_FAILURES).update(
            failed_attempts=0, locked_until=timezone.now() + self.LOCK_TIME
        ):
            signin.log.warning("Second step locked for 15 minutes: user=%r", self.user.username)

    def clear_failures(self) -> None:
        type(self).objects.filter(pk=self.pk).update(failed_attempts=0, locked_until=None)
