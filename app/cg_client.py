"""Fantasy Bags — CoinGecko client (spec §5.1, §5.5).

The ONLY module allowed to call the CoinGecko API. Reads
COINGECKO_API_KEY / COINGECKO_API_PLAN from the environment at
construction (in our deployment the run_fantasy.py connector wrapper
injects the vault surrogate as the key; the real key never enters
this process's logs or the repo).

Discipline (§5.5):
- in-memory + SQLite-backed cache with per-call TTLs,
- token-bucket rate limiter self-capped at 100 RPM (Analyst allows
  500) so the same key keeps serving Radar/Lens,
- exponential backoff on HTTP 429, respecting Retry-After,
- a persisted per-day call counter (cg_calls) for budget alarms.
"""
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import db as dbmod

BASE_URLS = {
    "pro": "https://pro-api.coingecko.com/api/v3",
    "demo": "https://api.coingecko.com/api/v3",
}
KEY_HEADERS = {"pro": "x-cg-pro-api-key", "demo": "x-cg-demo-api-key"}

# Default cache TTLs (seconds), per §5.5.
TTL_CATALOG = 24 * 3600
TTL_TRENDING = 15 * 60
TTL_LIVE_PRICE = 60
TTL_SEARCH = 5 * 60
TTL_DETAIL = 3600


class CGError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class _TokenBucket:
    """Simple token bucket: capacity = rpm, refill rpm/60 per second."""

    def __init__(self, rpm, now=time.monotonic, sleep=time.sleep):
        self.capacity = float(rpm)
        self.tokens = float(rpm)
        self.refill_per_sec = float(rpm) / 60.0
        self._now = now
        self._sleep = sleep
        self._last = now()
        self._lock = threading.Lock()

    def acquire(self):
        while True:
            with self._lock:
                t = self._now()
                self.tokens = min(
                    self.capacity,
                    self.tokens + (t - self._last) * self.refill_per_sec,
                )
                self._last = t
                if self.tokens >= 1.0:
                    self.tokens -= 1.0
                    return
                wait = (1.0 - self.tokens) / self.refill_per_sec
            self._sleep(wait)


def _urllib_transport(method, url, headers):
    req = urllib.request.Request(url, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read()


class CoinGeckoClient:
    def __init__(
        self,
        api_key=None,
        plan=None,
        db_path=None,
        transport=None,
        rpm_cap=100,
        now=time.time,
        sleep=time.sleep,
        max_retries=5,
    ):
        self.api_key = (
            api_key if api_key is not None else os.environ.get("COINGECKO_API_KEY", "")
        )
        self.plan = (plan or os.environ.get("COINGECKO_API_PLAN", "pro")).lower()
        if self.plan not in BASE_URLS:
            raise CGError(f"unknown COINGECKO_API_PLAN: {self.plan!r}")
        self.base_url = BASE_URLS[self.plan]
        self.key_header = KEY_HEADERS[self.plan]
        self._transport = transport or _urllib_transport
        self._now = now
        self._sleep = sleep
        self._max_retries = max_retries
        self._bucket = _TokenBucket(rpm_cap, sleep=sleep)
        self._mem_cache = {}
        self._mem_lock = threading.Lock()
        self._db_lock = threading.Lock()
        # check_same_thread=False: this client is process-wide
        # (app/server.py cg()) and the ThreadingHTTPServer calls it
        # from request threads other than the one that built it, so
        # its SQLite connection must be usable across threads. That
        # is safe ONLY because every use of self._conn — _cache_get,
        # _cache_put, _count_call, calls_today — is serialized
        # through self._db_lock; the connection is never touched
        # concurrently or outside that lock.
        self._conn = dbmod.connect(db_path, check_same_thread=False)

    # -- plumbing ---------------------------------------------------------

    def _cache_key(self, path, params):
        qs = urllib.parse.urlencode(sorted((params or {}).items()))
        return f"{path}?{qs}"

    def _cache_get(self, key):
        now = int(self._now())
        with self._mem_lock:
            hit = self._mem_cache.get(key)
            if hit and hit[1] > now:
                return hit[0]
        with self._db_lock:
            row = self._conn.execute(
                "SELECT response_json, expires_at FROM cg_cache WHERE cache_key=?",
                (key,),
            ).fetchone()
        if row and row["expires_at"] > now:
            data = json.loads(row["response_json"])
            with self._mem_lock:
                self._mem_cache[key] = (data, row["expires_at"])
            return data
        return None

    def _cache_put(self, key, data, ttl):
        expires = int(self._now()) + int(ttl)
        with self._mem_lock:
            self._mem_cache[key] = (data, expires)
        with self._db_lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO cg_cache(cache_key, response_json,"
                " fetched_at, expires_at) VALUES (?,?,?,?)",
                (key, json.dumps(data), int(self._now()), expires),
            )
            self._conn.commit()

    def _count_call(self):
        day = time.strftime("%Y-%m-%d", time.gmtime(self._now()))
        with self._db_lock:
            self._conn.execute(
                "INSERT INTO cg_calls(day, count) VALUES (?,1)"
                " ON CONFLICT(day) DO UPDATE SET count=count+1",
                (day,),
            )
            self._conn.commit()

    def calls_today(self):
        day = time.strftime("%Y-%m-%d", time.gmtime(self._now()))
        with self._db_lock:
            row = self._conn.execute(
                "SELECT count FROM cg_calls WHERE day=?", (day,)
            ).fetchone()
        return int(row["count"]) if row else 0

    def get(self, path, params=None, ttl=TTL_DETAIL):
        """GET a CoinGecko path with cache, rate limiting and backoff."""
        key = self._cache_key(path, params)
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {self.key_header: self.api_key} if self.api_key else {}
        backoff = 1.0
        last_status = None
        for attempt in range(self._max_retries + 1):
            self._bucket.acquire()
            self._count_call()
            status, resp_headers, body = self._transport("GET", url, headers)
            last_status = status
            if status == 200:
                try:
                    data = json.loads(body.decode("utf-8"))
                except Exception as e:
                    raise CGError(f"bad JSON from {path}: {e}", status=status)
                self._cache_put(key, data, ttl)
                return data
            if status == 429 and attempt < self._max_retries:
                retry_after = resp_headers.get("Retry-After") or resp_headers.get(
                    "retry-after"
                )
                wait = float(retry_after) if retry_after else backoff
                self._sleep(wait)
                backoff = min(backoff * 2, 30.0)
                continue
            raise CGError(f"CoinGecko {path} -> HTTP {status}", status=status)
        raise CGError(f"CoinGecko {path} -> HTTP {last_status}", status=last_status)

    # -- endpoint methods (§5.2) ------------------------------------------

    def coins_markets(self, page=1, per_page=250, ids=None, category=None,
                      order="market_cap_desc", ttl=TTL_CATALOG):
        params = {
            "vs_currency": "usd",
            "order": order,
            "per_page": per_page,
            "page": page,
            "sparkline": "false",
        }
        if ids:
            params["ids"] = ",".join(ids)
        if category:
            params["category"] = category
        return self.get("/coins/markets", params, ttl=ttl)

    def coin_detail(self, coin_id, ttl=TTL_DETAIL):
        params = {
            "localization": "false",
            "tickers": "false",
            "market_data": "true",
            "community_data": "false",
            "developer_data": "false",
            "sparkline": "false",
        }
        return self.get(f"/coins/{coin_id}", params, ttl=ttl)

    def search(self, query, ttl=TTL_SEARCH):
        return self.get("/search", {"query": query}, ttl=ttl)

    def search_trending(self, ttl=TTL_TRENDING):
        return self.get("/search/trending", ttl=ttl)

    def coins_categories(self, ttl=TTL_CATALOG):
        return self.get("/coins/categories", ttl=ttl)

    def rwas_list(self, ttl=TTL_CATALOG):
        return self.get("/rwas/list", ttl=ttl)

    def rwas_markets(self, page=1, per_page=250, ttl=TTL_CATALOG):
        return self.get("/rwas/markets", {"per_page": per_page, "page": page}, ttl=ttl)

    def onchain_trending_pools(self, page=1, ttl=TTL_TRENDING):
        return self.get(
            "/onchain/networks/solana/trending_pools", {"page": page}, ttl=ttl
        )

    def onchain_token(self, address, ttl=TTL_DETAIL):
        return self.get(f"/onchain/networks/solana/tokens/{address}", ttl=ttl)

    def simple_price(self, ids, ttl=TTL_LIVE_PRICE):
        return self.get(
            "/simple/price",
            {"ids": ",".join(ids), "vs_currencies": "usd",
             "include_24hr_change": "true"},
            ttl=ttl,
        )

    # -- settlement-grade endpoints (§5.2, §5.3) -----------------------
    # Snapshot pulls are NEVER served from cache (ttl=0): a snapshot
    # is one specific pull at one timestamp, archived raw by the
    # caller (§5.5 — snapshots are immutable once stored).

    def market_chart_range(self, coin_id, from_ts, to_ts):
        """Hourly price points over [from_ts, to_ts] (§5.3 step 1)."""
        return self.get(
            f"/coins/{coin_id}/market_chart/range",
            {"vs_currency": "usd", "from": int(from_ts), "to": int(to_ts)},
            ttl=0,
        )

    def coin_history(self, coin_id, date_str):
        """Daily figure for a UTC date, dd-mm-yyyy (§5.3 cross-check)."""
        return self.get(
            f"/coins/{coin_id}/history", {"date": date_str}, ttl=0)

    def onchain_token_pools(self, address, page=1):
        """Pools for a Solana token, best first (§5.3 sol: ladder)."""
        return self.get(
            f"/onchain/networks/solana/tokens/{address}/pools",
            {"page": page}, ttl=0)

    def onchain_pool_ohlcv_day(self, pool_address, before_ts=None, limit=100):
        """Daily OHLCV candles for a pool (§5.3 sol: settlement)."""
        params = {"aggregate": 1, "limit": int(limit)}
        if before_ts is not None:
            params["before_timestamp"] = int(before_ts)
        return self.get(
            f"/onchain/networks/solana/pools/{pool_address}/ohlcv/day",
            params, ttl=0)

    def onchain_token_price(self, addresses, ttl=TTL_LIVE_PRICE):
        """Batched current prices for Solana mints (<=30 per call,
        §5.2 live ticks). Returns the raw response; callers read
        data.attributes.token_prices."""
        joined = ",".join(addresses[:30])
        return self.get(
            f"/onchain/simple/networks/solana/token_price/{joined}",
            ttl=ttl)
