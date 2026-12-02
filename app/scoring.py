"""Tennis scoring. A live match is a string of events replayed from the start:
a/b = point to player A/B, A/B = whole game to A/B. Undo = drop the last char."""

A, B = 0, 1


def sets_to_win(fmt):
    return fmt["best_of"] // 2 + 1


def is_match_tiebreak(fmt, won):
    """True if the next set is a 10-point match tie-break replacing the final set."""
    need = sets_to_win(fmt) - 1
    return bool(fmt["mtb"]) and fmt["best_of"] > 1 and won[A] == need and won[B] == need


def wins_game(pts, p, tb, mtb, noad):
    """True if player p winning the next point wins the game (or tie-break)."""
    n = pts[p] + 1
    if tb:
        return n >= (10 if mtb else 7) and n - pts[1 - p] >= 2
    if noad:
        return n >= 4
    return n >= 4 and n - pts[1 - p] >= 2


def replay(events, fmt, first_server=A):
    G = fmt["games"]
    sets, won = [], [0, 0]
    games, pts = [0, 0], [0, 0]
    server = first_server          # who serves the current game / started the tie-break
    winner = None
    applied = ""
    log = []                       # (server, point winner, break point for the receiver)
    spans, start = [], 0           # where each finished game sits in `applied`

    for ev in events:
        if winner is not None:
            break
        p = A if ev in "aA" else B
        o = 1 - p
        mtb = is_match_tiebreak(fmt, won)
        tb = mtb or games == [G, G]
        game_won = False
        if ev in "AB":
            if pts != [0, 0] or mtb:
                continue
            game_won = True
        else:
            srv = 1 - server if tb and ((sum(pts) + 1) // 2) % 2 == 1 else server
            game_won = wins_game(pts, p, tb, mtb, fmt["noad"])
            log.append((srv, p, not tb and wins_game(pts, 1 - srv, False, False, fmt["noad"])))
            pts[p] += 1
        applied += ev
        if not game_won:
            continue
        spans.append({"first": start, "last": len(applied) - 1, "set": len(sets) + 1,
                      "game": sum(games) + 1, "tb": tb, "mtb": mtb})
        start = len(applied)

        done = None
        if mtb:
            done = {"score": pts[:], "tb": None, "mtb": True}
        else:
            games[p] += 1
            if tb:
                done = {"score": games[:], "tb": pts[:] if ev in "ab" else None, "mtb": False}
            elif games[p] >= G and games[p] - games[o] >= 2:
                done = {"score": games[:], "tb": None, "mtb": False}
        # After a tie-break the player who received first serves next, which is
        # the same simple alternation as after a normal game.
        server = 1 - server
        pts = [0, 0]
        if done:
            sets.append(done)
            won[p] += 1
            games = [0, 0]
            if won[p] == sets_to_win(fmt):
                winner = p

    mtb = winner is None and is_match_tiebreak(fmt, won)
    tb = winner is None and (mtb or games == [G, G])
    n = sum(pts)
    serving = server
    if tb and ((n + 1) // 2) % 2 == 1:
        serving = 1 - server

    # What the players should be told before the next point.
    notes, new_server, change_ends, status, leader = [], False, False, None, None
    deciding = False
    if winner is None:
        if n == 0:
            new_server = True
            # Ends change after every odd game of a set, also counted across the set break.
            if sum(games):
                total = sum(games)
            else:
                total = sum(sets[-1]["score"]) if sets and not sets[-1]["mtb"] else 0
            change_ends = total % 2 == 1
        elif tb:
            new_server = n % 2 == 1
            change_ends = n % 6 == 0
        if mtb:
            notes.append("Match tie-break: first to 10, win by 2")
        elif tb:
            notes.append(f"Tie-break at {G}-{G}: first to 7, win by 2")
        elif fmt["noad"] and pts == [3, 3]:
            deciding, status = True, "deciding"
        elif not fmt["noad"] and min(pts) >= 3:
            if pts[0] == pts[1]:
                status = "deuce"
            else:
                status, leader = "advantage", A if pts[0] > pts[1] else B

    # Set point / match point: who wins the set (or match) with the next point.
    point_for = None
    if winner is None:
        for p in (A, B):
            if not wins_game(pts, p, tb, mtb, fmt["noad"]):
                continue
            g = games[p] + 1
            if not (tb or (g >= G and g - games[1 - p] >= 2)):
                continue
            kind = "match" if won[p] + 1 == sets_to_win(fmt) else "set"
            if point_for is None or kind == "match":
                point_for = {"kind": kind, "player": p}

    side = None if deciding else ("right (deuce)" if n % 2 == 0 else "left (ad)")
    return {
        "sets": sets, "won": won, "games": games, "winner": winner,
        "points": point_labels(pts, tb, fmt["noad"]), "raw_points": pts,
        "server": serving, "side": side,
        "tiebreak": tb, "match_tiebreak": mtb, "notes": notes, "events": applied,
        "new_server": new_server, "change_ends": change_ends, "status": status, "leader": leader,
        "point_for": point_for, "log": log, "spans": spans,
    }


def point_labels(pts, tiebreak, noad):
    if tiebreak:
        return [str(pts[0]), str(pts[1])]
    a, b = pts
    if not noad and a >= 3 and b >= 3:
        if a == b:
            return ["40", "40"]
        return ["Ad", "–"] if a > b else ["–", "Ad"]
    names = ["0", "15", "30", "40"]
    return [names[min(a, 3)], names[min(b, 3)]]


def validate_result(rows, fmt):
    """rows: list of (a, b, tiebreak_loser_points|None) for a finished match.
    Returns (sets, winner) or raises ValueError with a readable message."""
    if not rows:
        raise ValueError("Enter at least one set.")
    G = fmt["games"]
    sets, won, winner = [], [0, 0], None
    for i, (a, b, tbl) in enumerate(rows, 1):
        if winner is not None:
            raise ValueError(f"Set {i}: the match was already decided.")
        w, l = max(a, b), min(a, b)
        p = A if a > b else B
        mtb = is_match_tiebreak(fmt, won)
        if mtb:
            ok = l >= 0 and w >= 10 and w - l >= 2 and (w == 10 or w - l == 2)
            if not ok:
                raise ValueError(f"Set {i} is a match tie-break: {a}-{b} is not possible (e.g. 10-7 or 12-10).")
            if tbl is not None:
                raise ValueError(f"Set {i}: leave the tie-break box empty for a match tie-break.")
            tb = None
        else:
            ok = l >= 0 and ((w == G and l <= G - 2) or (w == G + 1 and l in (G - 1, G)))
            if not ok:
                raise ValueError(f"Set {i}: {a}-{b} is not a finished set to {G} games.")
            tb = None
            if tbl is not None:
                if l != G:
                    raise ValueError(f"Set {i}: tie-break points only apply to a {G + 1}-{G} set.")
                if not 0 <= tbl <= 99:
                    raise ValueError(f"Set {i}: invalid tie-break points.")
                hi = max(7, tbl + 2)
                tb = [hi, tbl] if p == A else [tbl, hi]
        sets.append({"score": [a, b], "tb": tb, "mtb": mtb})
        won[p] += 1
        if won[p] == sets_to_win(fmt):
            winner = p
    if winner is None:
        raise ValueError(f"Not finished: someone needs {sets_to_win(fmt)} set(s).")
    return sets, winner


def format_sets(sets, flip=False):
    out = []
    for s in sets:
        a, b = s["score"][::-1] if flip else s["score"]
        t = f"{a}-{b}"
        if s["tb"]:
            t += f"({min(s['tb'])})"
        if s["mtb"]:
            t = f"[{t}]"
        out.append(t)
    return " ".join(out)


def point_stats(events, fmt, first_server=A):
    """Serve and return numbers per player, or None unless every point was scored one by one."""
    if not events or set(events) - {"a", "b"}:
        return None
    out = [{"sp": 0, "spw": 0, "bp": 0, "bpw": 0, "pw": 0, "run": 0} for _ in (A, B)]
    run, last = 0, None
    for srv, p, bp in replay(events, fmt, first_server)["log"]:
        out[srv]["sp"] += 1
        out[srv]["spw"] += p == srv
        out[p]["pw"] += 1
        if bp:
            out[1 - srv]["bp"] += 1
            out[1 - srv]["bpw"] += p != srv
        run = run + 1 if p == last else 1
        last = p
        out[p]["run"] = max(out[p]["run"], run)
    return out
