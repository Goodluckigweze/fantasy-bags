"""Fantasy Bags — the league feed (spec §8.1 messages, §9.4,
Day 8).

One table, two kinds of rows:

- kind='system': the game's own event log for the league —
  created, a player joined, the draft locked, a round closed,
  the season settled, a trophy minted, a prize claimed or left
  unclaimed past its window, a transfer swap, a lead change on
  the live tick, a promotion/relegation, a duel settled. Every
  system row is written by the module that performs the
  transition, at the moment it happens, from the transition's
  own numbers. Nothing is back-filled and nothing is invented:
  if the event did not happen, there is no row.
- kind='user': trash-talk posts by the league's own players
  (§9.4). Posting is deliberately narrow — you must hold a seat
  in the league — and rate-limited (one post per
  POST_MIN_SECONDS, at most POST_MAX_PER_HOUR per player per
  league per rolling hour), enforced from the messages table
  itself so the limits survive restarts.

Names in system bodies are resolved at post time (display name
if the player set one, else the short wallet form) — the feed
is a log of what was true when the event happened.

This module imports only app.db: every game module imports it,
never the reverse, so event hooks can sit inside money and
draft code without import cycles. A feed write must never break
the transition it describes — hooks therefore go through
post_system_quiet() in the money/draft paths, which logs the
event or swallows a feed-side failure; the transition's own
tests are the authority on the transition.
"""
import time

from . import db as dbmod

MAX_BODY_CHARS = 280
POST_MIN_SECONDS = 5
POST_MAX_PER_HOUR = 20


class FeedError(Exception):
    pass


class RateLimitError(FeedError):
    pass


def short_wallet(wallet):
    if not wallet or len(wallet) <= 12:
        return wallet or ""
    return wallet[:6] + "…" + wallet[-4:]


def display_name(wallet, db_path=None):
    """How a wallet is named in feed text: their display name if
    they set one, else the short wallet form."""
    if not wallet:
        return "A player"
    conn = dbmod.connect(db_path)
    row = conn.execute(
        "SELECT display_name FROM users WHERE wallet=?",
        (wallet,)).fetchone()
    if row and row["display_name"]:
        return row["display_name"]
    return short_wallet(wallet)


def _insert(league_id, wallet, kind, event, body, db_path, now):
    conn = dbmod.connect(db_path)
    cur = conn.execute(
        "INSERT INTO messages(league_id, wallet, kind, event, body,"
        " created_at) VALUES (?,?,?,?,?,?)",
        (league_id, wallet, kind, event, body, now))
    conn.commit()
    return cur.lastrowid


def post_system(league_id, event, body, wallet=None, db_path=None,
                now=None):
    """Write one system event row. Returns the message id."""
    now = int(time.time()) if now is None else int(now)
    return _insert(league_id, wallet, "system", event, body,
                   db_path, now)


def post_system_once(league_id, event, body, wallet=None, db_path=None,
                     now=None):
    """post_system for transitions that can be re-entered by an
    idempotent re-run (settlement, claim confirmation, draft
    lock): if a row for this (league, event, wallet) already
    exists, the event is already logged and nothing is written.
    Returns the existing or new message id."""
    now = int(time.time()) if now is None else int(now)
    conn = dbmod.connect(db_path)
    if wallet is None:
        row = conn.execute(
            "SELECT id FROM messages WHERE league_id=? AND"
            " kind='system' AND event=? AND wallet IS NULL"
            " ORDER BY id LIMIT 1", (league_id, event)).fetchone()
    else:
        row = conn.execute(
            "SELECT id FROM messages WHERE league_id=? AND"
            " kind='system' AND event=? AND wallet=?"
            " ORDER BY id LIMIT 1", (league_id, event, wallet)).fetchone()
    if row:
        return row["id"]
    return _insert(league_id, wallet, "system", event, body,
                   db_path, now)


def post_system_quiet(league_id, event, body, wallet=None, db_path=None,
                      now=None, once=False):
    """The hook form used inside money/draft transitions: the
    transition is the authority — a feed failure is reported by
    returning None, never by raising into the caller's path."""
    try:
        if once:
            return post_system_once(league_id, event, body,
                                    wallet=wallet, db_path=db_path,
                                    now=now)
        return post_system(league_id, event, body, wallet=wallet,
                           db_path=db_path, now=now)
    except Exception:
        return None


def post_message(league_id, wallet, body, db_path=None, now=None):
    """A player's trash-talk post (§9.4). The poster must hold a
    seat in the league; the body is plain text, 1..280 chars;
    the rate limits above apply. Returns the stored message."""
    now = int(time.time()) if now is None else int(now)
    body = (body or "").strip()
    if not body:
        raise FeedError("write something first")
    if len(body) > MAX_BODY_CHARS:
        raise FeedError(
            f"posts are capped at {MAX_BODY_CHARS} characters")
    conn = dbmod.connect(db_path)
    league = conn.execute(
        "SELECT id FROM leagues WHERE id=?", (league_id,)).fetchone()
    if league is None:
        raise FeedError("league not found")
    seated = conn.execute(
        "SELECT 1 FROM league_players WHERE league_id=? AND wallet=?",
        (league_id, wallet)).fetchone()
    if not seated:
        raise FeedError("only players in this league can post in its feed")
    last = conn.execute(
        "SELECT created_at FROM messages WHERE league_id=? AND"
        " wallet=? AND kind='user' ORDER BY id DESC LIMIT 1",
        (league_id, wallet)).fetchone()
    if last and now - last["created_at"] < POST_MIN_SECONDS:
        raise RateLimitError(
            f"slow down — one post every {POST_MIN_SECONDS} seconds")
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM messages WHERE league_id=? AND"
        " wallet=? AND kind='user' AND created_at>?",
        (league_id, wallet, now - 3600)).fetchone()["n"]
    if count >= POST_MAX_PER_HOUR:
        raise RateLimitError(
            f"you have hit the posting limit ({POST_MAX_PER_HOUR}"
            " per hour in one league)")
    mid = _insert(league_id, wallet, "user", None, body, db_path, now)
    return get_message(mid, db_path=db_path)


def get_message(message_id, db_path=None):
    conn = dbmod.connect(db_path)
    row = conn.execute(
        "SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()
    return dict(row) if row else None


def list_messages(league_id, limit=100, db_path=None):
    """The league's feed, oldest first (chat order), capped at
    the most recent `limit` rows."""
    conn = dbmod.connect(db_path)
    rows = conn.execute(
        "SELECT * FROM messages WHERE league_id=? ORDER BY id DESC"
        " LIMIT ?", (league_id, int(limit))).fetchall()
    return [dict(r) for r in reversed(rows)]


def recent_events(limit=12, db_path=None):
    """The newest system events across every league — the
    discover page's activity strip (§9.1). Each row carries its
    league's name for the link text."""
    conn = dbmod.connect(db_path)
    rows = conn.execute(
        "SELECT m.*, l.name AS league_name, l.kind AS league_kind"
        " FROM messages m JOIN leagues l ON l.id = m.league_id"
        " WHERE m.kind='system' ORDER BY m.id DESC LIMIT ?",
        (int(limit),)).fetchall()
    return [dict(r) for r in rows]
