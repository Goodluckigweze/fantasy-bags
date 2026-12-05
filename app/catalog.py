"""Fantasy Bags — draft catalogue (spec §5.2, §5.4).

Builds the draftable asset registry by merging three sources into
the `assets` table (§8.1), with display prices in `catalog_prices`:

- listed coins from /coins/markets (kind=cg, tag "crypto"),
- tokenized stocks / ETFs / RWAs from /rwas/list + /rwas/markets
  (kind=rwa, tag "stock") — these are `cg:` assets reclassified,
- the Solana long tail seeded from /onchain trending pools, enriched
  per token (kind=sol, tag "solana-token").

Priceability (§5.4): an asset is draftable only if a current USD
price resolves; for `sol:` assets the top-pool liquidity must also
exceed $1,000.

Run a build:  python3 -m app.catalog            (prints counts)
Search:       python3 -m app.catalog --search sol
"""
import argparse
import json
import sys
import time

from . import db as dbmod
from .cg_client import CGError, CoinGeckoClient

TYPE_TAGS = {"cg": "crypto", "rwa": "stock", "sol": "solana-token"}
MIN_POOL_LIQUIDITY_USD = 1000.0  # §5.4
WRAPPED_SOL = "So11111111111111111111111111111111111111112"


def _upsert_asset(conn, asset_key, kind, cg_id, mint, symbol, name, image_url,
                  liquidity_usd, priceable, now):
    conn.execute(
        "INSERT INTO assets(asset_key, kind, cg_id, mint, symbol, name,"
        " image_url, liquidity_usd, priceable, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(asset_key) DO UPDATE SET kind=excluded.kind,"
        " cg_id=excluded.cg_id, mint=excluded.mint, symbol=excluded.symbol,"
        " name=excluded.name, image_url=excluded.image_url,"
        " liquidity_usd=excluded.liquidity_usd, priceable=excluded.priceable,"
        " updated_at=excluded.updated_at",
        (asset_key, kind, cg_id, mint, symbol, name, image_url,
         liquidity_usd, 1 if priceable else 0, now),
    )


def _upsert_price(conn, asset_key, price, change, mcap, now):
    conn.execute(
        "INSERT INTO catalog_prices(asset_key, price_usd, change_24h_pct,"
        " market_cap_usd, fetched_at) VALUES (?,?,?,?,?)"
        " ON CONFLICT(asset_key) DO UPDATE SET price_usd=excluded.price_usd,"
        " change_24h_pct=excluded.change_24h_pct,"
        " market_cap_usd=excluded.market_cap_usd, fetched_at=excluded.fetched_at",
        (asset_key, price, change, mcap, now),
    )


def _f(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def build_catalog(client, db_path=None, max_market_pages=60, onchain_pages=3,
                  per_page=250):
    """Full catalogue build. Returns a counts dict (see catalog_counts)."""
    conn = dbmod.connect(db_path)
    now = int(time.time())

    # 1) Listed coins — /coins/markets, paged by market cap.
    for page in range(1, max_market_pages + 1):
        rows = client.coins_markets(page=page, per_page=per_page)
        if not rows:
            break
        for r in rows:
            key = f"cg:{r['id']}"
            _upsert_asset(
                conn, key, "cg", r["id"], None,
                (r.get("symbol") or "").upper(), r.get("name"),
                r.get("image"), None, r.get("current_price") is not None, now,
            )
            _upsert_price(
                conn, key, _f(r.get("current_price")),
                _f(r.get("price_change_percentage_24h")),
                _f(r.get("market_cap")), now,
            )
        conn.commit()
        if len(rows) < per_page:
            break

    # 2) RWA / tokenized stocks — /rwas/list (registry) + /rwas/markets
    #    (the priced subset). RWA rows reclassify any cg: twin to kind=rwa.
    rwa_list = client.rwas_list()
    for entry in rwa_list or []:
        key = f"cg:{entry['id']}"
        _upsert_asset(
            conn, key, "rwa", entry["id"], None,
            (entry.get("symbol") or "").upper(), entry.get("name"),
            None, None, False, now,
        )
    conn.commit()
    for page in range(1, 100):
        rows = client.rwas_markets(page=page, per_page=per_page)
        if not rows:
            break
        for r in rows:
            md = r.get("tokenized_market_data") or {}
            price = _f(md.get("current_price"))
            key = f"cg:{r['id']}"
            _upsert_asset(
                conn, key, "rwa", r["id"], None,
                (r.get("symbol") or "").upper(), r.get("name"),
                r.get("image"), None, price is not None, now,
            )
            _upsert_price(
                conn, key, price, _f(md.get("price_change_percentage_24h")),
                _f(md.get("market_cap")), now,
            )
        conn.commit()
        if len(rows) < per_page:
            break

    # 3) Solana long tail — trending pools seed, per-token enrichment.
    pools_by_mint = {}
    for page in range(1, onchain_pages + 1):
        resp = client.onchain_trending_pools(page=page)
        pools = (resp or {}).get("data") or []
        if not pools:
            break
        for pool in pools:
            attrs = pool.get("attributes") or {}
            rel = (pool.get("relationships") or {}).get("base_token") or {}
            mint = ((rel.get("data") or {}).get("id") or "").replace("solana_", "")
            if not mint or mint == WRAPPED_SOL:
                continue
            reserve = _f(attrs.get("reserve_in_usd")) or 0.0
            current = pools_by_mint.get(mint)
            if current is None or reserve > current["reserve"]:
                pools_by_mint[mint] = {
                    "reserve": reserve,
                    "price": _f(attrs.get("base_token_price_usd")),
                    "change": _f((attrs.get("price_change_percentage") or {}).get("h24")),
                    "pool_name": attrs.get("name") or "",
                }
    for mint, seed in pools_by_mint.items():
        name = symbol = image = None
        price, liquidity = seed["price"], seed["reserve"]
        try:
            tok = client.onchain_token(mint)
            tattrs = ((tok or {}).get("data") or {}).get("attributes") or {}
            name = tattrs.get("name")
            symbol = (tattrs.get("symbol") or "").upper() or None
            image = tattrs.get("image_url")
            price = _f(tattrs.get("price_usd")) or price
            reserve = _f(tattrs.get("total_reserve_in_usd"))
            if reserve is not None:
                liquidity = reserve
        except CGError:
            pass  # fall back to pool-derived fields below
        if not symbol and seed["pool_name"]:
            symbol = seed["pool_name"].split("/")[0].strip().upper() or None
        if not name:
            name = symbol
        key = f"sol:{mint}"
        priceable = price is not None and (liquidity or 0) > MIN_POOL_LIQUIDITY_USD
        _upsert_asset(
            conn, key, "sol", None, mint, symbol, name, image,
            liquidity, priceable, now,
        )
        _upsert_price(conn, key, price, seed["change"], None, now)
        conn.commit()  # short transactions: the client writes to the same DB

    return catalog_counts(db_path)


def catalog_counts(db_path=None):
    conn = dbmod.connect(db_path)
    by_kind = {}
    for kind in ("cg", "rwa", "sol"):
        total, priceable = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(priceable),0) FROM assets WHERE kind=?",
            (kind,),
        ).fetchone()
        by_kind[TYPE_TAGS[kind]] = {"total": int(total), "priceable": int(priceable)}
    grand = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
    return {"by_type": by_kind, "total_assets": int(grand)}


def search_catalog(query, db_path=None, limit=50, priceable_only=True):
    """Local index search over the built catalogue (§5.2 draft search)."""
    conn = dbmod.connect(db_path)
    q = f"%{query.strip().lower()}%"
    where_priceable = "AND a.priceable=1" if priceable_only else ""
    rows = conn.execute(
        "SELECT a.asset_key, a.kind, a.symbol, a.name, a.image_url,"
        " p.price_usd, p.change_24h_pct, p.market_cap_usd"
        " FROM assets a LEFT JOIN catalog_prices p ON p.asset_key=a.asset_key"
        " WHERE (LOWER(a.symbol) LIKE ? OR LOWER(a.name) LIKE ?"
        "        OR a.asset_key LIKE ?)"
        f" {where_priceable}"
        " ORDER BY (p.market_cap_usd IS NULL), p.market_cap_usd DESC"
        " LIMIT ?",
        (q, q, q, int(limit)),
    ).fetchall()
    return [
        {
            "id": r["asset_key"],
            "name": r["name"],
            "symbol": r["symbol"],
            "image": r["image_url"],
            "price": r["price_usd"],
            "change_24h_pct": r["change_24h_pct"],
            "type": TYPE_TAGS.get(r["kind"], r["kind"]),
        }
        for r in rows
    ]


def main(argv=None):
    ap = argparse.ArgumentParser(prog="app.catalog")
    ap.add_argument("--search", metavar="QUERY", help="search the built catalogue")
    ap.add_argument("--max-market-pages", type=int, default=60)
    ap.add_argument("--onchain-pages", type=int, default=3)
    args = ap.parse_args(argv)
    if args.search:
        print(json.dumps(search_catalog(args.search), indent=2))
        return 0
    client = CoinGeckoClient()
    counts = build_catalog(
        client,
        max_market_pages=args.max_market_pages,
        onchain_pages=args.onchain_pages,
    )
    counts["cg_calls_today"] = client.calls_today()
    print(json.dumps(counts, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
