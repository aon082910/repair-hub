"""Serves uploaded files (guide images, wiring diagrams, inspection photos, ALLDATA attachments).

WhiteNoise only serves static files, and the old route existed only when DEBUG was on, so uploads
returned 404 in the production image. These files are shop and customer data, so they need a login.
The one exception is an inspection photo shown on a customer's inspection portal (see shop.views).
"""
from django.contrib.auth.decorators import login_required
from django.views.static import serve

IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".gif", ".webp")


def harden(response, name):
    """Headers that stop an uploaded file from running as a page on this site."""
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "sandbox; default-src 'none'; img-src 'self'"
    if not str(name).lower().endswith(IMAGE_EXTENSIONS):
        response["Content-Disposition"] = "attachment"
    return response


@login_required
def serve_media(request, path):
    from django.conf import settings

    response = serve(request, path, document_root=settings.MEDIA_ROOT)  # blocks ../ path tricks
    return harden(response, path)
