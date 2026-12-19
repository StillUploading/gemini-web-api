"""Tests for client retries and atomic private file writes."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gemini_web.backend import GeminiBackend
from gemini_web.client import AuthError, GeminiChat, TransientError
from gemini_web.cookies import write_private_file


class RetryTest(unittest.TestCase):
    def make_chat(self):
        chat = GeminiChat("SID=x", cookie_path=None)
        chat.recover = mock.Mock()
        return chat

    def test_transient_error_is_retried(self):
        chat = self.make_chat()
        calls = []

        def fake_send(prompt, on_delta=None):
            calls.append(1)
            if len(calls) < 3:
                raise TransientError("temporary")
            return "ok"

        chat._send_once = fake_send
        with mock.patch("gemini_web.client.time.sleep") as sleep:
            self.assertEqual(chat.send("hi"), "ok")
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleep.call_count, 2)

    def test_transient_error_gives_up_after_three_attempts(self):
        chat = self.make_chat()
        calls = []

        def fake_send(prompt, on_delta=None):
            calls.append(1)
            raise TransientError("down")

        chat._send_once = fake_send
        with mock.patch("gemini_web.client.time.sleep"):
            with self.assertRaises(TransientError):
                chat.send("hi")
        self.assertEqual(len(calls), 3)

    def test_no_retry_after_partial_output(self):
        chat = self.make_chat()
        calls = []
        received = []

        def fake_send(prompt, on_delta=None):
            calls.append(1)
            if on_delta:
                on_delta("partial")
            raise TransientError("cut")

        chat._send_once = fake_send
        with mock.patch("gemini_web.client.time.sleep") as sleep:
            with self.assertRaises(TransientError):
                chat.send("hi", on_delta=received.append)
        self.assertEqual(len(calls), 1)
        self.assertEqual(received, ["partial"])
        sleep.assert_not_called()

    def test_auth_error_recovers_and_retries_once(self):
        chat = self.make_chat()
        calls = []

        def fake_send(prompt, on_delta=None):
            calls.append(1)
            if len(calls) == 1:
                raise AuthError("expired")
            return "ok"

        chat._send_once = fake_send
        self.assertEqual(chat.send("hi"), "ok")
        self.assertEqual(len(calls), 2)
        chat.recover.assert_called_once()

    def test_auth_error_after_recovery_is_raised(self):
        chat = self.make_chat()

        def fake_send(prompt, on_delta=None):
            raise AuthError("expired")

        chat._send_once = fake_send
        with self.assertRaises(AuthError):
            chat.send("hi")
        chat.recover.assert_called_once()


class BackendCookiePathTest(unittest.TestCase):
    def test_cookie_path_accepts_a_string(self):
        # The server passes the --cookies argument as a plain string.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cookies.txt"
            write_private_file(path, "SID=dummy\n")
            backend = GeminiBackend(
                cookie_path=str(path), use_browser=False
            )
            self.assertEqual(backend.cookie_path, path)
            self.assertEqual(backend._load_cookies(), "SID=dummy")


class PrivateFileTest(unittest.TestCase):
    def test_atomic_write_replaces_content_without_leftovers(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "sub" / "cookies.txt"
            write_private_file(target, "first\n")
            write_private_file(target, "second\n")
            self.assertEqual(target.read_text(encoding="utf-8"), "second\n")
            leftovers = [
                path
                for path in target.parent.iterdir()
                if path.name != "cookies.txt"
            ]
            self.assertEqual(leftovers, [])

    def test_failed_write_keeps_previous_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "cookies.txt"
            write_private_file(target, "keep\n")
            with mock.patch("gemini_web.cookies.os.replace",
                            side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    write_private_file(target, "new\n")
            self.assertEqual(target.read_text(encoding="utf-8"), "keep\n")
            leftovers = [
                path
                for path in Path(tmp).iterdir()
                if path.name != "cookies.txt"
            ]
            self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
