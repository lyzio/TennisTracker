"""Reset the admin password. Run it on the server while the app is running:

    podman exec tennis python reset_admin.py

A new random password is written to the container log (podman logs tennis), not to this terminal.
At the first log in with it you have to choose your own. All admin sessions end.
"""
import os
import sqlite3
import sys

import admin_pw

# The output of the container's first process, which is what "podman logs" shows.
LOG = "/proc/1/fd/1"


def reset(db_path, log_path):
    """Raises OSError or sqlite3.Error; the password is only changed once it is in the log."""
    if not os.path.isfile(db_path):
        raise OSError(f"no database at {db_path}")
    con = sqlite3.connect(db_path, timeout=10)
    try:
        admin_pw.stored(con)                      # fails early if the database is not ready
        password = admin_pw.random_password()
        with open(log_path, "a") as log:
            log.write(f"admin password reset. New password: {password}  (you must change it at the next log in)\n")
        admin_pw.store(con, password, must_change=True)
    finally:
        con.close()


def main():
    try:
        reset(os.path.join(os.environ.get("DATA_DIR", "/data"), "tennis.db"), LOG)
    except (OSError, sqlite3.Error) as e:
        print("Could not reset the password:", e, file=sys.stderr)
        print("If a new password appeared in the log, it does not work. Run the command again.", file=sys.stderr)
        return 1
    print("Done. The new admin password is in the log: podman logs tennis 2>&1 | grep 'admin password'")
    return 0


if __name__ == "__main__":
    sys.exit(main())
