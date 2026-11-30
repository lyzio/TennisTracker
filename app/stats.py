def empty():
    return {"p": 0, "w": 0, "l": 0, "sw": 0, "sl": 0, "gw": 0, "gl": 0, "tbw": 0, "tbl": 0, "form": []}


def add(row, m, side):
    """Add one finished match seen from `side` (0 or 1)."""
    won = m["winner"] == side
    row["p"] += 1
    row["w" if won else "l"] += 1
    row["form"].append("W" if won else "L")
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
