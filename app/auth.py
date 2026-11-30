"""PIN rules and wrong-guess limits."""
import threading
import time

from werkzeug.security import check_password_hash, generate_password_hash

DAY = 24 * 3600


def pin_problem(pin):
    """Why a PIN is not acceptable, or None."""
    if not (len(pin) == 6 and pin.isascii() and pin.isdigit()):
        return "The PIN must be exactly 6 digits."
    steps = {int(b) - int(a) for a, b in zip(pin, pin[1:])}
    if len(set(pin)) == 1 or steps in ({1}, {-1}):
        return "That PIN is too easy to guess."
    return None


def hash_pin(pin):
    return generate_password_hash(pin)


_DUMMY = generate_password_hash("no such player")


def check_pin(stored, pin):
    # Always do the work, so unknown nicknames take as long as known ones.
    ok = check_password_hash(stored or _DUMMY, pin)
    return bool(stored) and ok


class Limiter:
    """In-memory counter: at most `limit` hits per key within each (seconds, limit) rule."""

    def __init__(self):
        self.hits = {}
        self.lock = threading.Lock()

    def take(self, *checks):
        """checks: (key, seconds, limit). Records one hit on every key and returns True,
        or records nothing and returns False if any limit is already reached."""
        now = time.time()
        with self.lock:
            for key in list(self.hits):
                self.hits[key] = [t for t in self.hits[key] if now - t < DAY]
                if not self.hits[key]:
                    del self.hits[key]
            for key, seconds, limit in checks:
                if sum(now - t < seconds for t in self.hits.get(key, [])) >= limit:
                    return False
            for key in {c[0] for c in checks}:
                self.hits.setdefault(key, []).append(now)
            return True

    def clear(self, key=None):
        with self.lock:
            if key is None:
                self.hits.clear()
            else:
                self.hits.pop(key, None)
