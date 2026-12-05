"""Fantasy Bags — season groups, divisions, promotion/relegation
(spec §2.4, §8.3).

Leagues may be created standalone or as a division inside a
Season Group ("Lagos Group Chat — Division 1 / Division 2").
Between seasons, the group reshuffles: the TOP 2 of each lower
division are promoted and the BOTTOM 2 of the division above
them are relegated, computed from the FINAL standings of the
completed season and applied to the next season's group
assignments. (Spec §2.4 also describes a mid-season variant in
which bags travel between live leagues; this build applies the
moves at season end, where each division's pot, draft lock and
frozen scores stay exactly as settled — the move set is a pure
function of the final tables, recorded in `division_moves` with
its basis, and the next season's leagues are created under the
new assignments.)

Tie rule at the cut: standings are the §2.8 groups (equality at
2 decimals). If the promotion/relegation cut falls INSIDE a tied
group, the whole tied group moves — players level on points are
never split by an arbitrary tiebreak. A move set can therefore
occasionally move 3+ players; division sizes are set when the
next season's leagues are created, so nothing downstream breaks.

The swap is an automated job (jobs.settle applies it once every
league in a group is SETTLED); the admin manual swap (§8.3) is
the fallback — it records a move with basis 'admin manual swap'
and the same next-season effect. Pots never move: each league's
pot settled with its own season (§2.4).
"""
import time

from . import db as dbmod
from . import feed
from . import leagues as leagues_mod
from . import lifecycle

MOVE_COUNT = 2  # top 2 up, bottom 2 down (§2.4)


class DivisionError(Exception):
    pass


def group_leagues(season_group, db_path=None):
    """The group's leagues, ordered by division then creation."""
    leagues = [lg for lg in leagues_mod.list_leagues(db_path=db_path)
               if lg.get("season_group") == season_group
               and lg.get("kind") == "league"]
    leagues.sort(key=lambda lg: (lg.get("division") or "", lg["created_at"]))
    return leagues


def divisions_in_group(season_group, db_path=None):
    """Division names in the group, best first (Division 1 is the
    top flight; names sort naturally for the D1/D2 pattern)."""
    names = sorted({lg["division"] for lg in
                    group_leagues(season_group, db_path=db_path)
                    if lg.get("division")})
    return names


def league_standings(league_id, db_path=None):
    """Final standings for one league as §2.8 groups + totals —
    the frozen season table (§2.4)."""
    final = lifecycle.final_standings(league_id, db_path=db_path)
    players = {p["wallet"]: p for p in
               leagues_mod.list_players(league_id, db_path=db_path)}
    return {
        "league_id": league_id,
        "totals": final["totals"],
        "groups": final["groups"],
        "seats": {w: (players.get(w) or {}).get("seat")
                  for w in final["totals"]},
    }


def division_table(season_group, db_path=None):
    """Every division in the group with its league's standings —
    the §9 division view's data."""
    table = []
    for league in group_leagues(season_group, db_path=db_path):
        table.append({
            "league_id": league["id"],
            "league_name": league["name"],
            "division": league.get("division"),
            "state": league["state"],
            "standings": league_standings(league["id"],
                                          db_path=db_path),
        })
    return {"season_group": season_group, "divisions": table}


def _cut(groups, count, from_top):
    """The wallets a cut takes from one end of a standings table.

    groups: §2.8 tied groups, best first. from_top=True takes the
    best `count` places (promotion), False the worst `count`
    (relegation). A cut landing inside a tied group takes the
    WHOLE group (see module docstring)."""
    ordered = groups if from_top else list(reversed(groups))
    taken, places = [], 0
    for group in ordered:
        if places >= count and taken:
            break
        taken.extend(group)
        places += len(group)
    return taken


def compute_moves(season_group, db_path=None):
    """The promotion/relegation move set for a COMPLETED group:
    for each adjacent division pair, the higher division's
    bottom 2 are relegated and the lower division's top 2 are
    promoted (tied groups move whole). Pure computation — no
    rows are written. Every league in the group must be SETTLED:
    final standings are the only honest basis."""
    leagues = group_leagues(season_group, db_path=db_path)
    if not leagues:
        raise DivisionError(f"no leagues in group {season_group!r}")
    names = divisions_in_group(season_group, db_path=db_path)
    if len(names) < 2:
        return []  # a single division has nobody to swap with
    unsettled = [lg["id"] for lg in leagues if lg["state"] != "SETTLED"]
    if unsettled:
        raise DivisionError(
            "group is not complete — unsettled leagues: "
            + ", ".join(unsettled))
    by_division = {}
    for league in leagues:
        by_division.setdefault(league["division"], league)
    moves = []
    for i in range(len(names) - 1):
        higher = by_division[names[i]]
        lower = by_division[names[i + 1]]
        h_standings = league_standings(higher["id"], db_path=db_path)
        l_standings = league_standings(lower["id"], db_path=db_path)
        for wallet in _cut(h_standings["groups"], MOVE_COUNT,
                           from_top=False):
            moves.append({
                "wallet": wallet, "league_id": higher["id"],
                "from_division": names[i],
                "to_division": names[i + 1],
                "direction": "RELEGATED",
                "basis": (f"final standings: {wallet} finished in"
                          f" the bottom {MOVE_COUNT} of {names[i]}"
                          f" ({h_standings['totals'].get(wallet, 0.0):+.2f}%)"),
            })
        for wallet in _cut(l_standings["groups"], MOVE_COUNT,
                           from_top=True):
            moves.append({
                "wallet": wallet, "league_id": lower["id"],
                "from_division": names[i + 1],
                "to_division": names[i],
                "direction": "PROMOTED",
                "basis": (f"final standings: {wallet} finished in"
                          f" the top {MOVE_COUNT} of {names[i + 1]}"
                          f" ({l_standings['totals'].get(wallet, 0.0):+.2f}%)"),
            })
    return moves


def apply_season_moves(season_group, db_path=None, now=None):
    """Compute the group's season-end moves and record them
    (idempotent: the UNIQUE key on (group, league, wallet,
    after_round) makes a second application a no-op). Returns
    the full recorded move set for the group."""
    now = int(time.time()) if now is None else int(now)
    moves = compute_moves(season_group, db_path=db_path)
    conn = dbmod.connect(db_path)
    fresh = []
    for move in moves:
        cur = conn.execute(
            "INSERT OR IGNORE INTO division_moves(season_group,"
            " league_id, wallet, from_division, to_division,"
            " direction, after_round, basis, created_at)"
            " VALUES (?,?,?,?,?,?,4,?,?)",
            (season_group, move["league_id"], move["wallet"],
             move["from_division"], move["to_division"],
             move["direction"], move["basis"], now))
        if cur.rowcount == 1:
            fresh.append(move)
    conn.commit()
    # The feed (§9.4, Day 8): a promotion or relegation is a
    # system event on the league the player played in — posted
    # only for moves this application actually recorded, so an
    # idempotent re-run stays silent.
    for move in fresh:
        name = feed.display_name(move["wallet"], db_path=db_path)
        if move["direction"] == "PROMOTED":
            body = (f"{name} is promoted to {move['to_division']}"
                    f" for next season — a top-{MOVE_COUNT} finish"
                    f" in {move['from_division']}.")
            event = "promoted"
        else:
            body = (f"{name} is relegated to {move['to_division']}"
                    f" for next season — a bottom-{MOVE_COUNT}"
                    f" finish in {move['from_division']}.")
            event = "relegated"
        feed.post_system_quiet(move["league_id"], event, body,
                               wallet=move["wallet"], db_path=db_path,
                               now=now)
    return list_moves(season_group, db_path=db_path)


def list_moves(season_group, db_path=None):
    conn = dbmod.connect(db_path)
    rows = conn.execute(
        "SELECT * FROM division_moves WHERE season_group=?"
        " ORDER BY direction, wallet", (season_group,)).fetchall()
    return [dict(r) for r in rows]


def next_season_assignments(season_group, db_path=None):
    """{wallet: division} for the group's NEXT season: every
    player's current division, adjusted by the recorded moves."""
    assignments = {}
    for league in group_leagues(season_group, db_path=db_path):
        for player in leagues_mod.list_players(league["id"],
                                               db_path=db_path):
            assignments[player["wallet"]] = league.get("division")
    for move in list_moves(season_group, db_path=db_path):
        assignments[move["wallet"]] = move["to_division"]
    return assignments


def manual_swap(season_group, wallet, to_division, db_path=None,
                now=None):
    """The §8.3 admin fallback: move one player to another
    division of the group for next season, recorded with its
    basis like any computed move."""
    now = int(time.time()) if now is None else int(now)
    names = divisions_in_group(season_group, db_path=db_path)
    if to_division not in names:
        raise DivisionError(
            f"{to_division!r} is not a division of {season_group!r}")
    current = next_season_assignments(season_group, db_path=db_path)
    if wallet not in current:
        raise DivisionError(f"{wallet} is not in group {season_group!r}")
    if current[wallet] == to_division:
        raise DivisionError(f"{wallet} is already in {to_division}")
    league_id = next(
        lg["id"] for lg in group_leagues(season_group, db_path=db_path)
        if any(p["wallet"] == wallet
               for p in leagues_mod.list_players(lg["id"],
                                                 db_path=db_path)))
    direction = ("PROMOTED" if names.index(to_division)
                 < names.index(current[wallet]) else "RELEGATED")
    conn = dbmod.connect(db_path)
    conn.execute(
        "INSERT OR REPLACE INTO division_moves(season_group,"
        " league_id, wallet, from_division, to_division, direction,"
        " after_round, basis, created_at) VALUES (?,?,?,?,?,?,4,?,?)",
        (season_group, league_id, wallet, current[wallet], to_division,
         direction, "admin manual swap (§8.3)", now))
    conn.commit()
    feed.post_system_quiet(
        league_id,
        "promoted" if direction == "PROMOTED" else "relegated",
        f"{feed.display_name(wallet, db_path=db_path)} was moved to"
        f" {to_division} for next season by the house (admin manual"
        " swap, §8.3).",
        wallet=wallet, db_path=db_path, now=now)
    return next(m for m in list_moves(season_group, db_path=db_path)
                if m["wallet"] == wallet)


# --- prestige: the public division record (Day 8) ---------------------------
#
# Divisions are PRESTIGE-ONLY (user decision, 2026-12-05): moving
# between divisions changes a player's standing, never their
# money — no stake bands, no rake-funded bonuses, entry amounts
# stay whatever each league's creator sets. What promotion and
# relegation DO carry is a permanent public record: the badge
# beside the player's name, this season-by-season history, and a
# champion's trophy minted per division. The two functions below
# are that record's read side.

def player_division_history(wallet, db_path=None):
    """One entry per season group the player has played in,
    oldest first: the division they played, where they finished
    (once the league is SETTLED), whether they took that
    division's championship trophy, and the move the season
    produced for them (promoted / relegated / stayed)."""
    conn = dbmod.connect(db_path)
    rows = conn.execute(
        "SELECT l.* FROM leagues l JOIN league_players p"
        " ON p.league_id = l.id WHERE p.wallet=? AND"
        " l.season_group IS NOT NULL AND l.kind='league'"
        " ORDER BY l.created_at", (wallet,)).fetchall()
    history = []
    for row in rows:
        league = dict(row)
        entry = {
            "season_group": league["season_group"],
            "league_id": league["id"],
            "league_name": league["name"],
            "division": league.get("division"),
            "state": league["state"],
            "place": None,
            "total_pct": None,
            "champion": False,
            "move": None,
        }
        if league["state"] == "SETTLED":
            final = lifecycle.final_standings(league["id"],
                                              db_path=db_path)
            entry["total_pct"] = final["totals"].get(wallet)
            place = 1
            for group in final["groups"]:
                if wallet in group:
                    entry["place"] = place
                    break
                place += len(group)
            trophy = conn.execute(
                "SELECT winner_wallet FROM trophies WHERE league_id=?",
                (league["id"],)).fetchone()
            entry["champion"] = bool(
                trophy and trophy["winner_wallet"] == wallet)
        move = conn.execute(
            "SELECT * FROM division_moves WHERE season_group=?"
            " AND league_id=? AND wallet=?",
            (league["season_group"], league["id"], wallet)).fetchone()
        if move:
            entry["move"] = dict(move)
        history.append(entry)
    return history


def player_current_division(wallet, db_path=None):
    """The division the player plays in next, per the public
    record: their most recent group's division, adjusted by any
    recorded move out of it. None when the player has never
    played in a season group."""
    history = player_division_history(wallet, db_path=db_path)
    if not history:
        return None
    latest = history[-1]
    if latest["move"]:
        return {"division": latest["move"]["to_division"],
                "season_group": latest["season_group"],
                "next_season": True}
    return {"division": latest["division"],
            "season_group": latest["season_group"],
            "next_season": False}
