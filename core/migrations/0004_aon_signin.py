from django.conf import settings
from django.db import migrations, models

import core.aon_signin.totp
import core.models


def clear_old_sessions(apps, schema_editor):
    """The old table held session tokens as plain text. Everyone signs in once more after this update."""
    apps.get_model("sessions", "Session").objects.all().delete()


class Migration(migrations.Migration):
    """Sign-in on the AoN Sign-In Spec 2.1.0. Accounts, password hashes and second-step secrets are kept: the
    server encrypts the secrets when it starts (core.signin.start), because it owns the key file."""

    dependencies = [
        ("core", "0003_twofactor_lockout"),
        ("sessions", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="BrowserSession",
            fields=[
                ("session_key", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("session_data", models.TextField(verbose_name="session data")),
                ("expire_date", models.DateTimeField(db_index=True, verbose_name="expire date")),
                ("user", models.ForeignKey(db_constraint=False, null=True, on_delete=models.CASCADE,
                                           related_name="browser_sessions", to=settings.AUTH_USER_MODEL)),
            ],
            options={"verbose_name": "session", "verbose_name_plural": "sessions", "abstract": False},
        ),
        migrations.AlterField(
            model_name="twofactorcredential",
            name="secret",
            field=core.models.SealedSecretField(default=core.aon_signin.totp.new_totp_secret, max_length=200),
        ),
        migrations.AddField(
            model_name="twofactorcredential",
            name="last_step",
            field=models.BigIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="twofactorcredential",
            name="backup_codes",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.RunPython(clear_old_sessions, migrations.RunPython.noop),
    ]
