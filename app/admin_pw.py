"""The admin password. ADMIN_PASSWORD in tennis.env is used until the first reset; from then on
the one stored (hashed) in the database."""
import secrets

from werkzeug.security import check_password_hash, generate_password_hash

TABLE = """CREATE TABLE IF NOT EXISTS admin_auth (
  id INTEGER PRIMARY KEY CHECK (id = 1), pass_hash TEXT NOT NULL, must_change INTEGER NOT NULL);"""
MIN_LENGTH = 10


def stored(con):
    """(pass_hash, must_change), or None before the first reset."""
    return con.execute("SELECT pass_hash, must_change FROM admin_auth WHERE id=1").fetchone()


def matches(pass_hash, password):
    return check_password_hash(pass_hash, password)


def store(con, password, must_change):
    with con:
        con.execute("INSERT OR REPLACE INTO admin_auth(id, pass_hash, must_change) VALUES (1,?,?)",
                    (generate_password_hash(password), int(must_change)))


def random_password():
    return secrets.token_urlsafe(12)
