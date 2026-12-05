"""Fantasy Bags — the public player profile (spec §9.7, Day 8).

One page per wallet, assembled from the public record only:
leagues played and won, trophies (with their divisions — the
prestige pack), the duel record, prizes waiting to be claimed
and prizes already claimed, and the player's division history
season by season (app.divisions). Everything here is derived
from rows any visitor can already reach through the league,
ledger, verify and group pages — the profile just gathers one
player's slice of it in one place.
"""
from . import claims as claims_mod
from . import db as dbmod
from . import divisions, duels, leagues as leagues_mod, lifecycle


def player_exists(wallet, db_path=None):
    conn = dbmod.connect(db_path)
    if conn.execute("SELECT 1 FROM users WHERE wallet=?",
                    (wallet,)).fetchone():
        return True
    if conn.execute("SELECT 1 FROM league_players WHERE wallet=?",
                    (wallet,)).fetchone():
        return True
    return bool(conn.execute(
        "SELECT 1 FROM trophies WHERE winner_wallet=?",
        (wallet,)).fetchone())


def player_profile(wallet, db_path=None):
    """The §9.7 profile payload, or None for a wallet with no
    footprint in the game."""
    if not player_exists(wallet, db_path=db_path):
        return None
    conn = dbmod.connect(db_path)
    user = conn.execute("SELECT * FROM users WHERE wallet=?",
                        (wallet,)).fetchone()
    played = conn.execute(
        "SELECT l.* FROM leagues l JOIN league_players p"
        " ON p.league_id = l.id WHERE p.wallet=?"
        " ORDER BY l.created_at DESC", (wallet,)).fetchall()
    leagues_played = [dict(r) for r in played
                      if r["kind"] == "league"]
    wins = 0
    for league in leagues_played:
        if league["state"] != "SETTLED":
            continue
        final = lifecycle.final_standings(league["id"],
                                          db_path=db_path)
        if final["groups"] and wallet in final["groups"][0]:
            wins += 1
    trophies = conn.execute(
        "SELECT t.*, l.name AS league_name,"
        " l.season_group AS season_group FROM trophies t"
        " JOIN leagues l ON l.id = t.league_id"
        " WHERE t.winner_wallet=? ORDER BY t.created_at DESC",
        (wallet,)).fetchall()
    my_claims = claims_mod.list_claims(wallet=wallet, db_path=db_path)
    league_names = {lg["id"]: lg["name"]
                    for lg in leagues_mod.list_leagues(db_path=db_path)}
    for claim in my_claims:
        claim["league_name"] = league_names.get(claim["league_id"],
                                                 claim["league_id"])
    return {
        "wallet": wallet,
        "display_name": (dict(user).get("display_name")
                         if user else None),
        "leagues_played": leagues_played,
        "leagues_won": wins,
        "trophies": [dict(r) for r in trophies],
        "duel_record": duels.duel_record(wallet, db_path=db_path),
        "claims_claimable": [c for c in my_claims
                             if c["state"] == "CLAIMABLE"],
        "claims_claimed": [c for c in my_claims
                           if c["state"] == "CONFIRMED"],
        "division_history": divisions.player_division_history(
            wallet, db_path=db_path),
        "current_division": divisions.player_current_division(
            wallet, db_path=db_path),
    }
