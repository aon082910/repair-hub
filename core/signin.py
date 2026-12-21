"""Sign-in on the AoN Sign-In Spec 2.1.0, through the vendored `core/aon_signin` module. Rule IDs such as
S-SETUP-1 point at that spec.

What Django still does: accounts (`auth.User`), the sign-in form, sessions (core/sessions.py stores only a hash of
the token) and the CSRF token. What comes from the module: password hashing and rules (core/passwords.py), the
one-time setup code, the attempt limit, the second step, sealing of authenticator secrets, client addresses and
the cross-site check (core/middleware.py).

The limiter, the setup code and the pending second steps live in this process's memory. So the server must run as
ONE process (gunicorn --workers 1, with threads), or each worker would have its own setup code and its own count.

Not offered: single sign-on (section 11) and proxy-header sign-in (S-PROXY-1). Both are optional in the spec.
"""
import datetime
import hmac
import logging
import os
from functools import lru_cache

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UsernameField
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.signals import user_logged_in
from django.db import OperationalError, ProgrammingError
from django.dispatch import receiver
from django.utils import timezone

from .aon_signin import Limiter, Proxies, SecondStep, SetupBusyError, SetupCode, check_policy, limit_key
from .aon_signin.seal import Sealer

log = logging.getLogger("repairhub.signin")

DEFAULT_ADMIN = "aon0829"
SEALED_PREFIX = "gcm1:"
TOO_MANY = "Too many tries. Wait 15 minutes, then try again."

PROXIES, _bad_proxies = Proxies.parse(settings.TRUSTED_PROXIES)
LIMITER = Limiter()  # 10 failures in 15 minutes per address and name, 50 per address (S-RATE-1, S-RATE-4)
STEPS = SecondStep()  # right password given, code still to come (S-2FA-5)


def _announce(code):
    log.warning(
        "FIRST LOGIN: open /setup/ from your home network and choose a password for '%s'. Setup code: %s",
        getattr(first_account(), "username", admin_name()), code,
    )


SETUP = SetupCode(lambda code: _announce(code), start=False)  # looked up at call time, so tests can capture it


# ---- requests --------------------------------------------------------------------------------------------------
def client_ip(request):
    return PROXIES.client(request.META.get("REMOTE_ADDR", ""), request.headers)[0] or "unknown"


def is_local(request):
    """From the home network, with no sign that a proxy or tunnel passed it on (S-NET-4)."""
    return PROXIES.client(request.META.get("REMOTE_ADDR", ""), request.headers)[1]


def login_key(request, username):
    """The limiter key. The name is cleaned the way the sign-in form does it, so one account has one key."""
    return limit_key(client_ip(request), UsernameField().to_python(username or "")[:150])


# ---- the first account (S-ACCT-1, S-SETUP-1) -------------------------------------------------------------------
def admin_name():
    # DJANGO_SUPERUSER_USERNAME is the name this setting had up to 1.3.0. It wins when both are set.
    for name in ("DJANGO_SUPERUSER_USERNAME", "AUTH_USERNAME"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return DEFAULT_ADMIN


def first_account():
    admins = get_user_model().objects.filter(is_superuser=True, is_active=True).order_by("pk")
    return admins.filter(username=admin_name()).first() or admins.first()


def needs_setup():
    """True while the first account has no password. An empty password means "unclaimed"; Django's unusable
    password ("!...") does not. Read from the database every time (S-SETUP-7)."""
    account = first_account()
    return account is not None and account.password == ""


def ensure_setup():
    """Log a setup code if one is needed and none is waiting. Called on every sign-in page, which the container's
    health check opens too, so the server notices `reset-password` by itself. Returns needs_setup()."""
    needed = needs_setup()
    if needed:
        SETUP.ensure()
    return needed


def start():
    """Run once when the server starts (repairhub/wsgi.py), never from a management command."""
    for entry in _bad_proxies:
        log.warning("TRUSTED_PROXIES: ignored %r (not an IP address or CIDR)", entry)
    try:
        _create_first_account()
        _check_env_password()
        _seal_secrets()
        from .sessions import SessionStore

        SessionStore.clear_expired()
        ensure_setup()
    except (OperationalError, ProgrammingError) as exc:
        log.error("Sign-in could not start, the database is not ready (run `python manage.py migrate`): %s", exc)


def _create_first_account():
    User = get_user_model()
    if not User.objects.exists():
        User.objects.create(
            username=admin_name(), email=os.environ.get("DJANGO_SUPERUSER_EMAIL", ""),
            is_staff=True, is_superuser=True, password="",
        )
        log.info("Created the first account '%s'. It has no password yet.", admin_name())


def _check_env_password():
    """DJANGO_SUPERUSER_PASSWORD made the first account up to 1.3.0. It is no longer used as a password.

    S-ACCT-5 also says to clear a stored password that still equals the variable. Repair-Hub does not: an install
    that is already set up must not be asked to claim its account again. It warns at every start instead."""
    value = os.environ.get("DJANGO_SUPERUSER_PASSWORD", "")
    if not value:
        return
    account = first_account()
    if account and account.password and check_password(value, account.password):
        log.warning(
            "The password of '%s' is still the one in DJANGO_SUPERUSER_PASSWORD, where anyone who can read the "
            "container's settings can see it. Change it at /admin/password_change/ and remove the variable.",
            account.username,
        )
    else:
        log.warning("DJANGO_SUPERUSER_PASSWORD is no longer used. Remove it from the container's settings.")


class ClaimError(ValueError):
    """The new password was refused. The setup code stays valid (S-SETUP-9)."""


def claim(request, code, password, repeat):
    """First login. Returns (HTTP status, error message); (200, None) when the password is saved. Only a wrong
    code counts as a failed try."""
    account = first_account()
    client = client_ip(request)
    key = login_key(request, account.username if account else "")
    if LIMITER.blocked(key):
        log.warning("First login refused: client=%s reason=too many failures", client)
        return 429, TOO_MANY

    def save():
        if password != repeat:
            raise ClaimError("The two passwords are not the same.")
        problem = check_policy(password)
        if problem:
            raise ClaimError(f"Password: {problem}.")
        old = os.environ.get("DJANGO_SUPERUSER_PASSWORD", "")
        if old and hmac.compare_digest(password.encode(), old.encode()):
            raise ClaimError("That password is in the container's settings (DJANGO_SUPERUSER_PASSWORD). Choose another.")
        # Only while the account still has no password, so a claim never overwrites one.
        if not account or not get_user_model().objects.filter(pk=account.pk, password="").update(
            password=make_password(password)
        ):
            raise ClaimError("The password is already set. Sign in instead.")

    try:
        claimed = SETUP.use(code, save)
    except SetupBusyError:
        return 409, "Another first login is running. Try again in a moment."
    except ClaimError as exc:
        return 400, str(exc)
    if not claimed:
        LIMITER.fail(key)
        log.warning("First login failed: client=%s reason=wrong setup code", client)
        return 400, "That setup code is not right. Look in the container's log for the newest one."
    LIMITER.success(key)
    log.info("First login: password set for user=%r client=%s", account.username, client)
    return 200, None


def reset_password():
    """`repair-hub reset-password` (S-SETUP-7): clear the first account's password, sessions and second step.
    Returns its username, or None when there is no active admin."""
    from .models import BrowserSession, TwoFactorCredential

    account = first_account()
    if account is None:
        return None
    get_user_model().objects.filter(pk=account.pk).update(password="")
    BrowserSession.objects.filter(user=account).delete()
    TwoFactorCredential.objects.filter(user=account).delete()
    return account.username


@receiver(user_logged_in)
def _new_session(request, **kwargs):
    """Every sign-in gets a new token (S-SESS-5; Django keeps the old one when the same user signs in again), and
    the session ends a fixed time after it, however much it is used (S-SESS-4)."""
    request.session.cycle_key()
    request.session.set_expiry(timezone.now() + datetime.timedelta(seconds=settings.SESSION_COOKIE_AGE))


# ---- the second step (section 12) ------------------------------------------------------------------------------
def step_owner(user):
    """What a pending second step belongs to. The session hash is in it, so changing or resetting the password
    also ends the steps that were started with the old one."""
    return f"{user.pk}:{user.get_session_auth_hash()}"


def step_user(token):
    """The account of a live pending step, or None."""
    owner = STEPS.peek(token)
    if owner is None:
        return None
    user = get_user_model().objects.filter(pk=owner.partition(":")[0], is_active=True).first()
    if user is None or not hmac.compare_digest(step_owner(user), owner):
        STEPS.end(token)
        return None
    return user


def confirm_owner(request, code, allow_backup):
    """Password and code again, for a change to the second step (S-2FA-3, S-2FA-4). Returns an error or None."""
    user, client = request.user, client_ip(request)
    key = login_key(request, user.username)
    credential = user.two_factor
    if LIMITER.blocked(key) or credential.is_locked:
        return TOO_MANY
    if not user.check_password(request.POST.get("password", "")):
        reason, error = "wrong password", "That password is not right."
    elif not credential.use_code(code, allow_backup=allow_backup):
        reason, error = "wrong code", "That code is not right, or it was already used. Wait for the next one."
    else:
        LIMITER.success(key)
        credential.clear_failures()
        return None
    LIMITER.fail(key)
    credential.count_failure()
    log.warning("Second step change refused: user=%r client=%s reason=%s", user.username, client, reason)
    return error


# ---- authenticator secrets at rest (S-2FA-2, S-2FA-9) ----------------------------------------------------------
@lru_cache(maxsize=None)
def _sealer(path):
    return Sealer(path)


def seal_secret(text, user_id):
    return SEALED_PREFIX + _sealer(str(settings.SIGNIN_KEY_FILE)).seal(text, f"user:{user_id}")


def open_secret(stored, user_id):
    """The plain secret. Text that does not open is returned as it is: no code ever matches it, so the account
    needs a backup code, and saving the row does not destroy what a restored key file could still open."""
    if not stored.startswith(SEALED_PREFIX):
        return stored
    opened = _sealer(str(settings.SIGNIN_KEY_FILE)).open(stored.removeprefix(SEALED_PREFIX), f"user:{user_id}")
    return stored if opened is None else opened


def _seal_secrets():
    """Make the key file, and seal the secrets that 1.3.0 and older stored as plain text."""
    from .models import TwoFactorCredential

    path = settings.SIGNIN_KEY_FILE
    try:
        created = _sealer(str(path)).ensure()
    except (OSError, ValueError) as exc:
        log.error("The key file %s cannot be used, so authenticator codes will not work: %s", path, exc)
        return
    sealed = TwoFactorCredential.objects.filter(secret__startswith=SEALED_PREFIX)
    if created and sealed.exists():
        log.error("The key file %s was missing and a new one was made. Authenticators set up before cannot be "
                  "checked: put the old file back, or sign in with a backup code and set them up again.", path)
    for credential in TwoFactorCredential.objects.exclude(secret__startswith=SEALED_PREFIX):
        credential.save(update_fields=["secret"])
