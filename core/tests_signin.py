"""Sign-in on the AoN Sign-In Spec 2.1.0: password limit, first login, second step, sessions, and the upgrade of a
database from 1.3.0. The module's own cases are in core/aon_signin/test_*.py (pytest)."""
import datetime
import json
import os
import re
import tempfile
import time
from io import StringIO
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import PBKDF2PasswordHasher, check_password, get_hasher, make_password
from django.contrib.sessions.models import Session
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core import signin
from core.aon_signin import Proxies, hash_token, totp_code
from core.models import BrowserSession, TwoFactorCredential
from core.passwords import SignInPasswordValidator
from repairhub import settings as real_settings
from shop.models import Customer, Technician

User = get_user_model()
PASSWORD = "correct horse battery"
ORIGIN = "http://testserver"
REAL_HASHERS = override_settings(PASSWORD_HASHERS=real_settings.PASSWORD_HASHERS)


def browser(address="192.168.1.50", **headers):
    """A client that is checked like a real browser on a plain-HTTP LAN address: CSRF token, Origin, and no
    Sec-Fetch-Site."""
    return Client(enforce_csrf_checks=True, REMOTE_ADDR=address, **{"HTTP_HOST": "testserver", "HTTP_ORIGIN": ORIGIN, **headers})


def submit(client, url, data, **extra):
    """Open the page, then send its form with the CSRF token."""
    page = client.get(url)
    token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page.content.decode())
    return client.post(url, {**data, "csrfmiddlewaretoken": token.group(1) if token else ""}, **extra)


def sign_in(client, username, password=PASSWORD):
    return submit(client, reverse("login"), {"username": username, "password": password})


def signed_in(client):
    return "_auth_user_id" in client.session


def stored_secret(user):
    with connection.cursor() as cursor:
        cursor.execute("SELECT secret FROM core_twofactorcredential WHERE user_id = %s", [user.pk])
        return cursor.fetchone()[0]


def clean_env(**values):
    env = {k: v for k, v in os.environ.items() if k != "AUTH_USERNAME" and not k.startswith("DJANGO_SUPERUSER_")}
    return mock.patch.dict(os.environ, {**env, **values}, clear=True)


class FreshSetupCode:
    """Captures the setup codes the server logs."""

    def setUp(self):
        super().setUp()
        self.codes = []
        for patch in (
            mock.patch.object(signin, "SETUP", signin.SetupCode(self.codes.append, start=False)),
            clean_env(),
        ):
            patch.start()
            self.addCleanup(patch.stop)


class PasswordLimitTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("staff", password=PASSWORD, is_staff=True)

    def miss(self, times, client=None, username="staff"):
        client = client or browser()
        for _ in range(times):
            resp = sign_in(client, username, "wrong")
        return resp

    def test_ten_wrong_passwords_block_even_the_right_one(self):
        self.assertEqual(self.miss(10).status_code, 200)
        client = browser()
        with self.assertLogs("repairhub.signin", "WARNING") as logs:
            resp = sign_in(client, "staff")
        self.assertContains(resp, "Too many tries", status_code=429)
        self.assertFalse(signed_in(client))
        self.assertIn("user='staff' client=192.168.1.50 reason=too many failures", logs.output[0])

    def test_nine_wrong_passwords_do_not_block_and_success_clears_the_count(self):
        for _ in range(2):
            self.miss(9)
            client = browser()
            sign_in(client, "staff")
            self.assertTrue(signed_in(client))

    def test_block_ends_after_fifteen_minutes(self):
        self.miss(10)
        later = time.monotonic() + 15 * 60 + 5
        with mock.patch.object(signin.LIMITER, "now", lambda: later):
            client = browser()
            sign_in(client, "staff")
        self.assertTrue(signed_in(client))

    def test_other_address_and_other_name_are_not_blocked(self):
        User.objects.create_user("other", password=PASSWORD)
        self.miss(10)
        for client, name in ((browser("192.168.1.51"), "staff"), (browser(), "other")):
            sign_in(client, name)
            self.assertTrue(signed_in(client), name)

    def test_spellings_of_one_name_share_one_count(self):
        for name in ("staff", " staff ", "STAFF", "ｓｔａｆｆ") * 3:
            resp = self.miss(1, username=name)
        self.assertEqual(resp.status_code, 429)

    def test_one_address_is_blocked_after_fifty_failures_over_all_names(self):
        for i in range(50):
            signin.LIMITER.fail(signin.limit_key("192.168.1.50", f"guess{i}"))
        client = browser()
        self.assertEqual(sign_in(client, "staff").status_code, 429)
        self.assertFalse(signed_in(client))

    def test_forwarded_address_counts_only_from_a_trusted_proxy(self):
        # An attacker changes the header on every try: the address stays the real one.
        for i in range(10):
            self.miss(1, browser("203.0.113.9", HTTP_X_FORWARDED_FOR=f"198.51.100.{i}"))
        self.assertEqual(self.miss(1, browser("203.0.113.9")).status_code, 429)
        # Behind a listed proxy each visitor has their own count.
        with mock.patch.object(signin, "PROXIES", Proxies.parse("172.17.0.1")[0]):
            self.miss(10, browser("172.17.0.1", HTTP_X_FORWARDED_FOR="198.51.100.1"))
            client = browser("172.17.0.1", HTTP_X_FORWARDED_FOR="198.51.100.2")
            sign_in(client, "staff")
            self.assertTrue(signed_in(client))

    def test_unknown_name_gets_the_same_answer(self):
        def page(name):
            return re.sub(r'value="[^"]{20,}"', "", self.miss(1, username=name).content.decode())

        self.assertEqual(page("staff"), page("nobody"))
        self.assertIn("Invalid username or password.", page("staff"))

    def test_admin_login_has_no_way_around_the_limit(self):
        self.miss(10)
        client = browser()
        self.assertEqual(client.get("/admin/login/").status_code, 302)
        submit(client, "/admin/login/", {"username": "staff", "password": PASSWORD})
        self.assertFalse(signed_in(client))


class FirstLoginTests(FreshSetupCode, TestCase):
    def claim(self, client, code, password=PASSWORD, repeat=None):
        data = {"code": code, "password": password, "password2": repeat or password}
        return submit(client, reverse("first_login"), data)

    def test_new_install_is_claimed_with_the_code_from_the_log(self):
        signin.start()
        user = User.objects.get()
        self.assertEqual((user.username, user.password, user.is_superuser, user.is_staff), ("aon0829", "", True, True))
        self.assertRegex(self.codes[0], r"^([0-9A-Z]{4}-){3}[0-9A-Z]{4}$")

        client = browser()
        self.assertRedirects(client.get(reverse("login")), reverse("first_login"))
        self.assertNotContains(client.get(reverse("first_login")), self.codes[0])  # never on a page
        self.assertRedirects(self.claim(client, self.codes[0].lower()), reverse("login"))
        self.assertFalse(signed_in(client))
        sign_in(client, "aon0829")
        self.assertTrue(signed_in(client))
        self.assertEqual(client.get("/admin/").status_code, 200)

        # Closed from now on.
        self.assertRedirects(browser().get(reverse("first_login")), reverse("login"))
        self.assertEqual(len(self.codes), 1)

    def test_nobody_can_sign_in_before_the_claim(self):
        signin.start()
        for password in ("", " ", "admin", "aon0829"):
            client = Client()
            client.post(reverse("login"), {"username": "aon0829", "password": password})
            self.assertFalse(signed_in(client))

    def test_refused_password_keeps_the_code_and_a_wrong_code_sets_nothing(self):
        signin.start()
        client, code = browser(), self.codes[0]
        self.assertContains(self.claim(client, code, "short"), "at least 12", status_code=400)
        self.assertContains(self.claim(client, code, repeat="different password"), "not the same", status_code=400)
        self.assertContains(self.claim(client, "AAAA-AAAA-AAAA-AAAA"), "not right", status_code=400)
        self.assertEqual(User.objects.get().password, "")
        self.claim(client, code)
        self.assertTrue(User.objects.get().check_password(PASSWORD))

    def test_five_wrong_codes_make_a_new_code_and_ten_tries_block(self):
        signin.start()
        client = browser()
        for _ in range(5):
            self.claim(client, "AAAA-AAAA-AAAA-AAAA")
        self.assertEqual(len(self.codes), 2)
        self.assertEqual(self.claim(client, self.codes[0]).status_code, 400)  # the first code no longer works
        for _ in range(4):
            self.claim(client, "AAAA-AAAA-AAAA-AAAA")
        self.assertEqual(self.claim(client, self.codes[-1]).status_code, 429)

    def test_first_login_is_refused_from_outside_the_home_network(self):
        signin.start()
        for client in (
            browser("203.0.113.9"),
            browser("172.17.0.1", HTTP_X_FORWARDED_FOR="203.0.113.9"),  # a tunnel on the same host looks local
            browser("127.0.0.1", HTTP_CF_CONNECTING_IP="203.0.113.9"),
        ):
            self.assertContains(client.get(reverse("first_login")), "home network", status_code=403)
            data = {"code": self.codes[0], "password": PASSWORD, "password2": PASSWORD}
            client.handler.enforce_csrf_checks = False  # the page has no form: post past it
            self.assertEqual(client.post(reverse("first_login"), data).status_code, 403)
        self.assertEqual(User.objects.get().password, "")

    def test_username_is_a_setting_and_the_old_setting_wins(self):
        for env, name in (({"AUTH_USERNAME": "boss"}, "boss"),
                          ({"AUTH_USERNAME": "boss", "DJANGO_SUPERUSER_USERNAME": "admin"}, "admin")):
            User.objects.all().delete()
            with clean_env(**env):
                signin.start()
            self.assertEqual(User.objects.get().username, name)

    def test_password_variable_never_becomes_a_password(self):
        with clean_env(DJANGO_SUPERUSER_USERNAME="admin", DJANGO_SUPERUSER_PASSWORD="password-in-template"):
            with self.assertLogs("repairhub.signin", "WARNING") as logs:
                signin.start()
            self.assertEqual(User.objects.get().password, "")
            self.assertIn("no longer used", logs.output[0])
            resp = self.claim(browser(), self.codes[0], "password-in-template")
            self.assertContains(resp, "DJANGO_SUPERUSER_PASSWORD", status_code=400)

    def test_claim_does_not_overwrite_a_password_set_meanwhile(self):
        signin.start()
        unclaimed = signin.first_account()
        User.objects.update(password=make_password("set by someone else"))
        request = mock.Mock(META={"REMOTE_ADDR": "192.168.1.50"}, headers={})
        with mock.patch.object(signin, "first_account", return_value=unclaimed):
            status, error = signin.claim(request, self.codes[0], PASSWORD, PASSWORD)
        self.assertEqual((status, error), (400, "The password is already set. Sign in instead."))
        self.assertTrue(User.objects.get().check_password("set by someone else"))


class ExistingInstallTests(FreshSetupCode, TestCase):
    def test_no_claim_and_no_new_account(self):
        User.objects.create_superuser("admin", password=PASSWORD)
        signin.start()
        self.assertEqual(self.codes, [])
        self.assertEqual(User.objects.count(), 1)
        client = browser()
        self.assertRedirects(client.get(reverse("first_login")), reverse("login"))
        sign_in(client, "admin")
        self.assertTrue(signed_in(client))

    def test_password_that_is_still_in_the_variable_keeps_working_with_a_warning(self):
        User.objects.create_superuser("admin", password="old template pw")
        with clean_env(DJANGO_SUPERUSER_USERNAME="admin", DJANGO_SUPERUSER_PASSWORD="old template pw"):
            with self.assertLogs("repairhub.signin", "WARNING") as logs:
                signin.start()
        self.assertEqual(self.codes, [])
        self.assertIn("still the one in DJANGO_SUPERUSER_PASSWORD", logs.output[0])
        self.assertNotIn("old template pw", logs.output[0])
        client = browser()
        sign_in(client, "admin", "old template pw")
        self.assertTrue(signed_in(client))

    @REAL_HASHERS
    def test_old_password_shorter_than_the_new_minimum_still_signs_in(self):
        User.objects.create(username="desk", password=PBKDF2PasswordHasher().encode("short 8!", "oldsalt", iterations=1000))
        client = browser()
        sign_in(client, "desk", "short 8!")
        self.assertTrue(signed_in(client))
        self.assertTrue(User.objects.get().password.startswith("argon2$argon2id$"))

    def test_unusable_password_is_not_open_for_a_claim(self):
        User.objects.create_superuser("admin", password=None)
        signin.start()
        self.assertEqual(self.codes, [])

    def test_install_without_a_superuser_gets_no_new_one(self):
        User.objects.create_user("staff", password=PASSWORD, is_staff=True)
        signin.start()
        self.assertEqual((self.codes, User.objects.count()), ([], 1))
        with self.assertRaises(CommandError):
            call_command("reset_password", stdout=StringIO())

    def test_reset_password_reopens_the_first_login_for_that_account_only(self):
        admin = User.objects.create_superuser("admin", password=PASSWORD)
        User.objects.create_user("staff", password=PASSWORD, is_staff=True)
        admin_client, staff_client = browser(), browser()
        sign_in(admin_client, "admin")
        sign_in(staff_client, "staff")
        TwoFactorCredential.objects.create(user=admin, enabled=True)

        out = StringIO()
        call_command("reset_password", stdout=out)
        self.assertIn("'admin'", out.getvalue())
        self.assertEqual(self.codes, [])  # the command cannot know the code
        self.assertEqual(admin_client.get(reverse("dashboard")).status_code, 302)
        self.assertEqual(staff_client.get(reverse("dashboard")).status_code, 200)
        self.assertFalse(TwoFactorCredential.objects.exists())

        # The running server notices at the next request of the sign-in page (the health check).
        page = browser("127.0.0.1").get(reverse("login"))
        self.assertContains(page, reverse("first_login"))
        self.assertEqual(len(self.codes), 1)
        staff_again = browser()
        sign_in(staff_again, "staff")
        self.assertTrue(signed_in(staff_again))


@REAL_HASHERS
class UpgradeFrom130Tests(FreshSetupCode, TransactionTestCase):
    """A 1.3.0 database, made by the real migrations up to that version."""

    OLD = [("core", "0003_twofactor_lockout")]
    SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"

    def test_accounts_passwords_tiers_and_second_step_survive(self):
        executor = MigrationExecutor(connection)
        executor.migrate(self.OLD)
        self.addCleanup(call_command, "migrate", verbosity=0)
        old = MigrationExecutor(connection).loader.project_state(self.OLD).apps
        old_hash = PBKDF2PasswordHasher().encode(PASSWORD, "oldsalt", iterations=1000)
        people = {
            name: User.objects.create(username=name, password=old_hash, **flags)
            for name, flags in (
                ("admin", {"is_staff": True, "is_superuser": True}), ("desk", {"is_staff": True}), ("bob", {}), ("jane", {}),
            )
        }
        Technician.objects.create(user=people["bob"], name="Bob")
        Customer.objects.create(user=people["jane"], name="Jane")
        old.get_model("core", "TwoFactorCredential").objects.create(
            user_id=people["admin"].pk, secret=self.SECRET, enabled=True, confirmed_at=timezone.now()
        )
        tomorrow = timezone.now() + datetime.timedelta(days=1)
        Session.objects.create(session_key="a" * 32, session_data="x", expire_date=tomorrow)
        self.assertEqual(stored_secret(people["admin"]), self.SECRET)

        call_command("migrate", verbosity=0)
        signin.start()

        self.assertEqual(self.codes, [])  # nobody is asked to claim
        self.assertEqual(User.objects.count(), 4)
        self.assertFalse(Session.objects.exists())
        self.assertTrue(stored_secret(people["admin"]).startswith("gcm1:"))
        self.assertEqual(TwoFactorCredential.objects.get().secret, self.SECRET)

        for name, home in (("desk", "dashboard"), ("bob", "shop:technician_dashboard"), ("jane", "shop:customer_dashboard")):
            client = browser()
            sign_in(client, name)
            self.assertTrue(signed_in(client), name)
            self.assertEqual(client.get(reverse(home)).status_code, 200)
            user = User.objects.get(username=name)
            self.assertTrue(user.password.startswith("argon2$argon2id$v=19$m=19456,t=2,p=1$"), user.password)
            self.assertTrue(user.check_password(PASSWORD))

        client = browser()
        self.assertRedirects(sign_in(client, "admin"), reverse("two_factor_verify"))
        self.assertFalse(signed_in(client))
        resp = submit(client, reverse("two_factor_verify"), {"code": totp_code(self.SECRET)})
        self.assertTrue(signed_in(client))
        self.assertRedirects(resp, reverse("two_factor_backup_codes"))  # 1.3.0 had none

        # Starting again changes nothing.
        before = stored_secret(people["admin"])
        signin.start()
        self.assertEqual((stored_secret(people["admin"]), self.codes), (before, []))


class SecondStepTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("staff", password=PASSWORD, is_staff=True)
        self.credential = TwoFactorCredential.objects.create(user=self.user)
        self.now = time.time()
        self.codes = self.credential.enable(totp_code(self.credential.secret, self.now - 30))

    def code(self, step=0):
        return totp_code(self.credential.secret, self.now + 30 * step)

    def verify(self, client, code):
        return submit(client, reverse("two_factor_verify"), {"code": code})

    def test_a_code_works_once(self):
        code = self.code()
        for expected in (True, False):
            client = browser()
            sign_in(client, "staff")
            self.verify(client, code)
            self.assertEqual(signed_in(client), expected)

    def test_two_requests_with_one_code_get_one_success(self):
        for code in (self.code(), self.codes[0]):
            same_moment = [TwoFactorCredential.objects.get() for _ in range(5)]
            self.assertEqual(sum(bool(c.use_code(code)) for c in same_moment), 1)

    def test_a_backup_code_works_once_and_is_stored_as_a_hash(self):
        self.assertEqual(len(self.codes), 10)
        self.assertNotIn(self.codes[0].replace("-", ""), self.credential.backup_codes.upper())
        for expected in (True, False):
            client = browser()
            sign_in(client, "staff")
            self.verify(client, self.codes[0])
            self.assertEqual(signed_in(client), expected)
        self.assertEqual(TwoFactorCredential.objects.get().backup_codes_left, 9)

    def test_password_alone_cannot_buy_endless_code_guesses(self):
        guesses = 0
        for _ in range(5):
            client = browser()
            if sign_in(client, "staff").status_code == 429:
                break
            for _ in range(5):
                guesses += self.verify(client, "000000").status_code == 200
        self.assertLessEqual(guesses, 8)
        self.assertTrue(TwoFactorCredential.objects.get().is_locked)
        # The lock holds from another address too.
        client = browser("192.168.1.99")
        sign_in(client, "staff")
        self.verify(client, self.code())
        self.assertFalse(signed_in(client))

    def test_new_password_ends_a_waiting_second_step(self):
        client = browser()
        sign_in(client, "staff")
        self.user.set_password("another good password")
        self.user.save()
        page = client.get(reverse("two_factor_verify"))
        self.assertRedirects(page, reverse("login"))
        self.assertFalse(signed_in(client))

    def test_next_page_is_kept_but_never_leaves_the_site(self):
        for target, expected in (("/vehicles/", "/vehicles/"), ("https://evil.example/", "/")):
            client = browser()
            resp = submit(client, reverse("login") + "?next=" + target, {"username": "staff", "password": PASSWORD})
            resp = submit(client, resp.url, {"code": self.codes.pop()})
            self.assertEqual(resp.url, expected)
        client = browser()
        sign_in(client, "staff")
        resp = submit(client, reverse("two_factor_verify") + "?next=https://evil.example/", {"code": self.codes.pop()})
        self.assertEqual(resp.url, "/")

    def test_turning_it_off_and_new_backup_codes_need_password_and_code(self):
        client = browser()
        sign_in(client, "staff")
        self.verify(client, self.codes[0])
        renew = reverse("two_factor_backup_codes")
        for password, code in (("wrong", self.code()), (PASSWORD, "000000"), (PASSWORD, self.codes[1])):
            self.assertNotContains(submit(client, renew, {"password": password, "code": code}), "shown only this once")
        self.assertContains(submit(client, renew, {"password": PASSWORD, "code": self.code()}), "shown only this once")
        fresh = TwoFactorCredential.objects.get()
        self.assertEqual(fresh.backup_codes_left, 10)
        self.assertIsNone(fresh.use_code(self.codes[2]))  # the old set is gone

        def disable(password, code):
            page = client.get(reverse("two_factor_setup")).content.decode()
            token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page).group(1)
            client.post(reverse("two_factor_disable"),
                        {"password": password, "code": code, "csrfmiddlewaretoken": token})
            return not TwoFactorCredential.objects.filter(enabled=True).exists()

        self.assertFalse(disable("wrong", self.code(1)))
        self.assertFalse(disable(PASSWORD, ""))
        self.assertTrue(disable(PASSWORD, self.code(1)))

    def test_secret_is_sealed_in_the_database_and_in_backups(self):
        secret = self.credential.secret
        self.assertRegex(secret, r"^[A-Z2-7]{32}$")
        self.assertTrue(stored_secret(self.user).startswith("gcm1:"))
        out = StringIO()
        call_command("dumpdata", "auth.User", "core.TwoFactorCredential", stdout=out)
        self.assertNotIn(secret, out.getvalue())

        def restore(text):
            User.objects.all().delete()
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder, "backup.json")
                path.write_text(text)
                call_command("loaddata", str(path), verbosity=0)
            return TwoFactorCredential.objects.get()

        self.assertEqual(restore(out.getvalue()).secret, secret)
        # A backup from 1.3.0 has the plain secret and none of the new fields.
        rows = json.loads(out.getvalue())
        fields = next(r["fields"] for r in rows if r["model"] == "core.twofactorcredential")
        fields["secret"] = secret
        del fields["last_step"], fields["backup_codes"]
        self.assertEqual(restore(json.dumps(rows)).secret, secret)
        with clean_env():
            signin.start()
        self.assertTrue(stored_secret(User.objects.get()).startswith("gcm1:"))
        # Without the key file no code works, but nothing is lost: the file can still be put back.
        with override_settings(SIGNIN_KEY_FILE=Path(tempfile.gettempdir(), "repairhub-no-such-dir", "signin.key")):
            restored = restore(out.getvalue())
            self.assertIsNone(restored.use_code(self.code()))
            self.assertEqual(restored.use_code(self.codes[3]), "backup code")
        self.assertEqual(TwoFactorCredential.objects.get().secret, secret)

    def test_a_secret_copied_to_another_account_does_not_open(self):
        sealed = stored_secret(self.user)
        self.assertEqual(signin.open_secret(sealed, self.user.pk), self.credential.secret)
        self.assertEqual(signin.open_secret(sealed, self.user.pk + 1), sealed)


class SessionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("staff", password=PASSWORD, is_staff=True)

    def test_the_database_never_holds_the_token(self):
        client = browser()
        sign_in(client, "staff")
        token = client.cookies["sessionid"].value
        self.assertGreaterEqual(len(token), 43)
        self.assertEqual(BrowserSession.objects.get(user=self.user).pk, hash_token(token))
        stolen = browser()
        stolen.cookies["sessionid"] = hash_token(token)
        self.assertEqual(stolen.get(reverse("dashboard")).status_code, 302)

    def test_a_new_token_at_every_sign_in_and_sign_out_ends_it(self):
        client = browser()
        sign_in(client, "staff")
        first = client.cookies["sessionid"].value
        sign_in(client, "staff")
        self.assertNotEqual(client.cookies["sessionid"].value, first)
        self.assertEqual(BrowserSession.objects.filter(user=self.user).count(), 1)
        page = client.get(reverse("dashboard")).content.decode()  # the button in the menu
        token = re.search(r'<form method="post" action="/logout/">.*?value="([^"]+)"', page).group(1)
        client.post(reverse("logout"), {"csrfmiddlewaretoken": token})
        self.assertFalse(BrowserSession.objects.filter(user=self.user).exists())

    def test_the_end_does_not_move_when_the_session_is_used(self):
        client = browser()
        sign_in(client, "staff")
        end = BrowserSession.objects.get(user=self.user).expire_date
        self.assertLessEqual(end, timezone.now() + datetime.timedelta(days=30))
        later = timezone.now() + datetime.timedelta(days=10)
        session = client.session
        session["x"] = 1
        with mock.patch("django.utils.timezone.now", return_value=later):
            session.save()
        moved = BrowserSession.objects.get(user=self.user).expire_date - end
        self.assertLess(abs(moved), datetime.timedelta(seconds=5))

    def test_password_change_deactivation_and_removal_end_sessions(self):
        for change in ("password", "inactive", "removed"):
            user = User.objects.create_user(change, password=PASSWORD, is_staff=True)
            client = browser()
            sign_in(client, change)
            self.assertEqual(client.get(reverse("dashboard")).status_code, 200)
            if change == "password":
                user.set_password("another good password")
                user.save()
            elif change == "inactive":
                User.objects.filter(pk=user.pk).update(is_active=False)
            else:
                user.delete()
            self.assertEqual(client.get(reverse("dashboard")).status_code, 302, change)

    def test_cookies_are_secure_only_behind_https_from_a_trusted_proxy(self):
        with mock.patch.object(signin, "PROXIES", Proxies.parse("172.17.0.1")[0]):
            for address, origin, secure in (("172.17.0.1", "https://testserver", True), ("203.0.113.9", ORIGIN, False)):
                client = browser(address, HTTP_ORIGIN=origin, HTTP_X_FORWARDED_PROTO="https",
                                 HTTP_X_FORWARDED_FOR="198.51.100.1")
                resp = sign_in(client, "staff")
                self.assertTrue(signed_in(client))
                self.assertEqual(bool(resp.cookies["sessionid"]["secure"]), secure)
                self.assertEqual(resp.cookies["sessionid"]["samesite"], "Lax")
                self.assertTrue(resp.cookies["sessionid"]["httponly"])


class CrossSiteTests(TestCase):
    def setUp(self):
        User.objects.create_user("staff", password=PASSWORD, is_staff=True)

    def test_writes_from_another_site_are_refused(self):
        for headers in ({"HTTP_ORIGIN": "https://evil.example"}, {"HTTP_SEC_FETCH_SITE": "cross-site"},
                        {"HTTP_SEC_FETCH_SITE": "same-site"}, {"HTTP_ORIGIN": "null"}):
            client = browser()
            data = {"username": "staff", "password": PASSWORD}
            resp = submit(client, reverse("login"), data, **headers)
            self.assertContains(resp, "came from another site", status_code=403)
            self.assertFalse(signed_in(client))

    def test_a_lan_browser_can_sign_in(self):
        resp = browser().get(reverse("login"))
        self.assertEqual(resp["Referrer-Policy"], "same-origin")  # no-referrer would make browsers send Origin: null
        self.assertEqual(sign_in(browser(), "staff").url, reverse("dashboard"))


class PasswordRuleTests(SimpleTestCase):
    def test_policy_is_twelve_characters_and_nothing_else(self):
        validate = SignInPasswordValidator().validate
        for bad in ("x" * 11, "x" * 257, "é" * 129):
            with self.assertRaises(ValidationError):
                validate(bad)
        for good in ("111111111111", "x" * 256):
            self.assertIsNone(validate(good))

    @REAL_HASHERS
    def test_weaker_argon2_hash_is_replaced_and_a_current_one_is_kept(self):
        hasher = get_hasher()
        current = make_password(PASSWORD)
        self.assertFalse(hasher.must_update(current))
        self.assertTrue(hasher.must_update(current.replace("m=19456", "m=8192")))
        self.assertTrue(check_password(PASSWORD, current))
        self.assertFalse(check_password("wrong", current))
        self.assertIn("argon2", [str(v) for v in hasher.safe_summary(current).values()])  # the admin's user page


class AdminPageTests(TestCase):
    def setUp(self):
        self.root = User.objects.create_superuser("root", password=PASSWORD)
        self.staff = User.objects.create_user("staff", password=PASSWORD, is_staff=True)
        self.client.force_login(self.root)

    def change_root(self, **values):
        joined = timezone.localtime(self.root.date_joined)
        data = {"username": "root", "is_staff": "on", "date_joined_0": f"{joined:%Y-%m-%d}",
                "date_joined_1": f"{joined:%H:%M:%S}", **values}
        return self.client.post(f"/admin/auth/user/{self.root.pk}/change/", data)

    def test_the_last_admin_cannot_be_removed_or_switched_off(self):
        self.assertContains(self.change_root(is_superuser="on"), "last active superuser")
        self.assertContains(self.change_root(is_active="on"), "last active superuser")
        self.client.post(f"/admin/auth/user/{self.root.pk}/delete/", {"post": "yes"})
        self.client.post("/admin/auth/user/", {"action": "delete_selected", "post": "yes",
                                               "_selected_action": [self.root.pk, self.staff.pk]})
        self.assertTrue(User.objects.filter(pk=self.root.pk, is_active=True, is_superuser=True).exists())
        User.objects.create_superuser("second", password=PASSWORD)
        self.assertEqual(self.change_root(is_active="on").status_code, 302)

    def test_an_admin_can_turn_off_the_second_step_of_others_only(self):
        own = TwoFactorCredential.objects.create(user=self.root, enabled=True)
        other = TwoFactorCredential.objects.create(user=self.staff, enabled=True)
        page = self.client.get(f"/admin/core/twofactorcredential/{other.pk}/change/")
        self.assertContains(page, "staff")
        self.assertNotContains(page, other.secret)
        for row in (own, other):
            self.client.post(f"/admin/core/twofactorcredential/{row.pk}/delete/", {"post": "yes"})
        self.client.post("/admin/core/twofactorcredential/", {"action": "delete_selected", "post": "yes",
                                                             "_selected_action": [own.pk]})
        self.assertEqual(list(TwoFactorCredential.objects.all()), [own])
