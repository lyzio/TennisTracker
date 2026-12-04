import datetime as dt
import difflib
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
from urllib.parse import urlsplit

from flask import Flask, Response, abort, flash, g, redirect, render_template, request, send_file, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix

import scoring
import admin_pw
import auth
import mail
import card
import offsite
import photos
import push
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

BACKUP_DAYS = max(1, int(os.environ.get("BACKUP_DAYS") or 14))
NEXT_BY = {"loser": "The loser books the next game", "winner": "The winner books the next game",
           "alternate": "Take turns: whoever did not book this game", "nobody": "Nobody (no reminder)"}
REMIND_DAYS = {0: "Never", 3: "After 3 days", 7: "After 7 days", 14: "After 14 days"}
MAX_DATES = 12
SURFACES = {"": "Not set", "clay": "Clay", "hard": "Hard court", "indoor": "Indoor hall", "grass": "Grass", "other": "Other"}
KINDS = {"": "Not set", "friendly": "Friendly", "league": "League / tournament"}
PUSH_KINDS = {"result": "The result of a match", "book": "Reminder to book the next game",
              "invite": "Invitations, changes and cancellations", "answer": "Date suggestions and answers",
              "day": "The day before a game", "soon": "Time to get ready", "year": "My year in tennis (28 December)",
              "comment": "Comments and photos on my matches",
              "board": "Who wants to play? (new posts and answers)"}
PUSH_LEADS = {0: "Off", 30: "30 minutes before", 60: "1 hour before", 120: "2 hours before", 180: "3 hours before"}
DURATIONS = {30: "30 min", 45: "45 min", 60: "1 hour", 75: "1 h 15 min", 90: "1 h 30 min", 105: "1 h 45 min",
             120: "2 hours", 150: "2 h 30 min", 180: "3 hours"}
BOARD_OPEN, BOARD_DAYS = 3, 60      # open posts per player; how far ahead a post may be
SERIES_AHEAD = 4        # planned games a repeating game keeps ready
SERIES_EVERY = {1: "every week", 2: "every second week"}
MAX_SERIES = 10         # per pair
SIMILAR_PLACE = 0.85  # how alike (0-1) a typed place must be to a saved one to ask "did you mean ...?"
CURRENCY = os.environ.get("CURRENCY", "kr").strip()[:5]
# The licence (AGPL-3.0) asks that the people using a modified version can get its source: change this then.
SOURCE_URL = os.environ.get("SOURCE_URL", "https://github.com/lyzio/TennisTracker").strip()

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
CREATE TABLE IF NOT EXISTS equipment (
  id INTEGER PRIMARY KEY,
  player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
  name TEXT NOT NULL, details TEXT NOT NULL DEFAULT '', strung TEXT NOT NULL DEFAULT '',
  retired INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS push_subs (
  id INTEGER PRIMARY KEY,
  player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
  endpoint TEXT NOT NULL UNIQUE, p256dh TEXT NOT NULL, auth TEXT NOT NULL,
  agent TEXT NOT NULL DEFAULT '', created REAL NOT NULL, last_ok REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS push_sent (
  match_id INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
  player_id INTEGER NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL,
  PRIMARY KEY (match_id, player_id, kind, key));
CREATE TABLE IF NOT EXISTS board_posts (
  id INTEGER PRIMARY KEY, player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
  day TEXT NOT NULL, time TEXT NOT NULL DEFAULT '', place TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  match_id INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS board_answers (
  post_id INTEGER NOT NULL REFERENCES board_posts(id) ON DELETE CASCADE,
  player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE, created REAL NOT NULL,
  PRIMARY KEY (post_id, player_id));
CREATE TABLE IF NOT EXISTS series (
  id INTEGER PRIMARY KEY,
  p1 INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
  p2 INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
  creator INTEGER, every INTEGER NOT NULL, last_day TEXT NOT NULL, time TEXT NOT NULL DEFAULT '',
  place TEXT NOT NULL DEFAULT '', duration INTEGER NOT NULL DEFAULT 60,
  best_of INTEGER NOT NULL, games INTEGER NOT NULL, noad INTEGER NOT NULL, mtb INTEGER NOT NULL,
  next_by TEXT NOT NULL DEFAULT 'loser', remind_days INTEGER NOT NULL DEFAULT 7,
  surface TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT '', paused INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS match_photos (
  id INTEGER PRIMARY KEY, match_id INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
  player_id INTEGER NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS reactions (
  match_id INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE, player_id INTEGER NOT NULL,
  emoji TEXT NOT NULL, PRIMARY KEY (match_id, player_id, emoji));
CREATE TABLE IF NOT EXISTS comments (
  id INTEGER PRIMARY KEY, match_id INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
  player_id INTEGER NOT NULL, text TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS year_sent (
  year TEXT NOT NULL, player_id INTEGER NOT NULL, sent REAL NOT NULL, PRIMARY KEY (year, player_id));
CREATE TABLE IF NOT EXISTS places (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE);
CREATE TABLE IF NOT EXISTS proposals (
  id INTEGER PRIMARY KEY,
  p1 INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
  p2 INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
  proposer INTEGER NOT NULL,
  best_of INTEGER NOT NULL, games INTEGER NOT NULL, noad INTEGER NOT NULL, mtb INTEGER NOT NULL,
  next_by TEXT NOT NULL DEFAULT 'loser', remind_days INTEGER NOT NULL DEFAULT 7,
  note TEXT NOT NULL DEFAULT '', created REAL NOT NULL,
  match_id INTEGER REFERENCES matches(id) ON DELETE SET NULL,
  CHECK (p1 <> p2));
CREATE TABLE IF NOT EXISTS proposal_dates (
  id INTEGER PRIMARY KEY,
  proposal_id INTEGER NOT NULL REFERENCES proposals(id) ON DELETE CASCADE,
  day TEXT NOT NULL, UNIQUE (proposal_id, day));
CREATE TABLE IF NOT EXISTS proposal_answers (
  date_id INTEGER NOT NULL REFERENCES proposal_dates(id) ON DELETE CASCADE,
  player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
  ok INTEGER NOT NULL, after TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (date_id, player_id));
"""

# Columns added after the first version; older databases get them on start.
ADDED = {
    "matches": {"series_id": "INTEGER NOT NULL DEFAULT 0", "planned": "INTEGER NOT NULL DEFAULT 0", "time": "TEXT NOT NULL DEFAULT ''",
                "place": "TEXT NOT NULL DEFAULT ''", "uid": "TEXT NOT NULL DEFAULT ''",
                "sequence": "INTEGER NOT NULL DEFAULT 0", "booked_by": "INTEGER",
                "next_by": "TEXT NOT NULL DEFAULT 'loser'", "remind_days": "INTEGER NOT NULL DEFAULT 7",
                "finished_at": "REAL NOT NULL DEFAULT 0", "result_sent": "REAL NOT NULL DEFAULT 0",
                "remind_at": "REAL NOT NULL DEFAULT 0", "reminded": "INTEGER NOT NULL DEFAULT 0",
                "day_reminded": "INTEGER NOT NULL DEFAULT 0",
                "racket1": "INTEGER", "racket2": "INTEGER", "cost": "INTEGER NOT NULL DEFAULT 0",
                "paid_by": "INTEGER", "settled": "INTEGER NOT NULL DEFAULT 0",
                "duration": "INTEGER NOT NULL DEFAULT 90",
                "paid1": "INTEGER NOT NULL DEFAULT 0", "paid2": "INTEGER NOT NULL DEFAULT 0",
                "surface": "TEXT NOT NULL DEFAULT ''", "kind": "TEXT NOT NULL DEFAULT ''",
                "pt_times": "TEXT NOT NULL DEFAULT ''",
                "games_only": "INTEGER NOT NULL DEFAULT 0", "game_notes": "TEXT NOT NULL DEFAULT ''"},
    "players": {"email": "TEXT NOT NULL DEFAULT ''", "pin_hash": "TEXT NOT NULL DEFAULT ''",
                "session_key": "TEXT NOT NULL DEFAULT ''", "token_hash": "TEXT NOT NULL DEFAULT ''",
                "token_expires": "REAL NOT NULL DEFAULT 0",
                "full_name": "TEXT NOT NULL DEFAULT ''", "push_off": "TEXT NOT NULL DEFAULT ''",
                "push_lead": "INTEGER NOT NULL DEFAULT 60", "push_mail": "INTEGER NOT NULL DEFAULT 1",
                "year_mail": "INTEGER NOT NULL DEFAULT 1", "cal_token": "TEXT NOT NULL DEFAULT ''",
                "link_key": "TEXT NOT NULL DEFAULT ''"},
}
MAX_LINKS = 10
# "Just games" scoring: the loser's points that can be noted for a finished game.
GAME_NOTES = ("0", "15", "30", "40")
ADMIN_HOURS = 12


def init_db(path):
    con = sqlite3.connect(path)
    with con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)
        con.executescript(admin_pw.TABLE)
        for table, columns in ADDED.items():
            have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
            for col, kind in columns.items():
                if col not in have:
                    con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")
        # Earlier versions had one amount and one payer. Now each player has their own amount.
        con.execute("UPDATE matches SET paid1=CASE WHEN paid_by=p1 THEN cost ELSE 0 END,"
                    " paid2=CASE WHEN paid_by=p2 THEN cost ELSE 0 END"
                    " WHERE cost>0 AND paid1=0 AND paid2=0 AND paid_by IS NOT NULL")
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


# Changing the admin password ends admin sessions.
def admin_mark():
    row = admin_pw.stored(db())
    return sign("admin:" + (row["pass_hash"] if row else ADMIN_PASSWORD))


def admin_password_ok(password):
    row = admin_pw.stored(db())
    if row:
        return admin_pw.matches(row["pass_hash"], password)
    return hmac.compare_digest(password.encode(), ADMIN_PASSWORD.encode())


def must_change_password():
    row = admin_pw.stored(db())
    return bool(row and row["must_change"])


def log_in_admin():
    session.clear()
    session["admin"], session["since"] = admin_mark(), time.time()


# ---------- sessions ----------
limiter = auth.Limiter()
# "admin" checks for the admin session itself and sends others to the password page.
PUBLIC = {"static", "health", "manifest", "service_worker", "login", "admin", "admin_login", "forgot", "set_pin", "rsvp",
          "proposal_token", "calendar_feed"}


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


def can_edit(m):
    """Only the two players and the admin may change a match."""
    return g.admin or (g.player is not None and g.player["id"] in (m["p1"], m["p2"]))


def money(cents):
    whole, rest = divmod(abs(int(cents)), 100)
    return f"{whole}" + (f".{rest:02d}" if rest else "") + f" {CURRENCY}"


def clock_span(m):
    """'18:00–19:00' from the start time and the booked length, or '' without a time."""
    if not m["time"]:
        return ""
    start = dt.datetime.combine(dt.date.today(), dt.time.fromisoformat(m["time"]))
    return f"{m['time']}\u2013{(start + dt.timedelta(minutes=m['duration'])):%H:%M}"


def cents_input(c):
    return "" if not c else f"{c / 100:.2f}".rstrip("0").rstrip(".")


def saved_places():
    return [r["name"] for r in db().execute("SELECT name FROM places ORDER BY name")]


app.jinja_env.globals.update(csrf_token=csrf_token, can_edit=can_edit, mail_enabled=mail.enabled,
                             NEXT_BY=NEXT_BY, REMIND_DAYS=REMIND_DAYS, SURFACES=SURFACES, KINDS=KINDS,
                             money=money, cents_input=cents_input, clock_span=clock_span, DURATIONS=DURATIONS, saved_places=saved_places, similar_place=lambda *a: similar_place(*a), SERIES_EVERY=SERIES_EVERY, SOURCE_URL=SOURCE_URL, PUSH_KINDS=PUSH_KINDS, PUSH_LEADS=PUSH_LEADS)


def safe_next(path):
    ok = bool(path) and path.startswith("/") and not path.startswith(("//", "/login", "/admin")) and "\\" not in path
    return path if ok else None


@app.before_request
def guard():
    g.admin, g.player = False, None
    if request.endpoint == "add_photo":
        request.max_content_length = PHOTO_REQUEST_MAX
    if request.endpoint in ("static", "health", "manifest", "service_worker"):
        return
    if session.get("admin") and session["admin"] == admin_mark() and time.time() - session.get("since", 0) < ADMIN_HOURS * 3600:
        g.admin = True
    elif session.get("pid") and session.get("key"):
        g.player = db().execute("SELECT * FROM players WHERE id=? AND session_key=? AND pin_hash<>''",
                                (session["pid"], session["key"])).fetchone()
    if request.method == "POST":
        if not hmac.compare_digest(request.form.get("csrf", "").encode(), session.get("csrf", "-").encode()):
            flash("The form had expired, please try again.")
            return redirect(request.path if request.endpoint in PUBLIC else url_for("index"))
    if request.endpoint not in PUBLIC and not g.admin and g.player is None:
        if request.method == "GET":
            session["next"] = request.full_path.rstrip("?")
        return redirect(url_for("login"))
    # After a reset nothing else works until the admin has chosen a password.
    if g.admin and request.endpoint not in ("admin_password", "logout") and must_change_password():
        return redirect(url_for("admin_password"))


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
            back = safe_next(session.get("next"))
            log_in_player(p["id"], p["session_key"])
            return redirect(back or url_for("index"))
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
        if admin_password_ok(request.form.get("password", "")):
            limiter.clear(ip)
            log_in_admin()
            return redirect(url_for("admin"))
        flash("Wrong password.")
    return render_template("admin_login.html")


@app.route("/admin/password", methods=["GET", "POST"])
def admin_password():
    """Only used after a reset: replace the password that is in the log."""
    if not g.admin:
        return redirect(url_for("admin_login"))
    if not must_change_password():
        return redirect(url_for("admin"))
    if request.method == "POST":
        new = request.form.get("password", "")
        if len(new) < admin_pw.MIN_LENGTH:
            flash(f"Use at least {admin_pw.MIN_LENGTH} characters.")
        elif new != request.form.get("again", ""):
            flash("The two passwords are not the same.")
        elif admin_password_ok(new):
            flash("Choose a different password than the one from the log.")
        else:
            admin_pw.store(db(), new, must_change=False)
            log_in_admin()
            flash("Password changed.")
            return redirect(url_for("admin"))
    return render_template("admin_password.html", min_length=admin_pw.MIN_LENGTH)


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


def when_text(ts):
    return dt.datetime.fromtimestamp(ts, mail.TZ).strftime("%Y-%m-%d %H:%M") if ts else "never"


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
    gear = db().execute("SELECT e.*, (SELECT COUNT(*) FROM matches m WHERE (m.p1=e.player_id AND m.racket1=e.id)"
                        " OR (m.p2=e.player_id AND m.racket2=e.id)) AS used FROM equipment e WHERE player_id=?"
                        " ORDER BY retired, name", (p["id"],)).fetchall()
    on = push.enabled(mail.PUBLIC_URL)
    devices = db().execute("SELECT * FROM push_subs WHERE player_id=? ORDER BY created", (p["id"],)).fetchall() if on else []
    feed_url = f"{request.url_root.rstrip('/')}/cal/{p['cal_token']}.ics" if p["cal_token"] else ""
    return render_template("me.html", feed_url=feed_url, p=p, gear=gear, badge_totals=stats.badge_totals(p["id"], finished()), BADGES=stats.BADGES,
                            today=dt.date.today().isoformat(), push_on=on, devices=devices,
                           push_off=p["push_off"].split(","))


@app.post("/me/gear")
def gear_action():
    if g.player is None:
        abort(403)
    f, me_id = request.form, g.player["id"]
    act = f.get("act")
    row = None
    if f.get("id", "").isdigit():
        row = db().execute("SELECT * FROM equipment WHERE id=? AND player_id=?", (int(f["id"]), me_id)).fetchone()
    name, details = " ".join(f.get("name", "").split())[:40], " ".join(f.get("details", "").split())[:100]
    strung = f.get("strung", "").strip()
    try:
        if strung:
            strung = dt.date.fromisoformat(strung).isoformat()
    except ValueError:
        flash("Check the date.")
        return redirect(url_for("me"))
    if act in ("add", "save") and not name:
        flash("Give the racket a name.")
    elif act == "add":
        if db().execute("SELECT COUNT(*) FROM equipment WHERE player_id=?", (me_id,)).fetchone()[0] >= 30:
            flash("That is enough rackets. Delete or retire some first.")
        else:
            with db():
                db().execute("INSERT INTO equipment(player_id,name,details,strung,created) VALUES (?,?,?,?,?)",
                             (me_id, name, details, strung, time.time()))
            flash("Added.")
    elif row is None:
        abort(404)
    elif act == "save":
        with db():
            db().execute("UPDATE equipment SET name=?, details=?, strung=? WHERE id=?", (name, details, strung, row["id"]))
        flash("Saved.")
    elif act in ("retire", "restore"):
        with db():
            db().execute("UPDATE equipment SET retired=? WHERE id=?", (int(act == "retire"), row["id"]))
    elif act == "delete":
        used = db().execute("SELECT 1 FROM matches WHERE (p1=? AND racket1=?) OR (p2=? AND racket2=?)",
                            (me_id, row["id"], me_id, row["id"])).fetchone()
        if used:
            flash("That racket is used in matches. Retire it instead.")
        else:
            with db():
                db().execute("DELETE FROM equipment WHERE id=?", (row["id"],))
            flash("Deleted.")
    return redirect(url_for("me"))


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
    return render_template("admin.html", players=rows, used=used, link=link, offsite=offsite.status(DATA_DIR),
                           when_text=when_text)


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
    if action == "year_mail":
        year = str(dt.date.today().year)
        reached, failed = send_year_mails(year, again=bool(f.get("again")))
        flash(f"Year in review {year}: sent to {reached - len(failed)} player{'s' if reached - len(failed) != 1 else ''}"
              + (f", {len(failed)} could not be sent." if failed else "."))
        return None
    if action == "offsite":
        backup()
        flash(offsite.run(DATA_DIR, backup_file(), force=True))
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
        block_player(pid)
        flash(f"{display(p)} can no longer log in. The calendar link, notifications and old mail links are removed.")
    elif action == "unlock":
        limiter.clear("pin:" + p["name"].casefold())
        flash(f"{display(p)} can try to log in again. The PIN is the same.")
    elif action == "delete":
        try:
            with db():
                db().execute("DELETE FROM players WHERE id=?", (pid,))
            flash("Player removed.")
        except sqlite3.IntegrityError:
            flash("That player has matches, so it can't be removed.")
    return None


def block_player(pid):
    """Shut out everything the player already has. Mails sent after this have new links that work."""
    with db():
        db().execute("UPDATE players SET pin_hash='', session_key='', token_hash='', cal_token='', link_key=? WHERE id=?",
                     (secrets.token_hex(8), pid))
        db().execute("DELETE FROM push_subs WHERE player_id=?", (pid,))
        for r in db().execute("SELECT id FROM invites WHERE player_id=?", (pid,)).fetchall():
            db().execute("UPDATE invites SET nonce=? WHERE id=?", (secrets.token_hex(8), r["id"]))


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


def read_next(f):
    """(next_by, remind_days) from a form."""
    by = f.get("next_by", "loser")
    try:
        days = int(f.get("remind_days", 7))
    except ValueError:
        days = -1
    if by not in NEXT_BY or days not in REMIND_DAYS:
        raise ValueError("Unknown choice for the next game.")
    return by, days


def read_booked_by(f, m):
    """Who booked this match: one of its two players, or nobody known."""
    v = f.get("booked_by", "")
    if v == "":
        return None
    if v not in (str(m["p1"]), str(m["p2"])):
        raise ValueError("The one who booked must be one of the two players.")
    return int(v)


def next_planner(m):
    """Side (0 or 1) that books the next game, or None."""
    if m["next_by"] == "nobody" or m["winner"] is None:
        return None
    if m["next_by"] == "winner":
        return m["winner"]
    if m["next_by"] == "alternate":
        if m["booked_by"] == m["p1"]:
            return 1
        if m["booked_by"] == m["p2"]:
            return 0
    return 1 - m["winner"]          # the loser, also when nobody is known to have booked


def read_kind(f):
    surface, kind = f.get("surface", ""), f.get("kind", "")
    if surface not in SURFACES or kind not in KINDS:
        raise ValueError("Unknown surface or match type.")
    return surface, kind


def default_racket(pid):
    """The racket a player used last, or their only active racket."""
    active = {r["id"] for r in db().execute("SELECT id FROM equipment WHERE player_id=? AND retired=0", (pid,))}
    for r in db().execute("SELECT CASE WHEN p1=? THEN racket1 ELSE racket2 END AS r FROM matches"
                          " WHERE (p1=? AND racket1 IS NOT NULL) OR (p2=? AND racket2 IS NOT NULL) ORDER BY id DESC",
                          (pid, pid, pid)):
        if r["r"] in active:
            return r["r"]
        break                      # the last one used is retired: do not go further back
    return next(iter(active)) if len(active) == 1 else None


def read_money(text):
    """'150' or '150,50' -> cents. Raises ValueError."""
    try:
        cents = round(float(text.strip().replace(",", ".").replace(" ", "")) * 100)
    except ValueError:
        raise ValueError("Check the amount.")
    if not 0 <= cents <= 10_000_000:
        raise ValueError("Check the amount.")
    return cents


def read_length(f):
    """Booked length in minutes. A form without the field gets one hour."""
    try:
        minutes = int(f.get("length", 60))
    except ValueError:
        minutes = -1
    if minutes not in DURATIONS:
        raise ValueError("Choose how long the court is booked.")
    return minutes


def place_key(text):
    """Spelling-proof form of a place: no case, spaces, hyphens or dots ("Viktoria-stadion" = "viktoria stadion")."""
    return "".join(c for c in text.casefold() if c.isalnum())


def similar_place(text, saved=None):
    """A saved place that is almost, but not exactly, what was typed (a likely typo), or None."""
    key = place_key(text)
    best, top = None, 0.0
    for name in saved if saved is not None else saved_places():
        k = place_key(name)
        if k == key:
            return None
        ratio = difflib.SequenceMatcher(None, key, k).ratio()
        if ratio >= SIMILAR_PLACE and ratio > top:
            best, top = name, ratio
    return best


def resolve_place(text):
    """The spelling to store: a saved place that matches ignoring case/spaces/hyphens is used as saved; a new name is
    saved for next time, unless it looks like a typo of a saved one (the form asks about that, see app.js)."""
    text = " ".join(text.split())[:80]
    if not place_key(text):
        return ""
    saved = saved_places()
    for name in saved:
        if place_key(name) == place_key(text):
            return name
    if similar_place(text, saved) is None and len(text) <= 60:
        with db():
            db().execute("INSERT OR IGNORE INTO places(name) VALUES (?)", (text,))
    return text


def read_when(f):
    """(date, time, place, note) from a form."""
    try:
        played = dt.date.fromisoformat(f.get("played", "")).isoformat()
        clock = f.get("time", "").strip()
        if clock:
            clock = dt.time.fromisoformat(clock).strftime("%H:%M")
    except ValueError:
        raise ValueError("Check the date and time.")
    return played, clock, resolve_place(f.get("place", "")), f.get("note", "").strip()[:200]


@app.route("/")
def index():
    ms = all_matches()
    return render_template(
        "index.html",
        upcoming=sorted((m for m in ms if m["planned"]), key=lambda m: (m["played"], m["time"])),
        ongoing=[m for m in ms if m["winner"] is None and not m["planned"]],
        done=[m for m in ms if m["winner"] is not None],
        proposals=open_proposals(), board_open=len(board_posts()),
        today=dt.date.today().isoformat())


def open_proposals():
    names = players()
    rows = db().execute("SELECT p.*, (SELECT COUNT(*) FROM proposal_dates d WHERE d.proposal_id=p.id) AS dates"
                        " FROM proposals p WHERE match_id IS NULL ORDER BY created DESC").fetchall()
    return [dict(r, names=[names[r["p1"]], names[r["p2"]]]) for r in rows]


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
            minutes = read_length(f)
            next_by, remind_days = read_next(f)
            surface, kind = read_kind(f)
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
                    "sets,winner,live,planned,next_by,remind_days,booked_by,finished_at,surface,kind,racket1,racket2,duration,games_only)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (p1, p2, played, clock, place, note, fmt["best_of"], fmt["games"], fmt["noad"], fmt["mtb"],
                     int(f.get("server") == "1"), json.dumps(sets), winner,
                     int(action == "live"), int(action == "plan"), next_by, remind_days,
                     g.player["id"] if g.player and g.player["id"] in (p1, p2) else None,
                     time.time() if winner is not None else 0, surface, kind,
                     default_racket(p1), default_racket(p2), minutes,
                     int(action == "live" and f.get("count") == "games"))).lastrowid
            return redirect(url_for("match", mid=mid))
    defaults = request.args if request.args else ({"p1": str(g.player["id"])} if g.player else {})
    return render_template("new.html", players=players(), today=dt.date.today().isoformat(),
                           f=request.form if request.method == "POST" else defaults)


@app.route("/match/<int:mid>")
def match(mid):
    m = get_match(mid)
    state = scoring.replay(m["events"], fmt_of(m), m["first_server"]) if m["live"] else None
    links = db().execute("SELECT * FROM links WHERE match_id=? ORDER BY id", (mid,)).fetchall()
    invites = {r["player_id"]: r["answer"] for r in
               db().execute("SELECT player_id, answer FROM invites WHERE match_id=?", (mid,))}
    side = next_planner(m)
    planner = None if side is None else m["names"][side]
    rematch = {"p1": m["p1"], "p2": m["p2"], "best_of": m["best_of"], "games": m["games"], "next_by": m["next_by"],
               "remind_days": m["remind_days"], **{k: "on" for k in ("noad", "mtb") if m[k]}}
    gear = {}
    for pid in (m["p1"], m["p2"]):
        gear[pid] = db().execute("SELECT * FROM equipment WHERE player_id=? ORDER BY retired, name", (pid,)).fetchall()
    names = {r["id"]: r["name"] for rows in gear.values() for r in rows}
    timing, miles, earned, social = None, [], {0: [], 1: []}, None
    if m["winner"] is not None:
        everything = finished()
        miles = stats.milestones(m, everything)
        earned = stats.badges(m, everything)
        social = match_social(mid)
        secs, game = stats.match_seconds(m), stats.longest_game(m)
        if secs:
            timing = {"total": stats.clock(secs), "game": (stats.clock(game[0]), game[1]) if game else None}
    return render_template("match.html", m=m, st=state, short=short_names(m["names"]), links=links,
                           max_links=MAX_LINKS, invites=invites, planner=planner, rematch=rematch,
                           gear=gear, racket_names=names, owes=cost_line(m), timing=timing, milestones=miles,
                           earned=earned, BADGES=stats.BADGES, social=social, REACTIONS=REACTIONS,
                           max_photos=photos.MAX_PER_MATCH, comment_max=COMMENT_MAX,
                           noted=noted_games(m, state) if state else [],
                           notable=notable_game(m, state) if state else None,
                           last_note=game_notes(m).get(len(m["events"]) - 1))


def match_social(mid):
    """Photos, reactions (count and whether I gave it) and comments of a finished match."""
    me = g.player["id"] if g.player else None
    names = players()
    counts = {}
    for r in db().execute("SELECT emoji, player_id FROM reactions WHERE match_id=?", (mid,)):
        c = counts.setdefault(r["emoji"], [0, False])
        c[0] += 1
        c[1] = c[1] or r["player_id"] == me
    return {"photos": db().execute("SELECT * FROM match_photos WHERE match_id=? ORDER BY id", (mid,)).fetchall(),
            "reactions": counts,
            "comments": [dict(c, who=names.get(c["player_id"], "?"))
                         for c in db().execute("SELECT * FROM comments WHERE match_id=? ORDER BY id", (mid,))]}


def photo_path(mid, pid):
    return os.path.join(DATA_DIR, "photos", str(mid), f"{pid}.jpg")


def drop_photos(mid):
    shutil.rmtree(os.path.join(DATA_DIR, "photos", str(mid)), ignore_errors=True)


def finished_match(mid):
    m = get_match(mid)
    if m["winner"] is None:
        abort(400)
    return m


@app.post("/match/<int:mid>/react")
def react(mid):
    finished_match(mid)
    emoji = request.form.get("emoji", "")
    if g.player is None or emoji not in REACTIONS:
        abort(403 if g.player is None else 400)
    with db():
        gone = db().execute("DELETE FROM reactions WHERE match_id=? AND player_id=? AND emoji=?",
                            (mid, g.player["id"], emoji)).rowcount
        if not gone:
            db().execute("INSERT INTO reactions(match_id,player_id,emoji) VALUES (?,?,?)", (mid, g.player["id"], emoji))
    return redirect(url_for("match", mid=mid) + "#social")


@app.post("/match/<int:mid>/comment")
def comment(mid):
    m = finished_match(mid)
    f = request.form
    if f.get("delete", "").isdigit():
        row = db().execute("SELECT * FROM comments WHERE id=? AND match_id=?", (int(f["delete"]), mid)).fetchone()
        if row and (g.admin or (g.player and g.player["id"] == row["player_id"])):
            with db():
                db().execute("DELETE FROM comments WHERE id=?", (row["id"],))
        return redirect(url_for("match", mid=mid) + "#social")
    text = " ".join(f.get("text", "").split())[:COMMENT_MAX]
    if g.player is None:
        abort(403)
    if not text:
        return redirect(url_for("match", mid=mid) + "#social")
    if not limiter.take((f"comment:{g.player['id']}", 60, 5)):
        flash("Wait a moment before writing again.")
    elif db().execute("SELECT COUNT(*) FROM comments WHERE match_id=?", (mid,)).fetchone()[0] >= MAX_COMMENTS:
        flash(f"At most {MAX_COMMENTS} comments per match.")
    else:
        with db():
            db().execute("INSERT INTO comments(match_id,player_id,text,created) VALUES (?,?,?,?)",
                         (mid, g.player["id"], text, time.time()))
        notify([p for p in (m["p1"], m["p2"]) if p != g.player["id"]], "comment",
               f"{display(g.player)} commented on {m['names'][0]} - {m['names'][1]}", text, f"/match/{mid}#social")
    return redirect(url_for("match", mid=mid) + "#social")


@app.post("/match/<int:mid>/photo")
def add_photo(mid):
    m = finished_match(mid)
    if not can_edit(m):
        abort(403)
    upload = request.files.get("photo")
    try:
        if upload is None:
            raise photos.Bad("Choose a picture.")
        data = upload.read(photos.MAX_BYTES + 1)
        if db().execute("SELECT COUNT(*) FROM match_photos WHERE match_id=?", (mid,)).fetchone()[0] >= photos.MAX_PER_MATCH:
            raise photos.Bad(f"At most {photos.MAX_PER_MATCH} pictures per match.")
        data = photos.clean(data)
    except photos.Bad as e:
        flash(str(e))
        return redirect(url_for("match", mid=mid) + "#social")
    with db():
        pid = db().execute("INSERT INTO match_photos(match_id,player_id,created) VALUES (?,?,?)",
                           (mid, g.player["id"] if g.player else 0, time.time())).lastrowid
    path = photo_path(mid, pid)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    if g.player:
        notify([p for p in (m["p1"], m["p2"]) if p != g.player["id"]], "comment",
               f"New picture: {m['names'][0]} - {m['names'][1]}", f"{display(g.player)} added a picture.", f"/match/{mid}#social")
    return redirect(url_for("match", mid=mid) + "#social")


@app.get("/match/<int:mid>/card.png")
def result_card(mid):
    """The result as a square picture for a chat."""
    m = finished_match(mid)
    everything = finished()
    earned = stats.badges(m, everything)
    lines = [f"{stats.BADGES[k][1]}: {m['names'][side]}" for side in (0, 1) for k in earned[side]]
    png = card.result_card(m, lines)
    return Response(png, mimetype="image/png",
                    headers={"Content-Disposition": f'inline; filename="tennis-{m["played"]}.png"'})


@app.get("/match/<int:mid>/photo/<int:pid>")
def photo(mid, pid):
    row = db().execute("SELECT 1 FROM match_photos WHERE id=? AND match_id=?", (pid, mid)).fetchone()
    if not row or not os.path.exists(photo_path(mid, pid)):
        abort(404)
    resp = send_file(photo_path(mid, pid), mimetype="image/jpeg")
    resp.headers["Content-Disposition"] = "inline"
    return resp


@app.post("/match/<int:mid>/photo/<int:pid>/delete")
def delete_photo(mid, pid):
    m = get_match(mid)
    row = db().execute("SELECT * FROM match_photos WHERE id=? AND match_id=?", (pid, mid)).fetchone()
    if not row or not (can_edit(m) or (g.player and g.player["id"] == row["player_id"])):
        abort(403 if row else 404)
    with db():
        db().execute("DELETE FROM match_photos WHERE id=?", (pid,))
    try:
        os.remove(photo_path(mid, pid))
    except OSError:
        pass
    return redirect(url_for("match", mid=mid) + "#social")


def cost_line(m):
    """Plain-words line about what each player paid for the court, or None."""
    if not m["cost"]:
        return None
    said = [f"{m['names'][i]} paid {money(m[k])}" for i, k in enumerate(("paid1", "paid2")) if m[k]]
    line = ", ".join(said) + "."
    diff = m["paid1"] - m["paid2"]
    if diff:
        less = m["names"][1 if diff > 0 else 0]
        line += f" {less} owes {money((abs(diff) + 1) // 2)}" + (" (settled)." if m["settled"] else ".")
    return line


@app.post("/match/<int:mid>/rackets")
def set_rackets(mid):
    m = get_match(mid, edit=True)
    chosen = []
    for key, owner in (("racket1", m["p1"]), ("racket2", m["p2"])):
        v = request.form.get(key, "")
        if v == "":
            chosen.append(None)
        elif v.isdigit() and db().execute("SELECT 1 FROM equipment WHERE id=? AND player_id=?", (int(v), owner)).fetchone():
            chosen.append(int(v))
        else:
            flash("Choose a racket that belongs to that player.")
            return redirect(url_for("match", mid=mid))
    with db():
        db().execute("UPDATE matches SET racket1=?, racket2=? WHERE id=?", (*chosen, mid))
    flash("Saved.")
    return redirect(url_for("match", mid=mid))


@app.post("/match/<int:mid>/kind")
def set_kind(mid):
    get_match(mid, edit=True)
    try:
        surface, kind = read_kind(request.form)
    except ValueError as e:
        flash(str(e))
    else:
        with db():
            db().execute("UPDATE matches SET surface=?, kind=? WHERE id=?", (surface, kind, mid))
        flash("Saved.")
    return redirect(url_for("match", mid=mid))


@app.post("/match/<int:mid>/cost")
def set_cost(mid):
    get_match(mid, edit=True)
    f = request.form
    try:
        paid1, paid2 = (read_money(f.get(k, "").strip() or "0") for k in ("paid1", "paid2"))
    except ValueError as e:
        flash(str(e))
    else:
        with db():
            db().execute("UPDATE matches SET paid1=?, paid2=?, cost=?, paid_by=NULL, settled=0 WHERE id=?",
                         (paid1, paid2, paid1 + paid2, mid))
        flash("Saved.")
    return redirect(url_for("match", mid=mid))


@app.post("/match/<int:mid>/next")
def set_next(mid):
    m = get_match(mid, edit=True)
    try:
        next_by, remind_days = read_next(request.form)
        booked_by = read_booked_by(request.form, m)
    except ValueError as e:
        flash(str(e))
    else:
        with db():
            db().execute("UPDATE matches SET next_by=?, remind_days=?, booked_by=? WHERE id=?",
                         (next_by, remind_days, booked_by, mid))
            if m["result_sent"] > 0 and not m["reminded"]:
                remind_at = m["result_sent"] + remind_days * 86400 if remind_days and next_by != "nobody" else 0
                db().execute("UPDATE matches SET remind_at=? WHERE id=?", (remind_at, mid))
        flash("Saved.")
    return redirect(url_for("match", mid=mid))


@app.post("/match/<int:mid>/result-mail")
def result_mail_now(mid):
    m = get_match(mid, edit=True)
    if m["winner"] is None or not mail.enabled():
        abort(400)
    if not limiter.take((f"result:{mid}", 60, 1)):
        flash("Wait a moment before trying again.")
    else:
        failed = send_result(mid)
        if failed is None:
            flash("The result has already been mailed.")
        else:
            report(failed, 2, "Result")
    return redirect(url_for("match", mid=mid))


@app.route("/next/<int:mid>")
def next_game(mid):
    """Link from the result mail: suggest dates for the next game."""
    get_match(mid)
    return redirect(url_for("proposal_new", **{"from": mid}))


@app.post("/match/<int:mid>/start")
def start_match(mid):
    """Turn a planned game into a live one."""
    get_match(mid, edit=True)
    with db():
        db().execute("UPDATE matches SET planned=0, live=1, played=?, first_server=?, games_only=? WHERE id=? AND planned=1",
                     (dt.date.today().isoformat(), int(request.form.get("server") == "1"),
                      int(request.form.get("count") == "games"), mid))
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
            minutes = read_length(request.form)
            next_by, remind_days = read_next(request.form)
            booked_by = read_booked_by(request.form, m)
        except ValueError as e:
            flash(str(e))
        else:
            with db():
                db().execute("UPDATE matches SET played=?, time=?, place=?, note=?, best_of=?, games=?, noad=?,"
                             " mtb=?, next_by=?, remind_days=?, booked_by=?, duration=? WHERE id=? AND planned=1",
                             (played, clock, place, note, fmt["best_of"], fmt["games"], fmt["noad"],
                              fmt["mtb"], next_by, remind_days, booked_by, minutes, mid))
            if (played, clock, place, minutes) != (m["played"], m["time"], m["place"], m["duration"]):
                notify_change(mid)
            return redirect(url_for("match", mid=mid))
    values = request.form
    if request.method == "GET":
        values = {k: str(m[k]) for k in ("played", "time", "place", "note", "best_of", "games", "next_by", "remind_days")}
        values["booked_by"] = str(m["booked_by"] or "")
        values["length"] = str(m["duration"])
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


def point_times(m, new_events):
    """The time of every scored event, kept next to `events` (undo takes the last one away). Matches
    that were already running when this was added stay without times instead of getting wrong ones."""
    times = m["pt_times"].split(",") if m["pt_times"] else []
    old = len(m["events"])
    if len(times) != old:
        return m["pt_times"]
    if len(new_events) > old:
        times.append(str(int(time.time())))
    elif len(new_events) < old:
        times = times[:len(new_events)]
    return ",".join(times)


def game_notes(m):
    """Noted game scores of a "just games" match: {index in `events` of the game: loser's points}."""
    return {int(k): v for k, v in json.loads(m["game_notes"] or "{}").items()}


def noted_games(m, st):
    """The noted games in order, ready to show."""
    notes, out = game_notes(m), []
    for sp in st["spans"]:
        if sp["last"] in notes:
            winner = int(st["events"][sp["last"]] == "B")
            loser = notes[sp["last"]]
            score = ("deciding point" if m["noad"] else "after deuce") if loser == "40" else f"40–{loser}"
            out.append({"set": sp["set"], "game": sp["game"], "winner": winner, "score": score})
    return out


def notable_game(m, st):
    """The game just finished, if its score can be noted: the last tap gave a normal game."""
    if not m["games_only"] or not st["spans"]:
        return None
    sp = st["spans"][-1]
    return sp if sp["last"] == len(st["events"]) - 1 and not sp["tb"] else None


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
        if ev.startswith("note"):
            st = scoring.replay(m["events"], fmt_of(m), m["first_server"])
            sp, value = notable_game(m, st), ev[4:]
            if sp and value in GAME_NOTES + ("",):
                notes = game_notes(m)
                notes.pop(sp["last"], None)
                if value:
                    notes[sp["last"]] = value
                db().execute("UPDATE matches SET game_notes=? WHERE id=?", (json.dumps(notes), mid))
            return redirect(url_for("match", mid=mid))
        if ev == "undo":
            events = m["events"][:-1]
        elif ev in ("a", "b", "A", "B") and m["winner"] is None:
            # "Just games": single points are only counted in a tie-break.
            if m["games_only"] and ev in "ab" and not scoring.replay(m["events"], fmt_of(m), m["first_server"])["tiebreak"]:
                abort(400)
            events = m["events"] + ev
        else:
            return redirect(url_for("match", mid=mid))
        st = scoring.replay(events, fmt_of(m), m["first_server"])
        finished_at = 0 if st["winner"] is None else (m["finished_at"] if m["winner"] is not None else time.time())
        notes = {k: v for k, v in game_notes(m).items() if k < len(st["events"])}   # undo drops the note too
        db().execute("UPDATE matches SET events=?, sets=?, winner=?, finished_at=?, pt_times=?, game_notes=? WHERE id=?",
                     (st["events"], json.dumps(st["sets"]), st["winner"], finished_at,
                      point_times(m, st["events"]), json.dumps(notes), mid))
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
                # Old results keep finished_at = 0, so correcting one never sends a result mail by itself.
                finished_at = m["finished_at"] if m["winner"] is not None else time.time()
                db().execute("UPDATE matches SET sets=?, winner=?, played=?, note=?, live=0, planned=0, events='', pt_times='', game_notes='',"
                             " finished_at=? WHERE id=?",
                             (json.dumps(sets), winner, played, request.form.get("note", "").strip()[:200],
                              finished_at, mid))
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
    cancel_planned(mid)
    flash("Match deleted.")
    return redirect(url_for("index"))


def cancel_planned(mid):
    """Delete a match; if it was a planned one, tell everyone who was invited."""
    m = get_match(mid)
    rows = invitees(mid) if m["planned"] and mail.enabled() else []
    messages = [invite_mail(m, i, "cancelled") for i in rows]
    push_invites(m, rows, "cancelled")
    with db():
        db().execute("DELETE FROM matches WHERE id=?", (mid,))
    drop_photos(mid)
    if messages:
        report(mail.send(messages), len(messages), "Cancellation")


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
                        m["place"], m["note"], cancel=cancelled, minutes=m["duration"])
    subject = {"invited": "Invitation", "changed": "Changed", "cancelled": "Cancelled"}[kind]
    heading, intro = {
        "invited": ("You're invited to play", f"Hi {invite['name']}, are you up for a game?"),
        "changed": ("The game has changed", f"Hi {invite['name']}, here are the new details."),
        "cancelled": ("Game cancelled", f"Hi {invite['name']}, this game is off."),
    }[kind]
    sets = "One set" if m["best_of"] == 1 else f"Best of {m['best_of']} sets"
    details = [("Date", nice_date(m["played"])), ("Time", clock_span(m) or "Not set")]
    details += [(label, value) for label, value in (("Place", m["place"]), ("Note", m["note"])) if value]
    details.append(("Format", sets))
    html = designed(title=heading, intro=[intro], players=m["names"], details=details, button=button,
                    alert=cancelled,
                    footer="The attached calendar file " + ("removes the game from" if cancelled else "adds the game to")
                    + " your calendar.")
    return mail.message(invite["email"], f"{subject}: {title[8:]}, {when}", "\n".join(lines) + "\n",
                        ics=ics, cancel=cancelled, html=html)


def push_invites(m, rows, kind, skip=None):
    title = {"invited": "You're invited to play", "changed": "The game has changed", "cancelled": "Game cancelled"}[kind]
    when = f"{m['played']} {m['time']}".strip()
    for i in rows:
        if i["player_id"] != skip:
            notify([i["player_id"]], "invite", title, f"{m['names'][0]} - {m['names'][1]}, {when}",
                   "/" if kind == "cancelled" else f"/rsvp/{rsvp_token(i)}")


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
    push_invites(m, rows, "changed", sender)
    report(mail.send([invite_mail(m, i, "changed") for i in rows]), len(rows), "The change")


@app.post("/match/<int:mid>/invite")
def invite(mid):
    m = get_match(mid, edit=True)
    if not (m["planned"] and mail.enabled()):
        abort(400)
    send_invites(mid)
    return redirect(url_for("match", mid=mid))


def send_invites(mid, sender=None):
    sender = sender or (g.player["id"] if g.player else None)
    m = get_match(mid)
    with_mail = [r for r in db().execute("SELECT * FROM players WHERE id IN (?,?) AND email<>''",
                                         (m["p1"], m["p2"]))]
    if not any(r["id"] != sender for r in with_mail):
        flash("There is nobody to invite: the player has no e-mail address.")
        return
    if not limiter.take((f"invite:{mid}", 120, 1), (f"invite:{mid}", auth.DAY, 5)):
        flash("An invitation was just sent. Wait a little before sending again.")
        return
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
    push_invites(m, rows, "invited", sender)
    report(failed, len(rows), "Invitation")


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
    names, everything = players(), stats.attach_detail(finished())
    years = sorted({m["played"][:4] for m in everything}, reverse=True)
    year = request.args.get("year", "")
    year = year if year in years else ""
    surface = request.args.get("surface", "")
    surface = surface if surface in SURFACES else ""
    kind = request.args.get("kind", "")
    kind = kind if kind in KINDS else ""
    ms = [m for m in everything if (not year or m["played"][:4] == year) and (not surface or m["surface"] == surface)
          and (not kind or m["kind"] == kind)]
    table = stats.leaderboard(names, ms)
    # Elo counts every finished match up to the end of the chosen season, whatever the other filters say.
    ratings = stats.elo([m for m in everything if not year or m["played"][:4] <= year])
    for r in table:
        r["elo"], r["elo_n"] = round(ratings[r["id"]]["rating"]), ratings[r["id"]]["n"]
    longest = sorted(((stats.match_seconds(m), m) for m in ms if stats.match_seconds(m)), key=lambda x: -x[0])[:5]
    ids = [r["id"] for r in table]
    a = request.args.get("a", type=int)
    b = request.args.get("b", type=int)
    h2h = None
    if a in names and b in names and a != b:
        ra, rb, mine = stats.head_to_head(a, b, ms)
        series = stats.progress(a, b, everything)
        h2h = {"names": [names[a], names[b]], "a": ra, "b": rb, "matches": mine[::-1],
               "detail": bool(ra["dm"]), "chart": stats.chart(series) if len(series) > 2 else None,
               "total": series[-1]}
    gear = [dict(r, owner=names.get(r["player_id"], "?")) for r in db().execute("SELECT * FROM equipment")]
    racket_rows = [r for r in stats.rackets(gear, ms) if r["p"]]
    return render_template("stats.html", table=table, ids=ids, names=names, grid=stats.matrix(ids, ms),
                           h2h=h2h, a=a, b=b, years=years, year=year, surface=surface, kind=kind,
                           rackets=racket_rows, courts=court_rows(ms), clock=stats.clock, longest=longest)


@app.route("/year")
def year_page():
    """Year in review: one player's year."""
    names, everything = players(), finished()
    years = sorted({m["played"][:4] for m in everything}, reverse=True)
    year = request.args.get("year", "")
    year = year if year in years else (years[0] if years else "")
    pid = request.args.get("p", type=int)
    if pid not in names:
        pid = g.player["id"] if g.player is not None and g.player["id"] in names else None
    review = stats.year_review(pid, year, everything) if pid and year else None
    return render_template("year.html", names=names, years=years, year=year, pid=pid, r=review, clock=stats.clock)


@app.route("/month")
def month_page():
    """Player of the month and the month's rivalries."""
    everything = finished()
    months = sorted({m["played"][:7] for m in everything}, reverse=True)
    ym = request.args.get("m", "")
    ym = ym if ym in months else (months[0] if months else "")
    review = stats.month_review(ym, everything) if ym else None
    year, month = (ym[:4], int(ym[5:])) if ym else ("", 0)
    label = f"{stats.MONTHS[month - 1]} {year}" if ym else ""
    return render_template("month.html", months=[(x, f"{stats.MONTHS[int(x[5:]) - 1]} {x[:4]}") for x in months],
                           ym=ym, label=label, r=review)


def court_rows(ms):
    """Finished matches per place (spelled any way): count, last date, who won how often."""
    names, rows = players(), {}
    for m in ms:
        key = place_key(m["place"])
        if not key:
            continue
        r = rows.setdefault(key, {"place": m["place"].strip(), "n": 0, "last": "", "wins": {}})
        r["n"] += 1
        r["last"] = max(r["last"], m["played"])
        w = m["p1"] if m["winner"] == 0 else m["p2"]
        r["wins"][names[w]] = r["wins"].get(names[w], 0) + 1
    out = sorted(rows.values(), key=lambda r: (-r["n"], r["place"].casefold()))
    for r in out:
        r["wins"] = ", ".join(f"{n} {c}" for n, c in sorted(r["wins"].items(), key=lambda x: (-x[1], x[0])))
    return out[:12]


# ---------- places ----------
@app.route("/places", methods=["GET", "POST"])
def places():
    merge = None
    if request.method == "POST":
        act, name = request.form.get("act"), " ".join(request.form.get("name", "").split())[:60]
        if act == "add" and name:
            with db():
                db().execute("INSERT OR IGNORE INTO places(name) VALUES (?)", (resolve_place(name) if place_key(name) else name,))
            flash("Saved.")
        elif act == "delete" and g.admin:
            with db():
                db().execute("DELETE FROM places WHERE id=?", (request.form.get("id", type=int),))
        elif act in ("merge", "merge_do"):
            if not g.admin:
                abort(403)
            src = request.form.get("src", "")
            dst = db().execute("SELECT name FROM places WHERE id=?", (request.form.get("dst", type=int),)).fetchone()
            hits = [m["id"] for m in all_matches() if m["place"] == src]
            if not src or not dst or not hits:
                flash("Pick a spelling to change and a saved place to change it to.")
            elif act == "merge":
                merge = {"src": src, "dst": dst["name"], "dst_id": request.form.get("dst", type=int), "n": len(hits)}
            else:
                with db():
                    db().execute("UPDATE matches SET place=? WHERE place=?", (dst["name"], src))
                flash(f"{len(hits)} match{'es' if len(hits) != 1 else ''} now say “{dst['name']}”.")
        elif act == "delete":
            abort(403)
        if merge is None:
            return redirect(url_for("places"))
    saved = db().execute("SELECT * FROM places ORDER BY name").fetchall()
    known = {place_key(r["name"]) for r in saved}
    used = sorted({m["place"].strip() for m in all_matches() if m["place"].strip()
                   and place_key(m["place"]) not in known}, key=str.casefold)
    # spellings in old matches that differ from the saved one
    variants = sorted({m["place"] for m in all_matches() if m["place"]
                       and any(place_key(r["name"]) == place_key(m["place"]) and r["name"] != m["place"] for r in saved)},
                      key=str.casefold)
    # unsaved spellings that are close to a saved place, to merge
    close = [n for n in used if similar_place(n, [r["name"] for r in saved])]
    return render_template("places.html", saved=saved, used=used, merge=merge, fixable=variants + close)


# ---------- court cost ----------
def balances():
    """[(debtor_name, creditor_name, owed_cents, a, b, n)] for matches whose cost is not settled.
    Whoever put in less owes half of the difference."""
    names, net, count = players(), {}, {}
    for m in db().execute("SELECT * FROM matches WHERE cost>0 AND settled=0"):
        a, b = sorted((m["p1"], m["p2"]))
        diff = m["paid1"] - m["paid2"]                      # positive: p1 put in more
        half = (abs(diff) + 1) // 2 * (1 if diff > 0 else -1)
        net[(a, b)] = net.get((a, b), 0) + (half if m["p1"] == a else -half)
        count[(a, b)] = count.get((a, b), 0) + 1
    out = []
    for (a, b), cents in net.items():
        if cents:
            debtor, creditor = (b, a) if cents > 0 else (a, b)
            out.append((names[debtor], names[creditor], abs(cents), a, b, count[(a, b)]))
    return out


def yearly_costs():
    """Per year and pair: all court costs (settled or not), who paid how much, and who is ahead."""
    names, rows = players(), {}
    for m in db().execute("SELECT * FROM matches WHERE cost>0 ORDER BY played"):
        a, b = sorted((m["p1"], m["p2"]))
        r = rows.setdefault((m["played"][:4], a, b), {"n": 0, "total": 0, "paid": {a: 0, b: 0}})
        r["n"] += 1
        r["total"] += m["cost"]
        r["paid"][m["p1"]] += m["paid1"]
        r["paid"][m["p2"]] += m["paid2"]
    out = []
    for (year, a, b), r in sorted(rows.items(), key=lambda x: (x[0][0], names[x[0][1]]), reverse=True):
        ahead = r["paid"][a] - r["paid"][b]            # twice what the first one has paid over their half
        out.append({"year": year, "names": (names[a], names[b]), "n": r["n"], "total": r["total"],
                    "paid": (r["paid"][a], r["paid"][b]), "diff": abs(ahead) // 2,
                    "next": None if not ahead else names[b if ahead > 0 else a]})
    return out


@app.route("/money", methods=["GET", "POST"])
def money_page():
    if request.method == "POST":
        a, b = request.form.get("a", type=int), request.form.get("b", type=int)
        if not (g.admin or (g.player and g.player["id"] in (a, b))):
            abort(403)
        with db():
            db().execute("UPDATE matches SET settled=1 WHERE cost>0 AND settled=0 AND"
                         " ((p1=? AND p2=?) OR (p1=? AND p2=?))", (a, b, b, a))
        flash("Marked as settled.")
        return redirect(url_for("money_page"))
    return render_template("money.html", rows=balances(), years=yearly_costs())


@app.route("/rules")
def rules():
    return render_template("rules.html")


# ---------- result mail and reminders ----------
RESULT_DELAY = 600          # seconds after the last point, so an Undo can still reopen the match


def plan_link(mid):
    return f"{mail.PUBLIC_URL}/next/{mid}"


def result_mail(m, rec, planner, ra, rb, miles=()):
    mine = 0 if rec["id"] == m["p1"] else 1
    winner = m["names"][m["winner"]]
    headline = "You won!" if m["winner"] == mine else f"{winner} won"
    lines = [f"Hi {display(rec)},", "", f"{m['names'][0]} - {m['names'][1]}: {m['score']}  ({winner} wins)",
             f"Head-to-head: {m['names'][0]} {ra['w']} - {rb['w']} {m['names'][1]}"]
    details = [("Score", m["score"]), ("Date", nice_date(m["played"])),
               ("Head-to-head", f"{m['names'][0]} {ra['w']} – {rb['w']} {m['names'][1]}")]
    secs = stats.match_seconds(m)
    if secs:
        details.append(("Time played", stats.clock(secs)))
        lines.append(f"Time played: {stats.clock(secs)}")
    lines += [""] + list(miles) if miles else []
    button = None
    if planner is not None:
        who = m["names"][planner]
        details.append(("Books next game", who))
        if m[("p1", "p2")[planner]] == rec["id"]:
            lines += ["", "You book the next game. Suggest some dates:", plan_link(m["id"])]
            button = ("Plan next game", plan_link(m["id"]))
        else:
            lines += ["", f"{who} books the next game."]
    return mail.message(rec["email"], f"Result: {m['names'][0]} - {m['names'][1]}, {m['score']}",
                        "\n".join(lines) + "\n",
                        html=designed(title=headline, intro=[f"Hi {display(rec)}, here is the result.", *miles],
                                      players=m["names"], details=details, button=button))


REACTIONS = ["👍", "🔥", "👏", "😂", "😮", "💪"]
COMMENT_MAX, MAX_COMMENTS = 200, 30
PHOTO_REQUEST_MAX = photos.MAX_BYTES + 100 * 1024     # the one request that may be bigger than 32 kB
LAST = {"year": 0.0}            # when the year mails were last tried (a failed mail is tried again after 15 minutes)
YEAR_MAIL_FROM = (12, 28)       # the year in review goes out on this day (from 09:00 local), a few days of catch-up


def year_mail(rec, year, review, extra, everyone):
    """The year in review as a designed mail with big cards, plus a plain-text copy."""
    name = display(rec)
    hours = review["seconds"] / 3600
    title, why = stats.player_title(review, extra["comebacks"], hours)
    cards = [(title, f"Your tennis title for {year}. {why}"),
             (f"{review['p']} matches", f"{review['w']} won, {review['l']} lost: {review['pct']} % wins.")]
    if review["best"] >= 2:
        cards.append((f"{review['best']} in a row", "Your longest winning streak."))
    if review["seconds"]:
        cards.append((stats.clock(review["seconds"]), f"On court, in {review['timed']} match{'es' if review['timed'] != 1 else ''} scored live."))
    if extra["month"]:
        mo = extra["month"]
        cards.append((mo["name"], f"Your best month: {mo['w']} won, {mo['l']} lost."))
    if extra["weekday"]:
        cards.append((extra["weekday"]["name"] + "s", f"Your favourite day to play ({extra['weekday']['n']} matches)."))
    surfaces = [s for s in review["surfaces"] if s["surface"]]
    if surfaces:
        best = max(surfaces, key=lambda s: (s["pct"], s["p"]))
        cards.append((f"{best['pct']} % on {SURFACES[best['surface']].lower()}", f"Your best surface ({best['w']} won, {best['l']} lost)."))
    if review["opponent"]:
        o = review["opponent"]
        cards.append((o["name"], f"Your most played opponent: {o['p']} matches, {o['w']} won, {o['l']} lost."))
    if extra["uneven"]:
        u = extra["uneven"]
        cards.append((u["name"], f"Your most uneven rivalry: {u['w']}–{u['l']}."))
    if extra["racket"]:
        r = extra["racket"]
        cards.append((r["name"], f"Racket of the year: {r['w']} wins, {r['l']} losses."))
    if everyone:
        cards.append((f"{everyone['matches']} matches", f"Played by everyone together in {year}."))
    lines = [f"Hi {name},", "", f"Your tennis year {year}:", ""] + [f"* {big}: {label}" for big, label in cards]
    lines += ["", f"The full numbers: {mail.PUBLIC_URL}/year?year={year}"]
    return mail.message(rec["email"], f"Your year in tennis {year}", "\n".join(lines) + "\n",
                        html=designed(title=f"Your year in tennis {year}", intro=[f"Hi {name}, here is your year on court."],
                                      cards=cards, button=("See all numbers", f"{mail.PUBLIC_URL}/year?year={year}"),
                                      footer="You get this once a year. Switch it off under Me, Notifications."))


def send_year_mails(year, again=False):
    """Year in review to everyone who played that year. Each player once per year unless `again`.
    Returns (people reached, mails that failed)."""
    everything = finished()
    names = players()
    gear = {r["id"]: r["name"] for r in db().execute("SELECT id, name FROM equipment")}
    total = sum(1 for m in everything if m["played"][:4] == year)
    reached, failed, mails, claimed = 0, [], [], []
    for rec in db().execute("SELECT * FROM players").fetchall():
        review = stats.year_review(rec["id"], year, everything)
        if not review["p"]:
            continue
        with db():
            if again:
                db().execute("INSERT OR REPLACE INTO year_sent(year,player_id,sent) VALUES (?,?,?)", (year, rec["id"], time.time()))
                fresh = True
            else:
                fresh = db().execute("INSERT OR IGNORE INTO year_sent(year,player_id,sent) VALUES (?,?,?)",
                                     (year, rec["id"], time.time())).rowcount
        if not fresh:
            continue
        got = notify([rec["id"]], "year", f"Your year in tennis {year}",
                     f"{review['p']} matches, {review['w']} won. Tap to see your year.", f"/year?year={year}&p={rec['id']}")
        extra = stats.year_extras(rec["id"], year, everything, gear)
        if rec["email"] and rec["year_mail"] and mail.enabled():
            mails.append((rec, year_mail(rec, year, review, extra, {"matches": total})))
        elif not got:
            with db():
                db().execute("DELETE FROM year_sent WHERE year=? AND player_id=?", (year, rec["id"]))
            continue
        reached += 1
    if mails:
        bad = set(mail.send([m for _, m in mails]))
        for rec, msg in mails:
            if msg["To"] in bad:
                failed.append(rec["email"])
                with db():
                    db().execute("DELETE FROM year_sent WHERE year=? AND player_id=?", (year, rec["id"]))
    return reached, failed


def send_result(mid):
    """Mail the result to both players, once. Returns the failed addresses, or None if already sent."""
    with db():
        claimed = db().execute("UPDATE matches SET result_sent=? WHERE id=? AND result_sent=0 AND winner IS NOT NULL",
                               (time.time(), mid)).rowcount
    if not claimed:
        return None
    m = get_match(mid)
    everything = finished()
    ra, rb, _ = stats.head_to_head(m["p1"], m["p2"], everything)
    miles = stats.milestones(m, everything) + stats.badge_lines(m, everything)
    planner = next_planner(m)
    got = set()
    for pid in (m["p1"], m["p2"]):
        mine = 0 if pid == m["p1"] else 1
        text = f"{m['score']}. " + ("You won!" if m["winner"] == mine else f"{m['names'][m['winner']]} won.")
        if planner is not None and planner == mine:
            text += " You book the next game."
        got |= notify([pid], "result", f"Result: {m['names'][0]} - {m['names'][1]}", text, f"/match/{mid}")
    recipients = [r for r in db().execute("SELECT * FROM players WHERE id IN (?,?) AND email<>''",
                                          (m["p1"], m["p2"])).fetchall() if not skip_mail(r, got)]
    failed = mail.send([result_mail(m, r, planner, ra, rb, miles) for r in recipients]) \
        if recipients and mail.enabled() else []
    with db():
        if recipients and mail.enabled() and len(failed) == len(recipients) and not got:
            db().execute("UPDATE matches SET result_sent=0 WHERE id=?", (mid,))       # try again later
        elif planner is not None and m["remind_days"]:
            db().execute("UPDATE matches SET remind_at=? WHERE id=?", (time.time() + m["remind_days"] * 86400, mid))
    return failed


def next_is_planned(m):
    """True if the two already have a newer planned game or an open date proposal."""
    pair = (m["p1"], m["p2"], m["p2"], m["p1"])
    q = ("SELECT 1 FROM matches WHERE planned=1 AND id>? AND ((p1=? AND p2=?) OR (p1=? AND p2=?))"
         " UNION ALL SELECT 1 FROM proposals WHERE match_id IS NULL AND created>? AND"
         " ((p1=? AND p2=?) OR (p1=? AND p2=?))")
    return bool(db().execute(q, (m["id"], *pair, m["finished_at"], *pair)).fetchone())


def send_reminder(m):
    """'Don't forget to book the next tennis match' to whoever should book it."""
    with db():
        db().execute("UPDATE matches SET reminded=1 WHERE id=?", (m["id"],))
    side = next_planner(m)
    if side is None or next_is_planned(m):
        return
    rec = db().execute("SELECT * FROM players WHERE id=?", (m[("p1", "p2")[side]],)).fetchone()
    other = m["names"][1 - side]
    got = notify([rec["id"]], "book", "Don't forget to book the next tennis match",
                 f"It is your turn to book the next game against {other}.", f"/next/{m['id']}")
    if not rec["email"] or not mail.enabled() or skip_mail(rec, got):
        return
    link = plan_link(m["id"])
    text = (f"Hi {display(rec)},\n\nDon't forget to book the next tennis match against {other}.\n"
            f"Suggest some dates here:\n{link}\n")
    mail.send([mail.message(rec["email"], "Don't forget to book the next tennis match", text,
                            html=designed(title="Don't forget to book the next tennis match",
                                          intro=[f"Hi {display(rec)}, it is your turn to book the next game against {other}."],
                                          players=m["names"], button=("Plan next game", link),
                                          footer="No more reminders will be sent for this match."))])


def match_ics(m):
    """The calendar file of a planned game. Gives the game a stable id the first time, so a later
    invitation updates the same calendar entry."""
    if not m["uid"]:
        m["uid"] = "tennis-" + secrets.token_hex(12)
        with db():
            db().execute("UPDATE matches SET uid=? WHERE id=? AND uid=''", (m["uid"], m["id"]))
        m["uid"] = db().execute("SELECT uid FROM matches WHERE id=?", (m["id"],)).fetchone()["uid"]
    host = urlsplit(mail.PUBLIC_URL).hostname or request.host.split(":")[0] if request else "tennis"
    return mail.calendar(f"{m['uid']}@{host}", m["sequence"], m["played"], m["time"],
                         f"Tennis: {m['names'][0]} - {m['names'][1]}", m["place"], m["note"], minutes=m["duration"])


# ---------- who wants to play? ----------
def board_posts():
    """Open posts (today or later, not yet turned into a game), soonest first, with who is in."""
    names = players()
    out = []
    for r in db().execute("SELECT * FROM board_posts WHERE match_id=0 AND day>=? ORDER BY day, time, id",
                          (dt.date.today().isoformat(),)):
        who = [a["player_id"] for a in db().execute("SELECT player_id FROM board_answers WHERE post_id=? ORDER BY created", (r["id"],))]
        out.append(dict(r, name=names.get(r["player_id"], "?"), who=who, names=names))
    return out


@app.route("/board", methods=["GET", "POST"])
def board():
    if request.method == "POST":
        if g.player is None:
            abort(403)
        me, f = g.player["id"], request.form
        act = f.get("act")
        post = db().execute("SELECT * FROM board_posts WHERE id=?", (f.get("id", type=int),)).fetchone() if act != "post" else None
        if act == "post":
            try:
                day = dt.date.fromisoformat(f.get("day", ""))
                clock = f.get("time", "").strip()
                clock = dt.time.fromisoformat(clock).strftime("%H:%M") if clock else ""
            except ValueError:
                flash("Check the day and time.")
                return redirect(url_for("board"))
            today = dt.date.today()
            open_posts = db().execute("SELECT COUNT(*) FROM board_posts WHERE player_id=? AND match_id=0 AND day>=?",
                                      (me, today.isoformat())).fetchone()[0]
            if not today <= day <= today + dt.timedelta(days=BOARD_DAYS):
                flash(f"Pick a day from today up to {BOARD_DAYS} days ahead.")
            elif open_posts >= BOARD_OPEN:
                flash(f"You already have {BOARD_OPEN} open posts. Remove one first.")
            elif not limiter.take((f"board:{me}", 600, 3)):
                flash("Wait a moment before posting again.")
            else:
                with db():
                    db().execute("INSERT INTO board_posts(player_id,day,time,place,note,created) VALUES (?,?,?,?,?,?)",
                                 (me, day.isoformat(), clock, resolve_place(f.get("place", "")),
                                  " ".join(f.get("note", "").split())[:200], time.time()))
                others = [p for p in players() if p != me]
                notify(others, "board", f"{display(g.player)} wants to play",
                       f"{nice_date(day.isoformat())}{' ' + clock if clock else ''}. Tap if you are in.", "/board")
                flash("Posted. The others are told.")
        elif post is None:
            abort(404)
        elif act in ("in", "out") and post["player_id"] != me and not post["match_id"]:
            with db():
                if act == "in":
                    new = db().execute("INSERT OR IGNORE INTO board_answers(post_id,player_id,created) VALUES (?,?,?)",
                                       (post["id"], me, time.time())).rowcount
                else:
                    new = 0
                    db().execute("DELETE FROM board_answers WHERE post_id=? AND player_id=?", (post["id"], me))
            if new:
                notify([post["player_id"]], "board", f"{display(g.player)} is in",
                       f"For {nice_date(post['day'])}{' ' + post['time'] if post['time'] else ''}. Pick who to play with.", "/board")
        elif act == "pick" and post["player_id"] == me and not post["match_id"]:
            other = f.get("player", type=int)
            if not db().execute("SELECT 1 FROM board_answers WHERE post_id=? AND player_id=?", (post["id"], other)).fetchone():
                flash("Pick one of the players who are in.")
            else:
                with db():
                    mid = db().execute(
                        "INSERT INTO matches(p1,p2,played,time,place,note,best_of,games,noad,mtb,first_server,sets,winner,live,planned,"
                        "next_by,remind_days,booked_by,racket1,racket2,duration) VALUES (?,?,?,?,?,?,3,6,0,0,0,'[]',NULL,0,1,'loser',7,?,?,?,60)",
                        (me, other, post["day"], post["time"], post["place"], post["note"], me,
                         default_racket(me), default_racket(other))).lastrowid
                    db().execute("UPDATE board_posts SET match_id=? WHERE id=?", (mid, post["id"]))
                send_invites(mid, sender=me)
                return redirect(url_for("match", mid=mid))
        elif act == "delete" and post["player_id"] == me:
            with db():
                db().execute("DELETE FROM board_posts WHERE id=?", (post["id"],))
            flash("Removed.")
        else:
            abort(403)
        return redirect(url_for("board"))
    return render_template("board.html", posts=board_posts(), today=dt.date.today().isoformat(),
                           last=(dt.date.today() + dt.timedelta(days=BOARD_DAYS)).isoformat(), nice_date=nice_date)


# ---------- repeating games ----------
def series_view(r):
    names = players()
    return dict(r, names=[names[r["p1"]], names[r["p2"]]],
                weekday=stats.WEEKDAYS[dt.date.fromisoformat(r["last_day"]).weekday()],
                every_text=SERIES_EVERY[r["every"]])


def can_edit_series(r):
    return g.admin or (g.player is not None and g.player["id"] in (r["p1"], r["p2"]))


def invite_quietly(mid, sender):
    """send_invites without a page around it: for games the app plans by itself."""
    if not mail.enabled():
        return
    m = get_match(mid)
    recs = db().execute("SELECT * FROM players WHERE id IN (?,?) AND email<>''", (m["p1"], m["p2"])).fetchall()
    if not recs:
        return
    with db():
        if not m["uid"]:
            db().execute("UPDATE matches SET uid=? WHERE id=?", ("tennis-" + secrets.token_hex(12), mid))
        for r in recs:
            db().execute("INSERT OR IGNORE INTO invites(match_id,player_id,nonce,sent) VALUES (?,?,?,?)",
                         (mid, r["id"], secrets.token_hex(8), time.time()))
        if sender:
            db().execute("UPDATE invites SET answer='yes' WHERE match_id=? AND player_id=?", (mid, sender))
    m = get_match(mid)
    rows = invitees(mid)
    mail.send([invite_mail(m, i, "invited") for i in rows])
    push_invites(m, rows, "invited", sender)


def extend_series(today=None):
    """Keep SERIES_AHEAD planned games ready for every repeating game that is not paused. Past days are skipped,
    a game that was cancelled stays cancelled (the series moves on to the next date)."""
    today = today or dt.date.today()
    made = 0
    for s in db().execute("SELECT * FROM series WHERE paused=0").fetchall():
        planned = db().execute("SELECT COUNT(*) FROM matches WHERE series_id=? AND planned=1 AND played>=?",
                               (s["id"], today.isoformat())).fetchone()[0]
        last = dt.date.fromisoformat(s["last_day"])
        step = dt.timedelta(weeks=s["every"])
        while planned < SERIES_AHEAD:
            last += step
            if last < today:
                continue
            with db():
                mid = db().execute(
                    "INSERT INTO matches(p1,p2,played,time,place,note,best_of,games,noad,mtb,first_server,sets,winner,live,planned,"
                    "next_by,remind_days,booked_by,surface,kind,racket1,racket2,duration,series_id)"
                    " VALUES (?,?,?,?,?,'',?,?,?,?,0,'[]',NULL,0,1,?,?,?,?,?,?,?,?,?)",
                    (s["p1"], s["p2"], last.isoformat(), s["time"], s["place"], s["best_of"], s["games"], s["noad"],
                     s["mtb"], s["next_by"], s["remind_days"], s["creator"], s["surface"], s["kind"],
                     default_racket(s["p1"]), default_racket(s["p2"]), s["duration"], s["id"])).lastrowid
                db().execute("UPDATE series SET last_day=? WHERE id=?", (last.isoformat(), s["id"]))
            invite_quietly(mid, s["creator"])
            planned += 1
            made += 1
        with db():
            db().execute("UPDATE series SET last_day=? WHERE id=?", (last.isoformat(), s["id"]))
    return made


@app.post("/match/<int:mid>/repeat")
def repeat_match(mid):
    m = get_match(mid, edit=True)
    every = request.form.get("every", type=int)
    if every not in SERIES_EVERY:
        abort(400)
    if db().execute("SELECT COUNT(*) FROM series WHERE (p1=? AND p2=?) OR (p1=? AND p2=?)",
                    (m["p1"], m["p2"], m["p2"], m["p1"])).fetchone()[0] >= MAX_SERIES:
        flash(f"At most {MAX_SERIES} repeating games per pair.")
        return redirect(url_for("match", mid=mid))
    with db():
        sid = db().execute(
            "INSERT INTO series(p1,p2,creator,every,last_day,time,place,duration,best_of,games,noad,mtb,next_by,remind_days,"
            "surface,kind,created) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (m["p1"], m["p2"], g.player["id"] if g.player else None, every, m["played"], m["time"], m["place"],
             m["duration"], m["best_of"], m["games"], m["noad"], m["mtb"], m["next_by"], m["remind_days"],
             m["surface"], m["kind"], time.time())).lastrowid
    made = extend_series()
    flash(f"Repeating game made: {made} planned games are ready.")
    return redirect(url_for("series_page"))


@app.route("/series", methods=["GET", "POST"])
def series_page():
    if request.method == "POST":
        row = db().execute("SELECT * FROM series WHERE id=?", (request.form.get("id", type=int),)).fetchone()
        if not row or not can_edit_series(row):
            abort(403)
        act = request.form.get("act")
        with db():
            if act == "stop":
                db().execute("DELETE FROM series WHERE id=?", (row["id"],))
                db().execute("UPDATE matches SET series_id=0 WHERE series_id=?", (row["id"],))
            elif act in ("pause", "resume"):
                db().execute("UPDATE series SET paused=? WHERE id=?", (int(act == "pause"), row["id"]))
        if act == "resume":
            extend_series()
        flash({"stop": "Stopped. The games already planned stay.", "pause": "Paused. No new games are planned.",
               "resume": "Resumed."}.get(act, "Saved."))
        return redirect(url_for("series_page"))
    rows = [series_view(r) for r in db().execute("SELECT * FROM series ORDER BY id")
            if g.admin or (g.player and g.player["id"] in (r["p1"], r["p2"]))]
    nexts = {r["id"]: db().execute("SELECT id, played, time FROM matches WHERE series_id=? AND planned=1 AND played>=?"
                                   " ORDER BY played LIMIT 1", (r["id"], dt.date.today().isoformat())).fetchone() for r in rows}
    return render_template("series.html", rows=rows, nexts=nexts, ahead=SERIES_AHEAD)


@app.route("/cal/<token>.ics")
def calendar_feed(token):
    """A player's planned games as a calendar to subscribe to. The secret link is the login."""
    row = db().execute("SELECT * FROM players WHERE cal_token=? AND cal_token<>''", (token,)).fetchone() \
        if 20 <= len(token) <= 80 else None
    if row is None:
        abort(404)
    since = (dt.date.today() - dt.timedelta(days=7)).isoformat()
    events = []
    for r in db().execute("SELECT * FROM matches WHERE planned=1 AND (p1=? OR p2=?) AND played>=? ORDER BY played, time",
                          (row["id"], row["id"], since)).fetchall():
        m = load(r, players())
        match_ics(m)                                   # gives the game its stable id if it has none yet
        host = urlsplit(mail.PUBLIC_URL).hostname or request.host.split(":")[0]
        events.append((f"{m['uid']}@{host}", m["sequence"], m["played"], m["time"],
                       f"Tennis: {m['names'][0]} - {m['names'][1]}", m["place"], m["note"], False, m["duration"]))
    return Response(mail.feed(f"Tennis ({display(row)})", events), mimetype="text/calendar")


@app.post("/me/calendar")
def calendar_link():
    if g.player is None:
        abort(403)
    token = "" if request.form.get("act") == "remove" else secrets.token_urlsafe(32)
    with db():
        db().execute("UPDATE players SET cal_token=? WHERE id=?", (token, g.player["id"]))
    flash("The calendar link was removed." if not token else "New calendar link made. Add it to your calendar app.")
    return redirect(url_for("me") + "#calendar")


@app.route("/match/<int:mid>/calendar.ics")
def match_calendar(mid):
    m = get_match(mid)
    if not m["planned"]:
        abort(404)
    return Response(match_ics(m), mimetype="text/calendar",
                    headers={"Content-Disposition": f'attachment; filename="tennis-{m["played"]}.ics"'})


def send_day_before(m):
    with db():
        db().execute("UPDATE matches SET day_reminded=1 WHERE id=?", (m["id"],))
    answers = {i["player_id"]: i["answer"] for i in db().execute("SELECT * FROM invites WHERE match_id=?", (m["id"],))}
    msgs = []
    for pid, name in ((m["p1"], m["names"][0]), (m["p2"], m["names"][1])):
        rec = db().execute("SELECT * FROM players WHERE id=?", (pid,)).fetchone()
        if not rec or answers.get(pid) == "no":
            continue
        other = m["names"][1] if pid == m["p1"] else m["names"][0]
        details = [("Date", nice_date(m["played"])), ("Time", clock_span(m) or "Not set")]
        details += [(k, v) for k, v in (("Place", m["place"]),) if v]
        got = notify([pid], "day", f"Tennis tomorrow against {other}",
                     ", ".join(v for v in (m["time"], m["place"]) if v) or "Time not set", f"/match/{m['id']}")
        if not rec["email"] or not mail.enabled() or skip_mail(rec, got):
            continue
        text = f"Hi {display(rec)},\n\nTomorrow: tennis against {other}.\n" + "\n".join(f"{k}: {v}" for k, v in details) + "\n"
        msgs.append(mail.message(rec["email"], f"Tomorrow: tennis against {other}", text, ics=match_ics(m),
                                 html=designed(title="Tennis tomorrow", intro=[f"Hi {display(rec)}, a reminder."],
                                               players=m["names"], details=details)))
    if msgs:
        mail.send(msgs)


def send_soon(now):
    """'Time to get ready', a chosen number of minutes before a game with a time. Once per player and time."""
    local = dt.datetime.fromtimestamp(now, mail.TZ).date()
    days = (local.isoformat(), (local + dt.timedelta(days=1)).isoformat())
    for r in db().execute("SELECT id FROM matches WHERE planned=1 AND time<>'' AND played IN (?,?)", days).fetchall():
        m = get_match(r["id"])
        start = dt.datetime.combine(dt.date.fromisoformat(m["played"]), dt.time.fromisoformat(m["time"]), mail.TZ).timestamp()
        answers = {i["player_id"]: i["answer"] for i in db().execute("SELECT * FROM invites WHERE match_id=?", (m["id"],))}
        for pid in (m["p1"], m["p2"]):
            lead = db().execute("SELECT push_lead FROM players WHERE id=?", (pid,)).fetchone()["push_lead"]
            if not lead or answers.get(pid) == "no" or not start - lead * 60 <= now < start:
                continue
            with db():
                claimed = db().execute("INSERT OR IGNORE INTO push_sent(match_id,player_id,kind,key) VALUES (?,?,'soon',?)",
                                       (m["id"], pid, f"{m['played']} {m['time']}")).rowcount
            if claimed:
                left = max(1, round((start - now) / 60))
                left = f"{left} minutes" if left < 60 else f"{round(left / 60)} hour{'' if round(left / 60) == 1 else 's'}"
                other = m["names"][1] if pid == m["p1"] else m["names"][0]
                notify([pid], "soon", f"Tennis in {left}: time to get ready",
                       f"Against {other} at {m['time']}" + (f", {m['place']}" if m["place"] else ""), f"/match/{m['id']}")


# ---------- push ----------
def push_send(sub, payload):
    return push.send(DATA_DIR, sub, payload, mail.PUBLIC_URL)


def notify(pids, kind, title, text, url):
    """Push to every device of these players who want `kind`. Returns the player ids that got at least one."""
    got = set()
    if not push.enabled(mail.PUBLIC_URL):
        return got
    for pid in pids:
        p = db().execute("SELECT push_off FROM players WHERE id=?", (pid,)).fetchone()
        if not p or kind in p["push_off"].split(","):
            continue
        for sub in db().execute("SELECT * FROM push_subs WHERE player_id=?", (pid,)).fetchall():
            result = push_send(dict(sub), {"title": title, "text": text, "url": url, "tag": kind})
            with db():
                if result == "ok":
                    got.add(pid)
                    db().execute("UPDATE push_subs SET last_ok=? WHERE id=?", (time.time(), sub["id"]))
                elif result == "gone":
                    db().execute("DELETE FROM push_subs WHERE id=?", (sub["id"],))
    return got


def skip_mail(rec, got):
    """True if the player asked for no mail when a push arrives, and one did."""
    return rec["id"] in got and not rec["push_mail"]


@app.route("/push/key")
def push_key():
    if not push.enabled(mail.PUBLIC_URL):
        abort(404)
    return {"key": push.public_key(DATA_DIR)}


@app.post("/push/subscribe")
def push_subscribe():
    if g.player is None or not push.enabled(mail.PUBLIC_URL):
        abort(403)
    f = request.form
    endpoint, p256dh, auth_key = f.get("endpoint", ""), f.get("p256dh", ""), f.get("auth", "")
    ok = (push.allowed(endpoint) and re.fullmatch(r"[A-Za-z0-9_\-]{20,200}={0,2}", p256dh)
          and re.fullmatch(r"[A-Za-z0-9_\-]{10,100}={0,2}", auth_key))
    if not ok:
        return {"ok": False, "error": "This device cannot be used."}, 400
    mine = db().execute("SELECT COUNT(*) FROM push_subs WHERE player_id=? AND endpoint<>?", (g.player["id"], endpoint)).fetchone()[0]
    if mine >= 10 or not limiter.take((f"push:{g.player['id']}", 60, 10)):
        return {"ok": False, "error": "Too many devices or tries."}, 429
    with db():
        db().execute("INSERT INTO push_subs(player_id,endpoint,p256dh,auth,agent,created) VALUES (?,?,?,?,?,?)"
                     " ON CONFLICT(endpoint) DO UPDATE SET player_id=excluded.player_id, p256dh=excluded.p256dh,"
                     " auth=excluded.auth", (g.player["id"], endpoint, p256dh, auth_key,
                                             request.headers.get("User-Agent", "")[:120], time.time()))
    return {"ok": True}


@app.post("/push/unsubscribe")
def push_unsubscribe():
    if g.player is None:
        abort(403)
    with db():
        db().execute("DELETE FROM push_subs WHERE player_id=? AND (endpoint=? OR id=?)",
                     (g.player["id"], request.form.get("endpoint", ""), request.form.get("id", type=int)))
    if request.form.get("back"):
        return redirect(url_for("me"))
    return {"ok": True}


@app.post("/push/test")
def push_test():
    if g.player is None:
        abort(403)
    if not limiter.take((f"pushtest:{g.player['id']}", 30, 1)):
        flash("Wait a little before testing again.")
    else:
        got = notify([g.player["id"]], "test", "Tennis", "This is a test notification.", "/me")
        flash("A test notification was sent." if got else "Nothing could be sent. Turn notifications on for this device first.")
    return redirect(url_for("me"))


@app.post("/me/push")
def push_settings():
    if g.player is None:
        abort(403)
    f = request.form
    off = ",".join(k for k in PUSH_KINDS if not f.get(f"k_{k}"))
    lead = f.get("lead", type=int)
    if lead not in PUSH_LEADS:
        lead = 60
    with db():
        db().execute("UPDATE players SET push_off=?, push_lead=?, push_mail=?, year_mail=? WHERE id=?",
                     (off, lead, int(bool(f.get("also_mail"))), int(bool(f.get("year_mail"))), g.player["id"]))
    flash("Saved.")
    return redirect(url_for("me"))


# ---------- date proposals ----------
def prop_token(prop_id, player_id):
    # link_key is empty until the player's login is removed, so links sent earlier by others stay valid.
    row = db().execute("SELECT link_key FROM players WHERE id=?", (player_id,)).fetchone()
    text = "prop:%d:%d" % (prop_id, player_id) + (":" + row["link_key"] if row and row["link_key"] else "")
    return f"{prop_id}-{player_id}-{sign(text)[:40]}"


def load_proposal(pid):
    r = db().execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
    if not r:
        abort(404)
    names = players()
    prop = dict(r)
    prop["names"] = [names[r["p1"]], names[r["p2"]]]
    prop["dates"] = []
    today = dt.date.today().isoformat()
    rows = db().execute("SELECT * FROM proposal_dates WHERE proposal_id=? ORDER BY day", (pid,)).fetchall()
    for d in rows:
        ans = {a["player_id"]: a for a in db().execute("SELECT * FROM proposal_answers WHERE date_id=?", (d["id"],))}
        item = {"id": d["id"], "day": d["day"], "past": d["day"] < today, "answers": {}, "works": False, "after": ""}
        for pl in (r["p1"], r["p2"]):
            a = ans.get(pl)
            item["answers"][pl] = None if a is None else {"ok": bool(a["ok"]), "after": a["after"]}
        both = [item["answers"][r["p1"]], item["answers"][r["p2"]]]
        if all(x and x["ok"] for x in both) and not item["past"]:
            item["works"] = True
            item["after"] = max(x["after"] for x in both)
        prop["dates"].append(item)
    return prop


def proposal_can_edit(prop):
    return g.admin or (g.player is not None and g.player["id"] in (prop["p1"], prop["p2"]))


def read_dates(f):
    """[(day, after)] from the form's repeated fields, newest rules: no past days, no duplicates."""
    out, seen = [], set()
    today = dt.date.today().isoformat()
    for day, after in zip(f.getlist("day"), f.getlist("after")):
        day, after = day.strip(), after.strip()
        if not day:
            continue
        try:
            day = dt.date.fromisoformat(day).isoformat()
            after = dt.time.fromisoformat(after).strftime("%H:%M") if after else ""
        except ValueError:
            raise ValueError("Check the dates and times.")
        if day < today:
            raise ValueError("A suggested date is in the past.")
        if day not in seen:
            seen.add(day)
            out.append((day, after))
    return out


def proposal_mail(prop, rec, kind, extra=None, replaced=None):
    names = prop["names"]
    link = f"{mail.PUBLIC_URL}/p/{prop_token(prop['id'], rec['id'])}"
    days = [d for d in prop["dates"]]
    listing = [(nice_date(d["day"]), ("after " + d["answers"][prop["proposer"]]["after"])
                if d["answers"].get(prop["proposer"]) and d["answers"][prop["proposer"]]["after"] else "any time")
               for d in days]
    if kind == "new":
        subject, title = f"Which day works? {names[0]} - {names[1]}", "Which day works for you?"
        intro = [f"Hi {display(rec)}, {extra} suggests these days for a game of tennis. Tell us which ones work."]
        if replaced:
            intro.insert(0, f"{extra} cannot come on {nice_date(replaced)}, so that game is cancelled.")
        text = ("\n".join(intro) + "\n\nSuggested days:\n" + "\n".join(f"  {a}, {b}" for a, b in listing)
                + f"\n\nAnswer here:\n{link}\n")
        details, button = listing, ("Answer", link)
    else:
        good = [d for d in days if d["works"]]
        subject, title = f"Answers: {names[0]} - {names[1]}", "Answers are in"
        intro = [f"Hi {display(rec)}, {extra} has answered."]
        details = [(nice_date(d["day"]), "works" + (f", after {d['after']}" if d["after"] else "")) for d in good]
        if not good:
            intro.append("None of the suggested days work for both. Add new days.")
        text = ("\n".join(intro) + "\n\n" + "\n".join(f"  {a}: {b}" for a, b in details)
                + f"\n\nOpen it here:\n{link}\n")
        button = ("Open", link)
    return mail.message(rec["email"], subject, text if kind == "new" else f"Hi {display(rec)},\n\n" + text,
                        html=designed(title=title, intro=intro, players=names, details=details, button=button))


@app.route("/proposal/new", methods=["GET", "POST"])
def proposal_new():
    f = request.form if request.method == "POST" else request.args
    names = players()
    if request.method == "POST":
        try:
            p1, p2 = int(f.get("p1", 0)), int(f.get("p2", 0))
            if p1 == p2 or p1 not in names or p2 not in names:
                raise ValueError("Choose two different players.")
            if not (g.admin or (g.player and g.player["id"] in (p1, p2))):
                raise ValueError("You need to be one of the two.")
            fmt = read_format(f)
            next_by, remind_days = read_next(f)
            dates = read_dates(f)
            if not dates:
                raise ValueError("Suggest at least one date.")
            if len(dates) > MAX_DATES:
                raise ValueError(f"At most {MAX_DATES} dates.")
        except ValueError as e:
            flash(str(e))
        else:
            me = g.player["id"] if g.player else 0
            with db():
                pid = db().execute(
                    "INSERT INTO proposals(p1,p2,proposer,best_of,games,noad,mtb,next_by,remind_days,note,created)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (p1, p2, me, fmt["best_of"], fmt["games"], fmt["noad"], fmt["mtb"], next_by, remind_days,
                     f.get("note", "").strip()[:200], time.time())).lastrowid
                for day, after in dates:
                    did = db().execute("INSERT INTO proposal_dates(proposal_id,day) VALUES (?,?)", (pid, day)).lastrowid
                    if me:
                        db().execute("INSERT INTO proposal_answers(date_id,player_id,ok,after) VALUES (?,?,1,?)",
                                     (did, me, after))
            prop = load_proposal(pid)
            replaced = None
            old = db().execute("SELECT * FROM matches WHERE id=? AND planned=1", (f.get("replaces", type=int),)).fetchone() \
                if f.get("replaces", "").isdigit() else None
            if old and {old["p1"], old["p2"]} == {p1, p2} and can_edit(old):
                replaced = old["played"]
                cancel_planned(old["id"])
            who = display(g.player) if g.player else "The admin"
            for other in (x for x in (p1, p2) if x != me):
                notify([other], "answer", f"Which day works? {prop['names'][0]} - {prop['names'][1]}",
                       f"{who} suggests {len(dates)} day{'' if len(dates) == 1 else 's'}." +
                       (" The planned game is cancelled." if replaced else ""), f"/p/{prop_token(pid, other)}")
            if mail.enabled():
                recs = db().execute("SELECT * FROM players WHERE id IN (?,?) AND id<>? AND email<>''",
                                    (p1, p2, me)).fetchall()
                if recs:
                    report(mail.send([proposal_mail(prop, r, "new", who, replaced) for r in recs]), len(recs), "The suggestion")
            return redirect(url_for("proposal_view", pid=pid))
    else:
        if f.get("from"):
            src = get_match(int(f["from"])) if f["from"].isdigit() else abort(404)
            f = {"p1": str(src["p1"]), "p2": str(src["p2"]), "best_of": str(src["best_of"]), "games": str(src["games"]),
                 "next_by": src["next_by"], "remind_days": str(src["remind_days"]),
                 **({"replaces": str(src["id"])} if src["planned"] and f.get("replaces") == str(src["id"]) else {}),
                 **{k: "on" for k in ("noad", "mtb") if src[k]}}
        elif g.player:
            f = {"p1": str(g.player["id"])}
        else:
            f = {}
    return render_template("proposal_new.html", players=names, f=f, today=dt.date.today().isoformat(), rows=MAX_DATES)


def proposal_page(prop, who, token=None):
    """Shared by the logged-in page and the mail link. `who` is the player answering, or None."""
    names = players()
    return render_template("proposal.html", p=prop, who=who, token=token, names=names,
                           can=proposal_can_edit(prop) if token is None else False,
                           match=db().execute("SELECT id, played, time, place, duration FROM matches WHERE id=?",
                                              (prop["match_id"],)).fetchone() if prop["match_id"] else None,
                           today=dt.date.today().isoformat(), max_dates=MAX_DATES)


def save_answers(prop, who, form):
    with db():
        for d in prop["dates"]:
            if d["past"]:
                continue
            if form.get(f"ok{d['id']}"):
                try:
                    after = dt.time.fromisoformat(form.get(f"after{d['id']}", "").strip()).strftime("%H:%M")
                except ValueError:
                    after = ""
                db().execute("INSERT OR REPLACE INTO proposal_answers(date_id,player_id,ok,after) VALUES (?,?,1,?)",
                             (d["id"], who, after))
            else:
                db().execute("INSERT OR REPLACE INTO proposal_answers(date_id,player_id,ok,after) VALUES (?,?,0,'')",
                             (d["id"], who))
    prop = load_proposal(prop["id"])
    # Tell the others (not more than once a minute).
    others = [x for x in (prop["p1"], prop["p2"]) if x != who]
    name = players()[who]
    if limiter.take((f"proposal:{prop['id']}:{who}", 60, 1)):
        for other in others:
            good = sum(d["works"] for d in prop["dates"])
            notify([other], "answer", f"{name} answered", f"{good} day{'' if good == 1 else 's'} work for both.",
                   f"/p/{prop_token(prop['id'], other)}")
    if mail.enabled() and limiter.take((f"proposal-mail:{prop['id']}:{who}", 60, 1)):
        recs = db().execute(f"SELECT * FROM players WHERE id IN ({','.join('?' * len(others))}) AND email<>''", others).fetchall()
        if recs:
            mail.send([proposal_mail(prop, r, "answers", name) for r in recs])
    return prop


def book_proposal(prop, who, form):
    """Both players are free: one of them picks the day and enters the real time and place."""
    day = form.get("day", "")
    good = {d["day"]: d for d in prop["dates"] if d["works"]}
    if prop["match_id"] or day not in good:
        raise ValueError("Pick one of the days that work for both.")
    played, clock, place, note = read_when({"played": day, "time": form.get("time", ""), "place": form.get("place", ""),
                                            "note": prop["note"]})
    minutes = read_length(form)
    if good[day]["after"] and clock and clock < good[day]["after"]:
        raise ValueError(f"That day only works after {good[day]['after']}.")
    with db():
        mid = db().execute(
            "INSERT INTO matches(p1,p2,played,time,place,note,best_of,games,noad,mtb,first_server,sets,winner,live,planned,"
            "next_by,remind_days,booked_by,racket1,racket2,duration) VALUES (?,?,?,?,?,?,?,?,?,?,0,'[]',NULL,0,1,?,?,?,?,?,?)",
            (prop["p1"], prop["p2"], played, clock, place, note, prop["best_of"], prop["games"], prop["noad"],
             prop["mtb"], prop["next_by"], prop["remind_days"], who or None,
             default_racket(prop["p1"]), default_racket(prop["p2"]), minutes)).lastrowid
        db().execute("UPDATE proposals SET match_id=? WHERE id=?", (mid, prop["id"]))
    if mail.enabled() and who:
        send_invites(mid, sender=who)
    return mid


@app.route("/proposal/<int:pid>", methods=["GET", "POST"])
def proposal_view(pid):
    prop = load_proposal(pid)
    who = g.player["id"] if g.player and g.player["id"] in (prop["p1"], prop["p2"]) else None
    if request.method == "POST":
        if not proposal_can_edit(prop):
            abort(403)
        act = request.form.get("act")
        if act == "answer" and who and not prop["match_id"]:
            save_answers(prop, who, request.form)
            flash("Saved.")
        elif act == "book" and not prop["match_id"]:
            try:
                mid = book_proposal(prop, who, request.form)
            except ValueError as e:
                flash(str(e))
            else:
                return redirect(url_for("match", mid=mid))
        elif act == "add" and not prop["match_id"]:
            try:
                new = [d for d in read_dates(request.form) if d[0] not in {x["day"] for x in prop["dates"]}]
                if len(prop["dates"]) + len(new) > MAX_DATES:
                    raise ValueError(f"At most {MAX_DATES} dates.")
            except ValueError as e:
                flash(str(e))
            else:
                with db():
                    for day, after in new:
                        did = db().execute("INSERT INTO proposal_dates(proposal_id,day) VALUES (?,?)", (pid, day)).lastrowid
                        if who:
                            db().execute("INSERT INTO proposal_answers(date_id,player_id,ok,after) VALUES (?,?,1,?)",
                                         (did, who, after))
                flash("Added.")
        elif act == "remove" and not prop["match_id"]:
            with db():
                db().execute("DELETE FROM proposal_dates WHERE id=? AND proposal_id=?",
                             (request.form.get("date", type=int), pid))
        elif act == "delete":
            with db():
                db().execute("DELETE FROM proposals WHERE id=?", (pid,))
            flash("Suggestion deleted.")
            return redirect(url_for("index"))
        return redirect(url_for("proposal_view", pid=pid))
    return proposal_page(prop, who)


@app.route("/p/<token>", methods=["GET", "POST"])
def proposal_token(token):
    """Answer from the mail, no login needed. Answering takes a button press."""
    parts = token.split("-")
    if len(parts) != 3 or not (parts[0].isdigit() and parts[1].isdigit()) or max(len(parts[0]), len(parts[1])) > 9:
        abort(404)
    pid, who = int(parts[0]), int(parts[1])
    row = db().execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
    if not row or who not in (row["p1"], row["p2"]) or not hmac.compare_digest(token.encode(), prop_token(pid, who).encode()):
        abort(404)
    prop = load_proposal(pid)
    # The link works up to and including the last suggested day.
    if not any(not d["past"] for d in prop["dates"]):
        flash("That link has expired. Log in to see the suggestion.")
        return redirect(url_for("login"))
    if request.method == "POST":
        act = request.form.get("act")
        if act == "answer" and not prop["match_id"]:
            save_answers(prop, who, request.form)
            flash("Saved.")
        elif act == "book" and not prop["match_id"]:
            try:
                book_proposal(prop, who, request.form)
            except ValueError as e:
                flash(str(e))
        return redirect(url_for("proposal_token", token=token))
    return proposal_page(prop, who, token)


# ---------- background jobs ----------
def backup(now=None):
    """One copy of the database a day in DATA_DIR/backups; older ones are removed."""
    now = now or dt.datetime.now()
    folder = os.path.join(DATA_DIR, "backups")
    os.makedirs(folder, exist_ok=True)
    target = os.path.join(folder, f"tennis-{now:%Y%m%d}.db")
    if not os.path.exists(target):
        src = sqlite3.connect(DB)
        tmp = target + ".part"
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        os.replace(tmp, target)
    for name in os.listdir(folder):
        m = re.fullmatch(r"tennis-(\d{8})\.db", name)
        if m and dt.datetime.strptime(m[1], "%Y%m%d") < now - dt.timedelta(days=BACKUP_DAYS):
            os.remove(os.path.join(folder, name))


def backup_file(now=None):
    now = now or dt.datetime.now()
    return os.path.join(DATA_DIR, "backups", f"tennis-{now:%Y%m%d}.db")


copier = None


def offsite_tick():
    """Copy today's backup to the other machine, in a thread of its own so that a slow server never
    holds up the mail and notification jobs. offsite.run does nothing if today's copy is already there."""
    global copier
    try:
        if offsite.settings() is None:
            return
    except offsite.Problem:
        return                                          # /admin shows what is wrong
    if (copier and copier.is_alive()) or not os.path.exists(backup_file()):
        return

    def work():
        try:
            said = offsite.run(DATA_DIR, backup_file())
        except Exception as e:
            said = f"failed: {e!r}"
        if said:
            print("off site backup:", said, flush=True)

    copier = threading.Thread(target=work, daemon=True, name="offsite")
    copier.start()


def tick(now=None):
    """Everything that happens on its own. Safe to call often; each job marks itself done."""
    now = now or time.time()
    with app.app_context():
        backup()
        offsite_tick()
        extend_series(dt.datetime.fromtimestamp(now, mail.TZ).date())
        if not (mail.enabled() or push.enabled(mail.PUBLIC_URL)):
            return
        for r in db().execute("SELECT id FROM matches WHERE winner IS NOT NULL AND finished_at>0 AND result_sent=0 AND finished_at<=?",
                              (now - RESULT_DELAY,)).fetchall():
            send_result(r["id"])
        for r in db().execute("SELECT id FROM matches WHERE remind_at>0 AND remind_at<=? AND reminded=0", (now,)).fetchall():
            send_reminder(get_match(r["id"]))
        local = dt.datetime.fromtimestamp(now, mail.TZ)
        if local.hour >= 9:
            tomorrow = (local.date() + dt.timedelta(days=1)).isoformat()
            for r in db().execute("SELECT id FROM matches WHERE planned=1 AND played=? AND day_reminded=0", (tomorrow,)).fetchall():
                send_day_before(get_match(r["id"]))
        if (local.month, local.day) >= YEAR_MAIL_FROM and local.hour >= 9 and now - LAST["year"] >= 900:
            LAST["year"] = now
            send_year_mails(str(local.year))
        if push.enabled(mail.PUBLIC_URL):
            send_soon(now)


def loop():
    while True:
        try:
            tick()
        except Exception as e:                      # a failed job must not end the loop
            print("background job failed:", repr(e), flush=True)
        time.sleep(60)


if os.environ.get("BACKGROUND", "1") != "0":
    threading.Thread(target=loop, daemon=True, name="jobs").start()
