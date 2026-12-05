"""Tests: cg_client cache, rate limiter, 429 backoff, call counter (§5.1/§5.5)."""
import json
import tempfile
import threading
import unittest
from pathlib import Path

from app.cg_client import CGError, CoinGeckoClient, _TokenBucket


class FakeTransport:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def __call__(self, method, url, headers):
        self.calls.append((method, url, headers))
        status, resp_headers, payload = self.script.pop(0)
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        return status, resp_headers, body


def ok(payload):
    return (200, {}, payload)


class ClientTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "t.db")
        self.sleeps = []

    def tearDown(self):
        self.tmp.cleanup()

    def make_client(self, transport):
        return CoinGeckoClient(
            api_key="test-key",
            plan="pro",
            db_path=self.db,
            transport=transport,
            sleep=self.sleeps.append,
        )


class TestCache(ClientTestCase):
    def test_second_call_served_from_cache(self):
        t = FakeTransport([ok({"hello": "world"})])
        c = self.make_client(t)
        a = c.get("/coins/markets", {"page": 1})
        b = c.get("/coins/markets", {"page": 1})
        self.assertEqual(a, {"hello": "world"})
        self.assertEqual(a, b)
        self.assertEqual(len(t.calls), 1)
        self.assertEqual(c.calls_today(), 1)

    def test_sqlite_cache_shared_across_instances(self):
        t1 = FakeTransport([ok([1, 2, 3])])
        c1 = self.make_client(t1)
        c1.get("/search", {"query": "sol"})
        t2 = FakeTransport([])  # any network call would explode the script
        c2 = self.make_client(t2)
        self.assertEqual(c2.get("/search", {"query": "sol"}), [1, 2, 3])
        self.assertEqual(len(t2.calls), 0)

    def test_key_header_and_base_url(self):
        t = FakeTransport([ok({})])
        c = self.make_client(t)
        c.get("/ping")
        method, url, headers = t.calls[0]
        self.assertTrue(url.startswith("https://pro-api.coingecko.com/api/v3/ping"))
        self.assertEqual(headers.get("x-cg-pro-api-key"), "test-key")


class TestCrossThread(ClientTestCase):
    def test_client_built_in_one_thread_serves_range_call_from_another(self):
        """Regression: the server's CoinGecko client is process-wide
        (app/server.py cg()) — built on whichever thread asks first,
        then called from other request threads of the
        ThreadingHTTPServer. Its SQLite cache connection must work
        from a thread that did not create it. Before the fix, the
        first cache read on the foreign thread raised
        sqlite3.ProgrammingError before any HTTP fetch, and the
        draft-lock snapshot silently fell back to catalogue prices
        for the whole OPEN snapshot."""
        payload = {
            "prices": [[1700000000000, 100.0], [1700003600000, 101.5]],
            "market_caps": [],
            "total_volumes": [],
        }
        t = FakeTransport([ok(payload)])
        c = self.make_client(t)  # built on this (main) thread
        result, errors = {}, []

        def call():
            try:
                result["data"] = c.market_chart_range(
                    "bitcoin", 1700000000, 1700003600)
            except Exception as e:
                errors.append(e)

        worker = threading.Thread(target=call)
        worker.start()
        worker.join(timeout=10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(result["data"], payload)
        self.assertEqual(len(t.calls), 1)


class TestBackoff(ClientTestCase):
    def test_429_retries_with_retry_after(self):
        t = FakeTransport([
            (429, {"Retry-After": "7"}, {"error": "slow down"}),
            ok({"done": True}),
        ])
        c = self.make_client(t)
        self.assertEqual(c.get("/coins/markets"), {"done": True})
        self.assertEqual(self.sleeps, [7.0])
        self.assertEqual(len(t.calls), 2)

    def test_429_exponential_without_header(self):
        t = FakeTransport([(429, {}, {}), (429, {}, {}), ok({"x": 1})])
        c = self.make_client(t)
        c.get("/coins/markets")
        self.assertEqual(self.sleeps, [1.0, 2.0])

    def test_http_error_raises(self):
        t = FakeTransport([(500, {}, {"error": "boom"})])
        c = self.make_client(t)
        with self.assertRaises(CGError) as ctx:
            c.get("/coins/markets")
        self.assertEqual(ctx.exception.status, 500)


class TestTokenBucket(unittest.TestCase):
    def test_bucket_waits_after_capacity(self):
        clock = {"t": 0.0}
        waits = []

        def fake_now():
            return clock["t"]

        def fake_sleep(seconds):
            waits.append(seconds)
            clock["t"] += seconds

        bucket = _TokenBucket(60, now=fake_now, sleep=fake_sleep)
        for _ in range(60):
            bucket.acquire()
        self.assertEqual(waits, [])  # capacity covers the first minute's burst
        bucket.acquire()  # 61st must wait ~1s for a refill
        self.assertEqual(len(waits), 1)
        self.assertAlmostEqual(waits[0], 1.0, places=6)


if __name__ == "__main__":
    unittest.main()
