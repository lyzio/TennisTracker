"""Put an off site backup back into the data folder. Run it with the app stopped:

    podman run --rm -it --userns keep-id -v /opt/container-data/tennis/data:/data -v "$PWD":/in:ro \\
        ghcr.io/lyzio/tennistracker:latest python restore.py /in/tennis-20261202.tar.gz.age

It asks for the backup password (or reads BACKUP_PASSWORD). Existing files are kept next to the new
ones as *.before-restore. With --new-secret the login key is not restored, so everybody logs in again.
"""
import argparse
import getpass
import os
import sys

import offsite

# the files are written under these names; the database's -wal and -shm files must not survive
WRITE = {"tennis.db": 0o644, "vapid.pem": 0o600, "secret.key": 0o600}


def restore(path, data_dir, password, new_secret=False):
    """Returns the names that were written."""
    with open(path, "rb") as f:
        files = offsite.unpack(offsite.decrypt(f.read(), password))
    if new_secret:
        files.pop("secret.key", None)
    os.makedirs(data_dir, exist_ok=True)
    for name in ("tennis.db-wal", "tennis.db-shm"):
        old = os.path.join(data_dir, name)
        if os.path.exists(old):
            os.replace(old, old + ".before-restore")
    if new_secret and os.path.exists(os.path.join(data_dir, "secret.key")):
        os.replace(os.path.join(data_dir, "secret.key"), os.path.join(data_dir, "secret.key.before-restore"))
    for name, data in files.items():
        if name.startswith("photos/"):                     # names were checked by offsite.unpack
            target = os.path.join(data_dir, name)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target + ".new", "wb") as f:
                f.write(data)
            os.replace(target + ".new", target)
            continue
        target = os.path.join(data_dir, name)
        if os.path.exists(target):
            os.replace(target, target + ".before-restore")
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, WRITE[name])
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    return sorted(files)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Restore an off site backup (tennis-YYYYMMDD.tar.gz.age).")
    ap.add_argument("file")
    ap.add_argument("--data", default=os.environ.get("DATA_DIR", "/data"), help="the data folder (default /data)")
    ap.add_argument("--new-secret", action="store_true",
                    help="do not restore the login key: everybody has to log in again (use after a break-in)")
    args = ap.parse_args(argv)
    password = os.environ.get("BACKUP_PASSWORD") or getpass.getpass("Backup password: ")
    try:
        done = restore(args.file, args.data, password, args.new_secret)
    except (offsite.Problem, OSError) as e:
        print("Could not restore:", e, file=sys.stderr)
        return 1
    print("Restored:", ", ".join(done))
    print("Start the app again. Old files were kept as *.before-restore.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
