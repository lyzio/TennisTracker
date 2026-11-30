import os, re, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
os.environ.update(DATA_DIR=tempfile.mkdtemp(), PIN="123456", COOKIE_SECURE="0")
import app as web
import scoring

F = {"best_of": 3, "games": 6, "noad": 0, "mtb": 0}


class Scoring(unittest.TestCase):
    def test_game_and_deuce(self):
        s = scoring.replay("aaabbb", F)
        self.assertEqual(s["points"], ["40", "40"])
        self.assertEqual(scoring.replay("aaabbba", F)["points"], ["Ad", "–"])
        self.assertEqual(scoring.replay("aaabbbaa", F)["games"], [1, 0])
        self.assertEqual(scoring.replay("aaabbba", dict(F, noad=1))["games"], [1, 0])

    def test_set_and_match(self):
        s = scoring.replay("A" * 12 + "B", F)
        self.assertEqual((s["winner"], scoring.format_sets(s["sets"]), s["events"]), (0, "6-0 6-0", "A" * 12))

    def test_tiebreak_score_and_server(self):
        six = "AB" * 6
        self.assertTrue(scoring.replay(six, F)["tiebreak"])
        self.assertEqual([scoring.replay(six + ("ab" * 4)[:n], F)["server"] for n in range(7)], [0, 1, 1, 0, 0, 1, 1])
        s = scoring.replay(six + "a" * 5 + "b" * 5 + "aa", F)
        self.assertEqual(scoring.format_sets(s["sets"]), "7-6(5)")
        self.assertEqual(s["server"], 1)   # received first in the tie-break

    def test_match_tiebreak(self):
        f = dict(F, mtb=1)
        ev = "A" * 6 + "B" * 6
        self.assertTrue(scoring.replay(ev, f)["match_tiebreak"])
        self.assertEqual(scoring.replay(ev + "A", f)["events"], ev)
        s = scoring.replay(ev + "b" * 10, f)
        self.assertEqual((s["winner"], scoring.format_sets(s["sets"])), (1, "6-0 0-6 [0-10]"))

    def test_validate(self):
        ok = scoring.validate_result([(7, 6, 4), (3, 6, None), (7, 5, None)], F)
        self.assertEqual(ok[1], 0)
        scoring.validate_result([(5, 4, 3), (5, 3, None)], dict(F, games=4))
        scoring.validate_result([(6, 4, None), (4, 6, None), (12, 10, None)], dict(F, mtb=1))
        for bad in ([(6, 5, None), (6, 0, None)], [(8, 6, None), (6, 0, None)], [(6, 0, None)],
                    [(6, 0, None)] * 3, [(6, 4, 3), (6, 0, None)], []):
            with self.assertRaises(ValueError, msg=bad):
                scoring.validate_result(bad, F)


class Web(unittest.TestCase):
    def setUp(self):
        web.FAILS.clear()
        self.c = web.app.test_client()

    def post(self, path, /, **data):
        with self.c.session_transaction() as s:
            s.setdefault("csrf", "t")
            data["csrf"] = s["csrf"]
        return self.c.post(path, data=data, follow_redirects=True)

    def new(self, a, b, **extra):
        return self.post("/new", new1=a, new2=b, played="2026-11-30", best_of="3", games="6", **extra)

    def test_auth_and_throttle(self):
        for url in ("/", "/stats", "/players", "/rules", "/new", "/match/1"):
            self.assertIn("/login", self.c.get(url).location)
        self.assertEqual(self.c.post("/login", data={"pin": "123456"}).status_code, 302)  # no csrf
        self.assertIn("/login", self.c.get("/").location)
        for _ in range(5):
            self.post("/login", pin="000000")
        self.assertEqual(self.post("/login", pin="123456").status_code, 429)

    def test_flow(self):
        self.post("/login", pin="123456")
        r = self.new("Åke", "Bo", action="result", s1a="6", s1b="4", s2a="7", s2b="6", s2t="3")
        self.assertIn("Åke wins", r.text)
        self.assertIn("6-4 7-6(3)", self.c.get("/").text)
        self.new("åke", "Cia", action="result", s1a="2", s1b="6", s2a="1", s2b="6")
        self.assertEqual(sorted(web.sqlite3.connect(web.DB).execute("select name from players").fetchall()),
                         sorted([("Åke",), ("Bo",), ("Cia",)]))
        r = self.new("Bo", "Cia", action="live")
        mid = re.search(r"/match/(\d+)/score", r.text).group(1)
        self.post(f"/match/{mid}/score", n="0", ev="a")
        r = self.post(f"/match/{mid}/score", n="0", ev="a")      # stale tap
        self.assertIn("already changed", r.text)
        for n in range(1, 4):
            self.post(f"/match/{mid}/score", n=str(n), ev="a")
        self.assertEqual(web.sqlite3.connect(web.DB).execute(
            "select events from matches where id=?", (mid,)).fetchone()[0], "aaaa")
        self.assertEqual(self.c.get("/stats").status_code, 200)
        ids = dict((n, i) for i, n in web.sqlite3.connect(web.DB).execute("select id,name from players"))
        r = self.c.get(f"/stats?a={ids['Åke']}&b={ids['Bo']}")
        self.assertIn("Matches won", r.text)
        for url in ("/", "/players", "/rules", "/new", f"/match/{mid}", f"/match/{mid}/edit"):
            self.assertEqual(self.c.get(url).status_code, 200, url)
        self.assertIn("two different", self.new("Bo", "bo", action="live").text)
        self.assertIn("can&#39;t be removed", self.post("/players", id=str(ids["Bo"]), action="delete", name="Bo").text)

    def test_planned_game_and_links(self):
        self.post("/login", pin="123456")
        r = self.new("Dan", "Eva", action="plan", time="18:30", place="Hall 2")
        self.assertIn("Planned game", r.text)
        mid = re.search(r"/match/(\d+)/start", r.text).group(1)
        self.assertIn("18:30 · Hall 2", self.c.get("/").text)
        self.assertEqual(self.c.get(f"/match/{mid}/plan").status_code, 200)
        r = self.post(f"/match/{mid}/plan", played="2027-01-05", time="", place="Hall 3", best_of="1", games="4")
        self.assertIn("Hall 3", r.text)
        self.assertEqual(self.post(f"/match/{mid}/score", n="0", ev="a").status_code, 400)
        r = self.post(f"/match/{mid}/start", server="1")
        self.assertIn("Eva serves", r.text)

        url = f"/match/{mid}/links"
        for bad in ("javascript:alert(1)", "data:text/html,x", "youtube.com/x", "http://[", ""):
            self.assertIn("Paste a full link", self.post(url, url=bad).text, bad)
        r = self.post(url, url="https://example.com/v?a=1", label="Set <1>")
        self.assertIn("Set &lt;1&gt;", r.text)
        link = re.search(r'name="remove" value="(\d+)"', r.text).group(1)
        self.assertIn("No recording links", self.post(url, remove=link).text)
        self.post(url, url="https://example.com/2")
        self.post(f"/match/{mid}/delete", sure="1")
        self.assertEqual(web.sqlite3.connect(web.DB).execute(
            "select count(*) from links where match_id=?", (mid,)).fetchone()[0], 0)

    def test_planned_result(self):
        self.post("/login", pin="123456")
        r = self.new("Fia", "Gus", action="plan")
        mid = re.search(r"/match/(\d+)/start", r.text).group(1)
        r = self.post(f"/match/{mid}/edit", played="2026-11-30", s1a="6", s1b="0", s2a="6", s2b="1")
        self.assertIn("Fia wins", r.text)
        self.assertNotIn("Planned game", r.text)

    def test_app_files_without_login(self):
        for url in ("/manifest.webmanifest", "/sw.js", "/static/offline.html", "/static/icon-512.png"):
            r = self.c.get(url)
            self.assertEqual(r.status_code, 200, url)
            r.close()

    def test_upgrade_from_first_version(self):
        path = os.path.join(tempfile.mkdtemp(), "old.db")
        con = web.sqlite3.connect(path)
        con.executescript(web.SCHEMA)       # matches table as in the first version
        con.execute("DROP TABLE links")
        con.execute("insert into players(name) values ('x'), ('y')")
        con.execute("insert into matches(p1,p2,played,best_of,games,noad,mtb,live) values (1,2,'2026-11-30',3,6,0,0,1)")
        con.commit()
        con.close()
        web.init_db(path)
        web.init_db(path)                   # safe to run again
        row = web.sqlite3.connect(path).execute("select planned, time, place from matches").fetchone()
        self.assertEqual(row, (0, "", ""))


if __name__ == "__main__":
    unittest.main()
