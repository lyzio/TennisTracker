"""Takes the screenshots for the project website (docs/img) from a real, running copy of the app with invented players
and matches. Needs: pip install playwright, and Chrome (or `playwright install chromium`).

    python tools/screenshots.py

Run it again whenever a version changes how a screen looks, then commit docs/img."""
import datetime as dt
import os
import socket
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "img")
DATA = tempfile.mkdtemp()
os.environ.update(DATA_DIR=DATA, ADMIN_PASSWORD="demo-admin-password", COOKIE_SECURE="0", BACKGROUND="0")
os.environ.pop("PIN", None)
sys.path.insert(0, os.path.join(ROOT, "app"))
import app as web  # noqa: E402

PIN = "482913"
TODAY = dt.date.today()


def day(back):
    return (TODAY - dt.timedelta(days=back)).isoformat()


def seed():
    admin = web.app.test_client()

    def post(client, path, **data):
        with client.session_transaction() as s:
            s.setdefault("csrf", "demo")
            data["csrf"] = s["csrf"]
        return client.post(path, data=data, follow_redirects=True)

    post(admin, "/admin/login", password="demo-admin-password")
    for name in ("Alex", "Sam", "Robin"):
        post(admin, "/admin", action="add", name=name, email="")
    with web.app.app_context():
        ids = {r["name"]: r["id"] for r in web.db().execute("SELECT id, name FROM players")}
    for name in ids:
        post(admin, "/admin", action="pin", id=str(ids[name]), pin=PIN)
    clients = {}
    for name in ids:
        c = web.app.test_client()
        post(c, "/login", nickname=name, pin=PIN)
        clients[name] = c

    def result(a, b, sets, back, place="Central Court", surface="clay", kind="friendly", note=""):
        data = dict(p1=str(ids[a]), p2=str(ids[b]), played=day(back), best_of="3", games="6", action="result",
                    place=place, surface=surface, kind=kind, note=note, next_by="loser", remind_days="7")
        for i, (x, y) in enumerate(sets, 1):
            data[f"s{i}a"], data[f"s{i}b"] = str(x), str(y)
        r = post(clients[a], "/new", **data)
        return int(r.request.path.rsplit("/", 1)[1])

    last = None
    plan = [("Alex", "Sam", [(6, 3), (6, 4)], 80, "Central Court", "clay"), ("Sam", "Robin", [(6, 0), (6, 2)], 70, "Hall 2", "indoor"),
            ("Alex", "Robin", [(4, 6), (6, 3), (6, 2)], 62, "Central Court", "clay"),
            ("Sam", "Alex", [(7, 6), (6, 4)], 50, "Hall 2", "indoor"), ("Robin", "Alex", [(3, 6), (2, 6)], 41, "Central Court", "hard"),
            ("Alex", "Sam", [(6, 4), (3, 6), (6, 3)], 33, "Central Court", "clay"), ("Sam", "Robin", [(6, 2), (6, 1)], 22, "Hall 2", "indoor"),
            ("Alex", "Robin", [(6, 2), (6, 3)], 15, "Central Court", "hard")]
    for a, b, sets, back, place, surface in plan:
        last = result(a, b, sets, back, place, surface)
    finished = result("Sam", "Alex", [(7, 5), (4, 6), (7, 6)], 3, "Central Court", "clay", "league", "Sunny, new balls")
    post(clients["Robin"], f"/match/{finished}/react", emoji="🔥")
    post(clients["Alex"], f"/match/{finished}/react", emoji="👏")
    post(clients["Robin"], f"/match/{finished}/comment", text="What a third set!")
    post(clients["Alex"], f"/match/{finished}/comment", text="Rematch next week?")
    # a short match scored point by point, left in the middle of a game
    r = post(clients["Alex"], "/new", p1=str(ids["Alex"]), p2=str(ids["Robin"]), played=day(0), best_of="1", games="4",
             action="live", place="Central Court", surface="clay", kind="friendly", server="0", next_by="loser", remind_days="7")
    live = int(r.request.path.rsplit("/", 1)[1])
    n = 0
    for ev in "aaaabbbbaaaaaabbbbbba":
        post(clients["Alex"], f"/match/{live}/score", ev=ev, n=str(n))
        n += 1
    planned = post(clients["Sam"], "/new", p1=str(ids["Sam"]), p2=str(ids["Alex"]), played=day(-4), time="18:30", best_of="3",
                   games="6", action="plan", place="Hall 2", next_by="loser", remind_days="7")
    planned_id = int(planned.request.path.rsplit("/", 1)[1])
    post(clients["Sam"], f"/match/{planned_id}/repeat", every="1")
    post(clients["Robin"], "/board", act="post", day=day(-6), time="19:00", place="Hall 2", note="Any level, I bring balls")
    with web.app.app_context():
        board_id = web.db().execute("SELECT id FROM board_posts").fetchone()["id"]
    post(clients["Sam"], "/board", act="in", id=str(board_id))
    return ids, {"finished": finished, "live": live, "planned": int(planned.request.path.rsplit("/", 1)[1])}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main():
    ids, m = seed()
    port = free_port()
    server = subprocess.Popen([sys.executable, "-c", "import app; app.app.run(port=%d)" % port], cwd=os.path.join(ROOT, "app"),
                              env=dict(os.environ), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", port), 0.2).close()
                break
            except OSError:
                time.sleep(0.2)
        from playwright.sync_api import sync_playwright
        base = f"http://127.0.0.1:{port}"
        os.makedirs(OUT, exist_ok=True)
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(executable_path="/usr/bin/google-chrome" if os.path.exists("/usr/bin/google-chrome") else None,
                                            args=["--no-sandbox"])
            except Exception:
                browser = p.chromium.launch(args=["--no-sandbox"])
            ctx = browser.new_context(viewport={"width": 390, "height": 760}, device_scale_factor=2, locale="en-GB")
            page = ctx.new_page()

            def shot(name, path, full=True, scroll=None):
                page.goto(base + path)
                page.wait_for_load_state("networkidle")
                if scroll:
                    page.locator(scroll).first.scroll_into_view_if_needed()
                page.screenshot(path=os.path.join(OUT, name + ".png"), full_page=full)

            shot("login", "/login", full=False)
            page.fill("input[name=nickname]", "Alex")
            page.fill("input[name=pin]", PIN)
            page.click("button.primary")
            page.wait_for_load_state("networkidle")
            shot("home", "/", full=False)
            shot("live", f"/match/{m['live']}", full=False)
            shot("match", f"/match/{m['finished']}")
            shot("planned", f"/match/{m['planned']}", full=False)
            shot("stats", "/stats")
            shot("year", "/year")
            shot("month", "/month")
            shot("me", "/me")
            shot("board", "/board", full=False)
            shot("series", "/series", full=False)
            page.goto(base + f"/match/{m['finished']}/card.png")
            page.screenshot(path=os.path.join(OUT, "card.png"))
            browser.close()
    finally:
        server.terminate()
    print("Screenshots in", OUT)


if __name__ == "__main__":
    main()
