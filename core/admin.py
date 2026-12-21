from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.forms import UserChangeForm
from django.core.exceptions import ValidationError

from . import signin
from .models import TwoFactorCredential

User = get_user_model()


def _is_last_admin(users):
    """True if no active admin is left without `users` (S-ACCT-3)."""
    admins = User.objects.filter(is_superuser=True, is_active=True)
    gone = [u.pk for u in users]
    return admins.filter(pk__in=gone).exists() and not admins.exclude(pk__in=gone).exists()


class KeepOneAdminForm(UserChangeForm):
    def clean(self):
        data = super().clean()
        stays = data.get("is_superuser", self.instance.is_superuser) and data.get("is_active", self.instance.is_active)
        if self.instance.pk and not stays and _is_last_admin([self.instance]):
            raise ValidationError("This is the last active superuser. Make another one first.")
        return data


admin.site.unregister(User)


@admin.register(User)
class KeepOneAdminUserAdmin(UserAdmin):
    form = KeepOneAdminForm

    def get_deleted_objects(self, objs, request):
        to_delete, counts, perms_needed, protected = super().get_deleted_objects(objs, request)
        if _is_last_admin(objs):
            protected = [*protected, "The last active superuser cannot be deleted. Make another one first."]
        return to_delete, counts, perms_needed, protected


@admin.register(TwoFactorCredential)
class TwoFactorCredentialAdmin(admin.ModelAdmin):
    """Lets an admin turn the second step off for someone who lost their phone and their backup codes (S-2FA-3).
    Your own is turned off on its own page, which asks for your password and a code."""

    list_display = ["user", "enabled", "confirmed_at", "locked_until"]
    fields = ["user", "enabled", "confirmed_at", "locked_until"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and (obj is None or obj.user_id != request.user.pk)

    def delete_model(self, request, obj):
        signin.log.info("Second step turned off by an admin: user=%r admin=%r client=%s",
                        obj.user.username, request.user.username, signin.client_ip(request))
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            self.delete_model(request, obj)
