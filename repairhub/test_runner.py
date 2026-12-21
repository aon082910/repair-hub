import shutil
import unittest

from django.conf import settings
from django.test.runner import DiscoverRunner


class _FreshSignIn(unittest.TextTestResult):
    """The attempt limiter is in memory and every test client has the same address, so each test starts clean."""

    def startTest(self, test):
        from core import signin

        signin.LIMITER.__init__()
        signin.STEPS.__init__()
        super().startTest(test)


class Runner(DiscoverRunner):
    """`manage.py test`. The vendored module's own tests (core/aon_signin/test_*.py) need pytest:
    python -m pytest core/aon_signin"""

    def __init__(self, pattern=None, **kwargs):
        super().__init__(pattern=pattern or "tests*.py", **kwargs)

    def get_resultclass(self):
        return super().get_resultclass() or _FreshSignIn

    def teardown_test_environment(self, **kwargs):
        super().teardown_test_environment(**kwargs)
        shutil.rmtree(settings.SIGNIN_KEY_FILE.parent, ignore_errors=True)
