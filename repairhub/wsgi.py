import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "repairhub.settings")

application = get_wsgi_application()

from core import signin  # noqa: E402 -- needs the app registry

signin.start()  # first account, setup code in the log, key file: only the server does this, not manage.py
