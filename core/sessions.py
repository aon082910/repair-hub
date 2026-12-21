"""Browser sessions (S-SESS-1 to S-SESS-5): Django's database sessions, except that the table holds only the
SHA-256 of the cookie's token. Someone who reads the database or a backup cannot use what is in it to sign in.

Only the synchronous methods are changed; the app runs under gunicorn (WSGI) and never calls the async ones."""
from django.contrib.auth import SESSION_KEY
from django.contrib.sessions.backends.db import SessionStore as DBStore
from django.utils import timezone

from .aon_signin import hash_token, new_token


class SessionStore(DBStore):
    @classmethod
    def get_model_class(cls):
        from .models import BrowserSession

        return BrowserSession

    def _get_new_session_key(self):
        return new_token()

    def _get_session_from_db(self):
        row = self.model.objects.filter(
            session_key=hash_token(self.session_key), expire_date__gt=timezone.now()
        ).first()
        if row is None:
            self._session_key = None
        return row

    def exists(self, session_key):
        return super().exists(hash_token(session_key))

    def create_model_instance(self, data):
        row = super().create_model_instance(data)
        row.session_key = hash_token(row.session_key)
        row.user_id = data.get(SESSION_KEY)
        return row

    def delete(self, session_key=None):
        session_key = session_key or self.session_key
        if session_key:
            self.model.objects.filter(session_key=hash_token(session_key)).delete()
