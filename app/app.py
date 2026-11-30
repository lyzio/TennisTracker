import datetime as dt
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from urllib.parse import urlsplit

from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix

import scoring
import auth
import mail
import stats

DATA_DIR = os.environ.get("DATA_DIR", "/data")
DB = os.path.join(DATA_DIR, "tennis.db")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
if not ADMIN_PASSWORD and os.environ.get("PIN"):
    # Upgrade from the shared-PIN version: keep working until the .env file is updated.
    ADMIN_PASSWORD = os.environ["PIN"].strip()
    print("WARNING: set ADMIN_PASSWORD in tennis.env (using the old PIN as admin password)", flush=True)
elif len(ADMIN_PASSWORD) < 10:
    raise SystemExit("Set ADMIN_PASSWORD (at least 10 characters) in tennis.env")

SCHEMA = """
CREATE TABLE IF NOT EXISTS players (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS matches (
  id INTEGER PRIMARY KEY,
  p1 INTEGER NOT NULL REFERENCES players(id),
  p2 INTEGER NOT NULL REFERENCES players(id),
  played TEXT NOT NULL,
  best_of INTEGER NOT NULL, games INTEGER NOT NULL, noad INTEGER NOT NULL, mtb INTEGER NOT NULL,
  first_server INTEGER NOT NULL DEFAULT 0,
  events TEXT NOT NULL DEFAULT '',
  sets TEXT NOT NULL DEFAULT '[]',
  winner INTEGER,
  live INTEGER NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  CHECK (p1 <> p2));
CREATE TABLE IF NOT EXISTS links (
  id INTEGER PRIMARY KEY,
  match_id INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
  url TEXT NOT NULL, label TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS invites (
  id INTEGER PRIMARY KEY,
  match_id INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
  player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
  nonce TEXT NOT NULL, answer TEXT NOT NULL DEFAULT '', sent REAL NOT NULL,
  UNIQUE (match_id, player_id));
"""

# Columns added after the first version; older databases get them on start.
ADDED = {
    "matches": {"planned": "INTEGER NOT NULL DEFAULT 0", "time": "TEXT NOT NULL DEFAULT ''",
                "place": "TEXT NOT NULL DEFAULT ''", "uid": "TEXT NOT NULL DEFAULT ''",
                "sequence": "INTEGER NOT NULL DEFAULT 0"},
    "players": {"email": "TEXT NOT NULL DEFAULT ''", "pin_hash": "TEXT NOT NULL DEFAULT ''",
                "session_key": "TEXT NOT NULL DEFAULT ''", "token_hash": "TEXT NOT NULL DEFAULT ''",
                "token_expires": "REAL NOT NULL DEFAULT 0",
                "full_name": "TEXT NOT NULL DEFAULT ''"},
}
MAX_LINKS = 10
ADMIN_HOURS = 12


def init_db(path):
    con = sqlite3.connect(path)
    with con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)
        for table, columns in ADDED.items():
            have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
            for col, kind in columns.items():
                if col not in have:
                    con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")
    con.close()


def load_secret():
    path = os.path.join(DATA_DIR, "secret.key")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    with open(path) as f:
        return f.read().strip()


os.makedirs(DATA_DIR, exist_ok=True)
app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.config.update(
    SECRET_KEY=load_secret(),
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "1") == "1",
    PERMANENT_SESSION_LIFETIME=dt.timedelta(days=90),
    MAX_CONTENT_LENGTH=32 * 1024,
)

def sign(text):
    return hmac.new(app.config["SECRET_KEY"].encode(), text.encode(), hashlib.sha256).hexdigest()


# Changing the admin password ends admin sessions.
ADMIN_MARK = sign("admin:" + ADMIN_PASSWORD)

init_db(DB)


def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB, timeout=10)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys=ON")
    return g.db


@app.teardown_appcontext
def close_db(_):
    if "db" in g:
        g.db.close()


# ---------- sessions ----------
limiter = auth.Limiter()
# "admin" checks for the admin session itself and sends others to the password page.
PUBLIC = {"static", "health", "manifest", "service_worker", "login", "admin", "admin_login", "forgot", "set_pin", "rsvp"}


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


def can_edit(m):
    """Only the two players and the admin may change a match."""
    return g.admin or (g.player is not None and g.player["id"] in (m["p1"], m["p2"]))


app.jinja_env.globals.update(csrf_token=csrf_token, can_edit=can_edit, mail_enabled=mail.enabled)


@app.before_request
def guard():
    g.admin, g.player = False, None
    if request.endpoint in ("static", "health", "manifest", "service_worker"):
        return
    if session.get("admin") == ADMIN_MARK and time.time() - session.get("since", 0) < ADMIN_HOURS * 3600:
        g.admin = True
    elif session.get("pid") and session.get("key"):
        g.player = db().execute("SELECT * FROM players WHERE id=? AND session_key=? AND pin_hash<>''",
                                (session["pid"], session["key"])).fetchone()
    if request.method == "POST":
        if not hmac.compare_digest(request.form.get("csrf", "").encode(), session.get("csrf", "-").encode()):
            flash("The form had expired, please try again.")
            return redirect(request.path if request.endpoint in PUBLIC else url_for("index"))
    if request.endpoint not in PUBLIC and not g.admin and g.player is None:
        return redirect(url_for("login"))


@app.after_request
def headers(r):
    r.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'; form-action 'self'"
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "no-referrer"
    if request.endpoint != "static":
        r.headers["Cache-Control"] = "no-store"
    return r


# Needed before login so the site can be installed as an app.
@app.route("/manifest.webmanifest")
def manifest():
    return app.send_static_file("manifest.json"), {"Content-Type": "application/manifest+json"}


@app.route("/sw.js")
def service_worker():
    return app.send_static_file("sw.js")


@app.route("/health")
def health():
    return "ok"


def log_in_player(pid, key):
    session.clear()
    session.permanent = True
    session["pid"], session["key"] = pid, key


def find_player(nickname):
    wanted = clean_name(nickname).casefold()
    for r in db().execute("SELECT * FROM players"):
        if r["name"].casefold() == wanted:
            return r
    return None


def set_player_pin(pid, pin):
    """Store a new PIN. Logs the player out everywhere and voids any PIN link."""
    key = secrets.token_hex(16)
    with db():
        db().execute("UPDATE players SET pin_hash=?, session_key=?, token_hash='', token_expires=0 WHERE id=?",
                     (auth.hash_pin(pin), key, pid))
    return key


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        nick = clean_name(request.form.get("nickname", ""))
        who, ip = "pin:" + nick.casefold(), "ip:" + (request.remote_addr or "?")
        # The attempt is counted before the PIN is checked, so parallel guesses can't slip through.
        if not limiter.take((who, 900, 5), (who, auth.DAY, 20), (ip, 900, 15)):
            flash("Too many tries. Wait a while, or ask for a new PIN link.")
            return render_template("login.html", nickname=nick), 429
        p = find_player(nick)
        if auth.check_pin(p["pin_hash"] if p else "", request.form.get("pin", "")):
            limiter.clear(who)
            log_in_player(p["id"], p["session_key"])
            return redirect(url_for("index"))
        flash("Wrong nickname or PIN.")
        return render_template("login.html", nickname=nick)
    return render_template("login.html", nickname="")


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        ip = "admin:" + (request.remote_addr or "?")
        if not limiter.take((ip, 900, 5), ("admin", 900, 30)):
            flash("Too many tries. Try again in 15 minutes.")
            return render_template("admin_login.html"), 429
        if hmac.compare_digest(request.form.get("password", "").encode(), ADMIN_PASSWORD.encode()):
            limiter.clear(ip)
            session.clear()
            session["admin"], session["since"] = ADMIN_MARK, time.time()
            return redirect(url_for("admin"))
        flash("Wrong password.")
    return render_template("admin_login.html")


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------- mail layout ----------
def designed(**content):
    """The HTML version of a mail. Everything in `content` is escaped by the template."""
    template = app.jinja_env.get_template("mail.html")
    return lambda cid: template.render(logo_cid=cid, **content)


def nice_date(iso):
    d = dt.date.fromisoformat(iso)
    return f"{d:%A} {d.day} {d:%B %Y}"


# ---------- PIN links ----------
def make_pin_link(pid, hours, base):
    token = secrets.token_urlsafe(32)
    with db():
        db().execute("UPDATE players SET token_hash=?, token_expires=? WHERE id=?",
                     (hashlib.sha256(token.encode()).hexdigest(), time.time() + hours * 3600, pid))
    return f"{base}/set-pin/{token}"


def pin_mail(p, link, lasts):
    return mail.message(p["email"], "Tennis: choose your PIN",
                        f"Hi {display(p)},\n\nChoose your 6-digit PIN for the tennis tracker here:\n{link}\n\n"
                        f"Your nickname is: {p['name']}\nThe link works once, for {lasts}.\n"
                        "If you did not expect this mail you can ignore it.\n",
                        html=designed(title="Choose your PIN",
                                      intro=[f"Hi {display(p)}, set your own 6-digit PIN for the tennis tracker."],
                                      details=[("Nickname", p["name"]), ("Link valid", f"once, for {lasts}")],
                                      button=("Choose PIN", link),
                                      footer="If you did not expect this mail you can ignore it."))


@app.route("/forgot", methods=["GET", "POST"])
def forgot():
    if not mail.enabled():
        abort(404)
    if request.method == "POST":
        nick = clean_name(request.form.get("nickname", ""))
        ip = "ip-forgot:" + (request.remote_addr or "?")
        if limiter.take((ip, 3600, 10), ("forgot:" + nick.casefold(), 3600, 3)):
            p = find_player(nick)
            if p and p["email"]:
                msg = pin_mail(p, make_pin_link(p["id"], 1, mail.PUBLIC_URL), "one hour")
                # In the background, so the answer is as quick for unknown nicknames.
                threading.Thread(target=mail.send, args=([msg],), daemon=True).start()
        flash("If that nickname has an e-mail address, a link is on its way.")
        return redirect(url_for("login"))
    return render_template("forgot.html")


@app.route("/set-pin/<token>", methods=["GET", "POST"])
def set_pin(token):
    digest = hashlib.sha256(token.encode()).hexdigest()
    p = db().execute("SELECT * FROM players WHERE token_hash=? AND token_expires>?",
                     (digest, time.time())).fetchone()
    if not p:
        flash("That link has expired or was already used.")
        return redirect(url_for("login"))
    if request.method == "POST":
        pin = request.form.get("pin", "")
        problem = auth.pin_problem(pin) or ("The PINs don't match." if pin != request.form.get("pin2") else None)
        if problem:
            flash(problem)
        else:
            key = set_player_pin(p["id"], pin)
            limiter.clear("pin:" + p["name"].casefold())
            log_in_player(p["id"], key)
            flash("PIN saved. You are logged in.")
            return redirect(url_for("index"))
    return render_template("set_pin.html", p=p)


@app.route("/me", methods=["GET", "POST"])
def me():
    if g.player is None:
        return redirect(url_for("admin"))
    p = g.player
    if request.method == "POST":
        f = request.form
        # Both changes need the current PIN, and guessing it is limited like a login.
        who = "pin:" + p["name"].casefold()
        if not limiter.take((who, 900, 5), (who, auth.DAY, 20)):
            flash("Too many tries. Wait a while.")
        elif not auth.check_pin(p["pin_hash"], f.get("current", "")):
            flash("Your current PIN is wrong.")
        else:
            limiter.clear(who)
            email, pin = f.get("email", "").strip(), f.get("pin", "")
            full = clean_full_name(f.get("full_name", ""))
            if name_taken(p["id"], full):
                flash("Another player already uses that name.")
            elif email and not mail.valid_address(email):
                flash("Check the e-mail address.")
            elif pin and (auth.pin_problem(pin) or pin != f.get("pin2")):
                flash(auth.pin_problem(pin) or "The new PINs don't match.")
            else:
                with db():
                    # A changed address voids links sent to the old one.
                    db().execute("UPDATE players SET full_name=?, email=?,"
                                 " token_hash=CASE WHEN email=? THEN token_hash ELSE '' END WHERE id=?",
                                 (full, email, email, p["id"]))
                if pin:
                    log_in_player(p["id"], set_player_pin(p["id"], pin))
                flash("Saved.")
        return redirect(url_for("me"))
    return render_template("me.html", p=p)


# ---------- admin ----------
@app.route("/admin", methods=["GET", "POST"])
def admin():
    if not g.admin:
        return redirect(url_for("admin_login"))
    link = None
    if request.method == "POST":
        link = admin_action(request.form)
        if link is None:
            return redirect(url_for("admin"))
    used = {r[0] for r in db().execute("SELECT p1 FROM matches UNION SELECT p2 FROM matches")}
    rows = sorted(db().execute("SELECT * FROM players").fetchall(), key=lambda r: display(r).casefold())
    return render_template("admin.html", players=rows, used=used, link=link)


def admin_action(f):
    """Carry out one admin form. Returns (name, url) when a PIN link should be shown."""
    action = f.get("action")
    if action == "testmail":
        to = f.get("email", "").strip()
        if mail.enabled() and mail.valid_address(to):
            errors = []
            failed = mail.send([mail.message(to, "Tennis: test mail", "Mail from the tennis tracker works.\n",
                                              html=designed(title="Mail works",
                                                            intro=["This is a test from the tennis tracker."]))],
                               errors)
            flash("Could not send. " + " ".join(errors) if failed else "Test mail accepted by the mail server.")
        else:
            flash("Check the address and the mail settings.")
        return None
    pid = int(f["id"]) if f.get("id", "").isdigit() else None
    p = db().execute("SELECT * FROM players WHERE id=?", (pid,)).fetchone()
    if action in ("add", "save"):
        name, email = clean_name(f.get("name", "")), f.get("email", "").strip()
        full = clean_full_name(f.get("full_name", ""))
        if not name:
            flash("Type a nickname.")
        elif name_taken(pid, name, full):
            flash("Another player already uses that nickname or name.")
        elif email and not mail.valid_address(email):
            flash("Check the e-mail address.")
        else:
            with db():
                if action == "add":
                    db().execute("INSERT INTO players(name,full_name,email) VALUES (?,?,?)", (name, full, email))
                elif p:
                    db().execute("UPDATE players SET name=?, full_name=?, email=?,"
                                 " token_hash=CASE WHEN email=? THEN token_hash ELSE '' END WHERE id=?",
                                 (name, full, email, email, pid))
            flash("Saved.")
    elif not p:
        flash("No such player.")
    elif action == "pin":
        pin = f.get("pin", "")
        problem = auth.pin_problem(pin)
        if problem:
            flash(problem)
        else:
            set_player_pin(pid, pin)
            limiter.clear("pin:" + p["name"].casefold())
            flash(f"PIN set for {display(p)}.")
    elif action == "link":
        return display(p), make_pin_link(pid, 7 * 24, mail.PUBLIC_URL or request.url_root.rstrip("/"))
    elif action == "mail":
        if not (mail.enabled() and p["email"]):
            flash("Mail is not set up, or the player has no address.")
        elif mail.send([pin_mail(p, make_pin_link(pid, 7 * 24, mail.PUBLIC_URL), "7 days")]):
            flash("Could not send. See: podman logs tennis")
        else:
            flash(f"PIN link mailed to {display(p)}.")
    elif action == "block":
        with db():
            db().execute("UPDATE players SET pin_hash='', session_key='', token_hash='' WHERE id=?", (pid,))
        flash(f"{display(p)} can no longer log in.")
    elif action == "delete":
        try:
            with db():
                db().execute("DELETE FROM players WHERE id=?", (pid,))
            flash("Player removed.")
        except sqlite3.IntegrityError:
            flash("That player has matches, so it can't be removed.")
    return None


# ---------- data helpers ----------
def display(p):
    """The name others see. `name` in the database is the nickname used to log in."""
    return p["full_name"] or p["name"]


app.jinja_env.globals["display"] = display


def players():
    rows = db().execute("SELECT * FROM players").fetchall()
    return {r["id"]: display(r) for r in sorted(rows, key=lambda r: display(r).casefold())}


def short_names(names):
    """First names for the score buttons, unless both players share one."""
    first = [n.split()[0] for n in names]
    return list(names) if first[0].casefold() == first[1].casefold() else first


def clean_full_name(s):
    return " ".join(s.split())[:50]


def name_taken(pid, *wanted):
    """True if another player already goes by one of these, as nickname or name."""
    wanted = {w.casefold() for w in wanted if w}
    return any(r["id"] != pid and wanted & {r["name"].casefold(), r["full_name"].casefold()}
               for r in db().execute("SELECT * FROM players"))


def fmt_of(r):
    return {"best_of": r["best_of"], "games": r["games"], "noad": r["noad"], "mtb": r["mtb"]}


def load(r, names):
    m = dict(r)
    m["sets"] = json.loads(r["sets"])
    m["names"] = [names[r["p1"]], names[r["p2"]]]
    m["score"] = scoring.format_sets(m["sets"])
    return m


def all_matches(order="DESC"):
    names = players()
    q = f"SELECT * FROM matches ORDER BY played {order}, id {order}"
    return [load(r, names) for r in db().execute(q)]


def finished():
    return [m for m in all_matches("ASC") if m["winner"] is not None]


def get_match(mid, edit=False):
    r = db().execute("SELECT * FROM matches WHERE id=?", (mid,)).fetchone()
    if not r:
        abort(404)
    if edit and not can_edit(r):
        abort(403)
    return load(r, players())


def clean_name(s):
    return " ".join(s.split())[:30]


# ---------- matches ----------
def read_format(f):
    best_of, games = int(f.get("best_of", 3)), int(f.get("games", 6))
    if best_of not in (1, 3, 5) or games not in (4, 6):
        raise ValueError("Unknown format.")
    return {"best_of": best_of, "games": games, "noad": int("noad" in f),
            "mtb": int("mtb" in f and best_of > 1)}


def read_when(f):
    """(date, time, place, note) from a form."""
    try:
        played = dt.date.fromisoformat(f.get("played", "")).isoformat()
        clock = f.get("time", "").strip()
        if clock:
            clock = dt.time.fromisoformat(clock).strftime("%H:%M")
    except ValueError:
        raise ValueError("Check the date and time.")
    return played, clock, f.get("place", "").strip()[:80], f.get("note", "").strip()[:200]


@app.route("/")
def index():
    ms = all_matches()
    return render_template(
        "index.html",
        upcoming=sorted((m for m in ms if m["planned"]), key=lambda m: (m["played"], m["time"])),
        ongoing=[m for m in ms if m["winner"] is None and not m["planned"]],
        done=[m for m in ms if m["winner"] is not None],
        today=dt.date.today().isoformat())


def read_rows(form):
    rows = []
    for i in range(1, 6):
        a, b, t = (form.get(f"s{i}{k}", "").strip() for k in ("a", "b", "t"))
        if not (a or b or t):
            continue
        try:
            if len(a) > 2 or len(b) > 2 or len(t) > 2:
                raise ValueError
            rows.append((int(a), int(b), int(t) if t else None))
        except ValueError:
            raise ValueError(f"Set {i}: enter a number for both players.")
    return rows


@app.route("/new", methods=["GET", "POST"])
def new_match():
    if request.method == "POST":
        f = request.form
        try:
            known = players()
            p1, p2 = (int(f[k]) if f.get(k, "").isdigit() and int(f[k]) in known else None for k in ("p1", "p2"))
            if p1 is None or p2 is None:
                raise ValueError("Choose both players.")
            if p1 == p2:
                raise ValueError("Pick two different players.")
            if not can_edit({"p1": p1, "p2": p2}):
                raise ValueError("You can only add matches that you play in yourself.")
            fmt = read_format(f)
            played, clock, place, note = read_when(f)
            action = f.get("action")
            if action not in ("live", "result", "plan"):
                action = "live"
            sets, winner = scoring.validate_result(read_rows(f), fmt) if action == "result" else ([], None)
        except ValueError as e:
            flash(str(e))
        else:
            with db():
                mid = db().execute(
                    "INSERT INTO matches(p1,p2,played,time,place,note,best_of,games,noad,mtb,first_server,"
                    "sets,winner,live,planned) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (p1, p2, played, clock, place, note, fmt["best_of"], fmt["games"], fmt["noad"], fmt["mtb"],
                     int(f.get("server") == "1"), json.dumps(sets), winner,
                     int(action == "live"), int(action == "plan"))).lastrowid
            return redirect(url_for("match", mid=mid))
    defaults = {"p1": str(g.player["id"])} if g.player else {}
    return render_template("new.html", players=players(), today=dt.date.today().isoformat(),
                           f=request.form if request.method == "POST" else defaults)


@app.route("/match/<int:mid>")
def match(mid):
    m = get_match(mid)
    state = scoring.replay(m["events"], fmt_of(m), m["first_server"]) if m["live"] else None
    links = db().execute("SELECT * FROM links WHERE match_id=? ORDER BY id", (mid,)).fetchall()
    invites = {r["player_id"]: r["answer"] for r in
               db().execute("SELECT player_id, answer FROM invites WHERE match_id=?", (mid,))}
    return render_template("match.html", m=m, st=state, short=short_names(m["names"]), links=links, max_links=MAX_LINKS, invites=invites)


@app.post("/match/<int:mid>/start")
def start_match(mid):
    """Turn a planned game into a live one."""
    get_match(mid, edit=True)
    with db():
        db().execute("UPDATE matches SET planned=0, live=1, played=?, first_server=? WHERE id=? AND planned=1",
                     (dt.date.today().isoformat(), int(request.form.get("server") == "1"), mid))
    return redirect(url_for("match", mid=mid))


@app.route("/match/<int:mid>/plan", methods=["GET", "POST"])
def plan_match(mid):
    m = get_match(mid, edit=True)
    if not m["planned"]:
        return redirect(url_for("match", mid=mid))
    if request.method == "POST":
        try:
            fmt = read_format(request.form)
            played, clock, place, note = read_when(request.form)
        except ValueError as e:
            flash(str(e))
        else:
            with db():
                db().execute("UPDATE matches SET played=?, time=?, place=?, note=?, best_of=?, games=?, noad=?,"
                             " mtb=? WHERE id=? AND planned=1",
                             (played, clock, place, note, fmt["best_of"], fmt["games"], fmt["noad"],
                              fmt["mtb"], mid))
            if (played, clock, place) != (m["played"], m["time"], m["place"]):
                notify_change(mid)
            return redirect(url_for("match", mid=mid))
    values = request.form
    if request.method == "GET":
        values = {k: str(m[k]) for k in ("played", "time", "place", "note", "best_of", "games")}
        values.update({k: "on" for k in ("noad", "mtb") if m[k]})
    return render_template("plan.html", m=m, f=values)


@app.post("/match/<int:mid>/links")
def links(mid):
    get_match(mid, edit=True)
    f = request.form
    with db():
        db().execute("BEGIN IMMEDIATE")
        if f.get("remove", "").isdigit():
            db().execute("DELETE FROM links WHERE id=? AND match_id=?", (int(f["remove"]), mid))
        else:
            url = f.get("url", "").strip()
            try:
                parts = urlsplit(url)
                ok = parts.scheme in ("http", "https") and parts.hostname and len(url) <= 500
            except ValueError:
                ok = False
            count = db().execute("SELECT COUNT(*) FROM links WHERE match_id=?", (mid,)).fetchone()[0]
            if not ok:
                flash("Paste a full link starting with https:// or http://")
            elif count >= MAX_LINKS:
                flash(f"At most {MAX_LINKS} links per match.")
            else:
                db().execute("INSERT INTO links(match_id,url,label) VALUES (?,?,?)",
                             (mid, url, f.get("label", "").strip()[:60]))
    return redirect(url_for("match", mid=mid))


@app.post("/match/<int:mid>/score")
def score(mid):
    with db():
        db().execute("BEGIN IMMEDIATE")
        m = get_match(mid, edit=True)
        if not m["live"]:
            abort(400)
        ev = request.form.get("ev", "")
        # Ignore double taps and taps from a page that is out of date (two phones).
        if request.form.get("n") != str(len(m["events"])):
            flash("The score had already changed. Check it and tap again if needed.")
            return redirect(url_for("match", mid=mid))
        if ev == "undo":
            events = m["events"][:-1]
        elif ev in ("a", "b", "A", "B") and m["winner"] is None:
            events = m["events"] + ev
        else:
            return redirect(url_for("match", mid=mid))
        st = scoring.replay(events, fmt_of(m), m["first_server"])
        db().execute("UPDATE matches SET events=?, sets=?, winner=? WHERE id=?",
                     (st["events"], json.dumps(st["sets"]), st["winner"], mid))
    return redirect(url_for("match", mid=mid))


@app.route("/match/<int:mid>/edit", methods=["GET", "POST"])
def edit_match(mid):
    """Type in or correct the final result."""
    m = get_match(mid, edit=True)
    if request.method == "POST":
        try:
            sets, winner = scoring.validate_result(read_rows(request.form), fmt_of(m))
            played = dt.date.fromisoformat(request.form.get("played", "")).isoformat()
        except ValueError as e:
            flash(str(e))
        else:
            with db():
                db().execute("UPDATE matches SET sets=?, winner=?, played=?, note=?, live=0, planned=0, events='' WHERE id=?",
                             (json.dumps(sets), winner, played, request.form.get("note", "").strip()[:200], mid))
            return redirect(url_for("match", mid=mid))
    values = request.form
    if request.method == "GET":
        played = min(m["played"], dt.date.today().isoformat()) if m["planned"] else m["played"]
        values = {"played": played, "note": m["note"]}
        for i, s in enumerate(m["sets"], 1):
            values[f"s{i}a"], values[f"s{i}b"] = s["score"]
            if s["tb"]:
                values[f"s{i}t"] = min(s["tb"])
    return render_template("edit.html", m=m, f=values)


@app.post("/match/<int:mid>/delete")
def delete_match(mid):
    m = get_match(mid, edit=True)
    if not request.form.get("sure"):
        flash("Tick the box to confirm.")
        return redirect(url_for("plan_match" if m["planned"] else "edit_match", mid=mid))
    messages = []
    if m["planned"] and mail.enabled():
        messages = [invite_mail(m, i, "cancelled") for i in invitees(mid)]
    with db():
        db().execute("DELETE FROM matches WHERE id=?", (mid,))
    flash("Match deleted.")
    if messages:
        report(mail.send(messages), len(messages), "Cancellation")
    return redirect(url_for("index"))


# ---------- invitations ----------
def invitees(mid):
    return db().execute("SELECT i.*, COALESCE(NULLIF(p.full_name,''), p.name) AS name, p.email FROM invites i JOIN players p ON p.id=i.player_id"
                        " WHERE i.match_id=? AND p.email<>''", (mid,)).fetchall()


def rsvp_token(invite):
    return f"{invite['id']}-{sign('rsvp:%d:%s' % (invite['id'], invite['nonce']))[:40]}"


def invite_mail(m, invite, kind):
    """kind: invited, changed or cancelled."""
    title = f"Tennis: {m['names'][0]} - {m['names'][1]}"
    when = f"{m['played']} {m['time']}".strip()
    cancelled = kind == "cancelled"
    lines = [f"Hi {invite['name']},", "",
             {"invited": "You are invited to a game of tennis.", "changed": "The planned game has changed.",
              "cancelled": "The planned game is cancelled."}[kind], "",
             f"{m['names'][0]} - {m['names'][1]}", f"When:  {when}"]
    if m["place"]:
        lines.append(f"Where: {m['place']}")
    if m["note"]:
        lines.append(f"Note:  {m['note']}")
    button = None
    if not cancelled and invite["answer"] != "yes":
        button = ("Accept or decline", f"{mail.PUBLIC_URL}/rsvp/{rsvp_token(invite)}")
        lines += ["", "Accept or decline:", button[1]]
    host = urlsplit(mail.PUBLIC_URL).hostname
    ics = mail.calendar(f"{m['uid']}@{host}", m["sequence"] + int(cancelled), m["played"], m["time"], title,
                        m["place"], m["note"], cancel=cancelled)
    subject = {"invited": "Invitation", "changed": "Changed", "cancelled": "Cancelled"}[kind]
    heading, intro = {
        "invited": ("You're invited to play", f"Hi {invite['name']}, are you up for a game?"),
        "changed": ("The game has changed", f"Hi {invite['name']}, here are the new details."),
        "cancelled": ("Game cancelled", f"Hi {invite['name']}, this game is off."),
    }[kind]
    sets = "One set" if m["best_of"] == 1 else f"Best of {m['best_of']} sets"
    details = [("Date", nice_date(m["played"])), ("Time", m["time"] or "Not set")]
    details += [(label, value) for label, value in (("Place", m["place"]), ("Note", m["note"])) if value]
    details.append(("Format", sets))
    html = designed(title=heading, intro=[intro], players=m["names"], details=details, button=button,
                    alert=cancelled,
                    footer="The attached calendar file " + ("removes the game from" if cancelled else "adds the game to")
                    + " your calendar.")
    return mail.message(invite["email"], f"{subject}: {title[8:]}, {when}", "\n".join(lines) + "\n",
                        ics=ics, cancel=cancelled, html=html)


def report(failed, total, what):
    if failed:
        flash(f"{what}: {len(failed)} of {total} mails could not be sent. See: podman logs tennis")
    else:
        flash(f"{what} mailed.")


def notify_change(mid):
    """After a move: ask the others again and send everyone the new details."""
    if not (mail.enabled() and invitees(mid)):
        return
    sender = g.player["id"] if g.player else None
    with db():
        db().execute("UPDATE matches SET sequence=sequence+1 WHERE id=?", (mid,))
        db().execute("UPDATE invites SET answer=CASE WHEN player_id=? THEN 'yes' ELSE '' END WHERE match_id=?",
                     (sender, mid))
    m = get_match(mid)
    rows = invitees(mid)
    report(mail.send([invite_mail(m, i, "changed") for i in rows]), len(rows), "The change")


@app.post("/match/<int:mid>/invite")
def invite(mid):
    m = get_match(mid, edit=True)
    back = redirect(url_for("match", mid=mid))
    if not (m["planned"] and mail.enabled()):
        abort(400)
    with_mail = [r for r in db().execute("SELECT * FROM players WHERE id IN (?,?) AND email<>''",
                                         (m["p1"], m["p2"]))]
    sender = g.player["id"] if g.player else None
    if not any(r["id"] != sender for r in with_mail):
        flash("There is nobody to invite: the player has no e-mail address.")
        return back
    if not limiter.take((f"invite:{mid}", 120, 1), (f"invite:{mid}", auth.DAY, 5)):
        flash("An invitation was just sent. Wait a little before sending again.")
        return back
    with db():
        if not m["uid"]:
            db().execute("UPDATE matches SET uid=? WHERE id=?", ("tennis-" + secrets.token_hex(12), mid))
        for r in with_mail:
            db().execute("INSERT OR IGNORE INTO invites(match_id,player_id,nonce,sent) VALUES (?,?,?,?)",
                         (mid, r["id"], secrets.token_hex(8), time.time()))
        # The one who sends it is coming.
        db().execute("UPDATE invites SET answer='yes' WHERE match_id=? AND player_id=?", (mid, sender))
    m = get_match(mid)
    rows = invitees(mid)
    failed = mail.send([invite_mail(m, i, "invited") for i in rows])
    if failed:
        limiter.clear(f"invite:{mid}")
    report(failed, len(rows), "Invitation")
    return back


@app.route("/rsvp/<token>", methods=["GET", "POST"])
def rsvp(token):
    """Answer from the mail, no login needed. Answering takes a button press, because
    mail scanners open links on their own."""
    number = token.split("-")[0]
    row = None
    if number.isdigit() and len(number) < 10:
        row = db().execute("SELECT * FROM invites WHERE id=?", (int(number),)).fetchone()
    if not row or not hmac.compare_digest(token.encode(), rsvp_token(row).encode()):
        abort(404)
    m = get_match(row["match_id"])
    if request.method == "POST" and m["planned"] and request.form.get("answer") in ("yes", "no"):
        with db():
            db().execute("UPDATE invites SET answer=? WHERE id=?", (request.form["answer"], row["id"]))
        return redirect(url_for("rsvp", token=token))
    return render_template("rsvp.html", m=m, who=players()[row["player_id"]], answer=row["answer"])


# ---------- players & stats ----------
@app.route("/stats")
def stats_page():
    names, ms = players(), finished()
    table = stats.leaderboard(names, ms)
    ids = [r["id"] for r in table]
    a = request.args.get("a", type=int)
    b = request.args.get("b", type=int)
    h2h = None
    if a in names and b in names and a != b:
        ra, rb, mine = stats.head_to_head(a, b, ms)
        h2h = {"names": [names[a], names[b]], "a": ra, "b": rb, "matches": mine[::-1]}
    return render_template("stats.html", table=table, ids=ids, names=names, grid=stats.matrix(ids, ms),
                           h2h=h2h, a=a, b=b)


@app.route("/rules")
def rules():
    return render_template("rules.html")
