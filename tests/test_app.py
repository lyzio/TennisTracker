import os, re, sqlite3, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct-horse-battery", COOKIE_SECURE="0",
                  PUBLIC_URL="https://tennis.test", SMTP_HOST="smtp.test", MAIL_FROM="Tennis <t@tennis.test>",
                  TZ="Europe/Stockholm")
os.environ.pop("PIN", None)
import app as web
import auth
import mail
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

    def calls(self, events, **rules):
        s = scoring.replay(events, dict(F, **rules))
        return s["change_ends"], s["new_server"], s["status"]

    def test_calls_ends_and_server(self):
        quiet, serve, both = (False, False, None), (False, True, None), (True, True, None)
        self.assertEqual(self.calls(""), serve)
        self.assertEqual(self.calls("a"), quiet)
        self.assertEqual([self.calls("A" * n)[:2] for n in (1, 2, 3)], [(True, True), (False, True), (True, True)])
        # set ends 6-3 (odd): change now. 6-4 (even): after the first game of the next set.
        self.assertEqual(self.calls("AAABBBAAA"), both)
        self.assertEqual(self.calls("AAAABBBBAA"), serve)
        self.assertEqual(self.calls("AAAABBBBAA" + "B"), both)
        # tie-break: server changes after points 1, 3, 5; ends after 6
        six = "AB" * 6
        self.assertEqual([self.calls(six + ("ab" * 6)[:n]) for n in range(7)],
                         [serve, serve, quiet, serve, quiet, serve, (True, False, None)])

    def test_calls_follow_the_rules(self):
        deuce = "aaabbb"
        self.assertEqual(self.calls(deuce)[2], "deuce")
        s = scoring.replay(deuce + "b", F)
        self.assertEqual((s["status"], s["leader"]), ("advantage", 1))
        s = scoring.replay(deuce, dict(F, noad=1))
        self.assertEqual((s["status"], s["side"]), ("deciding", None))
        # short sets: tie-break at 4-4, and 5-3 ends the set with no change of ends
        s = scoring.replay("AB" * 4, dict(F, games=4))
        self.assertTrue(s["tiebreak"])
        self.assertIn("at 4-4", s["notes"][0])
        self.assertEqual(self.calls("AAABBBAA", games=4), (False, True, None))
        self.assertEqual(self.calls("AAABBBBA", games=4)[:2], (False, True))      # into the tie-break at 4-4
        # match tie-break after sets with an odd number of games
        s = scoring.replay("AAABBBAAA" + "BBBAAABBB", dict(F, mtb=1))
        self.assertTrue(s["match_tiebreak"] and s["change_ends"])
        # points in a tie-break are never called deuce
        self.assertIsNone(self.calls("AB" * 6 + "aaabbb")[2])

    def test_validate(self):
        ok = scoring.validate_result([(7, 6, 4), (3, 6, None), (7, 5, None)], F)
        self.assertEqual(ok[1], 0)
        scoring.validate_result([(5, 4, 3), (5, 3, None)], dict(F, games=4))
        scoring.validate_result([(6, 4, None), (4, 6, None), (12, 10, None)], dict(F, mtb=1))
        for bad in ([(6, 5, None), (6, 0, None)], [(8, 6, None), (6, 0, None)], [(6, 0, None)],
                    [(6, 0, None)] * 3, [(6, 4, 3), (6, 0, None)], []):
            with self.assertRaises(ValueError, msg=bad):
                scoring.validate_result(bad, F)


def q(sql, *args):
    con = sqlite3.connect(web.DB)
    with con:
        rows = con.execute(sql, args).fetchall()
    con.close()
    return rows


def calendar_of(msg):
    return next(p for p in msg.walk() if p.get_content_type() == "text/calendar").get_content()


class Web(unittest.TestCase):
    def setUp(self):
        web.limiter.clear()
        q("delete from matches")
        q("delete from players")
        self.sent = []
        patcher = mock.patch.object(mail, "send", lambda msgs: self.sent.extend(msgs) or [])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.admin = web.app.test_client()
        self.post(self.admin, "/admin/login", password="correct-horse-battery")
        for name, email in (("Åke", "ake@x.se"), ("Bo", "bo@x.se"), ("Cia", "")):
            self.post(self.admin, "/admin", action="add", name=name, email=email)
        self.ids = {n: i for i, n in q("select id, name from players")}
        for name in self.ids:
            self.post(self.admin, "/admin", action="pin", id=str(self.ids[name]), pin="482913")

    def post(self, client, path, /, **data):
        with client.session_transaction() as s:
            s.setdefault("csrf", "t")
            data["csrf"] = s["csrf"]
        return client.post(path, data=data, follow_redirects=True)

    def login(self, nick, pin="482913"):
        c = web.app.test_client()
        self.post(c, "/login", nickname=nick, pin=pin)
        return c

    def new(self, client, a, b, **extra):
        data = dict(p1=str(self.ids[a]), p2=str(self.ids[b]), played="2026-12-05", best_of="3", games="6")
        r = self.post(client, "/new", **{**data, **extra})
        found = re.search(r"/match/(\d+)", r.request.path)
        return r, found and int(found.group(1))

    def logged_in(self, c):
        return c.get("/").status_code == 200

    def test_login_rules(self):
        anon = web.app.test_client()
        for url in ("/", "/stats", "/me", "/rules", "/new", "/match/1"):
            self.assertIn("/login", anon.get(url).location, url)
        for client in (anon, self.login("Bo")):
            self.assertTrue(client.get("/admin").location.endswith("/admin/login"))
        self.post(anon, "/admin", action="add", name="Mallory")
        self.post(self.login("Bo"), "/admin", action="pin", id=str(self.ids["Cia"]), pin="907214")
        self.assertNotIn("Mallory", str(q("select name from players")))
        self.assertTrue(self.logged_in(self.login("Cia")))
        self.assertTrue(self.logged_in(self.login("  åKE ")))
        self.assertFalse(self.logged_in(self.login("Åke", "111222")))
        self.assertFalse(self.logged_in(self.login("nobody")))
        for _ in range(5):
            self.login("Bo", "000001")
        self.assertFalse(self.logged_in(self.login("Bo")))          # locked
        self.assertTrue(self.logged_in(self.login("Cia")))          # others are not
        page = anon.get("/login").text
        for part in ('inputmode="numeric"', 'pattern="[0-9]{6}"', 'maxlength="6"'):
            self.assertIn(part, page)

    def test_pin_rules(self):
        for bad in ("12345", "1234567", "abcdef", "000000", "123456", "654321", "١٢٣٤٥٦"):
            self.assertTrue(auth.pin_problem(bad), bad)
        self.assertIsNone(auth.pin_problem("482913"))
        self.assertNotIn("482913", str(q("select * from players")))

    def test_admin_throttle(self):
        c = web.app.test_client()
        for _ in range(5):
            self.post(c, "/admin/login", password="wrong")
        self.assertEqual(self.post(c, "/admin/login", password="correct-horse-battery").status_code, 429)

    def test_only_players_and_admin_change_a_match(self):
        ake, cia = self.login("Åke"), self.login("Cia")
        r, mid = self.new(ake, "Åke", "Bo", action="live")
        self.assertIn('name="ev"', r.text)
        page = cia.get(f"/match/{mid}").text
        for hidden in ('name="ev"', "Add a link", "/edit"):
            self.assertNotIn(hidden, page)
        for path in ("score", "links", "edit", "delete", "start", "plan", "invite"):
            self.assertEqual(self.post(cia, f"/match/{mid}/{path}", n="0", ev="a", sure="1").status_code, 403, path)
        self.assertEqual(cia.get(f"/match/{mid}/edit").status_code, 403)
        r, other = self.new(cia, "Åke", "Bo", action="live")
        self.assertIn("play in yourself", r.text)
        for client in (self.login("Bo"), self.admin):
            self.assertEqual(self.post(client, f"/match/{mid}/score", n=str(len(q(
                "select events from matches where id=?", mid)[0][0])), ev="a").status_code, 200)
        self.assertEqual(q("select events from matches where id=?", mid), [("aa",)])
        r = self.post(ake, f"/match/{mid}/score", n="0", ev="a")
        self.assertIn("already changed", r.text)

    def test_results_stats_and_links(self):
        ake = self.login("Åke")
        r, mid = self.new(ake, "Åke", "Bo", action="result", s1a="6", s1b="4", s2a="7", s2b="6", s2t="3")
        self.assertIn("Åke wins", r.text)
        self.assertIn("6-4 7-6(3)", ake.get("/").text)
        self.assertIn("Matches won", ake.get(f"/stats?a={self.ids['Åke']}&b={self.ids['Bo']}").text)
        url = f"/match/{mid}/links"
        for bad in ("javascript:alert(1)", "data:text/html,x", "youtube.com/x", "http://[", ""):
            self.assertIn("Paste a full link", self.post(ake, url, url=bad).text, bad)
        r = self.post(ake, url, url="https://example.com/v", label="Set <1>")
        self.assertIn("Set &lt;1&gt;", r.text)
        link = re.search(r'name="remove" value="(\d+)"', r.text).group(1)
        self.assertIn("No recording links", self.post(ake, url, remove=link).text)
        self.assertIn("can&#39;t be removed", self.post(self.admin, "/admin", action="delete", id=str(self.ids["Bo"])).text)
        for page in ("/", "/stats", "/rules", "/new", "/me", f"/match/{mid}", f"/match/{mid}/edit"):
            self.assertIn(ake.get(page).status_code, (200,), page)
        self.assertEqual(self.admin.get("/admin").status_code, 200)

    def test_pin_link_is_single_use(self):
        bo_old = self.login("Bo")
        r = self.post(self.admin, "/admin", action="link", id=str(self.ids["Bo"]))
        path = re.search(r"https://tennis\.test(/set-pin/[\w-]+)", r.text).group(1)
        c = web.app.test_client()
        self.assertIn("too easy", self.post(c, path, pin="111111", pin2="111111").text)
        self.post(c, path, pin="907214", pin2="907214")
        self.assertTrue(self.logged_in(c))
        self.assertFalse(self.logged_in(bo_old))                    # old sessions end
        self.assertIn("expired", self.post(web.app.test_client(), path, pin="550138", pin2="550138").text)
        self.assertTrue(self.logged_in(self.login("Bo", "907214")))
        self.post(self.admin, "/admin", action="block", id=str(self.ids["Bo"]))
        self.assertFalse(self.logged_in(c))

    def test_forgot_and_expiry(self):
        anon = web.app.test_client()
        with mock.patch.object(web.threading, "Thread") as thread:
            a = self.post(anon, "/forgot", nickname="Bo").text
            b = self.post(anon, "/forgot", nickname="nobody").text
        self.assertEqual(thread.call_count, 1)
        self.assertEqual("on its way" in a, "on its way" in b)
        msg = thread.call_args.kwargs["args"][0][0]
        path = re.search(r"https://tennis\.test(/set-pin/[\w-]+)", msg.get_body(("plain",)).get_content()).group(1)
        q("update players set token_expires=1")
        self.assertIn("expired", anon.get(path, follow_redirects=True).text)

    def test_own_pin_change(self):
        c = self.login("Bo")
        self.assertIn("current PIN is wrong", self.post(c, "/me", current="000001", pin="907214", pin2="907214").text)
        self.post(c, "/me", current="482913", pin="907214", pin2="907214", email="new@x.se")
        self.assertTrue(self.logged_in(c))
        self.assertTrue(self.logged_in(self.login("Bo", "907214")))
        self.assertEqual(q("select email from players where name='Bo'"), [("new@x.se",)])

    def test_designed_mail(self):
        ake = self.login("Åke")
        self.post(self.admin, "/admin", action="save", id=str(self.ids["Bo"]), name="Bo",
                  full_name="Bo <b>x</b>", email="bo@x.se")
        _, mid = self.new(ake, "Åke", "Bo", action="plan", time="18:00", place="<img src=x>")
        self.post(ake, f"/match/{mid}/invite")
        msg = next(m for m in self.sent if m["To"] == "bo@x.se")
        html = msg.get_body(("html",)).get_content()
        for part in ("TENNIS TRACKER", "Saturday 5 December 2026", "&lt;img src=x&gt;", "Bo &lt;b&gt;", "/rsvp/"):
            self.assertIn(part, html)
        self.assertNotIn("<img src=x>", html)
        images = [p for p in msg.walk() if p.get_content_type() == "image/png"]
        self.assertEqual(len(images), 1)
        self.assertIn("cid:" + images[0]["Content-ID"][1:-1], html)
        self.assertIn("text/calendar", [p.get_content_type() for p in msg.walk()])
        self.assertIn("Hi Bo", msg.get_body(("plain",)).get_content())
        self.sent.clear()
        self.post(ake, f"/match/{mid}/delete", sure="1")
        html = self.sent[0].get_body(("html",)).get_content()
        self.assertIn("Game cancelled", html)
        self.assertNotIn("/rsvp/", html)

    def test_name_shown_separately_from_nickname(self):
        bo = self.login("Bo")
        self.post(bo, "/me", current="482913", full_name="  Bo   Berg ", email="bo@x.se")
        self.post(self.admin, "/admin", action="save", id=str(self.ids["Åke"]), name="Åke",
                  full_name="Åke Ek", email="ake@x.se")
        self.assertTrue(self.logged_in(self.login("bo")))           # nickname still logs in
        self.assertFalse(self.logged_in(self.login("Bo Berg")))     # the name does not
        _, mid = self.new(bo, "Åke", "Bo", action="plan")
        self.post(bo, f"/match/{mid}/invite")
        text = next(m for m in self.sent if m["To"] == "ake@x.se").get_body(("plain",)).get_content()
        self.assertIn("Hi Åke Ek,", text)
        self.assertIn("Åke Ek - Bo Berg", text)
        self.assertIn("Bo Berg", bo.get("/").text)
        page = self.post(bo, f"/match/{mid}/start", server="0").text
        self.assertIn("<b>Åke</b>", page)                           # first name on the button
        self.assertIn("Åke Ek", page)                               # full name on the scoreboard
        for taken in ("bo berg", "Åke"):
            r = self.post(self.admin, "/admin", action="save", id=str(self.ids["Cia"]), name="Cia", full_name=taken)
            self.assertIn("already uses", r.text, taken)
        self.assertIn("already uses", self.post(bo, "/me", current="482913", full_name="cia").text)
        self.assertEqual(web.short_names(["Anna Ek", "Anna Berg"]), ["Anna Ek", "Anna Berg"])

    def test_invitation_answer_move_cancel(self):
        ake = self.login("Åke")
        _, mid = self.new(ake, "Åke", "Bo", action="plan", time="18:00", place="Hall 2; court, 1")
        self.assertIn("Invitation mailed", self.post(ake, f"/match/{mid}/invite").text)
        mails = {m["To"]: m for m in self.sent}
        self.assertEqual(set(mails), {"ake@x.se", "bo@x.se"})
        body = mails["bo@x.se"].get_body(("plain",)).get_content()
        path = re.search(r"https://tennis\.test(/rsvp/[\w-]+)", body).group(1)
        self.assertNotIn("/rsvp/", mails["ake@x.se"].get_body(("plain",)).get_content())
        ics = calendar_of(mails["bo@x.se"])
        ics = ics.decode() if isinstance(ics, bytes) else ics
        self.assertIn("DTSTART:20261205T170000Z", ics)              # 18:00 in Stockholm
        self.assertIn("LOCATION:Hall 2\\; court\\, 1", ics)

        bo = web.app.test_client()                                  # no login
        self.assertIn("are you in", bo.get(path).text)
        self.assertEqual(q("select answer from invites where player_id=?", self.ids["Bo"]), [("",)])
        self.assertIn("Your answer: coming", self.post(bo, path, answer="yes").text)
        self.assertIn("Bo: <b>coming</b>", ake.get(f"/match/{mid}").text)
        self.assertEqual(bo.get(path[:-1] + ("0" if path[-1] != "0" else "1")).status_code, 404)
        self.assertIn("just sent", self.post(ake, f"/match/{mid}/invite").text)

        self.sent.clear()
        self.post(ake, f"/match/{mid}/plan", played="2026-12-06", time="", best_of="3", games="6")
        self.assertEqual({str(m["Subject"]).split(":")[0] for m in self.sent}, {"Changed"})
        self.assertEqual(q("select answer from invites where player_id=?", self.ids["Bo"]), [("",)])

        self.sent.clear()
        self.post(ake, f"/match/{mid}/delete", sure="1")
        self.assertEqual(len(self.sent), 2)
        self.assertIn("METHOD:CANCEL", self.sent[0].as_string() + str(calendar_of(self.sent[0])))
        self.assertEqual(q("select count(*) from invites"), [(0,)])

    def test_planned_start(self):
        ake = self.login("Åke")
        _, mid = self.new(ake, "Åke", "Cia", action="plan")
        self.assertIn("nobody to invite", self.post(ake, f"/match/{mid}/invite").text)
        self.assertEqual(self.post(ake, f"/match/{mid}/score", n="0", ev="a").status_code, 400)
        self.assertIn("Cia serves", self.post(ake, f"/match/{mid}/start", server="1").text)

    def test_app_files_without_login(self):
        for url in ("/manifest.webmanifest", "/sw.js", "/static/offline.html", "/static/icon-512.png"):
            r = web.app.test_client().get(url)
            self.assertEqual(r.status_code, 200, url)
            r.close()


class MailErrors(unittest.TestCase):
    def test_reason_is_readable(self):
        e = mail.smtplib.SMTPAuthenticationError(535, b"5.7.8 Authentication failed")
        self.assertIn("535 5.7.8 Authentication failed", mail.describe(e))
        self.assertIn("SMTP_PASS", mail.describe(e))
        e = mail.smtplib.SMTPSenderRefused(550, b"sender not valid", "t@x.se")
        self.assertIn("MAIL_FROM", mail.describe(e))
        errors = []
        with mock.patch.object(mail.smtplib, "SMTP", side_effect=OSError("no route")):
            self.assertEqual(len(mail.send([mail.message("a@x.se", "s", "t")], errors)), 1)
        self.assertIn("SMTP_HOST", errors[0])


class Upgrade(unittest.TestCase):
    def test_upgrade_from_first_version(self):
        path = os.path.join(tempfile.mkdtemp(), "old.db")
        con = sqlite3.connect(path)
        con.executescript(web.SCHEMA)       # base tables as in the first version
        con.executescript("DROP TABLE links; DROP TABLE invites;")
        con.execute("insert into players(name) values ('x'), ('y')")
        con.execute("insert into matches(p1,p2,played,best_of,games,noad,mtb,live) values (1,2,'2026-11-30',3,6,0,0,1)")
        con.commit()
        con.close()
        web.init_db(path)
        web.init_db(path)                   # safe to run again
        con = sqlite3.connect(path)
        self.assertEqual(con.execute("select planned, time, uid, sequence from matches").fetchone(), (0, "", "", 0))
        self.assertEqual(con.execute("select email, pin_hash, full_name from players").fetchone(), ("", "", ""))
        con.close()


if __name__ == "__main__":
    unittest.main()
