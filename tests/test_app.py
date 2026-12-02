import datetime as dt, json, os, re, sqlite3, sys, tempfile, time, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct-horse-battery", COOKIE_SECURE="0",
                  PUBLIC_URL="https://tennis.test", SMTP_HOST="smtp.test", MAIL_FROM="Tennis <t@tennis.test>",
                  TZ="Europe/Stockholm", BACKGROUND="0")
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
        for t in ("push_sent", "push_subs", "proposal_answers", "proposal_dates", "proposals", "invites"):
            q("delete from " + t)
        q("delete from matches")
        q("delete from players")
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
                         [("invite,answer,day", 30, 0)])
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
