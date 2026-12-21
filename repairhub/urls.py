from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.contrib.auth.views import redirect_to_login
from django.urls import include, path, re_path

from core.media import serve_media
from core.views import TwoFactorLoginView, first_login, two_factor_verify


def _admin_login(request, extra_context=None):
    """The admin's own login form skips two-factor. Send everyone through /login/ instead."""
    return redirect_to_login(request.GET.get("next", "/admin/"), "login")


admin.site.login = _admin_login

urlpatterns = [
    path("admin/", admin.site.urls),
    path("login/", TwoFactorLoginView.as_view(), name="login"),
    path("login/verify/", two_factor_verify, name="two_factor_verify"),
    path("setup/", first_login, name="first_login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("", include("core.urls")),
    path("vehicles/", include("vehicles.urls")),
    path("diagnostics/", include("diagnostics.urls")),
    path("guides/", include("repairguides.urls")),
    path("shop/", include("shop.urls")),
    path("integrations/", include("integrations.urls")),
]

# Uploaded files need a login; they are served in production too (not only when DEBUG is on).
urlpatterns += [re_path(r"^media/(?P<path>.*)$", serve_media)]
