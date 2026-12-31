"""SQLite user service. Supply high-entropy bearer values and opaque key IDs only."""

import hashlib
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

DEFAULT_DB = Path("/app/data/users.db")
TOKEN = re.compile(r"[A-Za-z0-9._~+/-]+=*")
KEY_REF = re.compile(r"ref:[A-Za-z0-9_-]+")


@contextmanager
def get_db(database=DEFAULT_DB):
    """Use one transaction and connection per call. Require an existing database."""
    uri = Path(database).resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        yield db


def _valid_key_ref(value):
    return isinstance(value, str) and KEY_REF.fullmatch(value) is not None


def _reference(token):
    if not isinstance(token, str) or not TOKEN.fullmatch(token):
        raise ValueError("Invalid bearer value")
    return "ref:sha256_" + hashlib.sha256(token.encode("ascii")).hexdigest()


def _header_reference(authorization):
    if not isinstance(authorization, str):
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.isascii() and scheme.lower() == "bearer" and TOKEN.fullmatch(token):
        return _reference(token)
    return None


class UserService:
    def __init__(self, database=DEFAULT_DB):
        self.database = database

    def create_user(self, username, bearer_token, zai_key_ref):
        """Return the new ID. Uniqueness conflicts raise sqlite3.IntegrityError."""
        if not isinstance(username, str) or not username.strip() or "\x00" in username:
            raise ValueError("Invalid username")
        if not _valid_key_ref(zai_key_ref):
            raise ValueError("Expected an opaque key reference")
        reference = _reference(bearer_token)
        with get_db(self.database) as db:
            return db.execute(
                "INSERT INTO users (username, bearer_token, zai_api_key) VALUES (?, ?, ?)",
                (username.strip(), reference, zai_key_ref),
            ).lastrowid

    def get_user_by_token(self, authorization):
        """Resolve a complete Authorization header to an active user or None."""
        reference = _header_reference(authorization)
        if reference is None:
            return None
        with get_db(self.database) as db:
            row = db.execute(
                "SELECT id, username, zai_api_key AS zai_key_ref FROM users "
                "WHERE bearer_token = ? AND is_active = 1",
                (reference,),
            ).fetchone()
            return dict(row) if row and _valid_key_ref(row["zai_key_ref"]) else None

    def list_users(self):
        """Administrative listing with no authentication or key references."""
        with get_db(self.database) as db:
            return [dict(row) for row in db.execute(
                "SELECT id, username, created_at, is_active FROM users ORDER BY id"
            )]

    def deactivate_user(self, user_id):
        if type(user_id) is not int or not 0 < user_id < 2**63:
            return False
        with get_db(self.database) as db:
            return db.execute(
                "UPDATE users SET is_active = 0 WHERE id = ? AND is_active = 1",
                (user_id,),
            ).rowcount == 1

    def log_usage(self, authorization, model, tokens_used, request_type):
        """Derive the tenant from the header and check active status in the write."""
        reference = _header_reference(authorization)
        if reference is None:
            return False
        if type(tokens_used) is not int or not 0 <= tokens_used < 2**63:
            raise ValueError("Invalid token count")
        if not all(isinstance(s, str) and s.strip() for s in (model, request_type)):
            raise ValueError("Missing usage metadata")
        with get_db(self.database) as db:
            db.create_function("valid_key_ref", 1, _valid_key_ref)
            return db.execute(
                "INSERT INTO usage_logs (user_id, model, tokens_used, request_type) "
                "SELECT id, ?, ?, ? FROM users WHERE bearer_token = ? AND is_active = 1 "
                "AND valid_key_ref(zai_api_key)",
                (model, tokens_used, request_type, reference),
            ).rowcount == 1
