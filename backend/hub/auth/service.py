"""Local accounts and login sessions.

Login is enforced as soon as the first account exists. Before that the hub runs in
"setup" mode: the UI asks you to create the owner account. Passwords are hashed with
scrypt; session cookies are random tokens of which only a SHA-256 hash is stored.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import time
from collections import defaultdict
from datetime import timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from hub.core.timeutil import utcnow
from hub.database.models import User, UserSession

COOKIE = "lah_session"
SESSION_DAYS = 30
USERNAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{1,63}$")
MIN_PASSWORD = 8

_SCRYPT = {"n": 2**14, "r": 8, "p": 1}


class AuthError(Exception):
    pass


# --------------------------------------------------------------------------- passwords
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, dklen=32, **_SCRYPT)
    return "scrypt$%d$%d$%d$%s$%s" % (_SCRYPT["n"], _SCRYPT["r"], _SCRYPT["p"],
                                       base64.b64encode(salt).decode(), base64.b64encode(dk).decode())


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, dk = stored.split("$")
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), dklen=32,
                             n=int(n), r=int(r), p=int(p))
        return hmac.compare_digest(got, base64.b64decode(dk))
    except (ValueError, TypeError):
        return False


def validate_credentials(username: str, password: str) -> None:
    if not USERNAME_RE.match(username):
        raise AuthError("Username must be 2–64 characters: letters, digits, '.', '_' or '-'.")
    if len(password) < MIN_PASSWORD:
        raise AuthError(f"Password must be at least {MIN_PASSWORD} characters.")


# --------------------------------------------------------------------------- users
def user_count(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(User)) or 0


def auth_enabled(db: Session) -> bool:
    return user_count(db) > 0


def create_user(db: Session, username: str, password: str, display_name: str = "",
                is_admin: bool = False) -> User:
    validate_credentials(username, password)
    if db.scalar(select(User).where(func.lower(User.username) == username.lower())):
        raise AuthError("That username is taken.")
    u = User(username=username, display_name=display_name.strip() or username,
             password_hash=hash_password(password), is_admin=is_admin)
    db.add(u)
    db.flush()
    return u


def user_dict(u: User) -> dict:
    return {"id": u.id, "username": u.username, "display_name": u.display_name, "is_admin": u.is_admin,
            "created_at": u.created_at.isoformat(),
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None}


# --------------------------------------------------------------------------- throttling
class LoginThrottle:
    """After 5 failures for a username, refuse further attempts for 30 seconds."""

    def __init__(self, limit: int = 5, lockout: float = 30.0) -> None:
        self.limit, self.lockout = limit, lockout
        self._fails: dict[str, list[float]] = defaultdict(list)

    def blocked(self, username: str) -> float:
        fails = [t for t in self._fails[username.lower()] if time.monotonic() - t < self.lockout]
        self._fails[username.lower()] = fails
        if len(fails) >= self.limit:
            return self.lockout - (time.monotonic() - fails[0])
        return 0.0

    def fail(self, username: str) -> None:
        self._fails[username.lower()].append(time.monotonic())

    def reset(self, username: str) -> None:
        self._fails.pop(username.lower(), None)


throttle = LoginThrottle()


def authenticate(db: Session, username: str, password: str) -> User:
    wait = throttle.blocked(username)
    if wait > 0:
        raise AuthError(f"Too many failed attempts. Try again in {int(wait) + 1}s.")
    u = db.scalar(select(User).where(func.lower(User.username) == username.lower()))
    # Hash even when the user does not exist, so timing does not reveal valid usernames.
    ok = verify_password(password, u.password_hash if u else hash_password("x" * 12)) and u is not None
    if not ok:
        throttle.fail(username)
        raise AuthError("Wrong username or password.")
    throttle.reset(username)
    u.last_login_at = utcnow()
    return u


# --------------------------------------------------------------------------- sessions
def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(db: Session, user: User) -> str:
    token = secrets.token_urlsafe(32)
    db.execute(delete(UserSession).where(UserSession.expires_at < utcnow()))
    db.add(UserSession(user_id=user.id, token_hash=_hash_token(token),
                       expires_at=utcnow() + timedelta(days=SESSION_DAYS)))
    db.flush()
    return token


def session_user(db: Session, token: str | None) -> User | None:
    if not token or len(token) > 200:
        return None
    s = db.scalar(select(UserSession).where(UserSession.token_hash == _hash_token(token)))
    if s is None or s.expires_at < utcnow():
        return None
    return db.get(User, s.user_id)


def end_session(db: Session, token: str | None) -> None:
    if token:
        db.execute(delete(UserSession).where(UserSession.token_hash == _hash_token(token)))


def end_all_sessions(db: Session, user_id: int) -> None:
    db.execute(delete(UserSession).where(UserSession.user_id == user_id))
