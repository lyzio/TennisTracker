import scoring


def empty():
    return {"p": 0, "w": 0, "l": 0, "sw": 0, "sl": 0, "gw": 0, "gl": 0, "tbw": 0, "tbl": 0, "form": [],
            "dm": 0, "sp": 0, "spw": 0, "bp": 0, "bpw": 0, "pw": 0, "pt": 0, "run": 0}


def attach_detail(matches):
    """Add m["pts"]: serve numbers for matches scored point by point, else None."""
    for m in matches:
        fmt = {k: m[k] for k in ("best_of", "games", "noad", "mtb")}
        m["pts"] = scoring.point_stats(m["events"], fmt, m["first_server"]) if m["winner"] is not None else None
    return matches


def add(row, m, side):
    """Add one finished match seen from `side` (0 or 1)."""
    won = m["winner"] == side
    row["p"] += 1
    row["w" if won else "l"] += 1
    row["form"].append("W" if won else "L")
    if m.get("pts"):
        mine, theirs = m["pts"][side], m["pts"][1 - side]
        row["dm"] += 1
        for k in ("sp", "spw", "bp", "bpw", "pw"):
            row[k] += mine[k]
        row["pt"] += mine["pw"] + theirs["pw"]
        row["run"] = max(row["run"], mine["run"])
    for s in m["sets"]:
        mine, theirs = s["score"][side], s["score"][1 - side]
        row["sw" if mine > theirs else "sl"] += 1
        if s["mtb"]:
            row["tbw" if mine > theirs else "tbl"] += 1
            continue              # match tie-break points are not games
        row["gw"] += mine
        row["gl"] += theirs
        if abs(mine - theirs) == 1 and min(mine, theirs) >= 4 and s["score"][0] + s["score"][1] in (9, 13):
            # 7-6 (or 5-4 in short sets) can only come from a tie-break
            row["tbw" if mine > theirs else "tbl"] += 1


def finish(row):
    row["pct"] = round(100 * row["w"] / row["p"]) if row["p"] else 0
    form = row["form"]
    n = 0
    for r in reversed(form):
        if r != form[-1]:
            break
        n += 1
    row["streak"] = f"{form[-1]}{n}" if form else "–"
    row["last5"] = form[-5:]
    best = run = 0
    for r in form:
        run = run + 1 if r == "W" else 0
        best = max(best, run)
    row["best"] = best
    for key, num, den in (("spp", "spw", "sp"), ("bpp", "bpw", "bp"), ("pwp", "pw", "pt")):
        row[key] = round(100 * row[num] / row[den]) if row[den] else None
    return row


def leaderboard(players, matches):
    """matches: finished matches, oldest first."""
    rows = {pid: empty() for pid in players}
    for m in matches:
        add(rows[m["p1"]], m, 0)
        add(rows[m["p2"]], m, 1)
    table = [dict(finish(r), id=pid, name=players[pid]) for pid, r in rows.items() if r["p"]]
    return sorted(table, key=lambda r: (-r["pct"], -r["w"], r["name"].lower()))


def head_to_head(a, b, matches):
    ra, rb, mine = empty(), empty(), []
    for m in matches:
        if {m["p1"], m["p2"]} != {a, b}:
            continue
        side = 0 if m["p1"] == a else 1
        add(ra, m, side)
        add(rb, m, 1 - side)
        mine.append(m)
    return finish(ra), finish(rb), mine


def matrix(ids, matches):
    grid = {a: {b: [0, 0] for b in ids} for a in ids}
    for m in matches:
        w = m["p1"] if m["winner"] == 0 else m["p2"]
        l = m["p2"] if m["winner"] == 0 else m["p1"]
        grid[w][l][0] += 1
        grid[l][w][1] += 1
    return grid


def progress(a, b, matches):
    """Running number of matches won by each of a and b, after each of their matches."""
    wa = wb = 0
    series = [(0, 0)]
    for m in matches:
        if {m["p1"], m["p2"]} != {a, b}:
            continue
        winner = m["p1"] if m["winner"] == 0 else m["p2"]
        wa += winner == a
        wb += winner == b
        series.append((wa, wb))
    return series


def chart(series, width=320, height=120, pad=14):
    """Two polylines (as SVG point lists) for a progress series."""
    n, top = len(series) - 1, max(max(x) for x in series) or 1

    def xy(i, v):
        return f"{pad + (width - 2 * pad) * (i / n if n else 0):.1f},{height - pad - (height - 2 * pad) * v / top:.1f}"

    return [" ".join(xy(i, pt[k]) for i, pt in enumerate(series)) for k in (0, 1)]


def rackets(gear, matches):
    """One row per racket: results with it, and since it was last strung. `gear` rows need
    id, name, details, strung (ISO date or ''), retired and owner."""
    rows = {g["id"]: dict(empty(), since_w=0, since_l=0) for g in gear}
    for m in matches:
        for side, key in ((0, "racket1"), (1, "racket2")):
            row = rows.get(m.get(key))
            if row is None:
                continue
            add(row, m, side)
    for g in gear:
        row = rows[g["id"]]
        for m in matches:
            for side, key in ((0, "racket1"), (1, "racket2")):
                if m.get(key) == g["id"] and g["strung"] and m["played"] >= g["strung"]:
                    row["since_w" if m["winner"] == side else "since_l"] += 1
    out = [dict(finish(rows[g["id"]]), **{k: g[k] for k in ("id", "name", "details", "strung", "retired", "owner")})
           for g in gear]
    return sorted(out, key=lambda r: (-r["p"], r["owner"].lower(), r["name"].lower()))


# ---------- playing time ----------
MAX_MATCH = 8 * 3600           # longer than this means someone forgot to finish; not counted


def point_times(m):
    """Seconds (epoch) of every scored event of a live-scored match, or None unless there is one per event."""
    raw, events = m.get("pt_times", ""), m.get("events", "")
    if not raw or len(raw.split(",")) != len(events):
        return None
    try:
        return [int(x) for x in raw.split(",")]
    except ValueError:
        return None


def match_seconds(m):
    """First point to last point of a finished, live-scored match."""
    t = point_times(m)
    if m.get("winner") is None or not t or len(t) < 2:
        return None
    secs = t[-1] - t[0]
    return secs if 0 < secs <= MAX_MATCH else None


def longest_game(m):
    """(seconds, label) of the game that took longest, from its first to its last point. None if unknown.
    Games given as one tap (A/B) have no length."""
    t = point_times(m)
    if not t or m.get("winner") is None or m.get("games_only"):
        return None
    fmt = {k: m[k] for k in ("best_of", "games", "noad", "mtb")}
    best = None
    for sp in scoring.replay(m["events"], fmt, m["first_server"])["spans"]:
        if sp["first"] >= sp["last"] or set(m["events"][sp["first"]:sp["last"] + 1]) - {"a", "b"}:
            continue
        secs = t[sp["last"]] - t[sp["first"]]
        if 0 < secs <= MAX_MATCH and (best is None or secs > best[0]):
            label = ("match tie-break" if sp["mtb"] else "tie-break") if sp["tb"] else f"game {sp['game']}"
            best = (secs, f"set {sp['set']}, {label}")
    return best


def clock(seconds):
    """1 h 05 min, 42 min, 8 min 30 s."""
    mins, secs = divmod(int(seconds), 60)
    if mins >= 60:
        return f"{mins // 60} h {mins % 60:02d} min"
    return f"{mins} min {secs:02d} s" if mins < 10 else f"{mins} min"


# ---------- Elo ----------
ELO_START, ELO_K = 1000, 32


def elo(matches):
    """Rating per player from finished matches, oldest first. Everybody starts at 1000; the winner
    takes up to 32 points from the loser, more for beating a stronger player."""
    table = {}
    for m in matches:
        a = table.setdefault(m["p1"], {"rating": float(ELO_START), "n": 0})
        b = table.setdefault(m["p2"], {"rating": float(ELO_START), "n": 0})
        expected = 1 / (1 + 10 ** ((b["rating"] - a["rating"]) / 400))
        got = 1.0 if m["winner"] == 0 else 0.0
        a["rating"] += ELO_K * (got - expected)
        b["rating"] -= ELO_K * (got - expected)
        a["n"] += 1
        b["n"] += 1
    return table


# ---------- milestones ----------
def ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def milestones(m, everything):
    """Sentences about a finished match: every 5th/10th meeting, a first win over the other player,
    the longest match of the pair. `everything`: all finished matches, oldest first (as `finished()`)."""
    key = (m["played"], m["id"])
    pair = {m["p1"], m["p2"]}
    meetings = [x for x in everything if {x["p1"], x["p2"]} == pair and (x["played"], x["id"]) <= key]
    n = len(meetings)
    a, b = m["names"]
    out = []
    if n == 5 or (n >= 10 and n % 10 == 0):
        out.append(f"{ordinal(n)} meeting between {a} and {b}.")
    won, lost = (m["p1"], m["p2"]) if m["winner"] == 0 else (m["p2"], m["p1"])
    if n >= 2 and not any((x["p1"], x["p2"])[x["winner"]] == won for x in meetings[:-1]):
        out.append(f"{m['names'][m['winner']]}'s first win over {m['names'][1 - m['winner']]}, in {n} matches.")
    timed = [(match_seconds(x), x["id"]) for x in meetings]
    mine = match_seconds(m)
    others = [s for s, i in timed if s and i != m["id"]]
    if mine and others and mine > max(others):
        out.append(f"Longest match between {a} and {b} so far: {clock(mine)}.")
    return out


# ---------- the year ----------
def year_review(pid, year, matches):
    """Numbers for one player in one year (a string like '2026'). matches: all finished, oldest first."""
    mine = [m for m in matches if pid in (m["p1"], m["p2"]) and m["played"][:4] == year]
    row = {"p": len(mine), "w": 0, "l": 0, "best": 0, "opponent": None, "surfaces": [], "seconds": 0,
           "longest": None, "timed": 0}
    run, vs, by = 0, {}, {}
    for m in mine:
        side = 0 if m["p1"] == pid else 1
        won = m["winner"] == side
        row["w" if won else "l"] += 1
        run = run + 1 if won else 0
        row["best"] = max(row["best"], run)
        other = m["p2"] if side == 0 else m["p1"]
        v = vs.setdefault(other, [0, 0, m["names"][1 - side]])
        v[0 if won else 1] += 1
        s = by.setdefault(m["surface"], [0, 0])
        s[0 if won else 1] += 1
        secs = match_seconds(m)
        if secs:
            row["seconds"] += secs
            row["timed"] += 1
            if not row["longest"] or secs > row["longest"][0]:
                row["longest"] = (secs, m)
    row["pct"] = round(100 * row["w"] / row["p"]) if row["p"] else 0
    if vs:
        w, l, name = max(vs.values(), key=lambda v: (v[0] + v[1], v[0], v[2].lower()))
        row["opponent"] = {"name": name, "p": w + l, "w": w, "l": l}
    order = ["clay", "hard", "indoor", "grass", "other", ""]
    row["surfaces"] = [{"surface": k, "p": sum(by[k]), "w": by[k][0], "l": by[k][1],
                        "pct": round(100 * by[k][0] / sum(by[k]))} for k in order if k in by]
    return row


# ---------- year in review: the extras for the mail ----------
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def comebacks(pid, mine):
    """Matches won after losing the first set."""
    n = 0
    for m in mine:
        side = 0 if m["p1"] == pid else 1
        if m["winner"] == side and m["sets"]:
            a, b = m["sets"][0]["score"]
            if (a, b)[side] < (a, b)[1 - side]:
                n += 1
    return n


def player_title(r, comeback_n, hours):
    """(title, reason) from the year's numbers; the first rule that fits wins."""
    if r["p"] >= 3 and r["l"] == 0:
        return "The Untouchable", "You did not lose a single match."
    if r["best"] >= 5:
        return "Streak Machine", f"{r['best']} wins in a row at your best."
    if hours >= 10:
        return "Marathon Player", f"{clock(hours * 3600)} on court, and you outlasted most."
    if comeback_n >= 2:
        return "Comeback Kid", f"{comeback_n} matches won after losing the first set."
    for s in r["surfaces"]:
        if s["surface"] and s["p"] >= 5 and s["pct"] >= 70 and s["pct"] >= r["pct"] + 10:
            return "Surface Specialist", f"{s['pct']} % wins on {s['surface']}."
    if r["p"] >= 20:
        return "The Regular", f"{r['p']} matches. You turn up."
    return "Good Sport", "Every match counts, and you showed up for them."


def year_extras(pid, year, matches, racket_names=None):
    """Best month, most played weekday, record against each opponent and the racket of the year."""
    mine = [m for m in matches if pid in (m["p1"], m["p2"]) and m["played"][:4] == year]
    months, days, vs, gear = {}, {}, {}, {}
    for m in mine:
        side = 0 if m["p1"] == pid else 1
        won = m["winner"] == side
        mo = months.setdefault(int(m["played"][5:7]), [0, 0])
        mo[0 if won else 1] += 1
        wd = dt_weekday(m["played"])
        days[wd] = days.get(wd, 0) + 1
        other = m["p2"] if side == 0 else m["p1"]
        v = vs.setdefault(other, [0, 0, m["names"][1 - side]])
        v[0 if won else 1] += 1
        rid = m.get(("racket1", "racket2")[side])
        if rid:
            g = gear.setdefault(rid, [0, 0])
            g[0 if won else 1] += 1
    out = {"month": None, "weekday": None, "rivals": [], "uneven": None, "racket": None}
    if months:
        k = max(months, key=lambda k: (months[k][0] / sum(months[k]) if sum(months[k]) >= 2 else -1, months[k][0], -k))
        w, l = months[k]
        out["month"] = {"name": MONTHS[k - 1], "w": w, "l": l}
    if days:
        k = max(days, key=lambda k: (days[k], -k))
        out["weekday"] = {"name": WEEKDAYS[k], "n": days[k]}
    out["rivals"] = sorted(({"name": n, "w": w, "l": l} for w, l, n in vs.values()),
                           key=lambda r: (-(r["w"] + r["l"]), r["name"].lower()))
    uneven = [r for r in out["rivals"] if r["w"] + r["l"] >= 2 and r["w"] != r["l"]]
    if uneven:
        out["uneven"] = max(uneven, key=lambda r: (abs(r["w"] - r["l"]), r["w"] + r["l"]))
    if gear and racket_names:
        rid = max(gear, key=lambda k: (gear[k][0], -gear[k][1], -k))
        if gear[rid][0] and rid in racket_names:
            out["racket"] = {"name": racket_names[rid], "w": gear[rid][0], "l": gear[rid][1]}
    out["comebacks"] = comebacks(pid, mine)
    return out


def dt_weekday(iso):
    import datetime
    return datetime.date.fromisoformat(iso).weekday()


# ---------- badges ----------
BADGES = {"bagel": ("🥯", "Bagel", "Won a set 6–0."), "perfect": ("💯", "Perfect match", "Every set won 6–0."),
          "comeback": ("🔄", "Comeback", "Won after losing the first set."), "marathon": ("⏱️", "Marathon", "Over 2 hours on court."),
          "tiebreak": ("🎯", "Tie-break", "Won a set in a tie-break."), "revenge": ("😤", "Revenge", "Won after losing the last meeting."),
          "fire": ("🔥", "On fire", "Five or more wins in a row.")}


def badges(m, everything):
    """{0: [keys], 1: [keys]} for a finished match; `everything` is all finished matches, oldest first."""
    out = {0: [], 1: []}
    if m["winner"] is None:
        return out
    before = [x for x in everything if (x["played"], x["id"]) < (m["played"], m["id"])]
    last = next((x for x in reversed(before) if {x["p1"], x["p2"]} == {m["p1"], m["p2"]}), None)
    secs = match_seconds(m)
    for side in (0, 1):
        pid = (m["p1"], m["p2"])[side]
        got = out[side]
        won = m["winner"] == side
        mine = [tuple(x["score"]) if side == 0 else tuple(x["score"][::-1]) for x in m["sets"]]
        if any(a == 6 and b == 0 for a, b in mine):
            got.append("bagel")
        if won and len(mine) >= 2 and all(a == 6 and b == 0 for a, b in mine):
            got.append("perfect")
        if won and mine and mine[0][0] < mine[0][1]:
            got.append("comeback")
        if secs and secs >= 7200:
            got.append("marathon")
        if any(x["tb"] and (a > b) for x, (a, b) in zip(m["sets"], mine)):
            got.append("tiebreak")
        if won and last is not None and last["winner"] is not None \
                and (last["p1"], last["p2"])[last["winner"]] != pid:
            got.append("revenge")
        if won:
            run = 1
            for x in reversed([x for x in before if pid in (x["p1"], x["p2"])]):
                if (x["p1"], x["p2"])[x["winner"]] != pid:
                    break
                run += 1
            if run >= 5:
                got.append("fire")
    return out


def badge_lines(m, everything):
    """Plain sentences for the result mail: "🥯 Bagel: Åke won a set 6–0."."""
    lines = []
    for side, keys in badges(m, everything).items():
        for k in keys:
            emoji, name, why = BADGES[k]
            lines.append(f"{emoji} {name}: {m['names'][side]}. {why}")
    return lines


def badge_totals(pid, everything):
    """{key: how many matches} for one player over all finished matches."""
    totals = {}
    for i, m in enumerate(everything):
        if pid in (m["p1"], m["p2"]):
            for k in badges(m, everything)[0 if m["p1"] == pid else 1]:
                totals[k] = totals.get(k, 0) + 1
    return totals


# ---------- player of the month ----------
def month_review(ym, matches):
    """ym is '2026-12'. Ranking (wins, then win %, then matches; at least 2 matches to qualify), the pair that met most
    and the pair that had not met for longest before this month."""
    ms = [m for m in matches if m["played"][:7] == ym]
    rows, pairs = {}, {}
    for m in ms:
        for side in (0, 1):
            pid = (m["p1"], m["p2"])[side]
            r = rows.setdefault(pid, {"id": pid, "name": m["names"][side], "p": 0, "w": 0, "l": 0})
            r["p"] += 1
            r["w" if m["winner"] == side else "l"] += 1
        key = tuple(sorted((m["p1"], m["p2"])))
        pr = pairs.setdefault(key, {"names": None, "n": 0, "wins": {m["p1"]: 0, m["p2"]: 0}})
        pr["names"] = {m["p1"]: m["names"][0], m["p2"]: m["names"][1]}
        pr["n"] += 1
        pr["wins"][(m["p1"], m["p2"])[m["winner"]]] += 1
    table = sorted(rows.values(), key=lambda r: (-r["w"], -(r["w"] / r["p"]), -r["p"], r["name"].lower()))
    for r in table:
        r["pct"] = round(100 * r["w"] / r["p"])
    qualified = [r for r in table if r["p"] >= 2]
    winner = qualified[0] if qualified else None
    rivalry = None
    if pairs:
        key = max(pairs, key=lambda k: (pairs[k]["n"], -abs(pairs[k]["wins"][k[0]] - pairs[k]["wins"][k[1]])))
        pr = pairs[key]
        rivalry = {"a": pr["names"][key[0]], "b": pr["names"][key[1]], "n": pr["n"],
                   "wa": pr["wins"][key[0]], "wb": pr["wins"][key[1]]}
    gap = None
    for key, pr in pairs.items():
        earlier = [m for m in matches if m["played"][:7] < ym and tuple(sorted((m["p1"], m["p2"]))) == key]
        if earlier:
            import datetime
            first = min(m["played"] for m in ms if tuple(sorted((m["p1"], m["p2"]))) == key)
            days = (datetime.date.fromisoformat(first) - datetime.date.fromisoformat(max(m["played"] for m in earlier))).days
            if gap is None or days > gap["days"]:
                gap = {"a": pr["names"][key[0]], "b": pr["names"][key[1]], "days": days}
    return {"table": table, "winner": winner, "rivalry": rivalry, "gap": gap, "matches": len(ms)}
