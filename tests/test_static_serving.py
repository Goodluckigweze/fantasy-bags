"""Tests: file-serving routes must never escape their base dir.

Regression coverage for the path-traversal class in app/server.py:
the /static/ route and the /league/<id>/verify/archive/ download
route both serve files via Handler._serve_file, which resolves the
candidate and requires containment in the intended base directory.
Before the fix, /static/ joined the raw remainder onto STATIC_DIR
after only a ".." substring check, so an ABSOLUTE remainder
("/static//etc/passwd") discarded STATIC_DIR entirely and served
any file the process could read — including .codespace-secrets/.

Requests here go through http.client with the raw path untouched
(urllib/curl would normalise dot segments before sending).
"""
import http.client
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("SESSION_SECRET", "test-secret-for-unit-tests")

from app import leagues
from app.server import Handler, STATIC_DIR

CANARY = "FB-TRAVERSAL-CANARY-51d2e7"
WALLET = "4pz84KGwid1ehVtPyeBZZDMyrArVEfM9YPmpJFob2F2r"


class FileServingTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fb-fileserve-")
        self.db_path = os.path.join(self.tmp, "test.db")
        self._old_db = os.environ.get("FB_DB_PATH")
        os.environ["FB_DB_PATH"] = self.db_path
        # Canary OUTSIDE any served directory, at an absolute path.
        self.canary = Path(self.tmp) / "secret.txt"
        self.canary.write_text(CANARY + "\n")
        # Canary mimicking the deployment's keypair location.
        secrets_dir = Path(self.tmp) / ".codespace-secrets"
        secrets_dir.mkdir()
        self.keypair_canary = secrets_dir / "pot.json"
        self.keypair_canary.write_text(CANARY + "-POT\n")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        if self._old_db is None:
            os.environ.pop("FB_DB_PATH", None)
        else:
            os.environ["FB_DB_PATH"] = self._old_db

    def get_raw(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=10)
        conn.request("GET", path)
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        return resp.status, body

    def assert_blocked(self, path, marker=CANARY):
        status, body = self.get_raw(path)
        self.assertEqual(status, 404, f"{path} -> {status}")
        self.assertNotIn(marker.encode(), body)


class TestStaticRoute(FileServingTestCase):
    def test_legit_assets_serve_byte_identical(self):
        for name in ("style.css", "privy.js", "league.js"):
            status, body = self.get_raw(f"/static/{name}")
            self.assertEqual(status, 200, name)
            self.assertEqual(body, (STATIC_DIR / name).read_bytes())

    def test_missing_file_404(self):
        status, _ = self.get_raw("/static/does-not-exist.css")
        self.assertEqual(status, 404)

    def test_absolute_path_remainder(self):
        # The original hole: Path joining discards STATIC_DIR.
        self.assert_blocked(f"/static/{self.canary}")
        self.assert_blocked(f"/static/{self.keypair_canary}",
                            marker=CANARY + "-POT")

    def test_absolute_etc_passwd(self):
        status, body = self.get_raw("/static//etc/passwd")
        self.assertEqual(status, 404)
        self.assertNotIn(b"root:", body)

    def test_plain_dotdot(self):
        self.assert_blocked("/static/../server.py",
                            marker="BaseHTTPRequestHandler")
        self.assert_blocked("/static/../../../../etc/passwd",
                            marker="root:")

    def test_encoded_dotdot(self):
        self.assert_blocked("/static/%2e%2e%2fserver.py",
                            marker="BaseHTTPRequestHandler")
        self.assert_blocked("/static/%2e%2e%2f%2e%2e%2fetc%2fpasswd",
                            marker="root:")

    def test_encoded_absolute(self):
        self.assert_blocked("/static/%2fetc%2fpasswd", marker="root:")
        encoded_canary = str(self.canary).replace("/", "%2f")
        self.assert_blocked(f"/static/{encoded_canary}")

    def test_mixed_encoded_separators(self):
        self.assert_blocked("/static/..%2f..%2fetc%2fpasswd",
                            marker="root:")
        self.assert_blocked("/static/....//....//etc/passwd",
                            marker="root:")

    def test_backslash_variants(self):
        self.assert_blocked("/static/..%5c..%5cetc%5cpasswd",
                            marker="root:")
        self.assert_blocked("/static/..\\..\\etc\\passwd",
                            marker="root:")

    def test_double_encoded(self):
        self.assert_blocked("/static/%252e%252e%252fetc%252fpasswd",
                            marker="root:")

    def test_symlink_escape(self):
        link = STATIC_DIR / "evil-link.css"
        try:
            os.symlink(self.canary, link)
            self.assert_blocked("/static/evil-link.css")
        finally:
            if link.is_symlink():
                link.unlink()


class TestArchiveRoute(FileServingTestCase):
    def setUp(self):
        super().setUp()
        self.league = leagues.create_league(WALLET, "Archive League")
        self.league_id = self.league["id"]
        self.snap_dir = Path(self.tmp) / "snapshots" / self.league_id
        self.snap_dir.mkdir(parents=True)
        self.archive_name = "100-OPEN-r1.json"
        (self.snap_dir / self.archive_name).write_text(
            '{"assets": {}}\n')
        # Canary in the PARENT snapshots dir and in another league's
        # dir: neither may be reachable through this league's route.
        self.parent_canary = Path(self.tmp) / "snapshots" / "canary.json"
        self.parent_canary.write_text(CANARY + "\n")
        other_dir = Path(self.tmp) / "snapshots" / "lg-other"
        other_dir.mkdir(parents=True)
        (other_dir / "canary.json").write_text(CANARY + "\n")

    def url(self, filename):
        return f"/league/{self.league_id}/verify/archive/{filename}"

    def test_legit_archive_serves(self):
        status, body = self.get_raw(self.url(self.archive_name))
        self.assertEqual(status, 200)
        self.assertEqual(body, b'{"assets": {}}\n')

    def test_dotdot_filename_blocked(self):
        self.assert_blocked(self.url(".."), marker="snapshots")

    def test_encoded_traversal_blocked(self):
        self.assert_blocked(self.url("..%2fcanary.json"))
        self.assert_blocked(self.url("%2e%2e%2fcanary.json"))

    def test_other_leagues_archive_not_served(self):
        # "canary.json" resolves inside THIS league's dir, where it
        # does not exist — the other league's copy stays unreachable.
        self.assert_blocked(self.url("canary.json"))

    def test_missing_archive_404(self):
        status, _ = self.get_raw(self.url("999-CLOSE-r9.json"))
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
