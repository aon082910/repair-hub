from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"

    def ready(self):
        from . import signin  # noqa: F401 -- connects the user_logged_in receiver; start() is called by wsgi.py
