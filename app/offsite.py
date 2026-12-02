"""An encrypted copy of the daily backup on another machine (SFTP, S3 or WebDAV).

Off unless BACKUP_TARGET is set in tennis.env. Each day one file is made:
    tennis-YYYYMMDD.tar.gz.age = tar.gz of tennis.db (the day's backup), vapid.pem and secret.key,
encrypted with age in passphrase mode (BACKUP_PASSWORD). `age -d` opens it on any computer.
"""
import datetime as dt
import io
import json
import os
import re
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import pyrage

NAME = re.compile(r"tennis-(\d{8})\.tar\.gz\.age")
INSIDE = ("tennis.db", "vapid.pem", "secret.key")       # the only names a backup may contain
TARGETS = ("sftp", "s3", "webdav")
KEEP_DEFAULT = 30
RETRY_AFTER = 15 * 60          # seconds between tries after a failure
TIMEOUT = 30
LOCK = threading.Lock()


class Problem(Exception):
    """Something the person running the app can fix. The text is shown in /admin."""


# ---------- settings ----------
def settings(env=None):
    """None when off. Otherwise a dict with target, password, keep and the target's own settings."""
    env = os.environ if env is None else env
    target = env.get("BACKUP_TARGET", "").strip().lower()
    if not target:
        return None
    if target not in TARGETS:
        raise Problem(f"BACKUP_TARGET must be sftp, s3 or webdav (it is '{target}').")
    password = env.get("BACKUP_PASSWORD", "")
    if not password:
        raise Problem("BACKUP_PASSWORD is empty. Backups are encrypted, so a password is needed.")
    raw = env.get("BACKUP_REMOTE_KEEP", "").strip()
    try:
        keep = int(raw) if raw else KEEP_DEFAULT
    except ValueError:
        raise Problem(f"BACKUP_REMOTE_KEEP must be a number (it is '{raw}').") from None
    if keep < 1:
        raise Problem("BACKUP_REMOTE_KEEP must be at least 1.")
    prefix = target.upper() + "_"
    need = {"sftp": ("HOST", "USER", "PATH"), "s3": ("ENDPOINT", "BUCKET", "KEY_ID", "KEY"),
            "webdav": ("URL", "USER", "PASS")}[target]
    own = {k.lower(): env.get(prefix + k, "").strip() for k in
           ("HOST", "USER", "PASS", "KEY", "PATH", "ENDPOINT", "BUCKET", "KEY_ID", "URL")}
    missing = [prefix + k for k in need if not own[k.lower()]]
    if target == "sftp" and not (own["key"] or own["pass"]):
        missing.append("SFTP_KEY or SFTP_PASS")
    if missing:
        raise Problem("Missing in tennis.env: " + ", ".join(missing) + ".")
    return {"target": target, "password": password, "keep": keep, "own": own}


def describe(cfg):
    o = cfg["own"]
    return {"sftp": o["host"] + ":" + o["path"], "s3": o["bucket"] + "/" + o["path"].strip("/"),
            "webdav": o["url"]}[cfg["target"]].rstrip("/:")


# ---------- the file ----------
def day_name(day):
    return f"tennis-{day:%Y%m%d}.tar.gz.age"


PHOTO = re.compile(r"photos/\d{1,9}/\d{1,9}\.jpg")


def pack(db_copy, data_dir, photos=False):
    """tar.gz bytes of the day's database copy plus the two key files (and the match photos if asked)."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        tar.add(db_copy, arcname="tennis.db")
        base = os.path.join(data_dir, "photos")
        for folder in sorted(os.listdir(base)) if photos and os.path.isdir(base) else []:
            for name in sorted(os.listdir(os.path.join(base, folder))):
                arc = f"photos/{folder}/{name}"
                if PHOTO.fullmatch(arc):
                    tar.add(os.path.join(base, folder, name), arcname=arc)
        for name in ("vapid.pem", "secret.key"):
            path = os.path.join(data_dir, name)
            if os.path.exists(path):
                tar.add(path, arcname=name)
    return out.getvalue()


def encrypt(data, password):
    return pyrage.passphrase.encrypt(data, password)


def decrypt(data, password):
    try:
        return pyrage.passphrase.decrypt(data, password)
    except Exception:
        raise Problem("Wrong password, or the file is not a backup made by this app.") from None


def unpack(data):
    """{name: bytes} from a tar.gz. Only the expected names, plain files only."""
    found = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar.getmembers():
            if not (member.name in INSIDE or PHOTO.fullmatch(member.name)) or not member.isfile() or member.size > 2 ** 31:
                raise Problem(f"Unexpected item in the backup: {member.name}")
            found[member.name] = tar.extractfile(member).read()
    if "tennis.db" not in found:
        raise Problem("There is no database in that backup.")
    return found


# ---------- targets: put, names, remove, get ----------
class Sftp:
    def __init__(self, own, data_dir):
        import paramiko
        self.paramiko, self.own = paramiko, own
        self.known = os.path.join(data_dir, "known_hosts")
        self.client = self.sftp = None

    def __enter__(self):
        paramiko, o = self.paramiko, self.own
        host, _, port = o["host"].partition(":")
        client = paramiko.SSHClient()
        if os.path.exists(self.known):
            client.load_host_keys(self.known)
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())    # first contact is trusted and remembered
        try:
            args = dict(hostname=host, port=int(port or 22), username=o["user"], timeout=TIMEOUT,
                        banner_timeout=TIMEOUT, auth_timeout=TIMEOUT, look_for_keys=False, allow_agent=False)
            if o["key"]:
                args.update(key_filename=o["key"], passphrase=o["pass"] or None)
            else:
                args.update(password=o["pass"])
            client.connect(**args)
        except paramiko.BadHostKeyException:
            raise Problem("The server's host key changed. If the server was reinstalled, delete data/known_hosts.") from None
        except paramiko.AuthenticationException:
            raise Problem("The server refused the login (SFTP_USER, SFTP_KEY or SFTP_PASS).") from None
        except (OSError, paramiko.SSHException) as e:
            raise Problem(f"Could not connect to {host}: {e}") from None
        if not os.path.exists(self.known):
            client.save_host_keys(self.known)
            os.chmod(self.known, 0o600)
        self.client = client
        self.sftp = client.open_sftp()
        self.sftp.get_channel().settimeout(TIMEOUT)
        self.folder = o["path"].rstrip("/") or "/"
        self.make_folder()
        return self

    def __exit__(self, *_):
        if self.client:
            self.client.close()

    def make_folder(self):
        built = "/" if self.folder.startswith("/") else ""
        for part in (p for p in self.folder.split("/") if p):
            built = (built + "/" if built and not built.endswith("/") else built) + part
            try:
                self.sftp.stat(built)
            except FileNotFoundError:
                self.sftp.mkdir(built)

    def put(self, name, data):
        tmp = f"{self.folder}/.{name}.part"
        with self.sftp.open(tmp, "wb") as f:
            f.write(data)
        try:
            self.sftp.posix_rename(tmp, f"{self.folder}/{name}")
        except (OSError, AttributeError):
            try:
                self.sftp.remove(f"{self.folder}/{name}")
            except OSError:
                pass
            self.sftp.rename(tmp, f"{self.folder}/{name}")

    def names(self):
        return self.sftp.listdir(self.folder)

    def remove(self, name):
        self.sftp.remove(f"{self.folder}/{name}")

    def get(self, name):
        with self.sftp.open(f"{self.folder}/{name}", "rb") as f:
            return f.read()


class S3:
    def __init__(self, own, data_dir):
        import boto3
        from botocore.config import Config
        endpoint = own["endpoint"] if "://" in own["endpoint"] else "https://" + own["endpoint"]
        found = re.search(r"s3[.-]([a-z0-9-]+)\.(?:amazonaws|backblazeb2|wasabisys)\.com", endpoint)
        self.bucket = own["bucket"]
        self.prefix = own["path"].strip("/") + "/" if own["path"].strip("/") else ""
        self.client = boto3.client(
            "s3", endpoint_url=endpoint, aws_access_key_id=own["key_id"], aws_secret_access_key=own["key"],
            region_name=found[1] if found else "us-east-1",
            config=Config(s3={"addressing_style": "path"}, connect_timeout=TIMEOUT, read_timeout=TIMEOUT,
                          retries={"max_attempts": 2}))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def put(self, name, data):
        self.client.put_object(Bucket=self.bucket, Key=self.prefix + name, Body=data)

    def names(self):
        out, token = [], None
        while True:
            args = dict(Bucket=self.bucket, Prefix=self.prefix)
            if token:
                args["ContinuationToken"] = token
            page = self.client.list_objects_v2(**args)
            out += [o["Key"][len(self.prefix):] for o in page.get("Contents", [])]
            token = page.get("NextContinuationToken")
            if not token:
                return out

    def remove(self, name):
        self.client.delete_object(Bucket=self.bucket, Key=self.prefix + name)

    def get(self, name):
        return self.client.get_object(Bucket=self.bucket, Key=self.prefix + name)["Body"].read()


class WebDav:
    def __init__(self, own, data_dir):
        url = own["url"].rstrip("/") + "/"
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" and parts.hostname not in ("localhost", "127.0.0.1"):
            raise Problem("WEBDAV_URL must start with https:// (the password is sent with every request).")
        self.url, self.path = url, parts.path
        manager = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        manager.add_password(None, url, own["user"], own["pass"])
        self.opener = urllib.request.build_opener(urllib.request.HTTPBasicAuthHandler(manager))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def call(self, method, name="", data=None, headers=None):
        req = urllib.request.Request(self.url + urllib.parse.quote(name), data=data, method=method,
                                     headers=headers or {})
        try:
            with self.opener.open(req, timeout=TIMEOUT) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise Problem("The server refused the login (WEBDAV_USER or WEBDAV_PASS).") from None
            raise Problem(f"WebDAV {method} {name or '/'} failed: HTTP {e.code}") from None
        except (urllib.error.URLError, OSError) as e:
            raise Problem(f"Could not reach the WebDAV server: {getattr(e, 'reason', e)}") from None

    def put(self, name, data):
        self.call("PUT", name, data, {"Content-Type": "application/octet-stream"})

    def names(self):
        try:
            body = self.call("PROPFIND", "", b"", {"Depth": "1"})
        except Problem as e:
            if "HTTP 404" in str(e):
                raise Problem("The WebDAV folder does not exist. Create it first.") from None
            raise
        out = []
        for ref in ET.fromstring(body).iter("{DAV:}href"):
            path = urllib.parse.unquote(urllib.parse.urlsplit(ref.text or "").path)
            if path.startswith(self.path) and not path.endswith("/"):
                out.append(path[len(self.path):])
        return out

    def remove(self, name):
        self.call("DELETE", name)

    def get(self, name):
        return self.call("GET", name)


def connect(cfg, data_dir):
    return {"sftp": Sftp, "s3": S3, "webdav": WebDav}[cfg["target"]](cfg["own"], data_dir)


def prune(target, keep):
    """Remove all but the newest `keep` of our own files. Returns how many were removed."""
    ours = sorted(n for n in target.names() if NAME.fullmatch(n))
    old = ours[:-keep] if len(ours) > keep else []
    for n in old:
        target.remove(n)
    return len(old)


# ---------- state shown in /admin ----------
def state_path(data_dir):
    return os.path.join(data_dir, "offsite.json")


def read_state(data_dir):
    try:
        with open(state_path(data_dir)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def write_state(data_dir, **changes):
    state = dict(read_state(data_dir), **changes)
    tmp = state_path(data_dir) + ".part"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, state_path(data_dir))


def status(data_dir, env=None):
    """What /admin shows: on or off, where to, when it last worked, the last problem."""
    try:
        cfg = settings(env)
    except Problem as e:
        return {"on": False, "problem": str(e)}
    state = read_state(data_dir)
    if cfg is None:
        return {"on": False, "problem": ""}
    return {"on": True, "problem": "", "target": cfg["target"], "where": describe(cfg), "keep": cfg["keep"],
            "ok": state.get("ok", 0), "name": state.get("name", ""), "error": state.get("error", ""),
            "error_at": state.get("error_at", 0)}


# ---------- the job ----------
def run(data_dir, db_copy, now=None, force=False, env=None, connector=None):
    """Make today's encrypted file and put it on the target. Returns a sentence about what happened.
    Safe to call every minute: it only works once a day, and waits after a failure."""
    now = now if now is not None else time.time()
    cfg = settings(env)
    if cfg is None:
        return "Off site backup is not turned on."
    state = read_state(data_dir)
    name = day_name(dt.datetime.fromtimestamp(now))
    if not force:
        if state.get("name") == name and state.get("ok", 0) and not state.get("error"):
            return ""
        if state.get("error") and now - state.get("tried", 0) < RETRY_AFTER:
            return ""
    if not LOCK.acquire(blocking=False):
        return "A copy is already running."
    try:
        write_state(data_dir, tried=now)
        try:
            with_photos = (os.environ if env is None else env).get("BACKUP_PHOTOS", "").strip() == "1"
            blob = encrypt(pack(db_copy, data_dir, with_photos), cfg["password"])
            with (connector or connect)(cfg, data_dir) as target:
                target.put(name, blob)
                removed = prune(target, cfg["keep"])
        except Problem as e:
            write_state(data_dir, error=str(e), error_at=now)
            return f"Failed: {e}"
        except Exception as e:                       # network and library errors: say what, keep running
            message = f"{type(e).__name__}: {e}"[:300]
            write_state(data_dir, error=message, error_at=now)
            return f"Failed: {message}"
        write_state(data_dir, ok=now, name=name, error="", error_at=0)
        return f"Copied {name} ({len(blob) // 1024 + 1} kB)" + (f", removed {removed} old." if removed else ".")
    finally:
        LOCK.release()
