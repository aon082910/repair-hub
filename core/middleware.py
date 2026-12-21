from django.conf import settings
from django.http import HttpResponseForbidden

from . import signin


class SignInMiddleware:
    """The request rules of the AoN Sign-In Spec that hold for every page. Must be the first middleware.

    - HTTPS counts only from TLS or from a proxy in TRUSTED_PROXIES, and then the cookies are Secure (S-SESS-2).
    - A write from another site is refused (S-CSRF-1 to 6). Django's CSRF token check runs as well."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        peer = request.META.get("REMOTE_ADDR", "")
        if signin.PROXIES.is_https(peer, request.headers):
            request.META["wsgi.url_scheme"] = "https"

        # Django's test client sets this mark for the CSRF middleware; a real request cannot.
        in_test_client = getattr(request, "_dont_enforce_csrf_checks", False)
        if not in_test_client and not signin.PROXIES.check_write(
            request.method, request.get_host(), peer, request.headers, settings.CSRF_TRUSTED_ORIGINS
        ):
            signin.log.warning("Cross-site request refused: %s %r client=%s",
                               request.method, request.path, signin.client_ip(request))
            return HttpResponseForbidden(
                "This request came from another site, so it was refused. If you use a reverse proxy, it must keep "
                "the Host header, or be listed in TRUSTED_PROXIES and send X-Forwarded-Host.",
                content_type="text/plain",
            )

        response = self.get_response(request)
        if request.is_secure():
            for name in (settings.SESSION_COOKIE_NAME, settings.CSRF_COOKIE_NAME):
                if name in response.cookies:
                    response.cookies[name]["secure"] = True
        return response
