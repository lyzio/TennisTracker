import base64, tarfile, datetime as dt, http.server, io, os, socket, sys, tempfile, threading, time, unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import offsite
import restore

PW = "backup-password"
ENV = {"BACKUP_TARGET": "webdav", "BACKUP_PASSWORD": PW, "WEBDAV_URL": "https://dav.test/x",
       "WEBDAV_USER": "u", "WEBDAV_PASS": "p"}


def read(folder, name, mode="r"):
    with open(os.path.join(folder, name), mode) as f:
        return f.read()


def data_folder():
    """A data folder with a day's database copy and the two key files."""
    d = tempfile.mkdtemp()
    os.makedirs(os.path.join(d, "backups"))
    db = os.path.join(d, "backups", "tennis-20261202.db")
    with open(db, "wb") as f:
        f.write(b"SQLite format 3\0" + b"x" * 5000)
    for name, text in (("vapid.pem", "push-key"), ("secret.key", "login-key")):
        with open(os.path.join(d, name), "w") as f:
            f.write(text)
    return d, db


class Memory:
    """A target kept in a dict."""
    def __init__(self, files=None, fail=None):
        self.files, self.fail = files if files is not None else {}, fail

    def __enter__(self):
        if self.fail:
            raise self.fail
        return self

    def __exit__(self, *_):
        pass

    def put(self, name, data):
        self.files[name] = data

    def names(self):
        return list(self.files)

    def remove(self, name):
        del self.files[name]

    def get(self, name):
        return self.files[name]


class Settings(unittest.TestCase):
    def test_off_when_no_target(self):
        self.assertIsNone(offsite.settings({}))
        self.assertEqual(offsite.status(tempfile.mkdtemp(), {})["on"], False)

    def test_checked_and_explained(self):
        for env, text in (({"BACKUP_TARGET": "ftp"}, "sftp, s3 or webdav"),
                          ({"BACKUP_TARGET": "s3"}, "BACKUP_PASSWORD"),
                          ({"BACKUP_TARGET": "s3", "BACKUP_PASSWORD": "x"}, "S3_ENDPOINT, S3_BUCKET, S3_KEY_ID, S3_KEY"),
                          ({"BACKUP_TARGET": "sftp", "BACKUP_PASSWORD": "x", "SFTP_HOST": "h", "SFTP_USER": "u",
                            "SFTP_PATH": "/p"}, "SFTP_KEY or SFTP_PASS"),
                          (dict(ENV, BACKUP_REMOTE_KEEP="many"), "must be a number"),
                          (dict(ENV, BACKUP_REMOTE_KEEP="0"), "at least 1")):
            with self.assertRaises(offsite.Problem) as e:
                offsite.settings(env)
            self.assertIn(text, str(e.exception))
            self.assertIn(text, offsite.status(tempfile.mkdtemp(), env)["problem"])

    def test_keep_defaults_to_30(self):
        self.assertEqual(offsite.settings(ENV)["keep"], 30)
        self.assertEqual(offsite.settings(dict(ENV, BACKUP_REMOTE_KEEP="5"))["keep"], 5)


class TheFile(unittest.TestCase):
    def test_photos_travel_only_when_asked_and_restore_safely(self):
        d = tempfile.mkdtemp()
        db = os.path.join(d, "copy.db")
        open(db, "wb").write(b"db")
        os.makedirs(os.path.join(d, "photos", "7"))
        open(os.path.join(d, "photos", "7", "3.jpg"), "wb").write(b"jpg")
        self.assertEqual(sorted(offsite.unpack(offsite.decrypt(offsite.encrypt(offsite.pack(db, d, True), PW), PW))),
                         ["photos/7/3.jpg", "tennis.db"])
        self.assertEqual(sorted(offsite.unpack(offsite.pack(db, d))), ["tennis.db"])
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w:gz") as tar:
            info = tarfile.TarInfo("photos/../../evil.jpg")
            info.size = 1
            tar.addfile(info, io.BytesIO(b"x"))
        with self.assertRaises(offsite.Problem):
            offsite.unpack(out.getvalue())

    def test_roundtrip_and_password(self):
        d, db = data_folder()
        blob = offsite.encrypt(offsite.pack(db, d), PW)
        self.assertTrue(blob.startswith(b"age-encryption.org/v1"))
        self.assertNotIn(b"SQLite", blob)
        files = offsite.unpack(offsite.decrypt(blob, PW))
        self.assertEqual(sorted(files), ["secret.key", "tennis.db", "vapid.pem"])
        self.assertEqual(files["secret.key"], b"login-key")
        with self.assertRaises(offsite.Problem):
            offsite.decrypt(blob, "wrong")
        with self.assertRaises(offsite.Problem):
            offsite.decrypt(b"not a backup", PW)

    def test_unexpected_names_refused(self):
        import tarfile
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w:gz") as tar:
            info = tarfile.TarInfo("../evil")
            info.size = 1
            tar.addfile(info, io.BytesIO(b"x"))
        with self.assertRaises(offsite.Problem):
            offsite.unpack(out.getvalue())


class Job(unittest.TestCase):
    def go(self, d, db, mem, now, **kw):
        return offsite.run(d, db, now=now, env=ENV, connector=lambda cfg, dd: mem, **kw)

    def test_copies_once_a_day_and_keeps_the_newest(self):
        d, db = data_folder()
        mem = Memory({f"tennis-202611{n:02d}.tar.gz.age": b"old" for n in range(1, 31)})
        mem.files["notes.txt"] = b"not ours"
        env = dict(ENV, BACKUP_REMOTE_KEEP="30")
        now = dt.datetime(2026, 12, 2, 9, 0).timestamp()
        said = offsite.run(d, db, now=now, env=env, connector=lambda c, dd: mem)
        self.assertIn("Copied tennis-20261202.tar.gz.age", said)
        self.assertIn("removed 1 old", said)
        self.assertNotIn("tennis-20261101.tar.gz.age", mem.files)
        self.assertIn("notes.txt", mem.files)                      # other files are never touched
        self.assertEqual(len([n for n in mem.files if n.startswith("tennis-")]), 30)
        # the stored file opens with the password and holds all three files
        got = offsite.unpack(offsite.decrypt(mem.files["tennis-20261202.tar.gz.age"], PW))
        self.assertEqual(got["vapid.pem"], b"push-key")
        # a minute later nothing happens; "Copy now" does it again
        before = dict(mem.files)
        self.assertEqual(offsite.run(d, db, now=now + 60, env=env, connector=lambda c, dd: mem), "")
        self.assertIn("Copied", offsite.run(d, db, now=now + 120, force=True, env=env, connector=lambda c, dd: mem))
        self.assertEqual(sorted(before), sorted(mem.files))
        st = offsite.status(d, env)
        self.assertEqual((st["on"], st["error"], st["name"]), (True, "", "tennis-20261202.tar.gz.age"))

    def test_failure_is_shown_and_retried_later(self):
        d, db = data_folder()
        now = dt.datetime(2026, 12, 2, 9, 0).timestamp()
        bad = Memory(fail=offsite.Problem("The server refused the login."))
        self.assertIn("refused the login", self.go(d, db, bad, now))
        st = offsite.status(d, ENV)
        self.assertEqual((st["ok"], st["error"]), (0, "The server refused the login."))
        self.assertEqual(self.go(d, db, Memory(), now + 60), "")             # waits 15 minutes
        mem = Memory()
        self.assertIn("Copied", self.go(d, db, mem, now + 16 * 60))
        self.assertEqual(offsite.status(d, ENV)["error"], "")
        # an unexpected error (network) is caught too
        d2, db2 = data_folder()
        self.assertIn("OSError", self.go(d2, db2, Memory(fail=OSError("down")), now))

    def test_off(self):
        d, db = data_folder()
        self.assertIn("not turned on", offsite.run(d, db, env={}))


class Dav(http.server.BaseHTTPRequestHandler):
    root = None
    log = []

    def log_message(self, *a):
        pass

    def allowed(self):
        if self.headers.get("Authorization") != "Basic " + base64.b64encode(b"u:p").decode():
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="dav"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False
        return True

    def path_(self):
        return os.path.join(self.root, urllib.parse.unquote(self.path).removeprefix("/dav/"))

    def reply(self, code, body=b""):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_PUT(self):
        n = int(self.headers.get("Content-Length", 0))
        data = self.rfile.read(n)
        if self.allowed():
            with open(self.path_(), "wb") as f:
                f.write(data)
            self.reply(201)

    def do_GET(self):
        if self.allowed():
            with open(self.path_(), "rb") as f:
                self.reply(200, f.read())

    def do_DELETE(self):
        if self.allowed():
            os.remove(self.path_())
            self.reply(204)

    def do_PROPFIND(self):
        n = int(self.headers.get("Content-Length", 0))
        self.rfile.read(n)
        if self.allowed():
            hrefs = ["/dav/"] + ["/dav/" + urllib.parse.quote(f) for f in sorted(os.listdir(self.root))]
            body = ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:">' +
                    "".join(f"<d:response><d:href>{h}</d:href></d:response>" for h in hrefs) +
                    "</d:multistatus>").encode()
            self.reply(207, body)


class WebDavTarget(unittest.TestCase):
    def test_real_requests(self):
        Dav.root = tempfile.mkdtemp()
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Dav)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        env = dict(ENV, WEBDAV_URL=f"http://127.0.0.1:{server.server_port}/dav", BACKUP_REMOTE_KEEP="2")
        d, db = data_folder()
        for n, day in enumerate((1, 2, 3)):
            when = dt.datetime(2026, 12, day, 9, 0).timestamp()
            self.assertIn("Copied", offsite.run(d, db, now=when, env=env))
        self.assertEqual(sorted(os.listdir(Dav.root)), ["tennis-20261202.tar.gz.age", "tennis-20261203.tar.gz.age"])
        cfg = offsite.settings(env)
        with offsite.connect(cfg, d) as t:
            got = offsite.unpack(offsite.decrypt(t.get("tennis-20261203.tar.gz.age"), PW))
        self.assertEqual(got["secret.key"], b"login-key")
        bad = dict(env, WEBDAV_PASS="wrong")
        self.assertIn("refused the login", offsite.run(d, db, now=time.time(), env=bad, force=True))

    def test_http_needs_a_local_address(self):
        with self.assertRaises(offsite.Problem):
            offsite.WebDav({"url": "http://dav.example.com/x", "user": "u", "pass": "p"}, "")


class S3Target(unittest.TestCase):
    def test_keys_and_pages(self):
        pages = [{"Contents": [{"Key": "t/tennis-20261201.tar.gz.age"}, {"Key": "t/other"}], "NextContinuationToken": "n"},
                 {"Contents": [{"Key": "t/tennis-20261202.tar.gz.age"}]}]
        client = mock.Mock()
        client.list_objects_v2.side_effect = pages
        client.get_object.return_value = {"Body": io.BytesIO(b"data")}
        own = {"endpoint": "https://s3.eu-central-003.backblazeb2.com", "bucket": "b", "path": "/t/", "key_id": "i", "key": "k"}
        with mock.patch("boto3.client", return_value=client) as make:
            t = offsite.S3(own, "")
        args = make.call_args
        self.assertEqual(args.kwargs["region_name"], "eu-central-003")
        self.assertEqual(args.kwargs["endpoint_url"], own["endpoint"])
        t.put("tennis-20261203.tar.gz.age", b"x")
        client.put_object.assert_called_once_with(Bucket="b", Key="t/tennis-20261203.tar.gz.age", Body=b"x")
        self.assertEqual(t.names(), ["tennis-20261201.tar.gz.age", "other", "tennis-20261202.tar.gz.age"])
        t.remove("tennis-20261201.tar.gz.age")
        client.delete_object.assert_called_once_with(Bucket="b", Key="t/tennis-20261201.tar.gz.age")
        self.assertEqual(t.get("x"), b"data")


# ---- a real SFTP server for the SFTP target ----
try:
    import paramiko
except ImportError:                                         # pragma: no cover
    paramiko = None


def sftp_server_classes():
    class Handle(paramiko.SFTPHandle):
        def stat(self):
            try:
                return paramiko.SFTPAttributes.from_stat(os.fstat(self.readfile.fileno()))
            except OSError as e:
                return paramiko.SFTPServer.convert_errno(e.errno)

        def chattr(self, attr):
            return paramiko.SFTP_OK

    class Files(paramiko.SFTPServerInterface):
        ROOT = ""

        def real(self, path):
            return self.ROOT + self.canonicalize(path)

        def list_folder(self, path):
            out = []
            for name in os.listdir(self.real(path)):
                a = paramiko.SFTPAttributes.from_stat(os.stat(os.path.join(self.real(path), name)))
                a.filename = name
                out.append(a)
            return out

        def stat(self, path):
            try:
                return paramiko.SFTPAttributes.from_stat(os.stat(self.real(path)))
            except OSError as e:
                return paramiko.SFTPServer.convert_errno(e.errno)

        lstat = stat

        def open(self, path, flags, attr):
            try:
                fd = os.open(self.real(path), flags, 0o600)
            except OSError as e:
                return paramiko.SFTPServer.convert_errno(e.errno)
            mode = "wb" if flags & os.O_WRONLY else "rb"
            h = Handle(flags)
            h.filename = self.real(path)
            h.readfile = h.writefile = os.fdopen(fd, mode)
            return h

        def remove(self, path):
            os.remove(self.real(path))
            return paramiko.SFTP_OK

        def rename(self, old, new):
            if os.path.exists(self.real(new)):
                return paramiko.SFTP_FAILURE
            os.rename(self.real(old), self.real(new))
            return paramiko.SFTP_OK

        def posix_rename(self, old, new):
            os.replace(self.real(old), self.real(new))
            return paramiko.SFTP_OK

        def mkdir(self, path, attr):
            os.mkdir(self.real(path))
            return paramiko.SFTP_OK

    class Auth(paramiko.ServerInterface):
        client_key = None

        def check_channel_request(self, kind, chanid):
            return paramiko.OPEN_SUCCEEDED

        def get_allowed_auths(self, username):
            return "password,publickey"

        def check_auth_password(self, username, password):
            return paramiko.AUTH_SUCCESSFUL if (username, password) == ("tennis", "pw") else paramiko.AUTH_FAILED

        def check_auth_publickey(self, username, key):
            ok = username == "tennis" and self.client_key and key == self.client_key
            return paramiko.AUTH_SUCCESSFUL if ok else paramiko.AUTH_FAILED

    return Files, Auth


@unittest.skipIf(paramiko is None, "paramiko not installed")
class SftpTarget(unittest.TestCase):
    def start(self, host_key):
        Files, Auth = sftp_server_classes()
        Files.ROOT = self.root
        self.auth = Auth
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(5)
        self.addCleanup(sock.close)
        self.transports = []

        def accept():
            while True:
                try:
                    conn, _ = sock.accept()
                except OSError:
                    return
                t = paramiko.Transport(conn)
                t.add_server_key(host_key)
                t.set_subsystem_handler("sftp", paramiko.SFTPServer, Files)
                t.start_server(server=Auth())
                self.transports.append(t)

        threading.Thread(target=accept, daemon=True).start()
        self.addCleanup(lambda: [t.close() for t in self.transports])
        return sock.getsockname()[1]

    @classmethod
    def setUpClass(cls):
        cls.host_key, cls.other_key = paramiko.RSAKey.generate(2048), paramiko.RSAKey.generate(2048)
        cls.client_key = paramiko.RSAKey.generate(2048)

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.port = self.start(self.host_key)
        self.d, self.db = data_folder()

    def env(self, **more):
        env = dict(ENV, BACKUP_TARGET="sftp", SFTP_HOST=f"127.0.0.1:{self.port}", SFTP_USER="tennis",
                   SFTP_PASS="pw", SFTP_PATH="/backups/tennis", BACKUP_REMOTE_KEEP="2")
        env.update(more)
        return env

    def test_password_login_folder_and_keep(self):
        for day in (1, 2, 3):
            when = dt.datetime(2026, 12, day, 9, 0).timestamp()
            self.assertIn("Copied", offsite.run(self.d, self.db, now=when, env=self.env()))
        files = sorted(os.listdir(os.path.join(self.root, "backups", "tennis")))
        self.assertEqual(files, ["tennis-20261202.tar.gz.age", "tennis-20261203.tar.gz.age"])
        with offsite.connect(offsite.settings(self.env()), self.d) as t:
            got = offsite.unpack(offsite.decrypt(t.get("tennis-20261203.tar.gz.age"), PW))
        self.assertEqual(got["vapid.pem"], b"push-key")
        self.assertTrue(os.path.exists(os.path.join(self.d, "known_hosts")))

    def test_wrong_password(self):
        said = offsite.run(self.d, self.db, now=time.time(), env=self.env(SFTP_PASS="nope"))
        self.assertIn("refused the login", said)

    def test_key_login(self):
        key = self.client_key
        path = os.path.join(self.d, "backup_key")
        key.write_private_key_file(path)
        self.auth.client_key = key
        env = self.env(SFTP_KEY=path)
        env.pop("SFTP_PASS")
        self.assertIn("Copied", offsite.run(self.d, self.db, now=time.time(), env=env))

    def test_changed_host_key_is_refused(self):
        self.assertIn("Copied", offsite.run(self.d, self.db, now=time.time(), env=self.env()))
        # a different machine answers on the same address
        other = self.start(self.other_key)
        env = self.env(SFTP_HOST=f"127.0.0.1:{other}")
        # same host name, different key: the remembered key for [127.0.0.1]:port differs
        with open(os.path.join(self.d, "known_hosts")) as f:
            line = f.read().split()
        with open(os.path.join(self.d, "known_hosts"), "w") as f:
            f.write(f"[127.0.0.1]:{other} {line[1]} {line[2]}\n")
        said = offsite.run(self.d, self.db, now=time.time(), env=env, force=True)
        self.assertIn("host key changed", said)


class Restore(unittest.TestCase):
    def make(self):
        d, db = data_folder()
        path = os.path.join(d, "tennis-20261202.tar.gz.age")
        with open(path, "wb") as f:
            f.write(offsite.encrypt(offsite.pack(db, d), PW))
        return path

    def test_restore_keeps_old_files_and_removes_wal(self):
        path = self.make()
        out = tempfile.mkdtemp()
        for name, text in (("tennis.db", "current"), ("tennis.db-wal", "w"), ("tennis.db-shm", "s"), ("secret.key", "newer")):
            with open(os.path.join(out, name), "w") as f:
                f.write(text)
        self.assertEqual(restore.restore(path, out, PW), ["secret.key", "tennis.db", "vapid.pem"])
        self.assertTrue(read(out, "tennis.db", "rb").startswith(b"SQLite format 3"))
        self.assertEqual(read(out, "secret.key"), "login-key")
        self.assertEqual(read(out, "tennis.db.before-restore"), "current")
        self.assertFalse(os.path.exists(os.path.join(out, "tennis.db-wal")))
        self.assertFalse(os.path.exists(os.path.join(out, "tennis.db-shm")))
        self.assertEqual(oct(os.stat(os.path.join(out, "vapid.pem")).st_mode & 0o777), "0o600")

    def test_new_secret_means_everybody_logs_in_again(self):
        path = self.make()
        out = tempfile.mkdtemp()
        with open(os.path.join(out, "secret.key"), "w") as f:
            f.write("stolen")
        self.assertEqual(restore.restore(path, out, PW, new_secret=True), ["tennis.db", "vapid.pem"])
        self.assertFalse(os.path.exists(os.path.join(out, "secret.key")))      # the app makes a new one on start

    def test_wrong_password_changes_nothing(self):
        path = self.make()
        out = tempfile.mkdtemp()
        with self.assertRaises(offsite.Problem):
            restore.restore(path, out, "wrong")
        self.assertEqual(os.listdir(out), [])


if __name__ == "__main__":
    unittest.main()
