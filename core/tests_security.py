import datetime
import shutil
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import TwoFactorCredential
from shop.models import Customer, Inspection, InspectionItem, WorkOrder
from vehicles.models import Make, Vehicle, VehicleModel

User = get_user_model()
MEDIA = tempfile.mkdtemp()


def make_vehicle():
    make = Make.objects.create(name="Honda")
    return Vehicle.objects.create(year=2018, make=make, model=VehicleModel.objects.create(make=make, name="Civic"))


@override_settings(MEDIA_ROOT=MEDIA, DEBUG=False)
class MediaServingTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        User.objects.create_user("staff", password="pw", is_staff=True)
        Path(MEDIA, "guide_images").mkdir(exist_ok=True)
        Path(MEDIA, "guide_images", "a.png").write_bytes(b"\x89PNG fake")
        Path(MEDIA, "guide_images", "page.html").write_text("<script>alert(1)</script>")

    def test_media_needs_login_and_is_served_in_production(self):
        resp = self.client.get("/media/guide_images/a.png")
        self.assertEqual(resp.status_code, 302)  # not logged in -> login page, not an open file
        self.client.login(username="staff", password="pw")
        resp = self.client.get("/media/guide_images/a.png")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["X-Content-Type-Options"], "nosniff")

    def test_non_image_downloads_instead_of_rendering_and_paths_cannot_escape(self):
        self.client.login(username="staff", password="pw")
        resp = self.client.get("/media/guide_images/page.html")
        self.assertEqual(resp["Content-Disposition"], "attachment")
        self.assertIn("sandbox", resp["Content-Security-Policy"])
        self.assertIn(self.client.get("/media/../settings.py").status_code, (400, 404))
        self.assertIn(self.client.get("/media/%2e%2e/%2e%2e/manage.py").status_code, (400, 404))

    def test_inspection_portal_photo_works_with_token_only(self):
        cust = Customer.objects.create(name="Jane")
        wo = WorkOrder.objects.create(customer=cust, vehicle=make_vehicle(), complaint="x")
        insp = Inspection.objects.create(work_order=wo)
        item = InspectionItem.objects.create(inspection=insp, category="c", description="d")
        item.photo.save("p.png", ContentFile(b"\x89PNG fake"))
        url = reverse("shop:inspection_portal_photo", args=[insp.access_token, item.pk])
        self.assertEqual(self.client.get(url).status_code, 200)  # customer, no login
        other = Inspection.objects.create(work_order=wo)
        bad = reverse("shop:inspection_portal_photo", args=[other.access_token, item.pk])
        self.assertEqual(self.client.get(bad).status_code, 404)  # wrong token for that photo
        page = self.client.get(reverse("shop:inspection_portal", args=[insp.access_token]))
        self.assertContains(page, url)


class AdminTwoFactorTests(TestCase):
    def test_admin_login_form_is_gone_and_redirects_to_main_login(self):
        User.objects.create_superuser("root", "r@x.io", "pw")
        resp = self.client.get("/admin/login/")
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp["Location"].startswith(reverse("login")))
        # Posting the old admin form does not log anyone in.
        resp = self.client.post("/admin/login/", {"username": "root", "password": "pw"})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.client.get("/admin/").status_code, 302)

    def test_2fa_user_cannot_reach_admin_without_code(self):
        user = User.objects.create_superuser("root", "r@x.io", "pw")
        TwoFactorCredential.objects.create(user=user, enabled=True)
        self.client.post(reverse("login"), {"username": "root", "password": "pw"})
        self.assertEqual(self.client.get("/admin/").status_code, 302)


class TwoFactorLockoutTests(TestCase):
    def test_lockout_survives_a_new_session(self):
        user = User.objects.create_user("staff", password="pw", is_staff=True)
        TwoFactorCredential.objects.create(user=user, enabled=True)
        for _ in range(2):  # two sessions x 5 wrong codes = 10 wrong codes on the account
            self.client.logout()
            self.client.post(reverse("login"), {"username": "staff", "password": "pw"})
            for _ in range(5):
                self.client.post(reverse("two_factor_verify"), {"code": "000000"})
        user.two_factor.refresh_from_db()
        self.assertIsNotNone(user.two_factor.locked_until)
        self.assertGreater(user.two_factor.locked_until, timezone.now() + datetime.timedelta(minutes=10))
        # Even the right code is refused while locked.
        self.client.logout()
        self.client.post(reverse("login"), {"username": "staff", "password": "pw"})
        import pyotp

        code = pyotp.TOTP(user.two_factor.secret).now()
        resp = self.client.post(reverse("two_factor_verify"), {"code": code})
        self.assertRedirects(resp, reverse("login"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)


class SecretKeyAndBackupTests(TestCase):
    def test_secret_key_is_generated_and_reused(self):
        import importlib
        import os
        from unittest import mock

        d = tempfile.mkdtemp()
        try:
            with mock.patch.dict(os.environ, {"DB_PATH": str(Path(d) / "db.sqlite3")}, clear=False):
                os.environ.pop("DJANGO_SECRET_KEY", None)
                from repairhub import settings as s

                k1 = s._load_secret_key()
                k2 = s._load_secret_key()
            self.assertEqual(k1, k2)
            self.assertGreaterEqual(len(k1), 50)
            self.assertNotEqual(k1, "dev-only-insecure-key")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_backup_includes_2fa_and_leaves_no_partial_file(self):
        from io import StringIO

        from django.core.management import call_command

        user = User.objects.create_user("staff", password="pw", is_staff=True)
        TwoFactorCredential.objects.create(user=user, enabled=True)
        d = tempfile.mkdtemp()
        try:
            call_command("backup_snapshot", "--out-dir", d, "--retention", "2", stdout=StringIO())
            files = list(Path(d).iterdir())
            self.assertEqual([f.suffix for f in files], [".json"])
            self.assertIn("core.twofactorcredential", files[0].read_text())
        finally:
            shutil.rmtree(d, ignore_errors=True)
