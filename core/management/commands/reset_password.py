import os

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core import signin


class Command(BaseCommand):
    help = (
        "Clear the first admin account's password, sessions and two-factor setup. The running server then logs a "
        "new setup code for /setup/. In Docker: docker exec <container> repair-hub reset-password"
    )

    def handle(self, *args, **options):
        # `docker exec` runs as root. Become the owner of the database first, or the server may be left with
        # files it cannot write.
        database = settings.DATABASES["default"]["NAME"]
        if hasattr(os, "geteuid") and os.geteuid() == 0 and os.path.exists(database):
            owner = os.stat(database)
            os.setgroups([])
            os.setgid(owner.st_gid)
            os.setuid(owner.st_uid)

        username = signin.reset_password()
        if username is None:
            raise CommandError("There is no active admin account to reset.")
        signin.log.warning("Password reset from the command line: user=%r", username)
        self.stdout.write(
            f"The password of '{username}' is cleared. The server's log shows a new setup code within a minute. "
            "Open /setup/ to choose a new password."
        )
