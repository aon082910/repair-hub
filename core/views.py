import io
from urllib.parse import urlencode

import qrcode
from django.contrib import messages
from django.contrib.auth import get_user_model, login as auth_login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters

from diagnostics.models import DTCCode
from repairguides.models import RepairGuide
from shop.models import Appointment, Customer, Estimate, InventoryPart, WorkOrder
from vehicles.models import MaintenanceReminder, Vehicle

from . import signin
from .aon_signin import (
    SECOND_STEP_TTL,
    PendingFullError,
    StepBusyError,
    StepEndedError,
    new_totp_secret,
    session_cookie,
)
from .backup import BACKUP_APPS
from .decorators import staff_required
from .models import Favorite, TwoFactorCredential

STEP_COOKIE = "repairhub_step"  # the pending second step (S-2FA-5)


@login_required
def dashboard(request):
    customer = getattr(request.user, "customer_profile", None)
    if customer is not None:
        return redirect("shop:customer_dashboard")
    technician = getattr(request.user, "technician_profile", None)
    if technician is not None:
        return redirect("shop:technician_dashboard")

    reminders_due = [r for r in MaintenanceReminder.objects.filter(completed=False).select_related(
        "vehicle", "vehicle__make", "vehicle__model"
    ) if r.is_due_soon][:10]

    vehicles_with_recalls = Vehicle.objects.filter(open_recall_count__gt=0).select_related(
        "make", "model", "owner"
    )[:10]

    low_stock_parts = [p for p in InventoryPart.objects.all() if p.is_low_stock][:10]

    context = {
        "vehicle_count": Vehicle.objects.count(),
        "guide_count": RepairGuide.objects.count(),
        "dtc_count": DTCCode.objects.count(),
        "customer_count": Customer.objects.count(),
        "open_work_orders": WorkOrder.objects.exclude(status__in=["closed", "invoiced"]).select_related(
            "customer", "vehicle"
        )[:10],
        "pending_estimates": Estimate.objects.filter(status="sent").select_related("customer", "vehicle")[:10],
        "upcoming_appointments": Appointment.objects.filter(
            scheduled_at__gte=timezone.now(), status__in=["scheduled", "confirmed"]
        ).select_related("customer", "vehicle")[:10],
        "reminders_due": reminders_due,
        "vehicles_with_recalls": vehicles_with_recalls,
        "low_stock_parts": low_stock_parts,
    }
    return render(request, "core/dashboard.html", context)


@login_required
def toggle_favorite(request):
    if request.method == "POST":
        content_type = get_object_or_404(ContentType, pk=request.POST.get("content_type_id"))
        object_id = request.POST.get("object_id")
        favorite, created = Favorite.objects.get_or_create(
            user=request.user, content_type=content_type, object_id=object_id
        )
        if not created:
            favorite.delete()
    next_url = request.POST.get("next") or reverse("dashboard")
    return redirect(next_url)


@staff_required
def favorites_list(request):
    favorites = Favorite.objects.filter(user=request.user).select_related("content_type")
    items = [f for f in favorites if f.content_object is not None]
    return render(request, "core/favorites.html", {"items": items})


@staff_required
def global_search(request):
    query = request.GET.get("q", "").strip()
    results = {"vehicles": [], "guides": [], "dtc_codes": [], "customers": [], "work_orders": []}
    if query:
        results["vehicles"] = list(
            Vehicle.objects.filter(vin__icontains=query) | Vehicle.objects.filter(make__name__icontains=query)
            | Vehicle.objects.filter(model__name__icontains=query)
        )[:20]
        results["guides"] = list(RepairGuide.objects.filter(title__icontains=query))[:20]
        results["dtc_codes"] = list(
            DTCCode.objects.filter(code__icontains=query) | DTCCode.objects.filter(description__icontains=query)
        )[:20]
        results["customers"] = list(Customer.objects.filter(name__icontains=query))[:20]
        results["work_orders"] = list(
            WorkOrder.objects.filter(complaint__icontains=query).select_related("customer", "vehicle")
        )[:20]
    return render(request, "core/search_results.html", {"query": query, "results": results})


@staff_required
def download_backup(request):
    """Download a JSON snapshot of business data (vehicles, guides, DTC
    codes, shop records, favorites, and staff/customer accounts). Uploaded
    files (photos, diagrams, attachments) are NOT included -- back up the
    media volume separately. This is a convenience export, not a substitute
    for a real Postgres backup (see README)."""
    buffer = io.StringIO()
    call_command("dumpdata", *BACKUP_APPS, indent=2, stdout=buffer)
    filename = f"repairhub-backup-{timezone.now():%Y%m%d-%H%M%S}.json"
    response = HttpResponse(buffer.getvalue(), content_type="application/json")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


def _step_cookie(request, response, token, max_age):
    response.set_cookie(**session_cookie(STEP_COOKIE, token, request.is_secure(), max_age))
    return response


class TwoFactorLoginView(LoginView):
    """Django's LoginView with the attempt limit of the AoN Sign-In Spec (S-RATE-1, S-RATE-4). A user with 2FA
    enabled gets sent to a code-verification step instead of being logged in immediately."""

    template_name = "registration/login.html"

    def get(self, request, *args, **kwargs):
        # A new install has nobody who could sign in yet. After a password reset the others still can.
        if signin.ensure_setup() and not get_user_model().objects.exclude(password="").exists():
            return redirect("first_login")
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        signin.ensure_setup()
        self.typed_name = request.POST.get("username", "")
        self.limit_key = signin.login_key(request, self.typed_name)
        if signin.LIMITER.blocked(self.limit_key):
            self._log_failure("too many failures")
            form = self.get_form_class()(request)  # empty, so the password is not checked
            return self.render_to_response(self.get_context_data(form=form, error=signin.TOO_MANY), status=429)
        return super().post(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        return super().get_context_data(needs_setup=signin.needs_setup(), **kwargs)

    def _log_failure(self, reason):
        signin.log.warning("Sign-in failed: user=%r client=%s reason=%s",
                           self.typed_name[:150], signin.client_ip(self.request), reason)

    def form_invalid(self, form):
        signin.LIMITER.fail(self.limit_key)
        self._log_failure("wrong username or password")
        return self.render_to_response(self.get_context_data(form=form, error="Invalid username or password."))

    def form_valid(self, form):
        user = form.get_user()
        credential = getattr(user, "two_factor", None)
        if not (credential and credential.enabled):
            signin.LIMITER.success(self.limit_key)
            signin.log.info("Sign-in: user=%r client=%s", user.username, signin.client_ip(self.request))
            return super().form_valid(form)

        # The right password counts as one try until the right code comes (S-2FA-5). Without that, someone who
        # knows the password could start over after every few codes and guess forever.
        signin.LIMITER.fail(self.limit_key)
        if not credential.is_locked:
            credential.count_failure()
        try:
            token = signin.STEPS.begin(signin.step_owner(user))
        except PendingFullError:
            return self.render_to_response(self.get_context_data(form=form, error=signin.TOO_MANY), status=429)
        url = reverse("two_factor_verify")
        if self.get_redirect_url():
            url += "?" + urlencode({"next": self.get_redirect_url()})
        return _step_cookie(self.request, redirect(url), token, SECOND_STEP_TTL)


@never_cache
@sensitive_post_parameters("code", "password", "password2")
def first_login(request):
    """Choose the password of the first account with the setup code from the log (section 2 of the spec)."""
    if not signin.ensure_setup():
        return redirect("login")
    status, error = 200, None
    local = signin.is_local(request)
    if not local:
        status = 403
    elif request.method == "POST":
        status, error = signin.claim(
            request, request.POST.get("code", ""), request.POST.get("password", ""), request.POST.get("password2", "")
        )
        if error is None:
            messages.success(request, "Your password is saved. Sign in with it now.")
            return redirect("login")
    account = signin.first_account()
    context = {"local": local, "error": error, "username": account.username if account else ""}
    return render(request, "registration/first_login.html", context, status=status)


@never_cache
@sensitive_post_parameters("code")
def two_factor_verify(request):
    """Second login step for accounts with 2FA enabled. Deliberately not
    @login_required -- the user isn't logged in yet at this point."""
    token = request.COOKIES.get(STEP_COOKIE, "")

    def back_to_login(message=None):
        signin.STEPS.end(token)
        if message:
            messages.error(request, message)
        return _step_cookie(request, redirect("login"), "", 0)

    user = signin.step_user(token)
    credential = getattr(user, "two_factor", None)
    if not (credential and credential.enabled):
        return back_to_login()
    client = signin.client_ip(request)
    key = signin.login_key(request, user.username)
    if credential.is_locked:
        return back_to_login("Too many wrong codes. This account is locked for 15 minutes.")
    if signin.LIMITER.blocked(key):
        return back_to_login(signin.TOO_MANY)
    status, error = 200, None
    if request.method == "POST":
        used = None

        def check(_owner):
            nonlocal used
            used = credential.use_code(request.POST.get("code", ""))
            return used is not None

        try:
            _, ok = signin.STEPS.check(token, check)
        except StepEndedError:
            return back_to_login()
        except StepBusyError:
            status, error = 409, "Another code is being checked. Try again."
        else:
            if ok:
                signin.LIMITER.success(key)
                credential.clear_failures()
                signin.log.info("Sign-in: user=%r client=%s second step=%s", user.username, client, used)
                auth_login(request, user)
                next_url = request.GET.get("next", "")
                if not url_has_allowed_host_and_scheme(
                    next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
                ):
                    next_url = reverse("dashboard")
                if not credential.backup_codes_left:  # turned on before there were backup codes, or all are used
                    next_url = reverse("two_factor_backup_codes")
                return _step_cookie(request, redirect(next_url), "", 0)
            signin.LIMITER.fail(key)
            credential.count_failure()
            signin.log.warning("Second step failed: user=%r client=%s reason=wrong code", user.username, client)
            error = "Invalid code."
    return render(request, "registration/two_factor_verify.html", {"error": error}, status=status)


def _show_two_factor(request, credential, **context):
    return render(request, "registration/two_factor_setup.html", {"credential": credential, **context})


@never_cache
@staff_required
def two_factor_setup(request):
    credential, _ = TwoFactorCredential.objects.get_or_create(user=request.user)
    if not credential.enabled and credential.secret.startswith(signin.SEALED_PREFIX):
        credential.secret = new_totp_secret()  # the key file was replaced: this half-done setup cannot be finished
        credential.save(update_fields=["secret"])
    if request.method == "POST" and not credential.enabled:
        codes = credential.enable(request.POST.get("code", ""))
        if codes:
            signin.log.info("Second step turned on: user=%r client=%s", request.user.username, signin.client_ip(request))
            return _show_two_factor(request, credential, new_codes=codes)
        messages.error(request, "That code didn't match. Scan the QR code again and try the current one.")
    return _show_two_factor(request, credential)


@never_cache
@staff_required
def two_factor_qr_code(request):
    credential = get_object_or_404(TwoFactorCredential, user=request.user, enabled=False)
    img = qrcode.make(credential.provisioning_uri())
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return HttpResponse(buf.getvalue(), content_type="image/png")


@never_cache
@sensitive_post_parameters("code", "password")
@staff_required
def two_factor_backup_codes(request):
    """Make a new set of backup codes. Asks for the password and a code from the app, not a backup code."""
    credential = get_object_or_404(TwoFactorCredential, user=request.user, enabled=True)
    error = None
    if request.method == "POST":
        error = signin.confirm_owner(request, request.POST.get("code", ""), allow_backup=False)
        if error is None:
            codes = credential.renew_backup_codes()
            signin.log.info("New backup codes: user=%r client=%s", request.user.username, signin.client_ip(request))
            return _show_two_factor(request, credential, new_codes=codes)
    return render(request, "registration/two_factor_backup_codes.html", {"credential": credential, "error": error})


@sensitive_post_parameters("code", "password")
@staff_required
def two_factor_disable(request):
    credential = TwoFactorCredential.objects.filter(user=request.user).first()
    if request.method == "POST" and credential:
        if credential.enabled:
            error = signin.confirm_owner(request, request.POST.get("code", ""), allow_backup=True)
            if error:
                messages.error(request, error)
                return redirect("two_factor_setup")
            signin.log.info("Second step turned off: user=%r client=%s",
                            request.user.username, signin.client_ip(request))
        credential.delete()
        messages.success(request, "Two-factor authentication disabled.")
    return redirect("two_factor_setup")
