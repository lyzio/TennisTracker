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
import stats

DATA_DIR = os.environ.get("DATA_DIR", "/data")
DB = os.path.join(DATA_DIR, "tennis.db")
PIN = os.environ.get("PIN", "").strip()
if not (PIN.isdigit() and len(PIN) >= 4):
    raise SystemExit("Set PIN (digits only, at least 4) in tennis.env")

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
"""

# Columns added after the first version; older databases get them on start.
ADDED = {"planned": "INTEGER NOT NULL DEFAULT 0", "time": "TEXT NOT NULL DEFAULT ''",
         "place": "TEXT NOT NULL DEFAULT ''"}
MAX_LINKS = 10


def init_db(path):
    con = sqlite3.connect(path)
    with con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)
        have = {r[1] for r in con.execute("PRAGMA table_info(matches)")}
        for col, kind in ADDED.items():
            if col not in have:
                con.execute(f"ALTER TABLE matches ADD COLUMN {col} {kind}")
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
# Changing the PIN logs every device out.
PIN_MARK = hmac.new(app.config["SECRET_KEY"].encode(), PIN.encode(), hashlib.sha256).hexdigest()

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


# ---------- login ----------
FAILS, FAIL_LOCK = {}, threading.Lock()
WINDOW, PER_IP, TOTAL = 15 * 60, 5, 30


def throttled(ip, record=False):
    now = time.time()
    with FAIL_LOCK:
        for k in list(FAILS):
            FAILS[k] = [t for t in FAILS[k] if now - t < WINDOW]
            if not FAILS[k]:
                del FAILS[k]
        if record:
            FAILS.setdefault(ip, []).append(now)
        return len(FAILS.get(ip, [])) >= PER_IP or sum(map(len, FAILS.values())) >= TOTAL


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def guard():
    if request.endpoint in ("static", "health", "manifest", "service_worker"):
        return
    if request.method == "POST":
        if not hmac.compare_digest(request.form.get("csrf", "").encode(), session.get("csrf", "-").encode()):
            flash("The form had expired, please try again.")
            return redirect(request.path if request.endpoint == "login" else url_for("index"))
    if request.endpoint != "login" and session.get("auth") != PIN_MARK:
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


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        ip = request.remote_addr or "?"
        if throttled(ip):
            flash("Too many wrong PINs. Try again in 15 minutes.")
            return render_template("login.html"), 429
        if hmac.compare_digest(request.form.get("pin", "").encode(), PIN.encode()):
            session.clear()
            session.permanent = True
            session["auth"] = PIN_MARK
            return redirect(url_for("index"))
        throttled(ip, record=True)
        time.sleep(1)
        flash("Wrong PIN.")
    return render_template("login.html")


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------- data helpers ----------
def players():
    return {r["id"]: r["name"] for r in db().execute("SELECT * FROM players ORDER BY name COLLATE NOCASE")}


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


def get_match(mid):
    r = db().execute("SELECT * FROM matches WHERE id=?", (mid,)).fetchone()
    if not r:
        abort(404)
    return load(r, players())


def clean_name(s):
    return " ".join(s.split())[:30]


def player_id(name):
    """Find by name ignoring case (also å/ä/ö), else create."""
    for pid, existing in players().items():
        if existing.casefold() == name.casefold():
            return pid
    return db().execute("INSERT INTO players(name) VALUES (?)", (name,)).lastrowid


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
            names = []
            for n in (1, 2):
                name = clean_name(f.get(f"new{n}", ""))
                if not name:
                    pid = f.get(f"p{n}", "")
                    name = players().get(int(pid)) if pid.isdigit() else None
                if not name:
                    raise ValueError(f"Choose or type player {n}.")
                names.append(name)
            if names[0].casefold() == names[1].casefold():
                raise ValueError("Pick two different players.")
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
                p1, p2 = (player_id(n) for n in names)
                mid = db().execute(
                    "INSERT INTO matches(p1,p2,played,time,place,note,best_of,games,noad,mtb,first_server,"
                    "sets,winner,live,planned) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (p1, p2, played, clock, place, note, fmt["best_of"], fmt["games"], fmt["noad"], fmt["mtb"],
                     int(f.get("server") == "1"), json.dumps(sets), winner,
                     int(action == "live"), int(action == "plan"))).lastrowid
            return redirect(url_for("match", mid=mid))
    return render_template("new.html", players=players(), today=dt.date.today().isoformat(), f=request.form)


@app.route("/match/<int:mid>")
def match(mid):
    m = get_match(mid)
    state = scoring.replay(m["events"], fmt_of(m), m["first_server"]) if m["live"] else None
    links = db().execute("SELECT * FROM links WHERE match_id=? ORDER BY id", (mid,)).fetchall()
    return render_template("match.html", m=m, st=state, links=links, max_links=MAX_LINKS)


@app.post("/match/<int:mid>/start")
def start_match(mid):
    """Turn a planned game into a live one."""
    get_match(mid)
    with db():
        db().execute("UPDATE matches SET planned=0, live=1, played=?, first_server=? WHERE id=? AND planned=1",
                     (dt.date.today().isoformat(), int(request.form.get("server") == "1"), mid))
    return redirect(url_for("match", mid=mid))


@app.route("/match/<int:mid>/plan", methods=["GET", "POST"])
def plan_match(mid):
    m = get_match(mid)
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
            return redirect(url_for("match", mid=mid))
    values = request.form
    if request.method == "GET":
        values = {k: str(m[k]) for k in ("played", "time", "place", "note", "best_of", "games")}
        values.update({k: "on" for k in ("noad", "mtb") if m[k]})
    return render_template("plan.html", m=m, f=values)


@app.post("/match/<int:mid>/links")
def links(mid):
    get_match(mid)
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
        m = get_match(mid)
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
    m = get_match(mid)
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
    if request.form.get("sure"):
        with db():
            db().execute("DELETE FROM matches WHERE id=?", (mid,))
        flash("Match deleted.")
        return redirect(url_for("index"))
    flash("Tick the box to confirm.")
    return redirect(url_for("edit_match", mid=mid))


# ---------- players & stats ----------
@app.route("/players", methods=["GET", "POST"])
def players_page():
    if request.method == "POST":
        f = request.form
        name = clean_name(f.get("name", ""))
        pid = int(f["id"]) if f.get("id", "").isdigit() else None
        with db():
            clash = any(n.casefold() == name.casefold() and i != pid for i, n in players().items())
            if f.get("action") == "delete":
                try:
                    db().execute("DELETE FROM players WHERE id=?", (pid,))
                except sqlite3.IntegrityError:
                    flash("That player has matches, so it can't be removed.")
            elif not name:
                flash("Type a name.")
            elif clash:
                flash("That name already exists.")
            elif pid:
                db().execute("UPDATE players SET name=? WHERE id=?", (name, pid))
            else:
                player_id(name)
        return redirect(url_for("players_page"))
    used = {r[0] for r in db().execute("SELECT p1 FROM matches UNION SELECT p2 FROM matches")}
    return render_template("players.html", players=players(), used=used)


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
