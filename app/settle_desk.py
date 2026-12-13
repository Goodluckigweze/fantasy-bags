"""Public settlement history for leagues and duels.

The desk is a read only view over records the game already
keeps: frozen scores, prize claims, the money ledger, trophies
and draft lock memos. It never creates history. A fresh deploy
with no settled game returns an empty list and the page says so.
"""
from . import db as dbmod


def settled_history(db_path=None, limit=100):
    conn = dbmod.connect(db_path)
    leagues = [dict(r) for r in conn.execute(
        "SELECT * FROM leagues WHERE state IN ('SETTLED', 'CANCELLED') "
        "ORDER BY created_at DESC, id DESC LIMIT ?",
        (max(1, min(int(limit), 200)),)).fetchall()]
    history = []
    for league in leagues:
        league_id = league["id"]
        scores = [dict(r) for r in conn.execute(
            "SELECT wallet, SUM(score_pct) AS score_pct, "
            "COUNT(*) AS rounds FROM scores WHERE league_id=? "
            "GROUP BY wallet ORDER BY score_pct DESC, wallet",
            (league_id,)).fetchall()]
        claims = [dict(r) for r in conn.execute(
            "SELECT * FROM claims WHERE league_id=? "
            "ORDER BY place, id", (league_id,)).fetchall()]
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM money_ledger WHERE league_id=? ORDER BY id",
            (league_id,)).fetchall()]
        players = [dict(r) for r in conn.execute(
            "SELECT wallet, seat, paid_tx, joined_at FROM league_players "
            "WHERE league_id=? ORDER BY seat, joined_at",
            (league_id,)).fetchall()]
        trophy_row = conn.execute(
            "SELECT * FROM trophies WHERE league_id=?",
            (league_id,)).fetchone()
        memo_row = conn.execute(
            "SELECT league_id, doc_hash, memo_tx_sig, locked_at "
            "FROM memo_commits WHERE league_id=?",
            (league_id,)).fetchone()

        def total(kind):
            return sum(r["amount"] for r in rows
                       if r["kind"] == kind
                       and r["state"] in ("SENT", "CONFIRMED"))

        inflows = sum(total(k) for k in ("SEED", "ENTRY", "STRANDED"))
        outflows = sum(total(k) for k in ("RAKE", "PAYOUT", "REFUND"))
        settled_at = None
        times = [c["claimable_at"] for c in claims]
        times += [r["created_at"] for r in rows
                  if r["kind"] in ("RAKE", "PAYOUT", "REFUND", "UNCLAIMED")]
        if times:
            settled_at = min(times)
        history.append({
            "league": league,
            "players": players,
            "scores": scores,
            "claims": claims,
            "ledger_rows": rows,
            "pot": inflows,
            "rake": total("RAKE"),
            "payouts": total("PAYOUT"),
            "refunds": total("REFUND"),
            "balance": inflows - outflows,
            "settled_at": settled_at,
            "trophy": dict(trophy_row) if trophy_row else None,
            "memo": dict(memo_row) if memo_row else None,
        })
    return history
