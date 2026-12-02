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
