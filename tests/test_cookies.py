"""Tests for the browser cookie import and header building."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from gemini_web.cookies import (
    CookieError,
    build_cookie_header,
    _glob,
    _host_matches,
    read_google_cookies,
)


def make_db(path: Path, rows):
    connection = sqlite3.connect(path)
    connection.execute(
        "CREATE TABLE moz_cookies "
        "(host, name, value, path, expiry, creationTime, originAttributes)"
    )
    connection.executemany(
        "INSERT INTO moz_cookies VALUES (?,?,?,?,?,?,?)", rows
    )
    connection.commit()
    connection.close()


class HostMatchTest(unittest.TestCase):
    def test_domain_cookie_matches_subdomains(self):
        self.assertTrue(_host_matches(".google.com", "gemini.google.com"))
        self.assertTrue(_host_matches(".google.com", "google.com"))
        self.assertFalse(_host_matches(".google.com", "evilgoogle.com"))

    def test_exact_host(self):
        self.assertTrue(_host_matches("gemini.google.com", "gemini.google.com"))
        self.assertFalse(_host_matches("gemini.google.com", "other.google.com"))


class ReadCookiesTest(unittest.TestCase):
    def test_only_google_domains_are_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "cookies.sqlite"
            make_db(
                db,
                [
                    ("gemini.google.com", "a", "v1", "/", 0, 0, ""),
                    (".google.com", "b", "v2", "/", 0, 0, ""),
                    ("evilgoogle.com", "c", "v3", "/", 0, 0, ""),
                    ("notgoogle.com", "d", "v4", "/", 0, 0, ""),
                ],
            )
            hosts = {c["host"] for c in read_google_cookies(db)}
        self.assertIn("gemini.google.com", hosts)
        self.assertIn(".google.com", hosts)
        self.assertNotIn("evilgoogle.com", hosts)
        self.assertNotIn("notgoogle.com", hosts)

    def test_expired_and_partitioned_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "cookies.sqlite"
            make_db(
                db,
                [
                    ("gemini.google.com", "keep", "v", "/", 0, 0, ""),
                    ("gemini.google.com", "expired", "v", "/", 1, 0, ""),
                    ("gemini.google.com", "container", "v", "/", 0, 0, "^userContextId=2"),
                ],
            )
            names = {c["name"] for c in read_google_cookies(db)}
        self.assertEqual(names, {"keep"})


class HeaderTest(unittest.TestCase):
    def test_exact_host_wins_over_domain(self):
        cookies = [
            {"host": ".google.com", "name": "x", "value": "domain", "path": "/", "expiry": 0, "creation": 2},
            {"host": "gemini.google.com", "name": "x", "value": "exact", "path": "/", "expiry": 0, "creation": 1},
            {"host": "gemini.google.com", "name": "__Secure-1PSID", "value": "s", "path": "/", "expiry": 0, "creation": 1},
        ]
        header = build_cookie_header(cookies)
        self.assertIn("x=exact", header)
        self.assertIn("__Secure-1PSID=s", header)

    def test_missing_session_cookie_raises(self):
        with self.assertRaises(CookieError):
            build_cookie_header([])


class GlobTest(unittest.TestCase):
    def test_absolute_glob(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "profiles" / "a").mkdir(parents=True)
            (Path(tmp) / "profiles" / "a" / "cookies.sqlite").write_text("x")
            matches = _glob(Path(tmp) / "profiles" / "*" / "cookies.sqlite")
        self.assertEqual(len(matches), 1)

    def test_missing_glob_returns_empty(self):
        self.assertEqual(_glob(Path("/nonexistent") / "*" / "x"), [])


if __name__ == "__main__":
    unittest.main()
