import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta

from .audit import append_event
from .database import now
from .models import ApiError


COOKIE = "semakdulu_session"
SESSION_SECONDS = 8 * 60 * 60


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()


def configure_users(db, passwords):
    for user_id, name, role in (("clerk", "Demo Clerk", "CLERK"), ("owner", "Demo Owner", "OWNER")):
        if not passwords.get(user_id):
            db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            db.execute("UPDATE users SET password_hash='' WHERE id=?", (user_id,))
            continue
        existing = db.execute("SELECT password_hash FROM users WHERE id=?", (user_id,)).fetchone()
        if existing and password_matches(passwords[user_id], existing["password_hash"]):
            continue
        salt = secrets.token_hex(16)
        stored = salt + ":" + password_hash(passwords[user_id], salt)
        db.execute(
            """INSERT INTO users VALUES (?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET password_hash=excluded.password_hash""",
            (user_id, name, role, stored),
        )
        db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))


def password_matches(password, stored):
    if not stored:
        return False
    salt, digest = stored.split(":")
    return hmac.compare_digest(password_hash(password, salt), digest)


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def login(db, credentials):
    user = db.execute("SELECT * FROM users WHERE id=?", (credentials.username,)).fetchone()
    if not user or not password_matches(credentials.password, user["password_hash"]):
        raise ApiError(401, "INVALID_CREDENTIALS", "Invalid demo credentials.")
    token = secrets.token_urlsafe(32)
    expires = (datetime.now(UTC) + timedelta(seconds=SESSION_SECONDS)).isoformat()
    db.execute("DELETE FROM sessions WHERE expires_at <= ?", (now(),))
    db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (token_hash(token), user["id"], expires))
    append_event(db, user["id"], "LOGIN", user["id"])
    return token, {key: user[key] for key in ("id", "name", "role")}


def authenticated(db, token, role=None):
    if not token:
        raise ApiError(401, "AUTH_REQUIRED", "Sign in to continue.")
    user = db.execute(
        """SELECT u.id, u.name, u.role FROM users u JOIN sessions s ON s.user_id=u.id
           WHERE s.token_hash=? AND s.expires_at>? AND u.password_hash<>''""",
        (token_hash(token), now()),
    ).fetchone()
    if user is None:
        raise ApiError(401, "AUTH_REQUIRED", "Sign in to continue.")
    if role and user["role"] != role:
        raise ApiError(403, "FORBIDDEN", "This action requires a different demo role.")
    return dict(user)


def logout(db, token, actor):
    db.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(token),))
    append_event(db, actor, "LOGOUT", actor)
