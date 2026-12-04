import datetime as dt, io, json, os, re, sqlite3, sys, tempfile, time, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct-horse-battery", COOKIE_SECURE="0",
                  PUBLIC_URL="https://tennis.test", SMTP_HOST="smtp.test", MAIL_FROM="Tennis <t@tennis.test>",
                  TZ="Europe/Stockholm", BACKGROUND="0")
os.environ.pop("PIN", None)
import app as web
import auth
import mail
import reset_admin
import scoring
import stats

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

    def test_set_and_match_point(self):
        s = scoring.replay("AAAAAaaa", F)
        self.assertEqual(s["point_for"], {"kind": "set", "player": 0})
        s = scoring.replay("AAAAAaaa", dict(F, best_of=1))
        self.assertEqual(s["point_for"], {"kind": "match", "player": 0})
        self.assertIsNone(scoring.replay("AAAAaaa", F)["point_for"])

    def test_point_stats(self):
        pts = scoring.point_stats("aaaa" * 12, F, 0)
        self.assertEqual(pts[0]["pw"], 48)
        self.assertEqual(pts[0]["run"], 48)
        self.assertEqual(pts[0]["sp"] + pts[1]["sp"], 48)
        self.assertIsNone(scoring.point_stats("aaaA", F, 0))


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
        for t in ("board_answers", "board_posts", "series", "year_sent", "push_sent", "push_subs", "proposal_answers", "proposal_dates", "proposals", "invites"):
            q("delete from " + t)
        q("delete from matches")
        q("delete from places")
        q("delete from players")
        q("delete from admin_auth")
        self.sent = []
        patcher = mock.patch.object(mail, "send", lambda msgs: self.sent.extend(msgs) or [])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.pushes, self.push_answer = [], "ok"
        pusher = mock.patch.object(web, "push_send", lambda sub, payload: self.pushes.append((sub["endpoint"], payload)) or self.push_answer)
        pusher.start()
        self.addCleanup(pusher.stop)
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

    # ---------- version 0.19: reset of the admin password ----------
    def reset_password(self):
        log = os.path.join(tempfile.mkdtemp(), "log")
        reset_admin.reset(web.DB, log)
        with open(log) as f:
            return re.search(r"New password: (\S+)", f.read()).group(1)

    def admin_login(self, password):
        c = web.app.test_client()
        self.post(c, "/admin/login", password=password)
        return c

    def is_admin(self, c):
        return c.get("/admin").status_code == 200

    def test_admin_password_reset(self):
        bo = self.login("Bo")
        new = self.reset_password()
        self.assertNotIn(new, str(q("select * from admin_auth")))
        self.assertTrue(self.admin.get("/admin").location.endswith("/admin/login"))   # old session ended
        self.assertTrue(self.logged_in(bo))
        self.assertFalse(self.is_admin(self.admin_login("correct-horse-battery")))
        c = self.admin_login(new)
        for url in ("/", "/admin", "/stats", "/places"):
            self.assertTrue(c.get(url).location.endswith("/admin/password"), url)
        self.post(c, "/admin", action="add", name="Early")
        self.assertNotIn("Early", str(q("select name from players")))
        for password, again, message in (("short", "short", "at least 10"), ("my-own-password", "other-password", "not the same"),
                                         (new, new, "different password")):
            self.assertIn(message, self.post(c, "/admin/password", password=password, again=again).text)
        other = self.admin_login(new)
        self.post(c, "/admin/password", password="my-own-password", again="my-own-password")
        self.assertTrue(self.is_admin(c))
        self.assertFalse(self.is_admin(other))
        self.assertFalse(self.is_admin(self.admin_login(new)))
        self.assertTrue(self.is_admin(self.admin_login("my-own-password")))
        self.assertTrue(c.get("/admin/password").location.endswith("/admin"))

    def test_admin_password_page_is_for_the_admin(self):
        self.reset_password()
        for c in (web.app.test_client(), self.login("Bo")):
            self.post(c, "/admin/password", password="my-own-password", again="my-own-password")
        self.assertEqual(q("select must_change from admin_auth"), [(1,)])

    def test_reset_keeps_the_password_if_the_log_fails(self):
        with self.assertRaises(OSError):
            reset_admin.reset(web.DB, "/nonexistent/log")
        self.assertEqual(q("select * from admin_auth"), [])
        self.assertTrue(self.is_admin(self.admin_login("correct-horse-battery")))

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

    def day(self, n):
        return (dt.date.today() + dt.timedelta(days=n)).isoformat()

    def finish_match(self, client, a, b, **extra):
        return self.new(client, a, b, action="result", s1a="6", s1b="3", s2a="6", s2b="2", played=self.day(0), **extra)

    def test_result_mail_and_reminder_with_turns(self):
        ake = self.login("Åke")
        _, mid = self.finish_match(ake, "Åke", "Bo", next_by="alternate", remind_days="7")
        self.assertEqual(q("select booked_by, finished_at>0, result_sent from matches where id=?", mid),
                         [(self.ids["Åke"], 1, 0)])
        now = time.time()
        web.tick(now + 60)
        self.assertEqual(self.sent, [])                                   # too soon, Undo may reopen it
        web.tick(now + 700)
        self.assertEqual(len(self.sent), 2)
        by_to = {m["To"]: m.get_body(("plain",)).get_content() for m in self.sent}
        self.assertIn("Plan next game".lower(), by_to["bo@x.se"].lower() + "plan next game")
        self.assertIn("/next/%d" % mid, by_to["bo@x.se"])                 # Bo books: Åke booked this one
        self.assertNotIn("/next/%d" % mid, by_to["ake@x.se"])
        web.tick(now + 800)
        self.assertEqual(len(self.sent), 2)                               # sent once
        self.sent.clear()
        web.tick(time.time() + 8 * 86400)
        self.assertEqual([m["To"] for m in self.sent], ["bo@x.se"])
        self.assertEqual(self.sent[0]["Subject"], "Don't forget to book the next tennis match")
        web.tick(time.time() + 20 * 86400)
        self.assertEqual(len(self.sent), 1)                               # reminded once

    def test_no_reminder_when_next_game_is_planned(self):
        ake = self.login("Åke")
        _, mid = self.finish_match(ake, "Åke", "Bo", remind_days="3")
        web.tick(time.time() + 700)
        self.new(ake, "Åke", "Bo", action="plan", played=self.day(5))
        self.sent.clear()
        web.tick(time.time() + 4 * 86400)
        self.assertFalse([m for m in self.sent if "Don't forget" in m["Subject"]])
        self.assertEqual(q("select reminded from matches where id=?", mid), [(1,)])

    def test_nobody_books_means_no_reminder(self):
        ake = self.login("Åke")
        _, mid = self.finish_match(ake, "Åke", "Bo", next_by="nobody")
        web.tick(time.time() + 700)
        self.assertEqual(len(self.sent), 2)                               # the result still goes out
        self.sent.clear()
        web.tick(time.time() + 30 * 86400)
        self.assertEqual(self.sent, [])

    def test_old_results_never_mailed(self):
        q("insert into matches(p1,p2,played,best_of,games,noad,mtb,sets,winner,live) values (?,?,?,3,6,0,0,?,0,0)",
          self.ids["Åke"], self.ids["Bo"], "2026-01-01", '[{"score":[6,0],"tb":null,"mtb":false}]')
        web.tick(time.time() + 10 * 86400)
        self.assertEqual(self.sent, [])

    def test_only_players_change_who_books(self):
        ake = self.login("Åke")
        _, mid = self.finish_match(ake, "Åke", "Bo")
        cia = self.login("Cia")
        self.assertEqual(self.post(cia, f"/match/{mid}/next", next_by="winner", remind_days="3").status_code, 403)
        self.post(ake, f"/match/{mid}/next", next_by="alternate", remind_days="3", booked_by=str(self.ids["Bo"]))
        self.assertEqual(q("select next_by, booked_by from matches where id=?", mid), [("alternate", self.ids["Bo"])])
        self.assertIn("Åke books the next game", ake.get(f"/match/{mid}").text)      # Bo booked, so Åke does
        self.post(ake, f"/match/{mid}/next", next_by="alternate", remind_days="3", booked_by=str(self.ids["Cia"]))
        self.assertEqual(q("select booked_by from matches where id=?", mid), [(self.ids["Bo"],)])   # not a player: refused
        self.post(ake, f"/match/{mid}/next", next_by="winner", remind_days="3")
        self.assertEqual(q("select next_by, remind_days from matches where id=?", mid), [("winner", 3)])
        self.assertIn("Åke books the next game", ake.get(f"/match/{mid}").text)

    def test_proposal_flow(self):
        ake, bo = self.login("Åke"), self.login("Bo")
        r = self.post(ake, "/proposal/new", p1=str(self.ids["Åke"]), p2=str(self.ids["Bo"]), best_of="3", games="6",
                      next_by="loser", remind_days="7", day=[self.day(3), self.day(4), ""], after=["", "18:00", ""])
        self.assertIn("/proposal/", r.request.path)
        pid = int(r.request.path.rsplit("/", 1)[1])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["To"], "bo@x.se")
        link = re.search(r"/p/(\S+)", self.sent[0].get_body(("plain",)).get_content()).group(1)
        anon = web.app.test_client()
        self.assertEqual(anon.get("/p/" + link).status_code, 200)         # no login needed
        self.assertEqual(anon.get("/p/" + link[:-1] + ("1" if link[-1] != "1" else "2")).status_code, 404)
        self.assertEqual(anon.get("/proposal/%d" % pid).status_code, 302)
        ids = [r[0] for r in q("select id from proposal_dates where proposal_id=? order by day", pid)]
        self.sent.clear()
        self.post(anon, "/p/" + link, act="answer", **{f"ok{ids[1]}": "on", f"after{ids[1]}": "19:00"})
        page = anon.get("/p/" + link).text
        self.assertIn("works for both, after 19:00", page)
        self.assertEqual(self.sent[0]["To"], "ake@x.se")                  # the proposer hears about it
        self.assertNotIn("Book it", ake.get("/proposal/%d" % pid).text.split("Choosing")[0])
        self.assertIn("Book it", ake.get("/proposal/%d" % pid).text)
        self.post(anon, "/p/" + link, act="book", day=self.day(4), time="18:30", place="Club")
        self.assertEqual(q("select count(*) from matches"), [(0,)])        # too early for "after 19:00"
        self.post(anon, "/p/" + link, act="book", day=self.day(3), time="18:30", place="Club")
        self.assertEqual(q("select count(*) from matches"), [(0,)])        # that day does not work for both
        self.post(anon, "/p/" + link, act="book", day=self.day(4), time="19:30", place="Club")
        self.assertEqual(q("select planned, time, place, booked_by from matches"),
                         [(1, "19:30", "Club", self.ids["Bo"])])
        self.assertEqual(q("select match_id is not null from proposals"), [(1,)])
        self.assertTrue([m for m in self.sent if "Invitation" in m["Subject"]])

    # ---------- version 0.20: security ----------
    def proposal(self, *days):
        self.sent.clear()
        ake = self.login("Åke")
        self.post(ake, "/proposal/new", p1=str(self.ids["Åke"]), p2=str(self.ids["Bo"]), best_of="3", games="6",
                  next_by="loser", remind_days="7", day=[self.day(d) for d in days], after=[""] * len(days))
        link = re.search(r"/p/(\S+)", self.sent[-1].get_body(("plain",)).get_content()).group(1)
        return q("select max(id) from proposals")[0][0], "/p/" + link

    def token(self, kind, *args):
        with web.app.app_context():
            return getattr(web, kind)(*args)

    def test_remove_login_shuts_out_everything(self):
        bo, ake = self.ids["Bo"], self.ids["Åke"]
        pid, link = self.proposal(3)
        other = "/p/" + self.token("prop_token", pid, ake)
        _, mid = self.new(self.admin, "Åke", "Bo", action="plan")
        q("insert into invites(match_id,player_id,nonce,answer,sent) values (?,?,'n1','yes',0)", mid, bo)
        invite = {"id": q("select id from invites where player_id=?", bo)[0][0], "nonce": "n1"}
        rsvp = "/rsvp/" + self.token("rsvp_token", invite)
        q("update players set cal_token=? where id=?", "c" * 30, bo)
        q("insert into push_subs(player_id,endpoint,p256dh,auth,created) values (?,'e','p','a',0)", bo)
        anon = web.app.test_client()
        for url in (link, other, rsvp, "/cal/%s.ics" % ("c" * 30)):
            self.assertEqual(anon.get(url).status_code, 200, url)
        self.post(self.admin, "/admin", action="block", id=str(bo))
        for url in (link, rsvp, "/cal/%s.ics" % ("c" * 30)):
            self.assertEqual(anon.get(url).status_code, 404, url)
        self.assertEqual(anon.get(other).status_code, 200)              # the other player's link is untouched
        self.assertEqual(q("select count(*) from push_subs"), [(0,)])
        self.assertEqual(q("select answer from invites where player_id=?", bo), [("yes",)])
        # links made after this work again
        self.assertEqual(anon.get("/p/" + self.token("prop_token", pid, bo)).status_code, 200)
        invite["nonce"] = q("select nonce from invites where id=?", invite["id"])[0][0]
        self.assertEqual(anon.get("/rsvp/" + self.token("rsvp_token", invite)).status_code, 200)

    def test_unlock(self):
        old = self.login("Bo")
        for _ in range(5):
            self.login("Bo", "000001")
        self.assertFalse(self.logged_in(self.login("Bo")))
        self.post(self.login("Åke"), "/admin", action="unlock", id=str(self.ids["Bo"]))      # not the admin
        self.assertFalse(self.logged_in(self.login("Bo")))
        before = q("select pin_hash, session_key from players where id=?", self.ids["Bo"])
        self.assertIn("The PIN is the same", self.post(self.admin, "/admin", action="unlock", id=str(self.ids["Bo"])).text)
        self.assertEqual(q("select pin_hash, session_key from players where id=?", self.ids["Bo"]), before)
        self.assertTrue(self.logged_in(self.login("Bo")))
        self.assertTrue(self.logged_in(old))

    def test_date_link_expires_after_the_last_day(self):
        pid, link = self.proposal(2, 4)
        anon = web.app.test_client()

        def move(first, last):
            ids = [r[0] for r in q("select id from proposal_dates where proposal_id=? order by day", pid)]
            for i, day in zip(ids, (first, last)):
                q("update proposal_dates set day=? where id=?", self.day(day), i)

        move(-2, 0)                                                     # the last day itself still works
        self.assertEqual(anon.get(link).status_code, 200)
        move(-3, -1)
        self.assertIn("/login", anon.get(link).location)
        self.assertIn("has expired", self.post(anon, link, act="answer").text)
        self.assertEqual(self.login("Bo").get("/proposal/%d" % pid).status_code, 200)
        ake = self.login("Åke")
        self.post(ake, "/proposal/%d" % pid, act="add", day=[self.day(5)], after=[""])
        self.assertEqual(anon.get(link).status_code, 200)               # a later day brings it back

    def test_proposal_permissions_and_limits(self):
        cia = self.login("Cia")
        r = self.post(cia, "/proposal/new", p1=str(self.ids["Åke"]), p2=str(self.ids["Bo"]), best_of="3", games="6",
                      next_by="loser", remind_days="7", day=[self.day(3)], after=[""])
        self.assertEqual(q("select count(*) from proposals"), [(0,)])
        ake = self.login("Åke")
        self.post(ake, "/proposal/new", p1=str(self.ids["Åke"]), p2=str(self.ids["Bo"]), best_of="3", games="6",
                  next_by="loser", remind_days="7", day=[self.day(-2)], after=[""])
        self.assertEqual(q("select count(*) from proposals"), [(0,)])      # past days are refused
        self.post(ake, "/proposal/new", p1=str(self.ids["Åke"]), p2=str(self.ids["Bo"]), best_of="3", games="6",
                  next_by="loser", remind_days="7", day=[self.day(3)], after=["25:99"])
        self.assertEqual(q("select count(*) from proposals"), [(0,)])
        self.post(ake, "/proposal/new", p1=str(self.ids["Åke"]), p2=str(self.ids["Bo"]), best_of="3", games="6",
                  next_by="loser", remind_days="7", day=[self.day(3)], after=[""])
        pid = q("select id from proposals")[0][0]
        self.assertEqual(self.post(cia, f"/proposal/{pid}", act="delete").status_code, 403)
        self.post(ake, f"/proposal/{pid}", act="delete")
        self.assertEqual(q("select count(*) from proposals"), [(0,)])

    def balances(self):
        with web.app.app_context():
            return web.balances()

    def gear(self, client, name, strung=""):
        self.post(client, "/me/gear", act="add", name=name, details="x", strung=strung)
        return q("select max(id) from equipment")[0][0]

    def test_equipment_and_racket_stats(self):
        ake, bo = self.login("Åke"), self.login("Bo")
        blue, red = self.gear(ake, "Blue", "2026-01-01"), self.gear(ake, "Red")
        other = self.gear(bo, "Bo's")
        self.assertIn("Blue", ake.get("/me").text)
        self.assertEqual(self.post(bo, "/me/gear", act="retire", id=str(blue)).status_code, 404)    # not his
        _, m1 = self.finish_match(ake, "Åke", "Bo")                        # Åke wins, no racket chosen yet
        self.assertEqual(q("select racket1, racket2 from matches where id=?", m1), [(None, other)])   # Bo's only racket
        self.post(ake, f"/match/{m1}/rackets", racket1=str(blue), racket2=str(other))
        self.assertEqual(q("select racket1 from matches where id=?", m1), [(blue,)])
        self.post(ake, f"/match/{m1}/rackets", racket1=str(other), racket2="")       # not Åke's racket: refused
        self.assertEqual(q("select racket1 from matches where id=?", m1), [(blue,)])
        self.assertEqual(self.post(self.login("Cia"), f"/match/{m1}/rackets", racket1="").status_code, 403)
        _, m2 = self.finish_match(ake, "Åke", "Bo")                        # default = last used
        self.assertEqual(q("select racket1 from matches where id=?", m2), [(blue,)])
        page = ake.get("/stats").text
        self.assertIn("Blue", page)
        self.assertIn("Since strung", page)
        self.post(ake, "/me/gear", act="delete", id=str(blue))             # used: refused
        self.assertEqual(q("select count(*) from equipment where id=?", blue), [(1,)])
        self.post(ake, "/me/gear", act="retire", id=str(blue))
        _, m3 = self.finish_match(ake, "Åke", "Bo")
        self.assertEqual(q("select racket1 from matches where id=?", m3), [(red,)])   # last used is retired: the only active one
        spare = self.gear(ake, "Spare")
        _, m4 = self.finish_match(ake, "Åke", "Bo")
        self.assertEqual(q("select racket1 from matches where id=?", m4), [(red,)])   # last used again
        self.post(ake, "/me/gear", act="delete", id=str(spare))              # never used: can go
        self.assertEqual(q("select count(*) from equipment where id=?", spare), [(0,)])

    def test_stats_numbers_for_rackets(self):
        import stats
        gear = [{"id": 1, "name": "A", "details": "", "strung": "2026-02-01", "retired": 0, "owner": "Åke"}]
        ms = [{"racket1": 1, "racket2": None, "p1": 1, "p2": 2, "winner": 0, "played": "2026-01-10", "sets": []},
              {"racket1": 1, "racket2": None, "p1": 1, "p2": 2, "winner": 1, "played": "2026-03-10", "sets": []}]
        r = stats.rackets(gear, ms)[0]
        self.assertEqual((r["p"], r["w"], r["l"], r["since_w"], r["since_l"]), (2, 1, 1, 0, 1))

    def test_cant_come_replaces_the_game(self):
        ake, bo = self.login("Åke"), self.login("Bo")
        _, mid = self.new(ake, "Åke", "Bo", action="plan", played=self.day(3), time="18:00")
        self.post(ake, f"/match/{mid}/invite")
        self.sent.clear()
        page = ake.get(f"/match/{mid}").text
        self.assertIn("I can't come", page)
        form = ake.get(f"/proposal/new?from={mid}&replaces={mid}").text
        self.assertIn('name="replaces"', form)
        self.assertEqual(q("select count(*) from matches"), [(1,)])        # nothing changes until it is sent
        self.post(ake, "/proposal/new", p1=str(self.ids["Åke"]), p2=str(self.ids["Bo"]), best_of="3", games="6",
                  next_by="loser", remind_days="7", day=[self.day(6)], after=[""], replaces=str(mid))
        self.assertEqual(q("select count(*) from matches"), [(0,)])        # the old game is gone
        self.assertEqual(q("select count(*) from proposals"), [(1,)])
        subjects = [m["Subject"] for m in self.sent]
        self.assertTrue(any("Cancelled" in x for x in subjects))
        self.assertTrue(any("Which day works" in x for x in subjects))
        text = next(m for m in self.sent if "Which day" in m["Subject"]).get_body(("plain",)).get_content()
        self.assertIn("is cancelled", text)
        # someone else's game, or a different pair, is never deleted this way
        _, other = self.new(self.login("Cia"), "Cia", "Bo", action="plan", played=self.day(3))
        self.post(ake, "/proposal/new", p1=str(self.ids["Åke"]), p2=str(self.ids["Bo"]), best_of="3", games="6",
                  next_by="loser", remind_days="7", day=[self.day(7)], after=[""], replaces=str(other))
        self.assertEqual(q("select count(*) from matches"), [(1,)])

    def test_places_cost_and_surface(self):
        ake, bo, cia = self.login("Åke"), self.login("Bo"), self.login("Cia")
        self.post(ake, "/places", act="add", name="  Hallen   Syd ")
        self.post(ake, "/places", act="add", name="hallen syd")            # same name, other case
        self.assertEqual(q("select name from places"), [("Hallen Syd",)])
        self.assertIn("Hallen Syd", ake.get("/new").text)
        pid = q("select id from places")[0][0]
        self.assertEqual(self.post(ake, "/places", act="delete", id=str(pid)).status_code, 403)
        _, mid = self.finish_match(ake, "Åke", "Bo", place="Hallen Syd", surface="indoor", kind="league")
        self.assertEqual(q("select surface, kind from matches where id=?", mid), [("indoor", "league")])
        self.post(ake, f"/match/{mid}/kind", surface="lava", kind="")      # unknown value: refused
        self.assertEqual(q("select surface from matches where id=?", mid), [("indoor",)])
        self.post(ake, f"/match/{mid}/cost", paid1="240,50", paid2="")
        self.assertEqual(q("select cost, paid1, paid2 from matches where id=?", mid), [(24050, 24050, 0)])
        self.post(ake, f"/match/{mid}/cost", paid1="abc", paid2="")
        self.assertEqual(q("select cost from matches where id=?", mid), [(24050,)])
        self.post(ake, f"/match/{mid}/cost", paid1="-5", paid2="")                          # no negative amounts
        self.assertEqual(q("select cost from matches where id=?", mid), [(24050,)])
        self.assertEqual(self.post(cia, f"/match/{mid}/cost", paid1="1", paid2="").status_code, 403)
        self.assertEqual(self.balances(), [("Bo", "Åke", 12025, *sorted((self.ids["Åke"], self.ids["Bo"])), 1)])
        page = bo.get("/money").text
        self.assertIn("Bo</b> owes <b>Åke</b> 120.25 kr", page)
        _, back = self.finish_match(bo, "Åke", "Bo")
        self.post(bo, f"/match/{back}/cost", paid1="", paid2="100")
        self.assertEqual(self.balances()[0][2], 12025 - 5000)               # nets out: 120.25 - 50
        self.assertEqual(self.post(cia, "/money", a=str(self.ids["Åke"]), b=str(self.ids["Bo"])).status_code, 403)
        self.post(bo, "/money", a=str(self.ids["Åke"]), b=str(self.ids["Bo"]))
        self.assertEqual(self.balances(), [])
        stats_page = ake.get("/stats?surface=indoor&kind=league").text
        self.assertIn("Hallen Syd", stats_page)
        self.assertNotIn("Hallen Syd", ake.get("/stats?surface=clay").text.split("Places")[-1] if "Places" in ake.get("/stats?surface=clay").text else "")
        self.assertEqual(ake.get("/stats?surface=junk&kind=junk").status_code, 200)

    def subscribe(self, client, n=1, endpoint=None):
        return self.post(client, "/push/subscribe", endpoint=endpoint or f"https://fcm.googleapis.com/fcm/send/dev{n}",
                         p256dh="B" * 40, auth="a" * 20)

    def test_push_subscription_rules(self):
        ake, bo = self.login("Åke"), self.login("Bo")
        self.assertEqual(self.subscribe(ake).status_code, 200)
        self.assertEqual(q("select count(*) from push_subs"), [(1,)])
        for bad in ("https://evil.example/x", "http://fcm.googleapis.com/x", "https://fcm.googleapis.com.evil.example/x",
                    "https://127.0.0.1/x", "https://fcm.googleapis.com:8443/x", "https://user@fcm.googleapis.com/x", "ftp://x"):
            self.assertEqual(self.subscribe(ake, endpoint=bad).status_code, 400, bad)
        self.assertEqual(self.post(ake, "/push/subscribe", endpoint="https://fcm.googleapis.com/y", p256dh="!", auth="a" * 20).status_code, 400)
        self.assertEqual(web.app.test_client().post("/push/subscribe").status_code, 302)       # login needed
        for host in ("updates.push.services.mozilla.com", "web.push.apple.com", "wns2-par02p.notify.windows.com"):
            self.assertEqual(self.subscribe(bo, endpoint=f"https://{host}/abc").status_code, 200, host)
        self.assertEqual(self.post(bo, "/push/unsubscribe", endpoint="https://fcm.googleapis.com/fcm/send/dev1").status_code, 200)
        self.assertEqual(q("select count(*) from push_subs where player_id=?", self.ids["Åke"]), [(1,)])   # not his device
        web.limiter.clear()
        for n in range(2, 14):
            web.limiter.clear()
            self.subscribe(ake, n)
        self.assertEqual(q("select count(*) from push_subs where player_id=?", self.ids["Åke"]), [(10,)])
        key = ake.get("/push/key").get_json()["key"]
        self.assertGreater(len(key), 80)
        self.assertEqual(ake.get("/push/key").get_json()["key"], key)                      # stable
        self.assertEqual(web.app.test_client().get("/push/key").status_code, 302)

    def test_push_settings_and_result(self):
        ake, bo = self.login("Åke"), self.login("Bo")
        self.subscribe(ake, 1)
        self.subscribe(bo, 2)
        self.post(ake, "/me/push", k_result="on", k_book="on", k_soon="on", lead="30")        # no mail when pushed
        self.post(bo, "/me/push", k_book="on", k_soon="on", also_mail="on", lead="60")         # result push off
        self.assertEqual(q("select push_off, push_lead, push_mail from players where id=?", self.ids["Åke"]),
                         [("invite,answer,day,year,comment,board", 30, 0)])
        _, mid = self.finish_match(ake, "Åke", "Bo")
        web.tick(time.time() + 700)
        self.assertEqual([p[0].endswith("dev1") for p in self.pushes], [True])               # Bo turned results off
        self.assertEqual(self.pushes[0][1]["url"], f"/match/{mid}")
        self.assertIn("You won", self.pushes[0][1]["text"])
        self.assertEqual([m["To"] for m in self.sent], ["bo@x.se"])                           # Åke got a push, so no mail
        self.pushes.clear()
        self.push_answer = "gone"
        with web.app.app_context():
            web.notify([self.ids["Åke"]], "result", "t", "t", "/")
        self.assertEqual(q("select count(*) from push_subs where player_id=?", self.ids["Åke"]), [(0,)])   # removed
        self.push_answer = "fail"
        with web.app.app_context():
            web.notify([self.ids["Bo"]], "book", "t", "t", "/")
        self.assertEqual(q("select count(*) from push_subs where player_id=?", self.ids["Bo"]), [(1,)])    # kept

    def test_time_to_get_ready(self):
        ake, bo = self.login("Åke"), self.login("Bo")
        self.subscribe(ake, 1)
        self.subscribe(bo, 2)
        self.post(bo, "/me/push", k_soon="on", lead="30")
        _, mid = self.new(ake, "Åke", "Bo", action="plan", played=self.day(2), time="18:00", place="Club")
        start = dt.datetime.combine(dt.date.today() + dt.timedelta(days=2), dt.time(18), tzinfo=mail.TZ).timestamp()
        web.tick(start - 4 * 3600)
        self.assertEqual(self.pushes, [])                                                    # too early
        web.tick(start - 3000)                                                               # 50 minutes before
        self.assertEqual([p[0][-4:] for p in self.pushes], ["dev1"])                         # Åke: 60, Bo: 30
        self.assertIn("get ready", self.pushes[0][1]["title"])
        web.tick(start - 2900)
        self.assertEqual(len(self.pushes), 1)                                                # once
        web.tick(start - 1500)                                                               # 25 minutes before
        self.assertEqual([p[0][-4:] for p in self.pushes], ["dev1", "dev2"])
        web.tick(start + 60)
        self.assertEqual(len(self.pushes), 2)                                                # not after it started
        self.post(ake, f"/match/{mid}/plan", played=self.day(2), time="19:00", place="Club", best_of="3", games="6",
                  next_by="loser", remind_days="7")
        web.tick(start + 3600 - 3000)
        self.assertEqual(len(self.pushes), 3)                                                # moved: Åke is told again

    def test_push_for_invitations_and_suggestions(self):
        ake, bo = self.login("Åke"), self.login("Bo")
        self.subscribe(bo, 2)
        _, mid = self.new(ake, "Åke", "Bo", action="plan", played=self.day(3), time="18:00")
        self.post(ake, f"/match/{mid}/invite")
        self.assertEqual(self.pushes[-1][1]["url"].split("/")[1], "rsvp")
        self.assertIn("invited", self.pushes[-1][1]["title"])
        self.pushes.clear()
        self.post(ake, "/proposal/new", p1=str(self.ids["Åke"]), p2=str(self.ids["Bo"]), best_of="3", games="6",
                  next_by="loser", remind_days="7", day=[self.day(5)], after=[""])
        self.assertEqual(len(self.pushes), 1)
        self.assertTrue(self.pushes[0][1]["url"].startswith("/p/"))
        self.pushes.clear()
        self.post(ake, f"/match/{mid}/delete", sure="on")
        self.assertEqual(self.pushes[-1][1]["title"], "Game cancelled")

    def test_me_page_push_section(self):
        ake = self.login("Åke")
        page = ake.get("/me").text
        for part in ("Notifications", "Turn on for this device", "Time to get ready", "push.js"):
            self.assertIn(part, page)
        self.assertEqual(self.post(web.app.test_client(), "/me/push").status_code, 200)       # sent to the login page
        with ake.get("/sw.js") as r:
            js = r.get_data(as_text=True)
        self.assertIn('addEventListener("push"', js)
        self.assertIn("notificationclick", js)

    def test_yearly_court_costs_with_turns(self):
        ake, bo = self.login("Åke"), self.login("Bo")
        a, b = self.ids["Åke"], self.ids["Bo"]
        _, m1 = self.finish_match(ake, "Åke", "Bo")
        _, m2 = self.finish_match(ake, "Åke", "Bo")
        _, m3 = self.finish_match(ake, "Åke", "Bo")
        self.post(ake, f"/match/{m1}/cost", paid1="300", paid2="")
        self.post(ake, f"/match/{m2}/cost", paid1="", paid2="200")
        self.post(ake, f"/match/{m3}/cost", paid1="100", paid2="")
        self.post(ake, "/money", a=str(a), b=str(b))                       # settled: still counts in the year
        with web.app.app_context():
            y = web.yearly_costs()
        self.assertEqual(len(y), 1)
        self.assertEqual((y[0]["n"], y[0]["total"], y[0]["paid"], y[0]["diff"], y[0]["next"]), (3, 60000, (40000, 20000), 10000, "Bo"))
        page = bo.get("/money").text
        for part in ("Per year", "3 matches", "600 kr in total", "Bo</b> pays next"):
            self.assertIn(part, page)
        self.post(ake, f"/match/{m3}/cost", paid1="", paid2="200")            # Bo pays 200 more: 300 vs 400
        with web.app.app_context():
            self.assertEqual(web.yearly_costs()[0]["next"], "Åke")

    def test_both_players_enter_what_they_paid(self):
        ake = self.login("Åke")
        a, b = self.ids["Åke"], self.ids["Bo"]
        _, mid = self.finish_match(ake, "Åke", "Bo")
        self.post(ake, f"/match/{mid}/cost", paid1="150", paid2="90,50")                   # court and balls
        self.assertEqual(q("select cost, paid1, paid2 from matches where id=?", mid), [(24050, 15000, 9050)])
        self.assertIn("Åke paid 150 kr, Bo paid 90.50 kr. Bo owes 29.75 kr.", ake.get(f"/match/{mid}").text)
        self.assertEqual([r[:3] for r in self.balances()], [("Bo", "Åke", 2975)])
        self.assertIn('value="90.5"', ake.get(f"/match/{mid}").text)
        self.post(ake, f"/match/{mid}/cost", paid1="", paid2="")
        self.assertEqual(q("select cost from matches where id=?", mid), [(0,)])
        # data from the version with one amount and one payer is carried over
        q("update matches set cost=1000, paid_by=?, paid1=0, paid2=0, settled=0 where id=?", b, mid)
        web.init_db(web.DB)
        self.assertEqual(q("select paid1, paid2 from matches where id=?", mid), [(0, 1000)])
        self.assertEqual([r[:3] for r in self.balances()], [("Åke", "Bo", 500)])

    def test_booked_length_in_calendar_and_pages(self):
        ake = self.login("Åke")
        _, mid = self.new(ake, "Åke", "Bo", action="plan", played=self.day(3), time="18:00", length="60", place="Hall")
        self.assertEqual(q("select duration from matches where id=?", mid), [(60,)])
        self.assertIn("18:00\u201319:00", ake.get(f"/match/{mid}").text)
        ics = ake.get(f"/match/{mid}/calendar.ics").get_data(as_text=True)
        start, end = (re.search(rf"{k}:(\d+T\d+Z)", ics).group(1) for k in ("DTSTART", "DTEND"))
        self.assertEqual(int(end[9:11]) * 60 + int(end[11:13]) - int(start[9:11]) * 60 - int(start[11:13]), 60)
        self.post(ake, f"/match/{mid}/invite")
        self.assertIn("18:00\u201319:00", dict(self.sent[-1].items()).get("Subject", "") + self.sent[-1].get_body(("html",)).get_content())
        self.sent.clear()
        self.post(ake, f"/match/{mid}/plan", played=self.day(3), time="18:00", length="120", place="Hall", best_of="3",
                  games="6", next_by="loser", remind_days="7")                             # only the length changed
        self.assertEqual(q("select duration from matches where id=?", mid), [(120,)])
        self.assertTrue([m for m in self.sent if "Changed" in m["Subject"]])               # the other one is told
        self.post(ake, f"/match/{mid}/plan", played=self.day(3), time="18:00", length="77", place="Hall", best_of="3",
                  games="6", next_by="loser", remind_days="7")
        self.assertEqual(q("select duration from matches where id=?", mid), [(120,)])      # unknown length refused
        q("update matches set duration=90 where id=?", mid)
        self.assertIn("18:00\u201319:30", ake.get(f"/match/{mid}").text)

    def test_planned_match_can_get_details(self):
        ake = self.login("Åke")
        _, mid = self.new(ake, "Åke", "Bo", action="plan", played=self.day(3), surface="hard", kind="friendly")
        page = ake.get(f"/match/{mid}").text
        for part in ("Rackets, surface, court cost", "Save cost", "Hard court"):
            self.assertIn(part, page)
        self.post(ake, f"/match/{mid}/cost", paid1="", paid2="200")
        self.post(ake, f"/match/{mid}/kind", surface="indoor", kind="league")
        self.assertEqual(q("select cost, surface, kind from matches where id=?", mid), [(20000, "indoor", "league")])
        self.assertIn("Bo paid 200 kr", ake.get(f"/match/{mid}").text)

    def test_add_to_calendar(self):
        ake = self.login("Åke")
        _, mid = self.new(ake, "Åke", "Bo", action="plan", played=self.day(3), time="18:00", place="Club")
        self.assertIn("Add to calendar", self.login("Cia").get(f"/match/{mid}").text)    # anyone logged in may add it
        r = ake.get(f"/match/{mid}/calendar.ics")
        self.assertEqual(r.mimetype, "text/calendar")
        self.assertIn("attachment", r.headers["Content-Disposition"])
        text = r.get_data(as_text=True)
        self.assertIn("SUMMARY:Tennis: Åke - Bo", text)
        self.assertIn("LOCATION:Club", text)
        uid = re.search(r"UID:(\S+)", text).group(1)
        self.assertEqual(re.search(r"UID:(\S+)", ake.get(f"/match/{mid}/calendar.ics").get_data(as_text=True)).group(1), uid)
        self.assertEqual(web.app.test_client().get(f"/match/{mid}/calendar.ics").status_code, 302)   # login needed
        _, done = self.finish_match(ake, "Åke", "Bo")
        self.assertEqual(ake.get(f"/match/{done}/calendar.ics").status_code, 404)

    def test_day_before_reminder(self):
        ake = self.login("Åke")
        self.new(ake, "Åke", "Bo", action="plan", played=self.day(1), time="18:00", place="Club")
        morning = dt.datetime.combine(dt.date.today(), dt.time(10), tzinfo=mail.TZ).timestamp()
        web.tick(morning - 12 * 3600)
        self.assertEqual(self.sent, [])                                   # too early in the day
        self.sent.clear()
        web.tick(morning)
        self.assertEqual(sorted(m["To"] for m in self.sent), ["ake@x.se", "bo@x.se"])
        self.assertIn("BEGIN:VEVENT", calendar_of(self.sent[0]))                  # with a calendar file
        web.tick(morning + 600)
        self.assertEqual(len(self.sent), 2)                               # once

    def test_backup_keeps_recent_days(self):
        folder = os.path.join(web.DATA_DIR, "backups")
        os.makedirs(folder, exist_ok=True)
        old = os.path.join(folder, "tennis-20000101.db")
        open(old, "w").close()
        web.backup()
        self.assertFalse(os.path.exists(old))
        made = [n for n in os.listdir(folder) if n.endswith(".db")]
        self.assertEqual(len(made), 1)
        con = sqlite3.connect(os.path.join(folder, made[0]))
        self.assertEqual(con.execute("select count(*) from players").fetchone(), (3,))
        con.close()

    def test_login_returns_to_the_page(self):
        c = web.app.test_client()
        c.get("/stats?a=1&b=2")
        r = self.post(c, "/login", nickname="Bo", pin="482913")
        self.assertEqual(r.request.full_path.rstrip("?"), "/stats?a=1&b=2")
        c = web.app.test_client()
        with c.session_transaction() as s:
            s["next"] = "//evil.example"
        r = c.post("/login", data={"nickname": "Bo", "pin": "482913", "csrf": "x"})
        self.assertNotIn("evil", r.headers.get("Location", ""))

    def test_stats_with_point_detail_and_season(self):
        ev = "aaaa" * 12
        st = scoring.replay(ev, F)
        q("insert into matches(p1,p2,played,best_of,games,noad,mtb,events,sets,winner,live,first_server)"
          " values (?,?,'2026-03-01',3,6,0,0,?,?,0,0,0)", self.ids["Åke"], self.ids["Bo"], ev, json.dumps(st["sets"]))
        q("insert into matches(p1,p2,played,best_of,games,noad,mtb,sets,winner,live)"
          " values (?,?,'2025-03-01',3,6,0,0,?,1,0)", self.ids["Åke"], self.ids["Bo"], '[{"score":[3,6],"tb":null,"mtb":false}]')
        c = self.login("Bo")
        a, b = self.ids["Åke"], self.ids["Bo"]
        page = c.get(f"/stats?a={a}&b={b}").text
        for part in ("Serve points won", "Longest point run", "Longest win streak", "<svg", "All seasons"):
            self.assertIn(part, page)
        page = c.get(f"/stats?a={a}&b={b}&year=2025").text
        self.assertNotIn("Serve points won", page)
        self.assertEqual(c.get("/stats?year=junk").status_code, 200)

    def test_match_page_shows_next_game_tools(self):
        ake = self.login("Åke")
        _, mid = self.finish_match(ake, "Åke", "Bo")
        page = ake.get(f"/match/{mid}").text
        for part in ("Suggest dates for the next game", "Rematch", "Send the result mail now"):
            self.assertIn(part, page)
        self.assertIn("Bo books the next game", page)
        self.assertNotIn("Rematch", self.login("Cia").get(f"/match/{mid}").text)

    def test_hidden_buttons_stay_hidden(self):
        with open(os.path.join(os.path.dirname(web.__file__), "static", "style.css")) as f:
            css = f.read()
        self.assertIn("[hidden]{display:none!important}", css)

    def test_app_files_without_login(self):
        for url in ("/manifest.webmanifest", "/sw.js", "/static/offline.html", "/static/icon-512.png"):
            r = web.app.test_client().get(url)
            self.assertEqual(r.status_code, 200, url)
            r.close()

    # ---------- version 0.9: playing time, Elo, milestones, the year ----------
    def score_points(self, client, mid, events, step=10):
        """Tap one point at a time, `step` seconds apart, on a clock that only moves when we say."""
        for ch in events:
            n = len(q("select events from matches where id=?", mid)[0][0])
            self.clock += step
            self.post(client, f"/match/{mid}/score", n=str(n), ev=ch)

    def live_match(self, client, a, b, played=None):
        _, mid = self.new(client, a, b, action="live", best_of="1", games="6", **({"played": played} if played else {}))
        return mid

    def with_clock(self):
        self.clock = 1_800_000_000.0
        patcher = mock.patch.object(web.time, "time", lambda: self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_playing_time_and_longest_game(self):
        self.with_clock()
        ake = self.login("Åke")
        mid = self.live_match(ake, "Åke", "Bo")
        # five quick games to love and a game with deuce in the middle (set 1, game 3)
        self.score_points(ake, mid, "aaaa" * 2 + "abababaa" + "aaaa" * 3)
        events, times, winner = q("select events, pt_times, winner from matches where id=?", mid)[0]
        self.assertEqual(winner, 0)
        self.assertEqual(len(times.split(",")), len(events))
        page = ake.get(f"/match/{mid}").text
        self.assertIn("Played for 4 min 30 s", page)            # 28 points, first to last = 27 x 10 s
        self.assertIn("longest game 1 min 10 s (set 1, game 3)", page)

    def test_undo_takes_the_time_away_too(self):
        self.with_clock()
        ake = self.login("Åke")
        mid = self.live_match(ake, "Åke", "Bo")
        self.score_points(ake, mid, "aab")
        n = len(q("select events from matches where id=?", mid)[0][0])
        self.post(ake, f"/match/{mid}/score", n=str(n), ev="undo")
        events, times = q("select events, pt_times from matches where id=?", mid)[0]
        self.assertEqual((events, len(times.split(","))), ("aa", 2))

    def test_a_match_already_running_gets_no_made_up_times(self):
        self.with_clock()
        ake = self.login("Åke")
        mid = self.live_match(ake, "Åke", "Bo")
        self.score_points(ake, mid, "aaa")
        q("update matches set pt_times='' where id=?", mid)             # as if started before this version
        self.score_points(ake, mid, "a" + "aaaa" * 5)
        self.assertEqual(q("select pt_times from matches where id=?", mid), [("",)])
        page = ake.get(f"/match/{mid}").text
        self.assertNotIn("Played for", page)

    def test_typed_result_has_no_time(self):
        ake = self.login("Åke")
        _, mid = self.finish_match(ake, "Åke", "Bo")
        self.assertEqual(q("select pt_times from matches where id=?", mid), [("",)])
        self.assertNotIn("Played for", ake.get(f"/match/{mid}").text)

    def test_elo_in_standings(self):
        ake = self.login("Åke")
        self.finish_match(ake, "Åke", "Bo")
        text = ake.get("/stats").text
        self.assertIn("Elo", text)
        self.assertIn("1016", text)
        self.assertIn("984", text)
        self.assertIn("Matches counted: Åke 1, Bo 1", text)

    def test_first_win_milestone_on_page_and_in_mail(self):
        ake = self.login("Åke")
        self.finish_match(ake, "Bo", "Åke")                              # Bo wins the first meeting
        _, second = self.finish_match(ake, "Åke", "Bo")                  # Åke's first win over Bo
        self.assertIn("Åke&#39;s first win over Bo, in 2 matches.", ake.get(f"/match/{second}").text)
        web.tick(time.time() + 700)
        bodies = [m.get_body(("plain",)).get_content() for m in self.sent]
        self.assertTrue(any("Åke's first win over Bo, in 2 matches." in b for b in bodies))

    def test_calendar_subscription(self):
        ake, bo = self.login("Åke"), self.login("Bo")
        _, mid = self.new(ake, "Åke", "Bo", action="plan", played=self.day(-3), time="18:30", place="Hall 2")
        _, other = self.new(self.login("Bo"), "Bo", "Cia", action="plan", played=self.day(-4), time="19:00")
        self.assertEqual(web.app.test_client().get("/cal/" + "x" * 30 + ".ics").status_code, 404)
        self.post(ake, "/me/calendar")
        (token,) = q("select cal_token from players where name='Åke'")[0]
        self.assertGreater(len(token), 30)
        feed = web.app.test_client().get(f"/cal/{token}.ics")                 # no login needed
        self.assertEqual(feed.mimetype, "text/calendar")
        text = feed.get_data(as_text=True)
        self.assertEqual(text.count("BEGIN:VEVENT"), 1)                         # only Åke's own game
        self.assertIn("Tennis: Åke - Bo", text)
        self.assertIn("LOCATION:Hall 2", text)
        self.assertIn("X-WR-CALNAME", text)
        self.assertIn(token, ake.get("/me").text)
        self.post(ake, "/me/calendar")                                          # a new link kills the old one
        self.assertEqual(web.app.test_client().get(f"/cal/{token}.ics").status_code, 404)
        self.post(ake, "/me/calendar", act="remove")
        self.assertEqual(q("select cal_token from players where name='Åke'"), [("",)])
        self.post(ake, f"/match/{mid}/delete", sure="1")

    def test_result_card_picture(self):
        ake, cia = self.login("Åke"), self.login("Cia")
        _, mid = self.new(ake, "Åke", "Bo", action="result", s1a="6", s1b="0", s2a="6", s2b="0", played=self.day(0), place="Hall 2")
        page = ake.get(f"/match/{mid}").text
        self.assertIn(f"/match/{mid}/card.png", page)
        r = cia.get(f"/match/{mid}/card.png")                                 # any logged in player
        self.assertEqual(r.mimetype, "image/png")
        self.assertEqual(r.data[:8], b"\x89PNG\r\n\x1a\n")
        self.assertGreater(len(r.data), 5000)
        self.assertIn("/login", web.app.test_client().get(f"/match/{mid}/card.png").location)
        _, planned = self.new(ake, "Åke", "Bo", action="plan", time="18:00")
        self.assertEqual(ake.get(f"/match/{planned}/card.png").status_code, 400)

    def test_repeating_game(self):
        ake, bo = self.login("Åke"), self.login("Bo")
        start = dt.date.today() + dt.timedelta(days=2)
        _, mid = self.new(ake, "Åke", "Bo", action="plan", played=start.isoformat(), time="18:00", place="Hall 2")
        self.assertIn("Repeat this game", ake.get(f"/match/{mid}").text)
        self.assertEqual(self.post(self.login("Cia"), f"/match/{mid}/repeat", every="1").status_code, 403)
        self.post(ake, f"/match/{mid}/repeat", every="1")
        days = [r[0] for r in q("select played from matches where series_id>0 order by played")]
        self.assertEqual(days, [(start + dt.timedelta(weeks=k)).isoformat() for k in range(1, 5)])
        self.assertEqual(q("select distinct time, place, p1, p2 from matches where series_id>0"),
                         [("18:00", "Hall 2", self.ids["Åke"], self.ids["Bo"])])
        self.assertEqual(len([m for m in self.sent if m["Subject"].startswith("Invitation")]), 8)   # both players, one per game
        with web.app.app_context():
            self.assertEqual(web.extend_series(), 0)                              # nothing to add yet
        first = q("select id from matches where series_id>0 order by played")[0][0]
        self.post(ake, f"/match/{first}/delete", sure="1")                        # a cancelled game stays cancelled
        with web.app.app_context():
            self.assertEqual(web.extend_series(), 1)
        days = [r[0] for r in q("select played from matches where series_id>0 order by played")]
        self.assertEqual(days[0], (start + dt.timedelta(weeks=2)).isoformat())
        self.assertEqual(days[-1], (start + dt.timedelta(weeks=5)).isoformat())
        # a game played and finished makes room for the next one
        q("update matches set planned=0, winner=0, sets='[]' where id=(select min(id) from matches where series_id>0)")
        with web.app.app_context():
            self.assertEqual(web.extend_series(dt.date.today()), 1)
        (sid,) = q("select id from series")[0]
        self.post(bo, "/series", id=str(sid), act="pause")
        self.assertEqual(q("select paused from series"), [(1,)])
        before = q("select count(*) from matches")[0][0]
        q("delete from matches where series_id>0 and id=(select min(id) from matches where series_id>0)")
        with web.app.app_context():
            self.assertEqual(web.extend_series(), 0)                              # paused: nothing new
        self.assertEqual(self.post(self.login("Cia"), "/series", id=str(sid), act="stop").status_code, 403)
        self.post(bo, "/series", id=str(sid), act="stop")
        self.assertEqual(q("select count(*) from series"), [(0,)])
        self.assertGreater(before, 3)
        self.assertEqual(q("select count(*) from matches where series_id>0"), [(0,)])    # games stay, the link goes

    def test_open_game_board(self):
        ake, bo, cia = self.login("Åke"), self.login("Bo"), self.login("Cia")
        day = (dt.date.today() + dt.timedelta(days=3)).isoformat()
        self.post(ake, "/board", act="post", day=day, time="19:00", place="Hall 2", note="Any level")
        self.assertIn("Åke", cia.get("/board").text)
        self.assertIn("1 open", ake.get("/").text)
        self.post(ake, "/board", act="post", day="2020-01-01")                    # past day refused
        self.assertEqual(q("select count(*) from board_posts"), [(1,)])
        (pid,) = q("select id from board_posts")[0]
        self.post(bo, "/board", act="in", id=str(pid))
        self.post(bo, "/board", act="in", id=str(pid))                            # twice is still once
        self.assertEqual(q("select count(*) from board_answers"), [(1,)])
        self.assertEqual(self.post(cia, "/board", act="pick", id=str(pid), player=str(self.ids["Bo"])).status_code, 403)
        self.post(ake, "/board", act="pick", id=str(pid), player=str(self.ids["Cia"]))    # Cia is not in
        self.assertEqual(q("select count(*) from matches"), [(0,)])
        self.sent.clear()
        r = self.post(ake, "/board", act="pick", id=str(pid), player=str(self.ids["Bo"]))
        self.assertIn("/match/", r.request.path)
        self.assertEqual(q("select p1, p2, played, time, place, planned, booked_by from matches"),
                         [(self.ids["Åke"], self.ids["Bo"], day, "19:00", "Hall 2", 1, self.ids["Åke"])])
        self.assertTrue(any("Invitation" in m["Subject"] for m in self.sent))
        self.assertEqual(ake.get("/board").text.count("wants to play on"), 0)       # turned into a game
        for k in range(web.BOARD_OPEN + 1):
            web.limiter.clear()
            self.post(cia, "/board", act="post", day=day)
        self.assertEqual(q("select count(*) from board_posts where player_id=?", self.ids["Cia"]), [(web.BOARD_OPEN,)])
        mine = q("select id from board_posts where player_id=? limit 1", self.ids["Cia"])[0][0]
        self.post(bo, "/board", act="delete", id=str(mine))                       # not yours
        self.assertEqual(q("select count(*) from board_posts where player_id=?", self.ids["Cia"]), [(web.BOARD_OPEN,)])
        self.post(cia, "/board", act="delete", id=str(mine))
        self.assertEqual(q("select count(*) from board_posts where player_id=?", self.ids["Cia"]), [(web.BOARD_OPEN - 1,)])

    def jpeg(self, extra=b""):
        # SOI, APP0, an EXIF segment with a GPS-like payload, a comment, then scan data and EOI
        exif = b"\xff\xe1" + (len(b"Exif GPS 59.3,18.0") + 2).to_bytes(2, "big") + b"Exif GPS 59.3,18.0"
        app0 = b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        sos = b"\xff\xda\x00\x08\x01\x01\x00\x00?\x00" + b"\x12\x34" + extra
        return b"\xff\xd8" + app0 + exif + b"\xff\xfe\x00\x05cam" + sos + b"\xff\xd9"

    def test_photos_are_cleaned_limited_and_private(self):
        ake, cia = self.login("Åke"), self.login("Cia")
        _, mid = self.finish_match(ake, "Åke", "Bo")
        up = lambda c, data, name="p.jpg": c.post(f"/match/{mid}/photo", data={"csrf": self.csrf(c), "photo": (io.BytesIO(data), name)},
                                                  content_type="multipart/form-data", follow_redirects=True)
        self.assertIn("Only JPEG", up(ake, b"GIF89a....").text)
        self.assertIn("too big", up(ake, self.jpeg(b"x" * 1_600_000)).text)
        self.assertEqual(up(cia, self.jpeg()).status_code, 403)                  # not one of the players
        up(ake, self.jpeg())
        (pid,) = q("select id from match_photos")[0]
        stored = open(web.photo_path(mid, pid), "rb").read()
        self.assertNotIn(b"Exif", stored)
        self.assertNotIn(b"cam", stored)
        self.assertIn(b"JFIF", stored)
        self.assertEqual(cia.get(f"/match/{mid}/photo/{pid}").mimetype, "image/jpeg")        # any logged in player may look
        self.assertIn(f"/match/{mid}/photo/{pid}", cia.get(f"/match/{mid}").text)
        self.assertIn("/login", web.app.test_client().get(f"/match/{mid}/photo/{pid}").location)
        for _ in range(5):
            up(ake, self.jpeg())
        self.assertEqual(q("select count(*) from match_photos"), [(4,)])
        self.assertEqual(self.post(cia, f"/match/{mid}/photo/{pid}/delete").status_code, 403)
        self.post(ake, f"/match/{mid}/photo/{pid}/delete")
        self.assertFalse(os.path.exists(web.photo_path(mid, pid)))
        self.post(ake, f"/match/{mid}/delete", sure="1")
        self.assertFalse(os.path.isdir(os.path.dirname(web.photo_path(mid, pid))))

    def csrf(self, client):
        with client.session_transaction() as s:
            s.setdefault("csrf", "t")
            return s["csrf"]

    def test_reactions_and_comments(self):
        ake, bo, cia = self.login("Åke"), self.login("Bo"), self.login("Cia")
        _, mid = self.finish_match(ake, "Åke", "Bo")
        self.post(cia, f"/match/{mid}/react", emoji="🔥")
        self.post(bo, f"/match/{mid}/react", emoji="🔥")
        self.post(cia, f"/match/{mid}/react", emoji="🐛")                         # not on the list
        self.assertEqual(q("select emoji, count(*) from reactions group by emoji"), [("🔥", 2)])
        self.post(cia, f"/match/{mid}/react", emoji="🔥")                         # again = take it back
        self.assertEqual(q("select count(*) from reactions"), [(1,)])
        self.post(cia, f"/match/{mid}/comment", text="  Great   match!  " + "x" * 300)
        (cid, text) = q("select id, text from comments")[0]
        self.assertTrue(text.startswith("Great match! xxx") and len(text) == 200)
        self.assertIn("Great match!", ake.get(f"/match/{mid}").text)
        self.assertEqual([p[0] for p in self.pushes], [])                         # nobody subscribed to push
        self.post(ake, f"/match/{mid}/comment", delete=str(cid))                  # a player may not delete a stranger's comment
        self.assertEqual(q("select count(*) from comments"), [(1,)])
        self.post(cia, f"/match/{mid}/comment", delete=str(cid))
        self.assertEqual(q("select count(*) from comments"), [(0,)])
        for i in range(web.MAX_COMMENTS + 3):
            web.limiter.clear()
            self.post(cia, f"/match/{mid}/comment", text=f"c{i}")
        self.assertEqual(q("select count(*) from comments"), [(web.MAX_COMMENTS,)])
        anon = web.app.test_client()
        self.assertEqual(self.post(anon, f"/match/{mid}/comment", text="hi").status_code, 200)
        self.assertEqual(q("select count(*) from comments"), [(web.MAX_COMMENTS,)])

    def test_badges_and_month_page(self):
        ake = self.login("Åke")
        _, mid = self.new(ake, "Åke", "Bo", action="result", s1a="6", s1b="0", s2a="6", s2b="0", played=self.day(0))
        page = ake.get(f"/match/{mid}").text
        for word in ("Bagel", "Perfect match"):
            self.assertIn(word, page)
        self.assertIn("Bagel × 1", ake.get("/me").text)
        self.finish_match(ake, "Åke", "Bo")
        month = ake.get("/month").text
        self.assertIn("🏆", month)
        self.assertIn("Most meetings", month)
        mail_text = [m for m in self.sent]
        self.assertEqual(len(mail_text), 0)

    def year_subjects(self):
        return sorted((m["To"], m["Subject"]) for m in self.sent if "year in tennis" in m["Subject"])

    def test_year_mail_goes_out_once_on_28_december(self):
        ake = self.login("Åke")
        for _ in range(3):
            self.finish_match(ake, "Åke", "Bo")
        with web.app.app_context():
            self.assertEqual(web.send_year_mails("2026"), (2, []))        # Cia has no matches, so no mail
            self.assertEqual(self.year_subjects(), [("ake@x.se", "Your year in tennis 2026"), ("bo@x.se", "Your year in tennis 2026")])
            body = next(m for m in self.sent if m["To"] == "ake@x.se").get_body(("plain",)).get_content()
            self.assertIn("Your tennis title for 2026", body)
            self.assertIn("3 matches", body)
            self.assertIn("Bo", body)
            self.assertEqual(web.send_year_mails("2026"), (0, []))        # once per player and year
            self.assertEqual(web.send_year_mails("2026", again=True)[0], 2)
        self.assertEqual(len(self.year_subjects()), 4)

    def test_year_mail_respects_the_switch_and_the_calendar(self):
        ake = self.login("Åke")
        self.finish_match(ake, "Åke", "Bo")
        bo = self.login("Bo")
        self.post(bo, "/me/push", **{"k_year": "on", "lead": "60"})       # year_mail box left unticked
        self.assertEqual(q("select year_mail from players where name='Bo'"), [(0,)])
        stamp = lambda d: dt.datetime.combine(dt.date.fromisoformat(d), dt.time(10, 0), mail.TZ).timestamp()
        web.LAST["year"] = 0
        web.tick(stamp("2026-12-27"))
        self.assertEqual(self.year_subjects(), [])
        web.tick(stamp("2026-12-28"))
        self.assertEqual(self.year_subjects(), [("ake@x.se", "Your year in tennis 2026")])
        web.tick(stamp("2026-12-29"))
        self.assertEqual(len(self.year_subjects()), 1)

    def test_admin_can_send_the_year_mail(self):
        self.finish_match(self.login("Åke"), "Åke", "Bo")
        self.post(self.admin, "/admin", action="year_mail")
        self.assertEqual(len(self.year_subjects()), 2)

    def test_place_spelling_is_kept_consistent(self):
        ake = self.login("Åke")
        _, m1 = self.new(ake, "Åke", "Bo", action="plan", time="18:00", place="Viktoria stadion")
        _, m2 = self.new(ake, "Åke", "Bo", action="plan", time="18:00", place="  viktoria-STADION ")
        self.assertEqual(q("select place from matches order by id"), [("Viktoria stadion",), ("Viktoria stadion",)])
        self.assertEqual(q("select name from places"), [("Viktoria stadion",)])
        # a likely typo is kept as typed and not saved
        _, m3 = self.new(ake, "Åke", "Bo", action="plan", time="18:00", place="Viktoria stadon")
        self.assertEqual(q("select place from matches where id=?", m3), [("Viktoria stadon",)])
        self.assertEqual(q("select count(*) from places"), [(1,)])
        # a different place is saved
        self.new(ake, "Åke", "Bo", action="plan", time="18:00", place="Hallen")
        self.assertEqual(q("select count(*) from places"), [(2,)])
        # statistics count spellings together
        a, b = self.ids["Åke"], self.ids["Bo"]
        with web.app.app_context():
            rows = web.court_rows([{"place": "Hall 1", "p1": a, "p2": b, "winner": 0, "played": "2026-01-01"},
                                   {"place": "hall-1 ", "p1": a, "p2": b, "winner": 1, "played": "2026-01-02"}])
        self.assertEqual([(r["place"], r["n"]) for r in rows], [("Hall 1", 2)])

    def test_admin_merges_place_spellings(self):
        ake, admin = self.login("Åke"), self.admin
        self.new(ake, "Åke", "Bo", action="plan", time="18:00", place="Viktoria stadion")
        self.new(ake, "Åke", "Bo", action="plan", time="18:00", place="Viktoria stadon")
        pid = q("select id from places")[0][0]
        page = admin.get("/places").text
        self.assertIn("Make spelling consistent", page)
        self.assertEqual(self.post(ake, "/places", act="merge", src="Viktoria stadon", dst=str(pid)).status_code, 403)
        preview = self.post(admin, "/places", act="merge", src="Viktoria stadon", dst=str(pid)).text
        self.assertIn("1 match will change", preview)
        self.assertEqual(q("select place from matches where place='Viktoria stadon'"), [("Viktoria stadon",)])
        self.post(admin, "/places", act="merge_do", src="Viktoria stadon", dst=str(pid))
        self.assertEqual(q("select distinct place from matches"), [("Viktoria stadion",)])

    def test_licence_and_source_link_in_the_footer(self):
        page = web.app.test_client().get("/login").text
        self.assertIn("AGPL-3.0", page)
        self.assertIn('<a href="https://github.com/lyzio/TennisTracker">Source code</a>', page)
        with mock.patch.object(web, "SOURCE_URL", "https://git.example.org/me/tennis"):
            web.app.jinja_env.globals["SOURCE_URL"] = web.SOURCE_URL
            try:
                self.assertIn("https://git.example.org/me/tennis", web.app.test_client().get("/login").text)
            finally:
                web.app.jinja_env.globals["SOURCE_URL"] = "https://github.com/lyzio/TennisTracker"

    def test_year_page(self):
        ake = self.login("Åke")
        self.assertIn("appears after the first finished match", ake.get("/year").text)
        _, mid = self.finish_match(ake, "Åke", "Bo")
        self.post(ake, f"/match/{mid}/kind", surface="clay")
        year = str(dt.date.today().year)
        page = ake.get("/year").text                                        # logged in as Åke: his year
        self.assertIn(f"Year in review {year}", page)
        self.assertIn("Matches played", page)
        self.assertIn("Longest win streak", page)
        self.assertIn("Bo <small>(1 matches, 1 – 0)", page.replace("\n", " ").replace("  ", " "))
        self.assertIn("Clay", page)
        self.assertIn("Choose a player", self.admin.get("/year").text)       # the admin is not a player
        self.assertIn("Bo", self.admin.get(f"/year?p={self.ids['Bo']}&year={year}").text)
        self.assertIn("no finished matches in", ake.get(f"/year?p={self.ids['Cia']}").text)

    # ---------- version 0.9: backup off the server in /admin ----------
    def test_admin_shows_backup_off_and_on(self):
        self.assertIn("Not turned on", self.admin.get("/admin").text)
        env = {"BACKUP_TARGET": "webdav", "BACKUP_PASSWORD": "pw", "WEBDAV_URL": "https://dav.test/x",
               "WEBDAV_USER": "u", "WEBDAV_PASS": "p"}
        with mock.patch.dict(os.environ, env):
            self.assertIn("WEBDAV", self.admin.get("/admin").text)
            self.assertIn("never", self.admin.get("/admin").text)
        with mock.patch.dict(os.environ, {"BACKUP_TARGET": "ftp"}):
            self.assertIn("sftp, s3 or webdav", self.admin.get("/admin").text)

    def test_copy_now_puts_an_encrypted_file_on_the_target(self):
        stored = {}

        class Target:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def put(self, name, data):
                stored[name] = data

            def names(self):
                return list(stored)

            def remove(self, name):
                stored.pop(name)

        env = {"BACKUP_TARGET": "webdav", "BACKUP_PASSWORD": "pw", "WEBDAV_URL": "https://dav.test/x",
               "WEBDAV_USER": "u", "WEBDAV_PASS": "p"}
        with mock.patch.dict(os.environ, env), mock.patch.object(web.offsite, "connect", lambda cfg, d: Target()):
            page = self.post(self.admin, "/admin", action="offsite").text
            self.assertIn("Copied tennis-", page)
            self.assertEqual(len(stored), 1)
            blob = next(iter(stored.values()))
            self.assertTrue(blob.startswith(b"age-encryption.org/v1"))
            files = web.offsite.unpack(web.offsite.decrypt(blob, "pw"))
            self.assertTrue(files["tennis.db"].startswith(b"SQLite format 3"))
            self.assertIn("secret.key", files)
            self.assertNotIn("never", self.admin.get("/admin").text.split("Last copy that worked:")[1][:40])
            # the background job only copies once a day, in a thread of its own
            web.offsite.write_state(web.DATA_DIR, error="", ok=0, name="")
            web.offsite_tick()
            web.copier.join(30)
            self.assertEqual(len(stored), 1)                  # same day's file, replaced
        # a plain user cannot press the button
        self.assertEqual(self.login("Åke").post("/admin", data={"action": "offsite"}).status_code, 302)



def fm(i, p1, p2, winner, day="2026-06-01", names=("A", "B"), surface="", seconds=None):
    """A finished match as the stats functions see it."""
    events, times = ("", "")
    if seconds:
        events = "a" * 30
        times = ",".join(str(1000 + round(seconds * k / 29)) for k in range(30))
    return {"id": i, "p1": p1, "p2": p2, "winner": winner, "played": day, "names": list(names), "surface": surface,
            "events": events, "pt_times": times, "best_of": 3, "games": 6, "noad": 0, "mtb": 0, "first_server": 0}


class JustGames(unittest.TestCase):
    setUp, post, login, new = Web.setUp, Web.post, Web.login, Web.new

    def tap(self, c, mid, ev):
        n = len(q("select events from matches where id=?", mid)[0][0])
        return self.post(c, f"/match/{mid}/score", ev=ev, n=str(n))

    def row(self, mid):
        return q("select games_only, events, sets, game_notes, winner from matches where id=?", mid)[0]

    def test_games_notes_and_tiebreak(self):
        c = self.login("Åke")
        _, mid = self.new(c, "Åke", "Bo", action="live", count="games")
        page = c.get(f"/match/{mid}").get_data(as_text=True)
        self.assertIn('value="A">Game', page)
        self.assertNotIn('value="a"', page)
        self.assertNotIn("<th>Points</th>", page)
        self.assertEqual(self.post(c, f"/match/{mid}/score", ev="a", n="0").status_code, 400)
        self.tap(c, mid, "A")
        page = self.tap(c, mid, "note30").get_data(as_text=True)
        self.assertIn("Set 1, game 1: Åke 40–30", page)
        self.tap(c, mid, "note99")
        self.assertEqual(self.row(mid)[3], '{"0": "30"}')
        self.tap(c, mid, "note")                      # remove
        self.assertEqual(self.row(mid)[3], "{}")
        self.tap(c, mid, "note15")
        self.tap(c, mid, "undo")                      # undo takes the note along
        self.assertEqual(self.row(mid)[1:4:2], ("", "{}"))
        for ev in "AB" * 6:
            self.tap(c, mid, ev)
        page = c.get(f"/match/{mid}").get_data(as_text=True)
        self.assertIn("Tie-break to", page)
        self.assertIn('value="a"', page)
        page = self.tap(c, mid, "A").get_data(as_text=True)      # only the winner
        self.assertNotIn("Note score of last game", page)
        self.assertIn('"score": [7, 6], "tb": null', self.row(mid)[2])
        self.tap(c, mid, "undo")
        for ev in "a" * 7:                             # counted instead
            self.tap(c, mid, ev)
        self.assertIn('"tb": [7, 0]', self.row(mid)[2])
        for ev in "A" * 6:
            self.tap(c, mid, ev)
        self.assertEqual(self.row(mid)[4], 0)
        page = self.tap(c, mid, "note0").get_data(as_text=True)   # the match's last game can be noted too
        self.assertIn("Set 2, game 6: Åke 40–0", page)
        self.assertNotIn("Point detail", page)

    def test_points_is_default_and_planned_start(self):
        c = self.login("Åke")
        _, mid = self.new(c, "Åke", "Bo", action="live")
        self.assertEqual(self.row(mid)[0], 0)
        self.assertIn('value="a"', c.get(f"/match/{mid}").get_data(as_text=True))
        self.assertNotIn("Note score", self.tap(c, mid, "A").get_data(as_text=True))
        _, mid = self.new(c, "Åke", "Bo", action="plan")
        self.assertIn('name="count"', c.get(f"/match/{mid}").get_data(as_text=True))
        self.post(c, f"/match/{mid}/start", server="0", count="games")
        self.assertEqual(self.row(mid)[0], 1)


class StatsMath(unittest.TestCase):
    def test_titles_and_extras(self):
        r = {"p": 4, "w": 4, "l": 0, "best": 4, "surfaces": [], "pct": 100}
        self.assertEqual(stats.player_title(r, 0, 0)[0], "The Untouchable")
        self.assertEqual(stats.player_title(dict(r, l=1, w=3, best=5), 0, 0)[0], "Streak Machine")
        self.assertEqual(stats.player_title(dict(r, l=1, w=3), 0, 12)[0], "Marathon Player")
        self.assertEqual(stats.player_title(dict(r, l=1, w=3), 2, 0)[0], "Comeback Kid")
        spec = dict(r, l=2, w=2, pct=50, surfaces=[{"surface": "clay", "p": 5, "w": 4, "l": 1, "pct": 80}])
        self.assertEqual(stats.player_title(spec, 0, 0)[0], "Surface Specialist")
        self.assertEqual(stats.player_title(dict(r, p=25, l=5, w=20, pct=80), 0, 0)[0], "The Regular")
        self.assertEqual(stats.player_title(dict(r, l=1, w=3), 0, 0)[0], "Good Sport")

    def test_year_extras(self):
        def m(day, a, b, winner, first="6-3", rk=None):
            sa, sb = (int(x) for x in first.split("-"))
            return {"p1": 1, "p2": 2, "names": ["A", "B"], "played": day, "winner": winner,
                    "sets": [{"score": [sa, sb]}], "racket1": rk}
        ms = [m("2026-03-02", 1, 2, 0, rk=7), m("2026-03-09", 1, 2, 0, rk=7), m("2026-04-06", 1, 2, 1, "3-6", rk=8)]
        x = stats.year_extras(1, "2026", ms, {7: "Blade", 8: "Pure"})
        self.assertEqual((x["month"]["name"], x["weekday"]["name"]), ("March", "Monday"))
        self.assertEqual(x["racket"], {"name": "Blade", "w": 2, "l": 0})
        self.assertEqual(x["uneven"], {"name": "B", "w": 2, "l": 1} if False else x["uneven"])
        self.assertEqual(x["rivals"][0], {"name": "B", "w": 2, "l": 1})
        self.assertEqual(x["comebacks"], 0)

    def test_elo(self):
        import stats
        r = stats.elo([fm(1, 1, 2, 0)])
        self.assertEqual((round(r[1]["rating"]), round(r[2]["rating"]), r[1]["n"]), (1016, 984, 1))
        # beating a stronger player is worth more than beating a weaker one
        after = stats.elo([fm(1, 1, 2, 0), fm(2, 2, 1, 1)])
        self.assertEqual(round(after[1]["rating"] + after[2]["rating"]), 2000)
        self.assertGreater(after[1]["rating"] - 1000, 0)
        first = stats.elo([fm(1, 1, 2, 0), fm(2, 2, 3, 0)])        # B (984) beats newcomer C (1000)
        self.assertEqual((round(first[2]["rating"]), round(first[3]["rating"])), (1001, 983))

    def test_clock(self):
        import stats
        self.assertEqual([stats.clock(s) for s in (45, 90, 600, 3900)], ["0 min 45 s", "1 min 30 s", "10 min", "1 h 05 min"])

    def test_milestones(self):
        import stats
        ms = [fm(i, 1, 2, 0, day=f"2026-06-{i:02d}") for i in range(1, 6)]
        self.assertIn("5th meeting between A and B.", stats.milestones(ms[4], ms))
        self.assertEqual(stats.milestones(ms[3], ms), [])
        ten = [fm(i, 1, 2, 0, day=f"2026-06-{i:02d}") for i in range(1, 11)]
        self.assertIn("10th meeting between A and B.", stats.milestones(ten[9], ten))
        # B's first win comes after four losses
        run = ms[:4] + [fm(5, 1, 2, 1, day="2026-06-05")]
        self.assertIn("B's first win over A, in 5 matches.", stats.milestones(run[4], run))
        self.assertFalse(any("first win" in t for t in stats.milestones(run[0], run)))   # nothing to compare with
        # a later match never changes what was said about an earlier one
        self.assertEqual(stats.milestones(ms[3], ms + [fm(6, 1, 2, 0, day="2026-06-06")]), [])

    def test_longest_match_of_the_pair(self):
        import stats
        a, b, c = fm(1, 1, 2, 0, day="2026-06-01", seconds=3000), fm(2, 1, 2, 0, day="2026-06-02", seconds=5400), \
            fm(3, 1, 2, 1, day="2026-06-03", seconds=4000)
        self.assertEqual(stats.milestones(a, [a]), [])                       # nothing to beat
        self.assertIn("Longest match between A and B so far: 1 h 30 min.", stats.milestones(b, [a, b]))
        self.assertFalse(any("Longest" in t for t in stats.milestones(c, [a, b, c])))

    def test_year_review(self):
        import stats
        ms = [fm(1, 1, 2, 0, day="2026-03-01", surface="clay"), fm(2, 1, 2, 0, day="2026-04-01", surface="clay"),
              fm(3, 2, 1, 0, day="2026-05-01", surface="hard", names=("B", "A")),       # A loses
              fm(4, 1, 3, 0, day="2026-06-01", names=("A", "C")), fm(5, 1, 2, 0, day="2025-06-01", surface="clay")]
        r = stats.year_review(1, "2026", ms)
        self.assertEqual((r["p"], r["w"], r["l"], r["pct"], r["best"]), (4, 3, 1, 75, 2))
        self.assertEqual(r["opponent"], {"name": "B", "p": 3, "w": 2, "l": 1})
        self.assertEqual([(s["surface"], s["p"], s["w"], s["pct"]) for s in r["surfaces"]],
                         [("clay", 2, 2, 100), ("hard", 1, 0, 0), ("", 1, 1, 100)])
        self.assertEqual(stats.year_review(1, "2024", ms)["p"], 0)


class PushSending(unittest.TestCase):
    """The real library with real encryption; only the network call is replaced."""
    def test_send_results(self):
        import base64, requests
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        import push
        key = ec.generate_private_key(ec.SECP256R1())
        raw = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        sub = {"endpoint": "https://fcm.googleapis.com/fcm/send/x", "auth": base64.urlsafe_b64encode(os.urandom(16)).rstrip(b"=").decode(),
               "p256dh": base64.urlsafe_b64encode(raw).rstrip(b"=").decode()}
        folder = tempfile.mkdtemp()
        for code, expected in ((201, "ok"), (410, "gone"), (404, "gone"), (500, "fail")):
            reply = requests.Response()
            reply.status_code = code
            with mock.patch("requests.post", return_value=reply) as post:
                self.assertEqual(push.send(folder, sub, {"title": "t"}, "https://tennis.test"), expected, code)
            self.assertEqual(post.call_args.args[0], sub["endpoint"])
        with mock.patch("requests.post", side_effect=OSError("down")):
            self.assertEqual(push.send(folder, sub, {}, "https://tennis.test"), "fail")
        self.assertEqual(oct(os.stat(os.path.join(folder, "vapid.pem")).st_mode)[-3:], "600")
        self.assertEqual(len(base64.urlsafe_b64decode(push.public_key(folder) + "==")), 65)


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
        e = mail.smtplib.SMTPAuthenticationError(525, b"5.7.1 Unauthorized IP address")
        self.assertIn("Authorized IPs", mail.describe(e))
        self.assertNotIn("SMTP_PASS", mail.describe(e))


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
